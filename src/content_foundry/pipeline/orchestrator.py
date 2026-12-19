"""Pipeline orchestrator — sequences stages, drives the revision loop, enforces resumability,
the production gate, budget cap, and persistence (Ch. 14)."""

from __future__ import annotations

import contextlib
import random
import time
from pathlib import Path
from typing import Any

from ulid import ULID

from ..agents import (
    Brainstormer,
    DataFetcher,
    InstructionPlanner,
    Judge,
    Publisher,
    Renderer,
    Researcher,
    ScriptGenerator,
    Visuals,
    Voiceover,
)
from ..agents.judge_checks import (
    credential_recital_report,
    custom_ending_requested,
    detect_shell_expanded_dollars,
    open_loop_report,
    prompt_meta_leak_report,
    redundancy_report,
    serious_tone_requested,
    specified_figures_report,
)
from ..agents.research import research_key_facts
from ..agents.voiceover import reassemble_saved
from ..config import get_settings
from ..errors import BudgetExhaustedError, ContentFoundryError, SchemaValidationError
from ..logging import configure_logging, get_logger, set_run_log_file
from ..models import (
    DataBrief,
    IdeaSelection,
    JudgeReport,
    PublishResult,
    ResearchBrief,
    RunResult,
    RunState,
    Script,
    Verdict,
    VideoAsset,
    VisualPackage,
    VoiceoverAsset,
)
from ..persistence import Repository, init_db, make_engine, make_session_factory
from ..production.captions import write_srt
from ..providers import (
    build_broll_client,
    build_image_provider,
    build_llm_provider,
    build_publisher,
    build_render_backend,
    build_sfx_client,
    build_tts_provider,
)
from ..safeguards import CreditMonitor
from ..templates import get_template, pick_perspective_modifier, select_template
from .artifacts import (
    ARTIFACT_FILENAMES,
    ensure_run_dirs,
    load_model,
    load_run_data,
    load_run_idea,
    load_run_instructions,
    next_run_id,
    run_paths,
    save_model,
    save_run_data,
    save_run_format,
    save_run_idea,
    save_run_instructions,
    sha256_file,
)
from .creator_data import creator_key_facts, extract_instruction_facts, resolve_data
from .package import build_package_md
from .stages import PRODUCTION_STAGES, stages_between
from .topic_relevance import filter_to_idea

_UNSET = object()

_STAGE_LABELS = {
    "voiceover": "Voiceover (TTS)",
    "visuals": "Visuals & thumbnail",
    "render": "Rendering video",
    "publish": "Publishing",
}

ARTIFACT_MODELS: dict[str, tuple[type, str]] = {
    "data_brief": (DataBrief, "data_brief"),
    "script": (Script, "script"),
    "judge_report": (JudgeReport, "judge_report"),
    "voiceover": (VoiceoverAsset, "voiceover"),
    "visuals": (VisualPackage, "visuals"),
    "video": (VideoAsset, "video"),
    "publish": (PublishResult, "publish"),
}


class Orchestrator:
    def __init__(
        self,
        settings=None,
        *,
        repository: Repository | None = None,
        dry_run: bool = False,
        llm_provider=None,
        sources=None,
        tts_provider=None,
        image_provider=_UNSET,
        broll_client=None,
        render_backend=None,
        publisher=None,
        sfx_client=None,
        reporter=None,
        idea_chooser=None,
    ) -> None:
        self.s = settings or get_settings()
        self._reporter = reporter
        self._idea_chooser = idea_chooser
        # With a live progress reporter (the CLI), keep the CONSOLE quiet so it doesn't fight the
        # spinner — but only at the renderer, so the per-run run.log still records everything.
        if reporter is not None:
            configure_logging(fmt="console", console_level="ERROR")
        else:
            configure_logging()
        self.log = get_logger(component="orchestrator")
        self.repo = repository or self._build_repo()
        self.dry_run = dry_run
        self._llm = llm_provider
        self._sources = sources
        self._tts = tts_provider
        self._image = image_provider
        self._broll = broll_client
        self._render = render_backend
        self._publisher = publisher
        self._sfx = sfx_client
        self._run_instructions = ""  # per-run creator steer (raw --instructions)
        self._run_data = ""  # per-run creator-supplied facts (resolved --data text)
        self._voiceover_scenes: set[int] | None = None
        self._research_focus_text = ""  # steer for research synthesis (routed or verbatim)
        self._script_directions_text = ""  # steer for script generation (routed or verbatim)
        self._research_queries: list[str] = []  # planner-derived web searches for research
        self.credit = CreditMonitor(
            budget_usd=self.s.monthly_budget_usd,
            month_to_date_usd=float(self.repo.get_meta("spend_month", "0") or 0),
        )

    def _emit(self, event: str, **data) -> None:
        """Send a human-friendly progress event to the optional reporter (never raises)."""
        if self._reporter is not None:
            with contextlib.suppress(Exception):  # reporting must never break a run
                self._reporter(event, **data)

    # ============================================================= public API
    def run(
        self,
        *,
        run_id: str | None = None,
        from_stage: str = "fetch",
        to_stage: str = "publish",
        input_path: str | None = None,
        template_id: str | None = None,
        force: bool = False,
        niche: str | None = None,
        topic_seed: str | None = None,
        idea: str | None = None,
        instructions: str | None = None,
        data: str | None = None,
        voiceover_scenes: set[int] | None = None,
    ) -> RunResult:
        start = time.time()
        if voiceover_scenes is not None and (
            not run_id or from_stage != "voiceover" or to_stage != "voiceover"
        ):
            raise SchemaValidationError(
                "Selective voiceover requires an existing run and voiceover-only stages."
            )
        self._voiceover_scenes = voiceover_scenes
        if voiceover_scenes is not None:
            force = True
        niche = niche or self.s.target_niche
        stages = stages_between(from_stage, to_stage)
        run_id = self._ensure_run(run_id, topic_seed)
        paths = run_paths(run_id, self.s.output_dir)
        ensure_run_dirs(paths)
        if self.s.run_log_enabled:
            set_run_log_file(
                str(paths.root / "run.log")
            )  # tee every log line to a per-run debug file
        save_run_format(
            paths, self.s.content_format
        )  # so a re-run/thumbnail keeps this run's shape
        # Persist + REUSE the run's idea so a re-run (e.g. `--from-stage fetch` without `--idea`) keeps
        # the SAME topic instead of collapsing to the bare niche — the root of the "ML system design ->
        # tech career ladder" drift. A --idea/--topic passed now wins and is (re)saved; else reuse it.
        idea = (
            idea or topic_seed or load_run_idea(run_id, self.s.output_dir) or ""
        ).strip() or None
        if idea:
            save_run_idea(paths, idea)
        # Extra creator instructions: a steer that drives BOTH the research direction and the script's
        # angle/emphasis. Persisted + reused on a re-run exactly like the idea, so the whole run stays
        # pointed the way the creator asked even when re-run later without --instructions.
        self._run_instructions = (
            resolve_data(instructions) or load_run_instructions(run_id, self.s.output_dir) or ""
        ).strip()
        if self._run_instructions:
            save_run_instructions(paths, self._run_instructions)
        # The creator's OWN data (--data, literal text or a .txt file) outranks everything researched.
        # Resolved to text up front so the run is reproducible if that file later changes, then
        # persisted + reused exactly like the idea and instructions.
        self._run_data = (
            resolve_data(data) or load_run_data(run_id, self.s.output_dir) or ""
        ).strip()
        if self._run_data:
            save_run_data(paths, self._run_data)
        # DEFAULT steer = the raw instructions drive BOTH research and script (no extra queries). When
        # generating WITH instructions, the Instruction Planner (Agent 1.4) may REFINE this into a
        # routed plan: fact-finding focus + concrete search queries for research, delivery directions
        # for the script. Best-effort — a disabled/failed planner leaves these verbatim defaults.
        self._research_focus_text = self._run_instructions
        self._script_directions_text = self._run_instructions
        self._research_queries = []
        if self._run_instructions and "generate" in stages:
            self._plan_instructions(idea or niche, paths)
        self.log.info("run_start", run_id=run_id, from_stage=from_stage, to_stage=to_stage)
        self._emit("start", run_id=run_id, from_stage=from_stage, to_stage=to_stage, niche=niche)
        shell_corrupt = detect_shell_expanded_dollars(f"{idea or ''}\n{self._run_instructions}")
        if shell_corrupt:
            self.log.warning("shell_dollar_expansion_detected", run_id=run_id, detail=shell_corrupt)
            self._emit(
                "warn",
                message=(
                    f"Possible shell '$variable' stripping in idea/instructions ({shell_corrupt}). "
                    "In PowerShell, wrap --idea / --instructions in single quotes ('...') or pass a .txt file."
                ),
            )

        produced: dict[str, object] = {}
        hashes: dict[str, str] = {}
        self._preload(run_id, from_stage, input_path, paths, produced, hashes)

        try:
            result = self._execute(
                run_id,
                stages,
                paths,
                produced,
                hashes,
                niche=niche,
                topic_seed=topic_seed,
                template_id=template_id,
                force=force,
                idea=idea,
            )
        except ContentFoundryError as exc:
            self.repo.update_run(run_id, state=RunState.FAILED.value)
            self._persist_spend()
            self.log.error("run_failed", run_id=run_id, error=str(exc))
            raise

        self._persist_spend()
        result.duration_sec = round(time.time() - start, 2)
        self.log.info("run_end", run_id=run_id, state=result.final_state.value)
        self._emit(
            "end",
            run_id=run_id,
            state=result.final_state.value,
            verdict=result.verdict.value if result.verdict else None,
        )
        return result

    # ============================================================== execution
    def _execute(
        self,
        run_id,
        stages,
        paths,
        produced,
        hashes,
        *,
        niche,
        topic_seed,
        template_id,
        force,
        idea=None,
    ) -> RunResult:
        run_root = paths.root
        if "fetch" in stages or "generate" in stages:
            for stale_key in ("judge_report", "voiceover", "visuals", "video", "publish"):
                produced.pop(stale_key, None)
                hashes.pop(stale_key, None)
            with contextlib.suppress(OSError):
                paths.artifact("judge_report").unlink(missing_ok=True)
            self.repo.update_run(run_id, final_verdict=None, approved_attempt_id=None)
            verdict = None
        else:
            verdict = self._latest_verdict(run_id, produced)
        handled_judge = False
        gate_checked = False
        self._check_budget(run_id)

        for stage in stages:
            if stage == "fetch":
                self._emit("step", label="Fetching topic signals")
                brief = DataFetcher(self.s, self.repo, self._sources).run(
                    run_id, niche=niche, topic_seed=topic_seed or idea
                )
                self._persist(run_id, "data_brief", brief, paths, produced, hashes, None, {})
                self.repo.update_run(run_id, state=RunState.FETCHED.value)
                live = ", ".join(s for s, ok in brief.coverage.items() if ok) or "none"
                self._emit(
                    "done", label="Data brief", detail=f"{len(brief.key_facts)} facts · {live}"
                )

            elif stage == "generate":
                if "judge" in stages:
                    verdict = self._gen_judge_loop(
                        run_id,
                        paths,
                        produced,
                        hashes,
                        template_id=template_id,
                        idea=idea,
                        force=force,
                    )
                    handled_judge = True
                else:
                    self._generate_once(
                        run_id,
                        paths,
                        produced,
                        hashes,
                        template_id=template_id,
                        idea=idea,
                        force=force,
                    )

            elif stage == "judge":
                if handled_judge:
                    continue
                verdict = self._judge_once(run_id, paths, produced, hashes)

            elif stage in PRODUCTION_STAGES:
                if not gate_checked:
                    # `force=True` only bypasses the verdict check when invoking a standalone
                    # production stage directly (`"judge" not in stages`); when the Judge ran in
                    # this invocation, a non-PASS verdict MUST hard-block production stages.
                    gate_ok = verdict == Verdict.PASS or (force and "judge" not in stages)
                    if not gate_ok:
                        self.log.info(
                            "production_gate_blocked", run_id=run_id, verdict=str(verdict)
                        )
                        self._emit("gate", ok=False, verdict=verdict.value if verdict else None)
                        break
                    if self.s.require_script_approval and handled_judge and not force:
                        self.log.info("awaiting_script_approval", run_id=run_id)
                        self._emit("gate", ok=False, awaiting_approval=True, run_id=run_id)
                        break
                    self._emit("gate", ok=True)
                    gate_checked = True
                self._run_production_stage(
                    stage, run_id, run_root, paths, produced, hashes, force=force
                )

        self._assemble_package(run_id, paths, produced)
        return self._build_result(run_id, stages, paths, produced)

    # ----------------------------------------------------- generate <-> judge
    def _revise_reason(self, report, script, brief=None) -> str | None:
        """Human-readable 'why not PASS' for the progress line. Covers the length/completeness gate,
        every deterministic hard gate (which are NOT scored rubric dimensions), failing hard floors
        (respecting high-score gate relief), compliance, and template fatigue."""
        if report.verdict == Verdict.PASS:
            return None
        s = self.s
        factor = 1.0 - (
            s.gate_relief_ratio if report.weighted_total >= s.gate_relief_score else 0.0
        )
        floor = int(s.min_script_word_ratio * s.effective_target_words * factor)
        min_scenes = max(2, round(s.effective_min_scenes * factor))
        bits: list[str] = []
        if len(script.scenes) < min_scenes or script.word_count < floor:
            bits.append(
                f"too short ({script.word_count} words, need {floor}+ for target "
                f"{s.effective_target_words}, {len(script.scenes)} scenes)"
            )
        if not prompt_meta_leak_report(script)[0]:
            bits.append("prompt meta-leak")
        if not specified_figures_report(script, self._run_instructions, brief=brief)[0]:
            bits.append("changed specified figures")
        if not credential_recital_report(
            script,
            s.creator_bio,
            is_short=s.is_short,
            min_opening_sec=s.opening_peak_window_sec,
        )[0]:
            bits.append("credential recital")
        if not s.is_short and not open_loop_report(script)[0]:
            bits.append("unfulfilled open loop")
        if not redundancy_report(script, threshold=s.max_scene_similarity)[0]:
            bits.append("duplicate scenes")
        serious = serious_tone_requested(self._run_instructions)
        custom_end = custom_ending_requested(self._run_instructions)
        relieved_dims = {"insight", "wittiness", "engagement"}
        for d in report.scores:
            if d.dimension == "compliance" and not d.passed:
                bits.append("missing synthetic disclosure")
                continue
            if d.minimum is None:
                continue
            base_min = (
                0.0
                if (
                    (d.dimension == "wittiness" and serious)
                    or (d.dimension == "ending" and custom_end)
                )
                else d.minimum
            )
            eff_min = round(base_min * (factor if d.dimension in relieved_dims else 1.0), 2)
            if eff_min > 0 and d.score < eff_min:
                bits.append(f"{d.dimension} {d.score:.1f}<{eff_min:.1f}")
        if report.template_fatigue:
            bits.append("template fatigue")
        if not bits and report.weighted_total < s.pass_threshold:
            bits.append(f"score {report.weighted_total:.2f} < {s.pass_threshold}")
        return "; ".join(bits) or f"verdict {report.verdict.value}"

    def _resolve_idea(self, run_id, paths, brief, seed, recent_hooks, *, force=False) -> str:
        """The user's --idea (``seed``) FOCUSES the brainstormer rather than being used verbatim, so
        the script is a concrete, relevant video instead of generic niche filler. The Brainstormer
        proposes several ideas; an interactive chooser (CLI) picks one, else the first is used.
        Brainstorm off => the seed is used raw. Either way the ideas + the exact pick are recorded
        to ``ideas.json`` for provenance. On a resume (``ideas.json`` already exists) the saved pick
        is reused so re-running generate keeps the SAME video, unless ``force``."""
        seed = (seed or "").strip()
        if not force:
            saved = self._load_ideas(paths)
            if saved and saved.chosen:
                self._emit("done", label="Idea (reused)", detail=saved.chosen[:80])
                return saved.chosen
        if not self.s.brainstorm_enabled:
            self._record_idea(run_id, paths, seed=seed, generated=[], chosen=seed, source="seed")
            return seed
        ideas = Brainstormer(self.s, self._llm_provider()).propose(
            brief, recent_ideas=recent_hooks, count=self.s.brainstorm_idea_count, focus=seed
        )
        if not ideas:
            self._record_idea(run_id, paths, seed=seed, generated=[], chosen=seed, source="seed")
            return seed
        # Proven ideas (real YouTube outliers) are offered ALONGSIDE the brainstormed ones, each with
        # a view-count proof tag; the picker shows the tagged line but the run commits to the clean
        # title. Disabled/unavailable => proven==[] and the picker is exactly the brainstorm list.
        proven = self._mine_proven_ideas(brief.niche, seed)
        offered, display_to_idea = self._merge_idea_options(proven, ideas)
        picked = (self._idea_chooser(offered) if self._idea_chooser else offered[0]) or offered[0]
        chosen = display_to_idea.get(picked, picked)  # map a tagged line back to its clean title
        source = "brainstorm" if chosen in display_to_idea.values() else "custom"
        # Index of the PICKED display line (proven ideas carry a proof tag, so the clean `chosen`
        # title is not itself in `offered` — matching the tagged line is what makes the index right).
        chosen_index = offered.index(picked) if picked in offered else -1
        self._record_idea(
            run_id,
            paths,
            seed=seed,
            generated=offered,
            chosen=chosen,
            source=source,
            chosen_index=chosen_index,
        )
        self._emit("done", label="Idea", detail=chosen[:80])
        return chosen

    @staticmethod
    def _merge_idea_options(proven, brainstormed) -> tuple[list[str], dict[str, str]]:
        """Build the picker list — proven (proof-tagged) first, then brainstormed — plus a map from
        each DISPLAYED line back to the clean idea text a chosen run should actually build."""
        display_to_idea: dict[str, str] = {}
        offered: list[str] = []
        for idea in proven:
            line = idea.display()
            offered.append(line)
            display_to_idea[line] = idea.title
        for idea in brainstormed:
            offered.append(idea)
            display_to_idea.setdefault(idea, idea)
        return offered, display_to_idea

    def _mine_proven_ideas(self, niche: str, focus: str = "") -> list:
        """Mine outlier videos for proven ideas RELEVANT to the niche + the run's idea (``focus``);
        a nice-to-have that never raises (``[]`` on any problem — feature off, no API key, quota
        exhausted, network error)."""
        if not self.s.idea_mining_enabled:
            return []
        try:
            from ..agents import IdeaMiner
            from ..providers import build_youtube_data_client

            client = build_youtube_data_client(self.s)
            if not getattr(client, "enabled", False):
                return []
            return IdeaMiner(self.s, client).mine(niche, focus=focus)
        except Exception as exc:  # defensive: mining must never break idea selection
            self.log.warning("idea_mining_unavailable", error=str(exc))
            return []

    def _record_idea(
        self, run_id, paths, *, seed, generated, chosen, source, chosen_index=-1
    ) -> None:
        """Persist the brainstormed ideas + the exact pick to ``ideas.json`` for later inspection."""
        selection = IdeaSelection(
            run_id=run_id,
            seed=seed,
            brainstorm_enabled=self.s.brainstorm_enabled,
            source=source,
            generated=list(generated),
            chosen=chosen,
            chosen_index=chosen_index,
        )
        save_model(selection, paths.ideas)

    def _plan_instructions(self, idea, paths) -> None:
        """Agent 1.4: decompose --instructions into a ROUTED plan so research + the script each act on
        the right parts (research gets the fact-finding focus + concrete web-search queries; the script
        gets the delivery directions, the running order, the takes to argue against and the exact
        vocabulary). Best-effort — the planner falls back to a verbatim plan on failure, so this only
        REFINES the verbatim defaults set in run()."""
        if not self.s.instruction_planner_enabled:
            return
        self._emit("step", label="Planning your instructions")
        plan = InstructionPlanner(self.s, self._llm_provider()).plan(idea, self._run_instructions)
        # Terminology is routed to BOTH sides on purpose: research has to VERIFY the terms, and the
        # script has to USE them exactly. Getting one wrong is what an expert audience notices first.
        focus = _sections(
            ("FIND AND VERIFY", plan.research_focus),
            ("GET THIS VOCABULARY RIGHT", plan.terminology),
        )
        directions = _sections(
            ("HOW TO DELIVER IT", plan.script_directions),
            ("RUNNING ORDER", plan.outline),
            ("ARGUE AGAINST THESE — name them and refute them", plan.avoid),
            ("USE THIS VOCABULARY EXACTLY", plan.terminology),
        )
        if focus:
            self._research_focus_text = focus
        if directions:
            self._script_directions_text = directions
        self._research_queries = list(plan.research_queries)
        self._write_plan_debug(paths, plan)
        self._emit(
            "done",
            label="Instruction plan",
            detail=f"{len(plan.research_focus)} research · {len(plan.research_queries)} queries · "
            f"{len(plan.script_directions)} script · {len(plan.outline)} beats · "
            f"{len(plan.avoid)} myths · {len(plan.terminology)} terms",
        )

    def _write_plan_debug(self, paths, plan) -> None:
        """Persist the routed plan for inspection (not a loaded artifact). Best-effort."""
        with contextlib.suppress(Exception):
            (paths.root / "instruction_plan.json").write_text(
                plan.model_dump_json(indent=2), encoding="utf-8"
            )

    def _run_research(self, run_id, paths, brief, idea, *, force=False) -> ResearchBrief | None:
        """Agent 1.5: synthesize a source-backed DEPTH report for the chosen idea and persist it. Runs
        ONCE per generate stage (before the revision loop), so all attempts share it. Best-effort —
        research is enrichment, so any failure degrades to no research rather than blocking the run. On
        a resume it reuses a prior ``research.json`` for the SAME idea (research is a slow LLM + web
        call) unless ``force``."""
        if not self.s.research_enabled:
            return None
        if not force and paths.research.exists():
            try:
                cached = load_model(ResearchBrief, paths.research, expected_stage="research")
            except SchemaValidationError:
                cached = None
            if cached and cached.idea == idea:
                self._emit(
                    "done", label="Research (reused cached)", detail=f"{len(cached.points)} points"
                )
                return cached
        self._emit("step", label="Researching the topic")
        try:
            research = Researcher(
                self.s, self._llm_provider(), search_provider=self._search_provider()
            ).run(
                run_id,
                brief,
                idea=idea,
                instructions=self._research_focus_text,
                research_queries=self._research_queries,
            )
        except Exception as exc:  # never fatal
            self.log.warning("research_failed", run_id=run_id, error=str(exc))
            return None
        save_model(research, paths.research)
        if research.used_model:
            self.credit.record(research.used_model, 3000, 400)
        self._emit("done", label="Research", detail=f"{len(research.points)} points")
        return research

    def _search_provider(self):
        """Web-search provider for the Researcher's idea-focused fetch (built per generate stage,
        best-effort). None on failure, so research simply falls back to the brief's own URLs."""
        try:
            from ..datasources.search import build_search_provider

            return build_search_provider(self.s)
        except Exception as exc:
            self.log.warning("search_provider_unavailable", error=str(exc))
            return None

    def _resolve_affiliates(self, brief, idea):
        """Resolve affiliate resource candidates (tag-matched platforms + a REAL Amazon book) ONCE
        before generation, so the writer can name only resources whose links actually exist. Best-
        effort: any failure yields no candidates (the script then names no resource)."""
        if not getattr(self.s, "affiliate_enabled", False):
            return []
        try:
            from ..production.affiliate import resolve_candidates

            return resolve_candidates(
                self.s,
                idea=idea,
                niche=brief.niche,
                search_provider=self._search_provider(),
                amazon_queries=self._affiliate_queries(idea, brief.niche),
            )
        except Exception as exc:  # affiliate discovery must never break generation
            self.log.warning("affiliate_resolve_failed", error=str(exc))
            return []

    def _affiliate_queries(self, idea, niche) -> list[str]:
        """A few DISTINCT Amazon book-search queries for the topic via a cheap LIGHT-tier LLM call, so
        the search finds the best-KNOWN book (the model can name the canonical title) rather than a
        literal match for the headline. Uniquified, with the deterministic cleaned query appended as a
        safety net. Falls back to just the deterministic query if the LLM is unavailable/misbehaves."""
        from ..production.affiliate import amazon_search_query

        deterministic = amazon_search_query([idea], niche)
        try:
            from ..prompts import load_prompt, render_prompt
            from ..providers.tiering import TaskTier, select_model

            system = render_prompt(
                load_prompt("affiliate_queries.system"), topic=idea or niche, niche=niche
            )
            resp = self._llm_provider().complete(
                "Return ONLY the JSON array now.",
                system=system,
                temperature=0.3,
                max_tokens=self.s.llm_max_tokens,
                model=select_model(self.s, TaskTier.LIGHT, fallback=self.s.judge_model),
            )
            queries = self._parse_query_list(resp.text)
        except Exception as exc:  # a flaky query call must never break generation
            self.log.warning("affiliate_queries_fallback", error=str(exc))
            queries = []
        seen: set[str] = set()
        out: list[str] = []
        for query in [
            *queries,
            deterministic,
        ]:  # LLM queries first, deterministic as the safety net
            key = (query or "").strip().lower()
            if key and key not in seen:
                seen.add(key)
                out.append(query.strip())
        return out[:5]

    @staticmethod
    def _parse_query_list(text: str) -> list[str]:
        """Pull a list of query strings from an LLM reply (a bare JSON array, an array wrapped in
        prose, or an object whose first list value holds them)."""
        import json

        raw = (text or "").strip()
        sliced = raw[raw.find("[") : raw.rfind("]") + 1] if "[" in raw and "]" in raw else ""
        for candidate in (raw, sliced):
            if not candidate:
                continue
            try:
                data = json.loads(candidate)
            except (ValueError, TypeError):
                continue
            if isinstance(data, dict):
                data = next((v for v in data.values() if isinstance(v, list)), [])
            if isinstance(data, list):
                items = [str(x).strip() for x in data if str(x).strip()]
                if items:
                    return items
        return []

    def _augment_brief(self, brief: DataBrief, research: ResearchBrief | None) -> DataBrief:
        """Assemble the brief's CITABLE key_facts in PRIORITY order: the creator's own ``--data``
        and numeric benchmarks from ``--instructions`` first, then the Researcher's idea-relevant
        findings, then the broad raw-search facts FILTERED down to the ones that genuinely belong
        to the chosen idea — so the larger research volume can't drag the script off topic."""
        creator = creator_key_facts(self._run_data)
        existing_stmts = {kf.statement.strip().lower() for kf in creator}
        instr_facts = [
            kf
            for kf in extract_instruction_facts(self._run_instructions)
            if kf.statement.strip().lower() not in existing_stmts
        ]
        creator = creator + instr_facts
        if not research or not research.points:
            if not creator:
                return brief
            return brief.model_copy(update={"key_facts": creator + list(brief.key_facts)})
        idea = (research.idea or brief.topic_seed or brief.niche or "").strip()
        on_topic = filter_to_idea(list(brief.key_facts), idea=idea, text=lambda kf: kf.statement)
        return brief.model_copy(
            update={"key_facts": creator + research_key_facts(research) + on_topic}
        )

    def _load_research(self, paths) -> ResearchBrief | None:
        """Best-effort load of a run's saved research.json — so a `--from-stage judge` resume can
        re-augment the brief exactly as generation did (else research-cited fact_refs fall out of
        range and those stats silently score as ungrounded). None if absent/unreadable."""
        if not paths.research.exists():
            return None
        try:
            return load_model(ResearchBrief, paths.research, expected_stage="research")
        except SchemaValidationError:
            return None

    def _gen_judge_loop(
        self, run_id, paths, produced, hashes, *, template_id, idea=None, force=False
    ) -> Verdict | None:
        brief = self._need(produced, "data_brief", paths)
        # Exclude THIS run's own rows: template/hook fatigue is a CROSS-video signal, so iterating or
        # re-judging a single run must not fail structural-freshness against its own prior attempts.
        recent_ids = self.repo.recent_template_ids(self.s.fatigue_lookback, exclude_run_id=run_id)
        recent_hooks = self.repo.recent_hooks(self.s.fatigue_lookback, exclude_run_id=run_id)
        template = get_template(template_id) if template_id else select_template(recent_ids)
        idea = self._resolve_idea(run_id, paths, brief, idea, recent_hooks, force=force)
        research = self._run_research(run_id, paths, brief, idea, force=force)
        gen_brief = self._augment_brief(brief, research)
        aff_cands = self._resolve_affiliates(gen_brief, idea)

        feedback: str | None = None
        perspective = ""
        forced = False
        verdict: Verdict | None = None
        previous_script: Script | None = None
        # Track the BEST-scoring draft so far: each revision iterates from it (not the last attempt),
        # so one bad revision can't drag the loop away from a near-miss.
        best_total, best_script, best_feedback = -1.0, None, None
        # Resume-safe: continue the DB attempt numbering past any attempts from a prior run so the
        # UNIQUE(run_id, attempt_number) key never collides — while the judge still counts THIS
        # session's attempts from 1, so a resume gets a fresh MAX_REVISIONS budget.
        prior = self.repo.get_attempts(run_id)
        db_offset = prior[-1].attempt_number if prior else 0

        for attempt_number in range(1, self.s.max_revisions + 1):
            self._check_budget(run_id)
            self._emit(
                "step", label=f"Generating script (attempt {attempt_number}/{self.s.max_revisions})"
            )
            attempt_id = str(ULID())
            script = ScriptGenerator(self.s, self._llm_provider()).run(
                run_id,
                gen_brief,
                template,
                perspective_modifier=perspective,
                judge_feedback=feedback,
                attempt_number=attempt_number,
                idea=idea,
                previous_script=previous_script,
                research=research,
                affiliate_candidates=aff_cands,
                instructions=self._script_directions_text,
                past_videos=self._published_videos(run_id),
                raw_instructions=self._run_instructions,
            )
            self.repo.add_attempt(
                attempt_id, run_id, db_offset + attempt_number, template.id, forced
            )
            self._persist(
                run_id,
                "script",
                script,
                paths,
                produced,
                hashes,
                attempt_id,
                {"data_brief": hashes.get("data_brief", "")},
            )
            self.repo.record_template_usage(run_id, template.id, script.hook)
            self.repo.update_run(run_id, state=RunState.GENERATED.value)
            self._estimate_generate_spend(script)

            self._emit(
                "step", label=f"Evaluating script (attempt {attempt_number}/{self.s.max_revisions})"
            )
            report = Judge(self.s, self._llm_provider()).run(
                run_id,
                script,
                gen_brief,
                attempt_number=attempt_number,
                recent_template_ids=recent_ids,
                recent_hooks=recent_hooks,
                instructions=self._run_instructions,
            )
            self._record_judge_attempt(run_id, attempt_id, report, paths, produced, hashes)
            self.repo.update_run(
                run_id, state=RunState.JUDGED.value, final_verdict=report.verdict.value
            )
            if report.provenance.model:
                self.credit.record(self.s.judge_model, 800, 120)
            verdict = report.verdict
            self._emit(
                "judge",
                n=attempt_number,
                verdict=report.verdict.value,
                total=report.weighted_total,
                insight=report.insight_score,
                llm_scored=bool(report.provenance.model),
                reason=self._revise_reason(report, script, brief=gen_brief),
            )

            if report.verdict == Verdict.PASS:
                self.repo.update_run(
                    run_id, state=RunState.APPROVED.value, approved_attempt_id=attempt_id
                )
                break
            if report.verdict == Verdict.FAIL:
                self.repo.update_run(run_id, state=RunState.FAILED.value)
                break

            # Opt-in fail-fast: stop paying for revisions a hopeless script can't recover from.
            if (
                self.s.fail_fast_score > 0
                and attempt_number >= 2
                and report.weighted_total < self.s.fail_fast_score
            ):
                self.log.warning(
                    "fail_fast_abort",
                    run_id=run_id,
                    weighted_total=report.weighted_total,
                    threshold=self.s.fail_fast_score,
                )
                self.repo.update_run(
                    run_id, state=RunState.FAILED.value, final_verdict=Verdict.FAIL.value
                )
                verdict = Verdict.FAIL
                break

            if report.force_shift and report.forced_template_id:
                # Structural shift: regenerate fresh on the new template (the old best no longer fits).
                template = get_template(report.forced_template_id)
                perspective = pick_perspective_modifier(random.Random(attempt_number))
                forced = True
                previous_script, feedback = None, report.revision_instructions
                best_total, best_script, best_feedback = -1.0, None, None
            else:
                # Anchor the next revision on the BEST draft so far (not the last one), so a revision
                # that regresses wittiness/ending can't derail the loop off a near-miss.
                if report.weighted_total > best_total:
                    best_total = report.weighted_total
                    best_script = script
                    best_feedback = report.revision_instructions
                previous_script, feedback = best_script, best_feedback
            self.repo.update_run(run_id, state=RunState.REVISING.value)

        return verdict

    def _generate_once(
        self, run_id, paths, produced, hashes, *, template_id, idea=None, force=False
    ) -> None:
        brief = self._need(produced, "data_brief", paths)
        # Exclude THIS run's own rows so a re-generate on one run_id doesn't count against itself.
        recent_ids = self.repo.recent_template_ids(self.s.fatigue_lookback, exclude_run_id=run_id)
        template = get_template(template_id) if template_id else select_template(recent_ids)
        idea = self._resolve_idea(
            run_id,
            paths,
            brief,
            idea,
            self.repo.recent_hooks(self.s.fatigue_lookback, exclude_run_id=run_id),
            force=force,
        )
        research = self._run_research(run_id, paths, brief, idea, force=force)
        gen_brief = self._augment_brief(brief, research)
        aff_cands = self._resolve_affiliates(gen_brief, idea)
        attempt_id = str(ULID())
        script = ScriptGenerator(self.s, self._llm_provider()).run(
            run_id,
            gen_brief,
            template,
            attempt_number=1,
            idea=idea,
            research=research,
            affiliate_candidates=aff_cands,
            instructions=self._script_directions_text,
            raw_instructions=self._run_instructions,
        )
        self.repo.add_attempt(attempt_id, run_id, 1, template.id, False)
        self._persist(
            run_id,
            "script",
            script,
            paths,
            produced,
            hashes,
            attempt_id,
            {"data_brief": hashes.get("data_brief", "")},
        )
        self.repo.record_template_usage(run_id, template.id, script.hook)
        self.repo.update_run(run_id, state=RunState.GENERATED.value)
        self._estimate_generate_spend(script)

    def _judge_once(self, run_id, paths, produced, hashes) -> Verdict:
        script = self._need(produced, "script", paths)
        brief = self._need(produced, "data_brief", paths)
        # Re-augment with the saved research so the script's research-derived fact_refs line up with
        # the brief the Judge grounds against (generation used the augmented brief). Without this a
        # `--from-stage judge` resume silently scores those research-cited stats as ungrounded.
        brief = self._augment_brief(brief, self._load_research(paths))
        # Exclude THIS run's own rows so re-judging one run doesn't fail freshness against itself.
        recent_ids = self.repo.recent_template_ids(self.s.fatigue_lookback, exclude_run_id=run_id)
        recent_hooks = self.repo.recent_hooks(self.s.fatigue_lookback, exclude_run_id=run_id)
        attempts = self.repo.get_attempts(run_id)
        n = (attempts[-1].attempt_number + 1) if attempts else 1
        attempt_id = str(ULID())
        self.repo.add_attempt(attempt_id, run_id, n, script.template_id, False)
        report = Judge(self.s, self._llm_provider()).run(
            run_id,
            script,
            brief,
            attempt_number=n,
            recent_template_ids=recent_ids,
            recent_hooks=recent_hooks,
            instructions=self._run_instructions,
        )
        self._record_judge_attempt(run_id, attempt_id, report, paths, produced, hashes)
        state = (
            RunState.APPROVED
            if report.verdict == Verdict.PASS
            else (RunState.FAILED if report.verdict == Verdict.FAIL else RunState.JUDGED)
        )
        fields: dict[str, object] = {
            "state": state.value,
            "final_verdict": report.verdict.value,
            "approved_attempt_id": attempt_id if report.verdict == Verdict.PASS else None,
        }
        self.repo.update_run(run_id, **fields)
        return report.verdict

    def _direct_broll(self, script):
        """LLM visual-director pass (Agent 5.5): rewrite each scene's B-roll queries for relevance +
        cross-scene diversity. Gated + best-effort; keeps the generator's keywords on any failure."""
        if not self.s.broll_director_enabled or not script.scenes:
            return script
        try:
            from ..agents.broll_director import BrollDirector

            return BrollDirector(self.s, self._llm_provider()).run(script)
        except Exception as exc:  # never let visual direction break the visuals stage
            self.log.warning("broll_director_skipped", error=str(exc))
            return script

    # --------------------------------------------------------- production
    def _run_production_stage(
        self, stage, run_id, run_root, paths, produced, hashes, *, force=False
    ) -> None:
        stage_key = {
            "voiceover": "voiceover",
            "visuals": "visuals",
            "render": "video",
            "publish": "publish",
        }[stage]
        label = _STAGE_LABELS[stage]
        if not force and stage_key in produced and paths.artifact(stage_key).exists():
            self.log.info("stage_skipped_cached", run_id=run_id, stage=stage)
            self._emit("done", label=f"{label} (reused cached)")
            return
        if stage in ("voiceover", "visuals"):
            self._check_budget(run_id)
        self._emit("step", label=label)
        if stage == "voiceover":
            script = self._need(produced, "script", paths)
            previous = (
                self._need(produced, "voiceover", paths)
                if self._voiceover_scenes is not None
                else None
            )
            vo = Voiceover(self.s, self._tts_provider(run_id), self._llm_provider()).run(
                run_id,
                script,
                run_root=run_root,
                scene_indices=self._voiceover_scenes,
                previous=previous,
            )
            self._persist(
                run_id,
                "voiceover",
                vo,
                paths,
                produced,
                hashes,
                None,
                {"script": hashes.get("script", "")},
            )
            self.repo.update_run(run_id, state=RunState.VOICED.value)

        elif stage == "visuals":
            script = self._need(produced, "script", paths)
            script = self._direct_broll(script)
            vo = self._need(produced, "voiceover", paths)
            vis = Visuals(
                self.s, self._image_provider(), self._broll_client(), self._llm_provider()
            ).run(run_id, script, vo, run_root=run_root)
            self._persist(
                run_id,
                "visuals",
                vis,
                paths,
                produced,
                hashes,
                None,
                {"voiceover": hashes.get("voiceover", "")},
            )
            self.repo.update_run(run_id, state=RunState.VISUALIZED.value)

        elif stage == "render":
            vo = self._need(produced, "voiceover", paths)
            vis = self._need(produced, "visuals", paths)
            if vo.scene_audio:
                script = self._need(produced, "script", paths)
                rebuilt = reassemble_saved(self.s, script, vo, run_root=run_root)
                refresh_captions = rebuilt is not vo or vis.provenance.input_hashes.get(
                    "voiceover"
                ) != hashes.get("voiceover")
                if rebuilt is not vo:
                    self._persist(
                        run_id,
                        "voiceover",
                        rebuilt,
                        paths,
                        produced,
                        hashes,
                        None,
                        {"script": hashes.get("script", "")},
                    )
                    vo = rebuilt
                if vis.captions_path and refresh_captions:
                    write_srt(run_root / vis.captions_path, vo.word_timings)
            video = Renderer(self.s, self._render_backend(), self._sfx_client()).run(
                run_id, vo, vis, run_root=run_root
            )
            self._persist(
                run_id,
                "video",
                video,
                paths,
                produced,
                hashes,
                None,
                {"visuals": hashes.get("visuals", "")},
            )
            self.repo.update_run(run_id, state=RunState.RENDERED.value)

        elif stage == "publish":
            video = self._need(produced, "video", paths)
            script = self._need(produced, "script", paths)
            vis = self._need(produced, "visuals", paths)
            pub = Publisher(self.s, self._publisher_obj(), self._search_provider()).run(
                run_id, video, script, vis, run_root=run_root
            )
            self._persist(
                run_id,
                "publish",
                pub,
                paths,
                produced,
                hashes,
                None,
                {"video": hashes.get("video", "")},
            )
            self.repo.add_publish_result(
                run_id=run_id,
                attempt_id=None,
                youtube_video_id=pub.youtube_video_id,
                video_url=pub.video_url,
                privacy_status=pub.privacy_status,
                disclosure_set=pub.disclosure_set,
                upload_status=pub.upload_status,
                published_at=pub.published_at.isoformat() if pub.published_at else None,
            )
            self.repo.update_run(run_id, state=RunState.PUBLISHED.value)
            self._write_end_screen(run_id, script, pub, paths)

        self._emit("done", label=label)

    def _published_videos(self, run_id: str) -> list:
        """The channel's REAL published videos, so the writer can only cross-reference ones that
        exist. A script that promises "our guide on X, linked on screen" when X was never made is a
        broken promise to the viewer and a dead end-screen slot — and the list is already known here,
        so there is no reason to let the model guess. Best-effort: on any failure the writer simply
        gets an empty list, which forbids cross-references outright rather than inviting invention."""
        try:
            from ..production.end_screen import gather_past_videos

            return gather_past_videos(
                Path(self.s.output_dir) / "runs", exclude_run_id=run_id, niche=self.s.target_niche
            )
        except Exception as exc:  # a sidecar lookup must never block generation
            self.log.warning("published_videos_lookup_failed", error=str(exc))
            return []

    def _write_end_screen(self, run_id: str, script, pub: PublishResult, paths) -> None:
        """Best-effort sidecar: record the 2 most related prior videos (name + link) for the manual
        end screen. The Data API can't set end screens, so we hand the operator the picks."""
        if not self.s.end_screen_enabled:
            return
        try:
            from ..production.end_screen import build_end_screen, write_end_screen

            payload = build_end_screen(
                paths.root.parent,
                run_id=run_id,
                title=pub.chosen_title,
                tags=list(getattr(script, "tags", []) or []),
                niche=self.s.target_niche,
                count=self.s.end_screen_count,
            )
            write_end_screen(paths.end_screen, payload)
            self.log.info(
                "end_screen_written", run_id=run_id, picks=len(payload["recommendations"])
            )
        except Exception as exc:  # never break a publish over a sidecar
            self.log.warning("end_screen_failed", run_id=run_id, error=str(exc))

    def _check_budget(self, run_id: str) -> None:
        """Hard budget cap (cost safety): abort before more spend once over the monthly budget."""
        if self.s.enforce_budget_cap and self.credit.over_budget:
            self.log.error(
                "budget_exhausted",
                run_id=run_id,
                spend=round(self.credit.month_to_date_usd, 4),
                budget=self.s.monthly_budget_usd,
            )
            raise BudgetExhaustedError(
                f"Estimated month-to-date spend ${self.credit.month_to_date_usd:.2f} reached the "
                f"${self.s.monthly_budget_usd:.2f} cap (set ENFORCE_BUDGET_CAP=false to disable)."
            )

    def _record_judge_attempt(self, run_id, attempt_id, report, paths, produced, hashes) -> None:
        """Persist a judge report + rubric scores + the attempt verdict (shared by the two judge paths)."""
        self._persist(
            run_id,
            "judge_report",
            report,
            paths,
            produced,
            hashes,
            attempt_id,
            {"script": hashes.get("script", "")},
        )
        self.repo.add_rubric_scores(
            attempt_id,
            [
                {
                    "dimension": d.dimension,
                    "score": d.score,
                    "weight": d.weight,
                    "passed": d.passed,
                    "comment": d.justification,
                }
                for d in report.scores
            ],
        )
        self.repo.update_attempt(
            attempt_id,
            verdict=report.verdict.value,
            insight_score=report.insight_score,
            weighted_total=report.weighted_total,
        )

    # ============================================================= persistence
    def _persist(self, run_id, key, model, paths, produced, hashes, attempt_id, input_hashes):
        model.provenance.input_hashes = input_hashes or {}
        path = paths.artifact(key)
        save_model(model, path)
        digest = sha256_file(path)
        produced[key] = model
        hashes[key] = digest
        self.repo.add_artifact(
            artifact_id=str(ULID()),
            run_id=run_id,
            attempt_id=attempt_id,
            stage=key,
            schema_version=model.schema_version,
            path=str(path),
            content_hash=digest,
            provenance=model.provenance.model_dump(mode="json"),
        )

    def _preload(self, run_id, from_stage, input_path, paths, produced, hashes) -> None:
        if input_path:
            self._load_external(run_id, input_path, paths, produced, hashes)
        if from_stage == "fetch":
            return
        for key in ARTIFACT_MODELS:
            if key in produced:
                continue
            if from_stage == "generate" and key == "judge_report":
                continue
            path = paths.artifact(key)
            if path.exists():
                self._load_with_edit_detection(run_id, key, path, produced, hashes)

    def _load_external(self, run_id, input_path, paths, produced, hashes) -> None:
        import json

        raw = json.loads(Path(input_path).read_text(encoding="utf-8"))
        key = raw.get("stage")
        if key not in ARTIFACT_MODELS:
            raise SchemaValidationError(f"{input_path}: unknown artifact stage {key!r}")
        model_cls, expected = ARTIFACT_MODELS[key]
        model: Any = load_model(model_cls, input_path, expected_stage=expected)
        model.provenance.produced_by = "operator_edited"
        self._persist(
            run_id, key, model, paths, produced, hashes, None, model.provenance.input_hashes
        )

    def _load_with_edit_detection(self, run_id, key, path, produced, hashes) -> None:
        model_cls, expected = ARTIFACT_MODELS[key]
        model: Any = load_model(model_cls, path, expected_stage=expected)
        digest = sha256_file(path)
        recorded = self.repo.latest_artifact(run_id, key)
        if recorded and recorded.content_hash != digest:
            self.log.info("operator_edit_detected", run_id=run_id, stage=key)
            model.provenance.produced_by = "operator_edited"
            save_model(model, path)
            digest = sha256_file(path)
            self.repo.add_artifact(
                artifact_id=str(ULID()),
                run_id=run_id,
                attempt_id=None,
                stage=key,
                schema_version=model.schema_version,
                path=str(path),
                content_hash=digest,
                provenance=model.provenance.model_dump(mode="json"),
            )
        produced[key] = model
        hashes[key] = digest

    # ============================================================== helpers
    def _need(self, produced, key, paths):
        if key in produced:
            return produced[key]
        path = paths.artifact(key)
        if not path.exists():
            raise ContentFoundryError(f"Required artifact '{key}' is missing at {path}")
        model_cls, expected = ARTIFACT_MODELS[key]
        model = load_model(model_cls, path, expected_stage=expected)
        produced[key] = model
        return model

    def _latest_verdict(self, run_id, produced) -> Verdict | None:
        jr = produced.get("judge_report")
        if isinstance(jr, JudgeReport):
            return jr.verdict
        path = run_paths(run_id, self.s.output_dir).artifact("judge_report")
        if path.exists():
            try:
                return load_model(JudgeReport, path, expected_stage="judge_report").verdict
            except SchemaValidationError:
                pass
        run = self.repo.get_run(run_id)
        if run and run.final_verdict:
            return Verdict(run.final_verdict)
        return None

    def _assemble_package(self, run_id, paths, produced) -> None:
        script = produced.get("script")
        if not isinstance(script, Script):
            if paths.artifact("script").exists():
                script = load_model(Script, paths.artifact("script"), expected_stage="script")
            else:
                return
        md = build_package_md(
            run_id,
            script=script,
            judge_report=produced.get("judge_report"),
            publish_result=produced.get("publish"),
            brief=produced.get("data_brief"),
            visuals=produced.get("visuals"),
            ideas=self._load_ideas(paths),
            run_root=paths.root,
        )
        paths.package.write_text(md, encoding="utf-8")

    def _load_ideas(self, paths) -> IdeaSelection | None:
        """Best-effort read of the ideas.json sidecar for the package summary (never fatal)."""
        if not paths.ideas.exists():
            return None
        try:
            return load_model(IdeaSelection, paths.ideas, expected_stage="ideas")
        except SchemaValidationError:
            return None

    def _build_result(self, run_id, stages, paths, produced) -> RunResult:
        run = self.repo.get_run(run_id)
        final_state = RunState(run.state) if run else RunState.CREATED
        verdict = self._latest_verdict(run_id, produced)
        artifacts = {key: str(paths.artifact(key)) for key in produced if key in ARTIFACT_FILENAMES}
        pub = produced.get("publish")
        return RunResult(
            run_id=run_id,
            final_state=final_state,
            verdict=verdict,
            from_stage=stages[0],
            to_stage=stages[-1],
            artifacts=artifacts,
            video_url=pub.video_url if isinstance(pub, PublishResult) else None,
            package_path=str(paths.package) if paths.package.exists() else None,
        )

    def _estimate_generate_spend(self, script: Script) -> None:
        est_completion = int(script.word_count * 1.3) + 200
        self.credit.record(self.s.generator_model, 1500, est_completion)

    def _persist_spend(self) -> None:
        self.repo.set_meta("spend_month", str(self.credit.month_to_date_usd))

    def _ensure_run(self, run_id, topic_seed) -> str:
        if run_id is None:
            run_id = next_run_id(self.s.output_dir)
            # Never reuse an id still in the DB (e.g. its output folder was deleted).
            while self.repo.get_run(run_id) is not None:
                run_id = f"{int(run_id) + 1:04d}"
            self.repo.create_run(run_id, topic_seed, RunState.CREATED.value)
        elif self.repo.get_run(run_id) is None:
            self.repo.create_run(run_id, topic_seed, RunState.CREATED.value)
        return run_id

    def _build_repo(self) -> Repository:
        engine = make_engine(self.s.database_url)
        init_db(engine)
        return Repository(make_session_factory(engine))

    # --------------------------------------------------- lazy provider getters
    def _llm_provider(self):
        if self._llm is None:
            self._llm = build_llm_provider(self.s)
        return self._llm

    def _tts_provider(self, run_id=None):
        if self._tts is not None:
            return self._tts  # injected (tests) or already built
        return build_tts_provider(self.s, run_id=run_id)

    def _image_provider(self):
        if self._image is _UNSET:
            self._image = build_image_provider(self.s)
        return self._image

    def _broll_client(self):
        if self._broll is None:
            self._broll = build_broll_client(self.s)
        return self._broll

    def _render_backend(self):
        if self._render is None:
            self._render = build_render_backend(self.s)
        return self._render

    def _sfx_client(self):
        if self._sfx is None:
            self._sfx = build_sfx_client(self.s)
        return self._sfx

    def _publisher_obj(self):
        if self._publisher is None:
            self._publisher = build_publisher(self.s, dry_run=self.dry_run)
        return self._publisher


def _bullets(items: list[str]) -> str:
    """Render planner directives as a clean bullet list for a prompt block ('' when empty)."""
    return "\n".join(f"- {it}" for it in items if it and it.strip())


def _sections(*blocks: tuple[str, list[str]]) -> str:
    """Render several LABELLED bullet lists into one steer block, skipping any that are empty.

    The labels matter: the planner's buckets mean different things to the writer (a running order is
    not a delivery note, and a myth to refute is not a topic to cover), and merging them into one
    anonymous list is what made a rich plan read as a flat pile of suggestions.
    """
    parts = [f"{title}:\n{_bullets(items)}" for title, items in blocks if _bullets(items)]
    return "\n\n".join(parts)


def run_pipeline(
    *,
    run_id: str | None = None,
    from_stage: str = "fetch",
    to_stage: str = "publish",
    input_path: str | None = None,
    template_id: str | None = None,
    force: bool = False,
    dry_run: bool = False,
    niche: str | None = None,
    topic_seed: str | None = None,
    idea: str | None = None,
    instructions: str | None = None,
    data: str | None = None,
    voiceover_scenes: set[int] | None = None,
    idea_chooser=None,
    orchestrator: Orchestrator | None = None,
    reporter=None,
) -> RunResult:
    """Thin functional entry point over :class:`Orchestrator` (Ch. 14.3)."""
    orch = orchestrator or Orchestrator(
        dry_run=dry_run, reporter=reporter, idea_chooser=idea_chooser
    )
    return orch.run(
        run_id=run_id,
        from_stage=from_stage,
        to_stage=to_stage,
        input_path=input_path,
        template_id=template_id,
        force=force,
        niche=niche,
        topic_seed=topic_seed,
        idea=idea,
        instructions=instructions,
        data=data,
        voiceover_scenes=voiceover_scenes,
    )
