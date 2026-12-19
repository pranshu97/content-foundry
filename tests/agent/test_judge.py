"""Agent 3 (Judge) tests: hard-gate short-circuit, insight floor, fatigue, JUDGE_MODE (Ch. 9)."""

from __future__ import annotations

from content_foundry.agents import Judge
from content_foundry.config import get_settings, reset_settings_cache
from content_foundry.models import Verdict

_UNGROUNDED = {
    "title_options": ["t"],
    "hook": "Salaries jumped 55% overnight.",
    "scenes": [
        {
            "index": 0,
            "narration": "Pay jumped 55% with no source at all.",
            "on_screen_text": None,
            "b_roll_keywords": [],
            "fact_ref": None,
        }
    ],
    "cta": "x",
    "description": "uses synthetic content",
    "tags": [],
    "thumbnail_concept": "x",
    "grounded_fact_refs": [],
}


def test_grounding_violation_revises_without_llm(settings, data_brief, make_script, fakes):
    script = make_script(_UNGROUNDED)
    llm = fakes.LLM()
    report = Judge(settings, llm).run("R", script, data_brief, attempt_number=1)
    assert report.verdict == Verdict.REVISE
    assert llm.call_count == 0  # short-circuit: hard gate decided it
    assert report.grounding_score < settings.grounding_min


def test_generic_script_revises_on_insight_floor(settings, data_brief, generic_script, fakes):
    llm = fakes.LLM(
        judge_json={
            "actionability": {"justification": "weak", "evidence": "x", "score_1_5": 2},
            "insight": {"justification": "cliche", "evidence": "x", "score_1_5": 1},
        }
    )
    report = Judge(settings, llm).run("R", generic_script, data_brief, attempt_number=1)
    assert report.verdict == Verdict.REVISE
    assert report.insight_score < settings.insight_min
    assert llm.call_count >= 1  # no hard gate failed -> LLM was consulted


def test_template_fatigue_forces_shift_no_llm(monkeypatch, data_brief, good_script, fakes):
    monkeypatch.setenv("JUDGE_MODE", "deterministic")
    reset_settings_cache()
    settings = get_settings()
    llm = fakes.LLM()
    report = Judge(settings, llm).run(
        "R", good_script, data_brief, attempt_number=1, recent_template_ids=["contrarian"]
    )
    assert report.template_fatigue and report.force_shift
    assert report.forced_template_id and report.forced_template_id != "contrarian"
    assert report.verdict == Verdict.REVISE
    assert llm.call_count == 0


def test_deterministic_mode_passes_good_script_zero_llm(
    monkeypatch, data_brief, good_script, fakes
):
    monkeypatch.setenv("JUDGE_MODE", "deterministic")
    reset_settings_cache()
    settings = get_settings()
    llm = fakes.LLM()
    report = Judge(settings, llm).run("R", good_script, data_brief, attempt_number=1)
    assert llm.call_count == 0
    assert report.verdict == Verdict.PASS


def test_hybrid_pass(settings, data_brief, good_script, fakes):
    llm = fakes.LLM()
    report = Judge(settings, llm).run("R", good_script, data_brief, attempt_number=1)
    assert report.verdict == Verdict.PASS
    assert llm.call_count >= 1
    assert report.weighted_total >= settings.pass_threshold


def test_engagement_and_wittiness_are_floored(settings, data_brief, good_script, fakes):
    report = Judge(settings, fakes.LLM()).run("R", good_script, data_brief, attempt_number=1)
    dims = {d.dimension: d for d in report.scores}
    assert "engagement" in dims and "wittiness" in dims and "ending" in dims
    # LLM-scored (from the fake judge JSON): the 1-5 integer IS the score directly (0-5 scale).
    assert dims["engagement"].score_1_5 == 4 and dims["engagement"].score == 4.0
    assert dims["wittiness"].score_1_5 == 4
    # Retention now carries a hard floor too (a flat/list-like draft REVISES), like wittiness.
    assert dims["engagement"].minimum == settings.engagement_min
    assert dims["wittiness"].minimum == settings.wittiness_min


def test_low_engagement_revises_on_floor(settings, data_brief, good_script, fakes):
    # A grounded, complete, insightful, funny script that is FLAT / list-like (weak retention) REVISES.
    llm = fakes.LLM(
        judge_json={
            "actionability": {"justification": "ok", "evidence": "x", "score_1_5": 4},
            "insight": {"justification": "ok", "evidence": "x", "score_1_5": 4},
            "engagement": {"justification": "flat, list-like", "evidence": "x", "score_1_5": 2},
            "wittiness": {"justification": "ok", "evidence": "x", "score_1_5": 4},
        }
    )
    report = Judge(settings, llm).run("R", good_script, data_brief, attempt_number=1)
    assert report.verdict == Verdict.REVISE
    eng = next(d for d in report.scores if d.dimension == "engagement")
    assert not eng.passed and eng.minimum == settings.engagement_min


def test_low_wittiness_revises_on_floor(settings, data_brief, good_script, fakes):
    # A grounded, complete, insightful script that simply is not funny enough must still REVISE.
    llm = fakes.LLM(
        judge_json={
            "actionability": {"justification": "ok", "evidence": "x", "score_1_5": 4},
            "insight": {"justification": "ok", "evidence": "x", "score_1_5": 4},
            "engagement": {"justification": "ok", "evidence": "x", "score_1_5": 4},
            "wittiness": {"justification": "dry", "evidence": "x", "score_1_5": 2},
        }
    )
    report = Judge(settings, llm).run("R", good_script, data_brief, attempt_number=1)
    assert report.verdict == Verdict.REVISE
    wit = next(d for d in report.scores if d.dimension == "wittiness")
    assert wit.score < settings.wittiness_min
    # The feedback now tells the Generator what to PRESERVE, not just what to fix — so a revision
    # edit does not regress a passing dimension (the whack-a-mole that sank run 0010).
    assert "KEEP INTACT" in report.revision_instructions
    assert "WITTINESS" in report.revision_instructions  # while still critiquing the weak dim


def test_ending_dimension_is_tracked(settings, data_brief, good_script, fakes):
    report = Judge(settings, fakes.LLM()).run("R", good_script, data_brief, attempt_number=1)
    ending = next(d for d in report.scores if d.dimension == "ending")
    assert (
        ending.score == 5.0
    )  # good_script closes with a subscribe nudge + a sign-off (both = 5/5)


def test_duplicate_scenes_revise(settings, data_brief, make_script, fakes):
    # Two near-identical scenes (lazy padding) must REVISE without an LLM call, naming the pair.
    line = (
        "The average FAANG salary is 133,000 dollars, so staying calm in the interview "
        "matters more than raw coding speed for most people."
    )
    payload = {
        "title_options": ["t"],
        "hook": "FAANG pays 133,000 on average this year.",
        "scenes": [
            {
                "index": 0,
                "narration": line,
                "on_screen_text": None,
                "b_roll_keywords": [],
                "fact_ref": 0,
            },
            {
                "index": 1,
                "narration": line,
                "on_screen_text": None,
                "b_roll_keywords": [],
                "fact_ref": 0,
            },
            {
                "index": 2,
                "narration": "Ship three portfolio projects and rehearse answers out loud with a friend this week.",
                "on_screen_text": None,
                "b_roll_keywords": [],
                "fact_ref": 1,
            },
        ],
        "cta": "x",
        "description": "uses synthetic content",
        "tags": [],
        "thumbnail_concept": "x",
        "grounded_fact_refs": [0, 1],
    }
    llm = fakes.LLM()
    report = Judge(settings, llm).run("R", make_script(payload), data_brief, attempt_number=1)
    assert report.verdict == Verdict.REVISE
    assert llm.call_count == 0  # duplicate scenes are a deterministic hard gate — no tokens spent
    assert "scenes 1 & 2" in (report.revision_instructions or "")


def test_abrupt_ending_revises_on_floor(settings, data_brief, make_script, fakes):
    # Grounded, complete, and (per _TOP) funny + insightful — but it just STOPS: no CTA, no sign-off.
    payload = {
        "title_options": ["t"],
        "hook": "Layoffs hit 12,000 tech workers this year.",
        "scenes": [
            {
                "index": 0,
                "narration": "Google cut 12,000 tech roles this year, a real shift for juniors.",
                "on_screen_text": None,
                "b_roll_keywords": [],
                "fact_ref": 0,
            },
            {
                "index": 1,
                "narration": "Amazon added 8,000 cloud jobs, so the pivot is genuinely worth it.",
                "on_screen_text": None,
                "b_roll_keywords": [],
                "fact_ref": 1,
            },
            {
                "index": 2,
                "narration": "Microsoft pays 150,000 median, and that is simply where the market sits.",
                "on_screen_text": None,
                "b_roll_keywords": [],
                "fact_ref": 2,
            },
        ],
        "cta": "x",
        "description": "uses synthetic content",
        "tags": [],
        "thumbnail_concept": "x",
        "grounded_fact_refs": [0, 1, 2],
    }
    report = Judge(settings, fakes.LLM(judge_json=_TOP)).run(
        "R", make_script(payload), data_brief, attempt_number=1
    )
    ending = next(d for d in report.scores if d.dimension == "ending")
    assert ending.score < settings.ending_min and not ending.passed
    assert report.verdict == Verdict.REVISE  # the abrupt close alone blocks the pass


def test_ending_needs_both_nudge_and_signoff(settings, data_brief, make_script, fakes):
    # One element is not enough: a sign-off with NO subscribe nudge is half credit and must REVISE,
    # and the revision feedback must name EXACTLY what is missing (not a blind retry).
    payload = {
        "title_options": ["t"],
        "hook": "Layoffs hit 12,000 tech workers this year.",
        "scenes": [
            {
                "index": 0,
                "narration": "Google cut 12,000 tech roles this year, a real shift for juniors.",
                "on_screen_text": None,
                "b_roll_keywords": [],
                "fact_ref": 0,
            },
            {
                "index": 1,
                "narration": "Amazon added 8,000 cloud jobs, so the pivot is genuinely worth it.",
                "on_screen_text": None,
                "b_roll_keywords": [],
                "fact_ref": 1,
            },
            {
                "index": 2,
                "narration": "Microsoft pays 150,000 median. That is the market, so see you next time.",
                "on_screen_text": None,
                "b_roll_keywords": [],
                "fact_ref": 2,
            },
        ],
        "cta": "x",
        "description": "uses synthetic content",
        "tags": [],
        "thumbnail_concept": "x",
        "grounded_fact_refs": [0, 1, 2],
    }
    report = Judge(settings, fakes.LLM(judge_json=_TOP)).run(
        "R", make_script(payload), data_brief, attempt_number=1
    )
    ending = next(d for d in report.scores if d.dimension == "ending")
    assert ending.score == 2.5  # sign-off only -> half credit (2.5/5), below the floor
    assert report.verdict == Verdict.REVISE
    assert "NO like/subscribe nudge" in (report.revision_instructions or "")


def test_fail_when_attempts_exhausted(settings, data_brief, make_script, fakes):
    script = make_script(_UNGROUNDED)
    report = Judge(settings, fakes.LLM()).run("R", script, data_brief, attempt_number=3)
    assert report.verdict == Verdict.FAIL


# A single-scene draft that is otherwise well-formed: its one stat is grounded (fact_ref=0) and the
# disclosure is present, so grounding + compliance PASS. The quality rubric would score it well —
# only the completeness gate can catch that it is far too short to be a real video.
_STUB = {
    "title_options": ["t"],
    "hook": "Tech layoffs hit 12,000 workers last month.",
    "scenes": [
        {
            "index": 0,
            "narration": "Layoffs hit 12,000 last month, but the data says otherwise.",
            "on_screen_text": None,
            "b_roll_keywords": [],
            "fact_ref": 0,
        }
    ],
    "cta": "x",
    "description": "uses synthetic content",
    "tags": [],
    "thumbnail_concept": "x",
    "grounded_fact_refs": [0],
}


def test_short_stub_revises_on_completeness(settings, data_brief, make_script, fakes):
    llm = fakes.LLM()
    report = Judge(settings, llm).run("R", make_script(_STUB), data_brief, attempt_number=1)
    assert report.verdict == Verdict.REVISE
    assert report.grounding_score >= settings.grounding_min  # grounding did NOT fail
    assert llm.call_count == 0  # a stub is rejected deterministically — no tokens spent
    assert "LENGTH" in (report.revision_instructions or "")


# 18 narration words < the strict length floor (20 in tests), but every dimension is strong, so the
# weighted total clears gate_relief_score and the length floor is relaxed 20% -> PASS.
_NEAR_MISS = {
    "title_options": ["t"],
    "hook": "Layoffs hit 12,000 tech workers.",
    "scenes": [
        {
            "index": 0,
            "narration": "Google cut 12,000 tech roles here.",
            "on_screen_text": None,
            "b_roll_keywords": [],
            "fact_ref": 0,
        },
        {
            "index": 1,
            "narration": "Amazon added 8,000 cloud jobs today.",
            "on_screen_text": None,
            "b_roll_keywords": [],
            "fact_ref": 1,
        },
        {
            "index": 2,
            "narration": "Microsoft pays 150,000. Subscribe, see you.",
            "on_screen_text": None,
            "b_roll_keywords": [],
            "fact_ref": 2,
        },
    ],
    "cta": "x",
    "description": "uses synthetic content",
    "tags": [],
    "thumbnail_concept": "x",
    "grounded_fact_refs": [0, 1, 2],
}
_TOP = {
    "actionability": {"justification": "great", "evidence": "ship it", "score_1_5": 5},
    "insight": {"justification": "great", "evidence": "reframe", "score_1_5": 5},
    "engagement": {"justification": "great", "evidence": "hooks hard", "score_1_5": 5},
    "wittiness": {"justification": "great", "evidence": "funny", "score_1_5": 5},
}


def test_high_score_relaxes_length_gate(monkeypatch, data_brief, make_script, fakes):
    report = Judge(get_settings(), fakes.LLM(judge_json=_TOP)).run(
        "R", make_script(_NEAR_MISS), data_brief, attempt_number=1
    )
    assert report.weighted_total >= 4.5
    assert report.verdict == Verdict.PASS  # relaxed length floor cleared it
    assert "relaxed" in report.summary

    # With relief disabled, the identical near-miss is blocked on length.
    monkeypatch.setenv("GATE_RELIEF_SCORE", "6")
    reset_settings_cache()
    report2 = Judge(get_settings(), fakes.LLM(judge_json=_TOP)).run(
        "R", make_script(_NEAR_MISS), data_brief, attempt_number=1
    )
    assert report2.verdict == Verdict.REVISE


def test_serious_editorial_tone_instructions_waive_wittiness_floor(
    settings, data_brief, good_script, fakes
):
    llm = fakes.LLM(
        judge_json={
            "actionability": {"justification": "ok", "evidence": "x", "score_1_5": 4},
            "insight": {"justification": "ok", "evidence": "x", "score_1_5": 4},
            "engagement": {"justification": "ok", "evidence": "x", "score_1_5": 4},
            "wittiness": {
                "justification": "strictly professional",
                "evidence": "x",
                "score_1_5": 2,
            },
        }
    )
    instructions = "Maintain a calm, sharp, systems-and-economics editorial tone with zero hype."
    report = Judge(settings, llm).run(
        "R", good_script, data_brief, attempt_number=1, instructions=instructions
    )
    wit = next(d for d in report.scores if d.dimension == "wittiness")
    comp = next(d for d in report.scores if d.dimension == "compliance")
    assert wit.score == 2.0
    assert wit.minimum is None and wit.passed and wit.fix_suggestion is None
    assert comp.justification == "synthetic_disclosure flag is set."
    assert report.verdict == Verdict.PASS


def test_revise_reason_surfaces_hard_gates_instead_of_bogus_score_comparison(
    monkeypatch, data_brief, good_script, fakes
):
    from content_foundry.pipeline.orchestrator import Orchestrator

    bio = "Senior Data Platform Engineer at Contoso, previously Data Platform Engineer at Northwind"
    monkeypatch.setenv("CREATOR_BIO", bio)
    reset_settings_cache()
    s = get_settings()

    bad = good_script.model_copy(deep=True)
    bad.scenes[0].narration = (
        "As a Senior Data Platform Engineer at Contoso, previously Data Platform Engineer at "
        "Northwind, I saw Google cut 12,000 tech roles while model code took 5% of the effort "
        "on this comment friction beat."
    )
    bad.open_loop = "the hidden compiler flag"
    instr = "Explain why model code is 10% of the job."

    orch = Orchestrator(s, llm_provider=fakes.LLM())
    orch._run_instructions = instr
    report = Judge(s, fakes.LLM()).run("R", bad, data_brief, attempt_number=1, instructions=instr)
    assert report.verdict == Verdict.REVISE
    assert report.weighted_total >= s.pass_threshold

    reason = orch._revise_reason(report, bad)
    assert reason is not None
    assert f"< {s.pass_threshold}" not in reason
    assert "prompt meta-leak" in reason
    assert "changed specified figures" in reason
    assert "credential recital" in reason
    assert "unfulfilled open loop" in reason


def test_instructions_accepts_file_path(tmp_path, settings, sample_signals, fakes):
    from content_foundry.pipeline.orchestrator import Orchestrator

    instr_file = tmp_path / "brief_instructions.txt"
    instr_file.write_text(
        "Maintain a calm, analytical tone with $50B and $1/$3 pricing intact.",
        encoding="utf-8",
    )
    orch = Orchestrator(
        settings,
        llm_provider=fakes.LLM(),
        sources=[fakes.DataSource("search", sample_signals)],
    )
    res = orch.run(
        from_stage="fetch",
        to_stage="fetch",
        niche="tech",
        instructions=str(instr_file),
    )
    assert "$50B" in orch._run_instructions and "$1/$3" in orch._run_instructions
    assert res.run_id


def test_custom_no_filler_ending_waives_ending_floor_and_skips_injected_cta(
    settings, data_brief, make_script, fakes
):
    from content_foundry.agents.judge_checks import (
        custom_ending_requested,
        detect_shell_expanded_dollars,
    )
    from content_foundry.agents.script_generator import ScriptGenerator
    from content_foundry.templates import get_template

    instr = (
        "Close without generic like-and-subscribe filler by using a direct verbal bridge "
        "telling viewers to watch the previous breakdown next."
    )
    assert custom_ending_requested(instr)

    custom_outro_payload = {
        "title_options": ["Why Amazon Undercut Its AI Bets"],
        "hook": "Google cut 12,000 tech roles this year.",
        "scenes": [
            {
                "index": 0,
                "narration": "Google cut 12,000 tech roles this year while shifting infra spend.",
                "on_screen_text": "12K CUTS",
                "b_roll_keywords": ["engineer desk"],
                "fact_ref": 0,
            },
            {
                "index": 1,
                "narration": "Amazon added 8,000 cloud jobs to build out custom silicon.",
                "on_screen_text": "8K CLOUD ROLES",
                "b_roll_keywords": ["datacenter rack"],
                "fact_ref": 1,
            },
            {
                "index": 2,
                "narration": "Microsoft pays 150,000 median. If you want to see how this AI "
                "infrastructure spend is reshaping headcount, watch our previous breakdown next.",
                "on_screen_text": "WATCH NEXT",
                "b_roll_keywords": ["developer screen"],
                "fact_ref": 2,
            },
        ],
        "cta": "Watch our previous breakdown next.",
        "description": "uses synthetic content",
        "tags": [],
        "thumbnail_concept": "x",
        "grounded_fact_refs": [0, 1, 2],
    }
    gen = ScriptGenerator(settings, fakes.LLM(script_json=custom_outro_payload))
    produced = gen.run(
        "R", data_brief, get_template("contrarian"), instructions=instr, raw_instructions=instr
    )
    assert "subscribe" not in produced.scenes[-1].narration.lower()

    report = Judge(settings, fakes.LLM(judge_json=_TOP)).run(
        "R", produced, data_brief, attempt_number=1, instructions=instr
    )
    ending_dim = next(d for d in report.scores if d.dimension == "ending")
    assert ending_dim.minimum is None and ending_dim.passed and ending_dim.fix_suggestion is None
    assert report.verdict == Verdict.PASS

    corrupted = "Why Amazon Just Undercut Its  AI Bets: Amazon poured  billion into OpenAI (.03 cached input)"
    assert detect_shell_expanded_dollars(corrupted) is not None
    assert (
        detect_shell_expanded_dollars(
            "Why Amazon Just Undercut Its $58B AI Bets: $50 billion ($0.03 cached input)"
        )
        is None
    )
