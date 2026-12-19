"""Agent 2 — Script Generator. The single always-on LLM call (Ch. 8)."""

from __future__ import annotations

import json
import re

from ..errors import LLMError, SchemaValidationError
from ..logging import get_logger
from ..models import DataBrief, Provenance, ResearchBrief, SceneCue, Script
from ..production.affiliate import affiliate_context, select_used
from ..production.end_screen import library_context
from ..production.timebox import build_time_context
from ..prompts import load_prompt, render_prompt
from ..providers.base import LLMProvider, extract_json
from ..providers.tiering import TaskTier, select_model
from ..safeguards.grounding import STAT_RE, ungrounded_scene_indices
from ..templates import Template
from .judge_checks import (
    _stat_count,
    custom_ending_requested,
    dedupe_scene_indices,
    ending_parts_present,
    parse_creator_bio,
    serious_tone_requested,
)

SCRIPT_JSON_SHAPE = """{
  "title_options": ["...", "..."],
  "hook": "first ~10s spoken opening that delivers the SAME hook the title and thumbnail promise (the trifecta), specific, opens a curiosity gap",
  "scenes": [
    {"index": 0, "narration": "3-6 spoken sentences that OPEN VERBATIM WITH THE hook ABOVE (the hook is literally the first thing spoken), then take ONE point deep as natural speech: the how, the why, and a concrete, witty example woven together, with NO section labels or headings and NO restating the hook in other words", "on_screen_text": "short on-screen caption",
     "b_roll_keywords": ["subject performing the main action", "close up of a key detail", "wide shot of the setting"], "fact_ref": 0, "sfx": "whoosh", "editor_note": "punch in on the key detail", "cut": "fast", "visual_source": null, "is_comment_friction": false, "discussion_question": null},
    {"index": 1, "narration": "FINAL scene: 3-6 spoken sentences that pay off the idea with your wittiest line, then one natural like/subscribe nudge, then a warm 'see you in the next one' sign-off",
     "on_screen_text": "short on-screen caption",
     "b_roll_keywords": ["subject reacting with emotion", "two people celebrating together"], "fact_ref": 1, "sfx": "pop", "editor_note": "hold on the payoff line", "cut": "hold", "visual_source": null, "is_comment_friction": false, "discussion_question": null}
  ],
  "cta": "call to action",
  "description": "YouTube description draft: SEO-friendly, keyword-rich first sentence, no AI/synthetic-content note",
  "tags": ["tag1", "tag2"],
  "thumbnail_concept": "ONE bold, emotional, curiosity-driving SCENE for an image generator: concrete subject + exaggerated expression + dramatic lighting + bold contrasting colors; only what the camera sees, NO words in the image",
  "thumbnail_text": "VERY short punchy words rendered into the thumbnail (2-5 words); MAY differ from the title — a bold hook or intriguing question",
  "open_loop": "the EXACT end-payoff you promised early to make viewers stay till the end, or empty string if you planted none (see the retention rules); if set it MUST be delivered in a later scene",
  "time_sensitive": false,
  "word_count": 0,
  "grounded_fact_refs": [0],
  "synthetic_disclosure": true
}"""


def _script_to_prompt_json(script: Script) -> dict:
    """Serialize a draft back into the exact JSON shape the prompt asks for, so a revision can EDIT
    its own previous draft in place instead of regenerating from scratch (which loses what worked)."""
    return {
        "title_options": script.title_options,
        "hook": script.hook,
        "scenes": [
            {
                "index": s.index,
                "narration": s.narration,
                "on_screen_text": s.on_screen_text or "",
                "b_roll_keywords": s.b_roll_keywords,
                "fact_ref": s.fact_ref,
                "sfx": s.sfx,
                "editor_note": s.editor_note,
                "cut": s.cut,
                "visual_source": s.visual_source,
                "is_comment_friction": s.is_comment_friction,
                "discussion_question": s.discussion_question,
            }
            for s in script.scenes
        ],
        "cta": script.cta,
        "description": script.description,
        "tags": script.tags,
        "thumbnail_concept": script.thumbnail_concept,
        "thumbnail_text": script.thumbnail_text,
        "open_loop": script.open_loop,
        "time_sensitive": script.time_sensitive,
        "grounded_fact_refs": script.grounded_fact_refs,
        "synthetic_disclosure": script.synthetic_disclosure,
    }


def _indefinite_article(phrase: str) -> str:
    w = (phrase or "").strip()
    if not w:
        return "a"
    first = w.split()[0]
    if first.isupper() and len(first) <= 4 and first[0] in "AEFHILMNORSX":
        return "an"
    return "an" if first[0].lower() in "aeiou" else "a"


def _creator_context(bio: str, title_tag: str = "", *, is_short: bool = False) -> str:
    """Optional CREATOR CREDIBILITY clause from the user-configured ``creator_bio`` (narration
    authority) plus an optional short ``creator_title_tag`` (a credential some titles/thumbnails may
    carry). Empty when both are unset, so the shipped prompt files stay fully generic."""
    bio = (bio or "").strip()
    title_tag = (title_tag or "").strip()
    if not bio and not title_tag:
        return ""
    parts = [
        "CREATOR CREDIBILITY (use SPARINGLY, never braggy, only where it genuinely sharpens the "
        "moment):"
    ]
    if bio:
        roles = parse_creator_bio(bio)
        prior = next((r for r in roles if r.is_past and r.employer), None)
        current = next((r for r in roles if not r.is_past and r.employer), None)

        parts.append(
            "- NARRATION: lean on the presenter's real background AT MOST ONCE in the script for "
            "earned insider authority (or zero times on a Short / when it does not naturally sharpen "
            f"a technical point). Background facts: {bio}."
        )
        parts.append(
            "- NAME IT, DO NOT HINT AT IT: when you use it, state ONE actual ROLE AND EMPLOYER from "
            "that background in plain, concise words ('during my time at Northwind as a Data "
            "Engineer,', 'when I was a Data Engineer at Northwind,'). Vague gestures ('someone who "
            "has worked in big tech', 'years inside FAANG teams') WASTE the credential, because the "
            "viewer cannot tell whether they are hearing an insider or a commentator. Say that ONE "
            "role briefly once and move straight on: never a brag, never a recital of the whole CV."
        )
        parts.append(
            "- THE BACKGROUND ABOVE IS FACTS, NOT A PHRASE TO QUOTE: it may list several roles "
            "comma-joined with words like 'previously'. NEVER mention both roles or both employers "
            "in the script ('currently X at A and previously Y at B' is an automatic HARD REJECT). "
            "Drop resume rank bloat ('Senior', 'Staff', 'Principal') so the spoken clause stays "
            "short (~6-10 words), and spell out the core role in natural spoken words rather than "
            "raw two-letter acronyms that TTS misreads."
        )
        if prior and current:
            p_role = prior.core_role or prior.full_role or "Engineer"
            c_role = current.core_role or current.full_role or "Engineer"
            p_art = _indefinite_article(p_role)
            c_art = _indefinite_article(c_role)
            parts.append(
                f"- PICK THE ROLE THAT FITS THIS VIDEO (ONE ONLY, PREFER {prior.employer.upper()} BY "
                f"DEFAULT): choose EITHER {prior.employer} OR {current.employer}, NEVER both. Prefer "
                f"{prior.employer} more often — use {prior.employer} whenever the video touches "
                f"{prior.employer} AND as your default choice on general cloud, AI/ML, infrastructure, "
                f"interview, or career topics, even when it is the older one. Switch to "
                f"{current.employer} ONLY when the video's subject is specifically about "
                f"{current.employer}. For {prior.employer}, ALWAYS use crisp, natural past-tense "
                f"insider phrasing ('during my time at {prior.employer} as {p_art} {p_role},' or "
                f"'when I was {p_art} {p_role} at {prior.employer},'); for {current.employer} when "
                f"specifically relevant, keep it equally brief ('as {c_art} {c_role} at "
                f"{current.employer},'). NEVER say awkward negative disclaimers like 'I am not at "
                f"{prior.employer}', 'I no longer work at {prior.employer}', or 'I don't work at "
                f"{prior.employer} anymore' — 'during my time at' / 'when I was at' already puts it "
                "cleanly in the past tense."
            )
        else:
            parts.append(
                "- PICK THE ROLE THAT FITS THIS VIDEO (ONE ONLY, NEVER BOTH): when the background "
                "lists both a current and a 'previously' role, NEVER cite both. Prefer the prior "
                "('previously') role more often by default — both when the video touches that "
                "company and on general industry/career topics, even when it is the older one — and "
                "use the current role ONLY when the video is specifically about that current "
                "employer. Use short, natural past-tense insider phrasing ('during my time at "
                "Northwind as a Data Engineer,' or 'when I was a Data Engineer at Northwind,') and "
                "NEVER say negative disclaimers like 'I am not at Northwind' or 'I no longer work "
                "at Northwind'."
            )
        parts.append(
            "- HARD LINE — the EMPLOYER is licensed, an ACHIEVEMENT is not. Do NOT fabricate a "
            "SPECIFIC, checkable achievement the background does not give: no claim you personally "
            "built, led, or shipped a NAMED project, product or system, and no moving a NAMED "
            "company's metric by a figure. From 'Data Platform Engineer at Northwind' you MAY say "
            "'when I was a Data Engineer at Northwind' — that is the credential itself — but NOT "
            "'when I rebuilt Northwind's recommendation pipeline' or 'I improved their fraud model "
            "by 20%'. Illustrative, hypothetical and anonymized stories ARE welcome ('I have watched "
            "candidates freeze on exactly this'). A fake named-and-numbered personal achievement is "
            "a hard REJECT."
        )
        timing_rule = (
            "- TIMING — NEVER IN THE HOOK OR SCENE 0 (skip entirely if tight): on a Short, either "
            "omit the credential completely or place a <=7-word past-tense clause in Scene 2+ only."
            if is_short
            else "- WHERE THE AUTHORITY LINE GOES — STRICTLY AFTER THE INITIAL 30 SECONDS (NEVER IN "
            "THE HOOK OR SCENE 0): early-video biographies tank retention. Keep the hook and ALL of "
            "Scene 0 (~first 30-45 seconds) 100% focused on the viewer's problem, cold-open hook, "
            "and data stakes — ZERO personal credentials in Scene 0. Place your ONE short credential "
            "clause later in the video (Scene 1 or later, after the initial 30 seconds), welded as "
            "HOW YOU KNOW THIS, not WHO YOU ARE, inside ONE sentence at most. "
            "GOOD (short insider clause in a later scene, from an UNRELATED video so you can see the "
            "SHAPE without copying the words): 'During my time at Northwind as a Data Engineer, I "
            "watched those exact ingestion queues back up every peak season.' "
            "BAD (opening biography / CV recital that kills retention): 'Hi, I am a Senior Data "
            "Platform Engineer at Contoso and previously at Northwind, and in today's video we are "
            "going to talk about resumes.' "
            "ALSO BAD: 'As someone who spent years as a Senior Engineer at Contoso...' or 'I am not "
            "at Northwind anymore, but...'. "
            "Do NOT reuse the good example's wording — write the one short clause THIS video's "
            "mid-script mechanism actually earns."
        )
        parts.append(timing_rule)
        parts.append(
            "- NEVER VISUALIZE CREDENTIALS AS A SLIDE OR CALLOUT: never put your job title, "
            "employer bio, or career background into `on_screen_text`, `b_roll_keywords`, or "
            "`editor_note`. Every visual field on that scene must depict the external technical "
            "system or data point being discussed — NEVER a presenter bio card."
        )
    tag = (
        f'"{title_tag}"'
        if title_tag
        else "a SHORT, accurate credential you can infer from that background (e.g. 'FAANG AI Scientist')"
    )
    parts.append(
        "- TITLE / THUMBNAIL: on SOME (not all) of the title options, you MAY append a short "
        "credibility tag when it strengthens the hook and stays truthful — e.g. 'Resume Optimization "
        f"Tips from a FAANG AI Scientist'. Use {tag} as that tag by default. When the video is about "
        "a company the presenter actually worked inside, you MAY swap in the tag for THAT role "
        "instead when it is both shorter and stronger there (e.g. 'from an ex-Northwind Data "
        "Engineer' on a Northwind video), as long as it stays truthful to the background above. Keep "
        "the title under ~70 characters and never clunky; skip the tag when it doesn't fit. Never "
        "fabricate a credential."
    )
    return "\n".join(parts)


def _format_context(settings) -> str:
    """Short-form override block, injected ONLY when producing a vertical Short (empty for long-form
    so the shipped prompt stays generic). Recasts the long-form guidance into the fast, hook-first,
    caption-led pacing a ~50s vertical video needs."""
    if not getattr(settings, "is_short", False):
        return ""
    seconds = int(settings.shorts_max_duration_sec)
    return (
        "<format>\n"
        f"THIS IS A VERTICAL YOUTUBE SHORT (about {seconds} seconds, 9:16). Recast the rules above for "
        "short form:\n"
        "- ONE tight idea only: pick the single most surprising, useful point and cut everything else. "
        "No setup, no background, no 'in this video'.\n"
        f"- HARD LENGTH CAP (this OVERRIDES the 'longer is better' length rule above): the ENTIRE "
        f"script must stay UNDER about {seconds} seconds of speech — roughly "
        f"{int(settings.shorts_target_words)} words TOTAL across all {int(settings.effective_scenes)} "
        "scenes. A Short that runs long gets buried; cut hard and NEVER pad to reach a length.\n"
        "- HOOK IN THE FIRST SPOKEN LINE: open on a bold claim, a striking number, or a sharp question "
        "that stops the scroll. No greeting or throat-clearing.\n"
        "- FAST PACING: short, punchy spoken sentences. Every sentence adds a NEW beat; if it doesn't, "
        "delete it.\n"
        "- CAPTION-LED: each scene's on_screen_text is a SHORT bold caption (2-5 words) that echoes the "
        "spoken line, because most viewers watch muted.\n"
        "- Still grounded and still witty, but ONE line that lands beats three that try; stay specific.\n"
        "- Close with a quick, natural nudge to follow for more, in a single short line.\n"
        "</format>"
    )


def _retention_context(settings) -> str:
    """OPTIONAL open-loop retention nudge — LONG-FORM only (empty for a Short or when disabled). Lets
    the writer plant ONE genuine 'stick around for X' promise, with a hard anti-bait guardrail that a
    declared payoff MUST be delivered (a deterministic Judge gate enforces it)."""
    if getattr(settings, "is_short", False) or not getattr(
        settings, "retention_open_loop_enabled", True
    ):
        return ""
    return (
        "<retention_open_loop>\n"
        "OPTIONAL OPEN LOOP (a strong retention tool — YOUR call whether it fits): near the top (the "
        "hook or scene 0-1) you MAY plant ONE curiosity 'open loop' that gives the viewer a concrete "
        "reason to stay to the end — tease a SPECIFIC, valuable payoff that lands LATER (e.g. 'there is "
        "one mistake that quietly sinks most offers, and by the end I'll show you exactly how to dodge "
        "it', 'the last step is the one almost nobody does'). An unresolved question is what keeps "
        'people watching. Put the EXACT payoff you promise in the "open_loop" field (or leave it "" '
        "when you plant none).\n"
        "HARD GUARDRAILS (breaking any is a REJECT):\n"
        "- CONDITIONAL: only plant it when it fits the topic NATURALLY and genuinely helps. Never bolt "
        "on a forced, generic 'stay till the end!'. If nothing here earns a real payoff to tease, plant "
        'NONE and set open_loop to "" — that is the correct, common choice, and a forced tease reads '
        "worse than none.\n"
        "- NEVER A BAIT-AND-SWITCH: if you tease it, you MUST DELIVER it. The exact payoff MUST actually "
        "appear, clearly and specifically, in a LATER scene (ideally the final one before the sign-off). "
        "Teasing something and never paying it off is the single worst outcome — do not do it.\n"
        "- Tease it ONCE, in your own natural voice; do not nag about it through the script, and make "
        "the payoff feel worth the wait when it lands.\n"
        "</retention_open_loop>"
    )


def _engagement_hygiene_context(settings) -> str:
    """De-LLM spoken cadence, visual citation offloading, periodic micro-loops, and ~60% Comment
    Friction beat guidance (empty when both programmatic graphics and comment friction are off)."""
    prog_on = bool(getattr(settings, "enable_programmatic_graphics", False))
    cf_on = bool(getattr(settings, "enable_comment_friction_beat", False))
    if not prog_on and not cf_on:
        return ""
    avg_words = int(getattr(settings, "target_avg_sentence_words", 15))
    loop_sec = int(round(float(getattr(settings, "open_loop_interval_sec", 75.0))))
    cf_pct = int(round(float(getattr(settings, "comment_friction_position_ratio", 0.60)) * 100))
    lines = [
        "<spoken_craft_and_engagement>",
        f"- SPOKEN CADENCE: target an average sentence length <= {avg_words} words. Favor active "
        "voice, crisp conversational rhythm, and punchy short-after-long sentence contrast. Zero "
        "essay transitions ('Moreover', 'Furthermore', 'It is worth noting').",
        "- OFFLOAD CITATIONS TO VISUAL_SOURCE: never read formal report titles aloud ('According to "
        "the October report by...'). Keep spoken narration direct and conversational. Set a scene's "
        '"visual_source" ONLY when that scene cites a real external outlet/domain from GROUNDING '
        'FACTS; for analytical or unsourced scenes, MUST set "visual_source": null (never invent '
        "report or matrix names).",
    ]
    if not getattr(settings, "is_short", False):
        lines.append(
            f"- FORWARD MOMENTUM: roughly every ~{loop_sec} seconds of runtime, plant a "
            "brief forward tension question bridging into the next mechanism so mid-video momentum "
            "never plateaus."
        )
        if cf_on:
            lines.append(
                f"- AUDIENCE DEBATE BEAT (~{cf_pct}% mark): on ONE scene near {cf_pct}% through the "
                "script, state a sharp, falsifiable practitioner claim that experienced viewers "
                'genuinely debate, set "is_comment_friction": true, and write a punchy <= 6-word '
                "\"discussion_question\" (e.g. 'Fair bar or broken loop?') rendered on screen. "
                "STRICT NARRATION BAN: NEVER speak internal structural labels out loud in narration "
                "('comment friction', 'open loop', 'retention hook', 'b-roll', 'call to action', "
                "'script template')."
            )
    lines.append("</spoken_craft_and_engagement>")
    return "\n".join(lines)


_ENDING_FALLBACK_CTA = "If this helped, subscribe so the next one finds you."
_ENDING_FALLBACK_SIGNOFF = "See you in the next one."


class ScriptGenerator:
    def __init__(self, settings, llm_provider: LLMProvider):
        self._settings = settings
        self._llm = llm_provider
        self._log = get_logger(component="script_generator")

    def run(
        self,
        run_id: str,
        brief: DataBrief,
        template: Template,
        *,
        perspective_modifier: str = "",
        judge_feedback: str | None = None,
        attempt_number: int = 1,
        idea: str = "",
        previous_script: Script | None = None,
        research: ResearchBrief | None = None,
        affiliate_candidates: list | None = None,
        instructions: str = "",
        past_videos: list | None = None,
        raw_instructions: str = "",
    ) -> Script:
        guard_text = f"{instructions}\n{raw_instructions}".strip()
        system = self._build_prompt(
            brief,
            template,
            perspective_modifier,
            judge_feedback,
            idea,
            previous_script,
            research,
            affiliate_candidates,
            instructions,
            past_videos,
            guard_text=guard_text,
        )
        text = self._complete(system)
        parsed = self._parse_json(system, text)
        script = self._coerce_script(parsed, run_id=run_id, template_id=template.id)
        script = self._dedupe_scenes(script)
        script = self._repair_grounding(script, brief)
        script = self._ensure_min_length(system, script, brief, run_id, template.id)
        script = self._ensure_spoken_hook(script)
        script = self._prepend_intro(script)
        script = self._ensure_ending(script, instructions=guard_text)
        script = self._stamp_sources(script, brief)
        script = self._ensure_comment_friction(script)
        script = self._stamp_affiliate(script, affiliate_candidates)
        script = self._design_sound(script)
        return script

    # ------------------------------------------------------------------ prompt
    def _build_prompt(
        self,
        brief: DataBrief,
        template: Template,
        perspective_modifier: str,
        judge_feedback: str | None,
        idea: str = "",
        previous_script: Script | None = None,
        research: ResearchBrief | None = None,
        affiliate_candidates: list | None = None,
        instructions: str = "",
        past_videos: list | None = None,
        *,
        guard_text: str = "",
    ) -> str:
        beats = "\n".join(f"{i + 1}) {b}" for i, b in enumerate(template.beats))
        facts = []
        for i, kf in enumerate(brief.key_facts):
            # A fact with no stated source carries none at all: showing an empty or placeholder
            # source would invite the model to invent one.
            citation = {"source": kf.citation.source} if kf.citation.source else {}
            citation["snippet"] = kf.citation.snippet
            entry = {
                "index": i,
                "statement": kf.statement,
                "metric": kf.metric,
                "value": kf.value,
                "citation": citation,
            }
            if kf.creator_supplied:
                entry["creator_supplied"] = True
            facts.append(entry)
        perspective = perspective_modifier or f"PERSPECTIVE: {template.default_perspective}"
        revision = self._revision_clause(judge_feedback, previous_script)
        time_context = (
            build_time_context(self._settings.effective_content_year)
            if self._settings.time_box_enabled
            else ""
        )
        creator_context = _creator_context(
            self._settings.creator_bio,
            self._settings.creator_title_tag,
            is_short=self._settings.is_short,
        )
        floor = int(self._settings.min_script_word_ratio * self._settings.effective_target_words)
        eff_words = self._settings.effective_target_words
        eff_scenes = self._settings.effective_scenes
        per_scene = max(
            20 if self._settings.is_short else 40, round(eff_words / max(eff_scenes, 1))
        )
        idea_focus = (
            "THIS VIDEO'S TOPIC — the single most important instruction. The whole script must "
            f'deliver EXACTLY this specific, helpful video, NOT generic "{brief.niche}" advice, and '
            "NOT a tangent — EVERY scene must be about this exact topic:\n"
            f">>> {idea} <<<\n\n"
            "The GROUNDING facts below come from a BROAD web search and MAY include tangential or "
            "off-topic items (adjacent tools, salary/career trivia, a loosely-related subject). "
            "Use ONLY the facts that DIRECTLY serve the topic above; SILENTLY IGNORE the rest and "
            "NEVER let an unrelated fact or number pull a scene off this topic. If a fact isn't "
            "about the topic, drop it — do not mention it.\n\n"
            if idea
            else ""
        )
        if (instructions or "").strip():
            # The creator's extra steer (often a routed, bulleted list from the Instruction Planner):
            # it shapes the ANGLE, emphasis, what to SHOW/build, and tone — applied ON TOP of, never
            # instead of, the exact topic above.
            idea_focus += (
                "CREATOR'S EXTRA INSTRUCTIONS for THIS video — follow EVERY one of these directions "
                "(they shape the angle, what to emphasize, what to show or build, and the tone) while "
                "every scene still stays ON the topic above:\n"
                f"{instructions.strip()}\n\n"
            )
        system = render_prompt(
            load_prompt("script_generator.system"),
            target_words=eff_words,
            scenes=eff_scenes,
            min_words=floor,
            words_per_scene=per_scene,
            idea_focus=idea_focus,
            niche=brief.niche,
            template_name=template.name,
            template_beats=beats,
            perspective_modifier=perspective,
            key_facts_json=json.dumps(facts, ensure_ascii=False),
            revision_clause=revision,
            time_context=time_context,
            creator_context=creator_context,
            format_context=_format_context(self._settings),
            retention_context=_retention_context(self._settings),
            affiliate_context=affiliate_context(self._settings, candidates=affiliate_candidates),
            library_context=library_context(past_videos),
            research_context=self._research_context(research),
            script_schema=SCRIPT_JSON_SHAPE,
        )
        if self._settings.script_wit_craft_enabled and not serious_tone_requested(
            guard_text or instructions
        ):
            system += "\n\n" + load_prompt("script_wit_craft.system")
        hygiene = _engagement_hygiene_context(self._settings)
        if hygiene:
            system += "\n\n" + hygiene
        return system

    def _revision_clause(self, judge_feedback: str | None, previous_script: Script | None) -> str:
        """Build the revision block. When the previous draft is available it is embedded so the model
        EDITS it in place (surgical fixes that keep what already scored well) instead of regenerating
        from scratch — the root cause of the loop dropping a good ending or wit between attempts."""
        if not judge_feedback:
            return ""
        if previous_script is not None and previous_script.scenes:
            draft = json.dumps(
                _script_to_prompt_json(previous_script), ensure_ascii=False, indent=2
            )
            return (
                "REVISION — do NOT start over. Below is YOUR PREVIOUS DRAFT; a reviewer scored it and\n"
                "it did not pass. Work FROM this draft, not a blank page.\n\n"
                f"PREVIOUS DRAFT:\n{draft}\n\n"
                "Now improve THAT draft: keep every scene, the hook, and ESPECIALLY the final scene's\n"
                "like/subscribe nudge + sign-off that already work, and change ONLY what the fix-list\n"
                "calls out. If the fix-list says the script is too short or to EXPAND, KEEP all existing\n"
                "scenes and ADD new distinct scenes plus more depth to each — never delete or shorten;\n"
                "the revised script must come back LONGER, not shorter. Return the COMPLETE revised\n"
                "script (all scenes, in order).\n\n"
                "FIX-LIST — address every point, without regressing anything already good:\n"
                f"{judge_feedback}"
            )
        return (
            "REVISION — a reviewer scored your previous draft and it did NOT pass. Keep what already\n"
            "worked and fix EVERY point below without regressing anything good (each line: a\n"
            f"dimension, its score, the reviewer's reasoning, and the fix):\n{judge_feedback}"
        )

    @staticmethod
    def _research_context(research: ResearchBrief | None) -> str:
        """Render the Researcher's depth report into a prompt section the generator mines for the
        HOW/WHY mechanism. It is background understanding, NOT a source of citable numbers — numbers
        the script SAYS still come from the GROUNDING facts (with a fact_ref), so grounding holds."""
        if not research or not research.points:
            return ""
        lines = [
            "RESEARCH (source-backed depth on THIS topic — build the video AROUND these findings and use",
            "them to EXPLAIN the mechanism, the HOW and WHY, in your own words. Their key numbers are also",
            "in your GROUNDING facts above, so when you state one, cite it with that fact's fact_ref):",
        ]
        for i, point in enumerate(research.points, 1):
            bit = f"{i}. {point.point}"
            if point.explanation:
                bit += f" | WHY/HOW: {point.explanation}"
            if point.evidence:
                bit += f" | e.g. {point.evidence}"
            lines.append(bit)
        return "\n".join(lines) + "\n"

    # ------------------------------------------------------------------ llm I/O
    def _complete(self, system: str) -> str:
        resp = self._llm.complete(
            "Return ONLY the JSON script now.",
            system=system,
            temperature=self._settings.llm_temperature,
            max_tokens=self._settings.llm_max_tokens,
            model=select_model(
                self._settings, TaskTier.HEAVY, fallback=self._settings.generator_model
            ),
        )
        return resp.text

    def _parse_json(self, system: str, text: str) -> dict:
        try:
            return json.loads(extract_json(text))
        except json.JSONDecodeError:
            self._log.warning("invalid_json_reformat_retry")
        # One reformat-retry (Ch. 8.8) — a mechanical fix, so route to the light model.
        retry = self._llm.complete(
            "Your previous output was not valid JSON. Return ONLY corrected, valid JSON "
            "matching the requested shape — no prose.",
            system=system,
            temperature=0.0,
            max_tokens=self._settings.llm_max_tokens,
            model=select_model(
                self._settings, TaskTier.LIGHT, fallback=self._settings.generator_model
            ),
        )
        try:
            return json.loads(extract_json(retry.text))
        except json.JSONDecodeError as exc:
            self._log.error("script_parse_failed", snippet=retry.text[:200], error=str(exc))
            raise LLMError(f"Script generator returned invalid JSON twice: {exc}") from exc

    # --------------------------------------------------------------- coercion
    def _coerce_script(self, parsed: dict, *, run_id: str, template_id: str) -> Script:
        for managed in ("run_id", "stage", "schema_version", "template_id", "provenance"):
            parsed.pop(managed, None)

        scenes: list[SceneCue] = []
        for i, raw_scene in enumerate(parsed.get("scenes", [])):
            index = _coerce_int(raw_scene.get("index"))
            raw_narr = raw_scene.get("narration", "") or ""
            raw_vsrc = _str_or_none(_replace_em_dashes(raw_scene.get("visual_source")))
            narr_clean, offloaded_src = _offload_spoken_citation(raw_narr, raw_vsrc)
            disc_q = _str_or_none(_replace_em_dashes(raw_scene.get("discussion_question")))
            scenes.append(
                SceneCue(
                    index=i if index is None else index,
                    narration=_clean_narration(narr_clean),
                    on_screen_text=_replace_em_dashes(raw_scene.get("on_screen_text")),
                    b_roll_keywords=raw_scene.get("b_roll_keywords", []) or [],
                    fact_ref=_coerce_int(raw_scene.get("fact_ref")),
                    sfx=_str_or_none(raw_scene.get("sfx")),
                    editor_note=_str_or_none(raw_scene.get("editor_note")),
                    cut=_str_or_none(raw_scene.get("cut")),
                    visual_source=offloaded_src,
                    is_comment_friction=bool(raw_scene.get("is_comment_friction", False)),
                    discussion_question=disc_q,
                )
            )

        description = _replace_em_dashes(parsed.get("description", ""))
        try:
            script = Script(
                run_id=run_id,
                template_id=template_id,
                title_options=[
                    _replace_em_dashes(t) for t in (parsed.get("title_options", []) or [])
                ],
                hook=_clean_narration(parsed.get("hook", "") or ""),
                scenes=scenes,
                cta=_replace_em_dashes(parsed.get("cta", "")),
                description=description,
                tags=parsed.get("tags", []) or [],
                thumbnail_concept=_replace_em_dashes(parsed.get("thumbnail_concept", "")),
                thumbnail_text=_replace_em_dashes(parsed.get("thumbnail_text", "")),
                word_count=0,
                grounded_fact_refs=[],
                synthetic_disclosure=True,
                time_sensitive=bool(parsed.get("time_sensitive", False)),
                open_loop=_replace_em_dashes(parsed.get("open_loop", "") or ""),
                provenance=Provenance(
                    produced_by="script_generator",
                    model=self._settings.generator_model,
                    config_hash=self._settings.config_hash,
                ),
            )
        except Exception as exc:  # pydantic validation
            raise SchemaValidationError(f"Generated script failed validation: {exc}") from exc
        return script

    # -------------------------------------------------------------- grounding
    def _ensure_min_length(self, system, script, brief, run_id, template_id):
        """Local models often under-produce. If a draft falls short of the Judge's completeness floor
        (``min_scenes`` / ``min_script_word_ratio`` × target), ask once more for the full-length
        script and keep whichever draft is longer — so the generator targets what the gate enforces."""
        floor = int(self._settings.min_script_word_ratio * self._settings.effective_target_words)
        if len(script.scenes) >= self._settings.effective_min_scenes and script.word_count >= floor:
            return script
        self._log.warning("script_too_short", words=script.word_count, scenes=len(script.scenes))
        eff_words = self._settings.effective_target_words
        eff_scenes = self._settings.effective_scenes
        per_scene = max(
            20 if self._settings.is_short else 40, round(eff_words / max(eff_scenes, 1))
        )
        boost = (
            f"Your previous draft was only {script.word_count} words in {len(script.scenes)} scene(s) — "
            f"the required minimum is {floor} words. Rewrite it MUCH longer: exactly "
            f"{eff_scenes} scenes, each at least {per_scene} spoken words (4-6 full "
            f"sentences of real narration with concrete detail and examples). Total at least {floor} "
            f"words (aim for ~{eff_words}). Return ONLY the JSON."
        )
        try:
            resp = self._llm.complete(
                boost,
                system=system,
                temperature=self._settings.llm_temperature,
                max_tokens=self._settings.llm_max_tokens,
                model=select_model(
                    self._settings, TaskTier.HEAVY, fallback=self._settings.generator_model
                ),
            )
            longer = self._repair_grounding(
                self._dedupe_scenes(
                    self._coerce_script(
                        json.loads(extract_json(resp.text)), run_id=run_id, template_id=template_id
                    )
                ),
                brief,
            )
            if longer.word_count > script.word_count:
                return longer
        except (json.JSONDecodeError, LLMError, SchemaValidationError) as exc:
            self._log.warning("length_retry_failed", error=str(exc))
        return script

    def _repair_grounding(self, script: Script, brief: DataBrief) -> Script:
        offending = set(ungrounded_scene_indices(script, brief))
        if offending:
            self._log.warning("stripping_ungrounded_stats", scenes=sorted(offending))
            for scene in script.scenes:
                if scene.index in offending:
                    scene.narration = _strip_stats(scene.narration)
        script.grounded_fact_refs = sorted(
            {
                s.fact_ref
                for s in script.scenes
                if s.fact_ref is not None and 0 <= s.fact_ref < len(brief.key_facts)
            }
        )
        script.word_count = _word_count(script)
        return script

    def _dedupe_scenes(self, script: Script) -> Script:
        """HARD GUARANTEE (Ch. 8.5): drop any scene whose narration near-duplicates an EARLIER scene
        (the same 3-gram Jaccard the reviewer uses), so a model that padded by recycling scenes is
        trimmed to its distinct ones BEFORE grading — a code guarantee, not a plea in the prompt. The
        length gate then EXPANDS if trimming left the draft short, forcing new content over repeats."""
        keep = dedupe_scene_indices(script, threshold=self._settings.max_scene_similarity)
        if len(keep) == len(script.scenes):
            return script
        kept_scenes = [script.scenes[i] for i in keep]
        for new_index, scene in enumerate(kept_scenes):
            scene.index = new_index
        self._log.warning(
            "deduped_scenes", dropped=len(script.scenes) - len(keep), kept=len(kept_scenes)
        )
        script.scenes = kept_scenes
        script.word_count = _word_count(script)
        return script

    def _ensure_spoken_hook(self, script: Script) -> Script:
        """HARD GUARANTEE: the crafted ``hook`` is the FIRST thing spoken. The writer is told to open
        scene 0 verbatim on the hook; this backstops it — when scene 0 does NOT already lead with the
        hook (as a verbatim lead OR a clearly reworded restatement of it), the hook is prepended to
        scene 0 so it is heard. The restatement check is what stops us saying the same opening twice
        when the writer only lightly reworded it. Runs BEFORE the intro tagline, so the tagline still
        leads straight into the hook. No-op when the hook is blank or already spoken."""
        hook = (script.hook or "").strip()
        if not hook or not script.scenes:
            return script
        first = script.scenes[0]
        if _hook_already_spoken(hook, first.narration):
            return (
                script  # scene 0 already opens on the hook (verbatim or reworded) — don't duplicate
            )
        first.narration = f"{hook} {first.narration.lstrip()}".strip()
        script.word_count = _word_count(script)
        return script

    def _prepend_intro(self, script: Script) -> Script:
        """Fixed channel intro (Ch. 8): every video opens with the same signature line, prepended to
        the first scene so it is the FIRST thing spoken. Guaranteed in code, topic-agnostic, and
        idempotent (never doubled — even when a revision lightly REWORDED an already-introed draft).
        A no-op when disabled or the tagline is blank."""
        if not self._settings.effective_intro_enabled or not script.scenes:
            return script
        tagline = _replace_em_dashes((self._settings.intro_tagline or "").strip())
        if not tagline:
            return script
        first = script.scenes[0]
        body = first.narration.lstrip()
        if self._opens_with_intro(body, tagline):
            return script  # already opens with the signature line (even lightly reworded)
        first.narration = f"{tagline} {body}".strip()
        script.word_count = _word_count(script)
        return script

    @staticmethod
    def _opens_with_intro(body: str, tagline: str) -> bool:
        """True when the narration already opens with the intro — including a lightly reworded or
        re-punctuated echo from a revision (e.g. 'let us' for 'let's', '.' for '!') — so the fixed
        intro is never spoken twice. Scores how many of the tagline's words land in the opening
        window rather than demanding an exact prefix."""
        tag_words = [w for w in re.findall(r"[a-z0-9]+", tagline.lower()) if len(w) >= 2]
        if not tag_words:
            return True
        window = re.findall(r"[a-z0-9]+", body.lower())[: len(tag_words) + 4]
        hits = sum(1 for w in tag_words if w in window)
        return hits >= max(2, int(0.7 * len(tag_words)))

    def _ensure_ending(self, script: Script, *, instructions: str = "") -> Script:
        """HARD GUARANTEE (Ch. 8): the last scene must close with BOTH a like/subscribe nudge AND a
        warm sign-off (the reviewer's ending floor) — UNLESS the creator's ``--instructions``
        explicitly forbade generic like-and-subscribe filler."""
        if not script.scenes or custom_ending_requested(instructions):
            return script
        has_cta, has_signoff = ending_parts_present(script)
        if has_cta and has_signoff:
            return script
        parts = []
        if not has_cta:
            parts.append(_ENDING_FALLBACK_CTA)
        if not has_signoff:
            parts.append(_ENDING_FALLBACK_SIGNOFF)
        last = script.scenes[-1]
        last.narration = (last.narration.rstrip() + " " + " ".join(parts)).strip()
        script.word_count = _word_count(script)
        self._log.info("ending_ensured", added_cta=not has_cta, added_signoff=not has_signoff)
        return script

    def _stamp_sources(self, script: Script, brief: DataBrief) -> Script:
        """HARD RULE (Ch. 8.6): a statistic is never shown without its exact verified source, and
        an unverified/invented ``visual_source`` is NEVER allowed onto screen."""
        from ..production.visual_router import is_low_tier_source

        seen_urls: set[str] = set()
        collected_links: list[dict[str, str]] = []
        verified_pool: dict[str, str] = {}
        for kf in brief.key_facts:
            lbl = _source_label(kf.citation)
            u = (getattr(kf.citation, "url", None) or "").strip()
            if lbl and not is_low_tier_source(u or lbl, self._settings):
                verified_pool[lbl.lower()] = lbl

        for s_idx, scene in enumerate(script.scenes):
            is_closing_cta = (
                s_idx == len(script.scenes) - 1
                and _stat_count(scene.narration or "") == 0
                and bool(
                    re.search(
                        r"\b(?:subscribe|drop a like|thank you for watching|thanks for watching|see you in the next)\b",
                        scene.narration or "",
                        re.I,
                    )
                )
            )
            ref = None if is_closing_cta else scene.fact_ref
            verified_label = ""
            if ref is not None and 0 <= ref < len(brief.key_facts):
                cit = brief.key_facts[ref].citation
                raw_url = (getattr(cit, "url", None) or "").strip()
                cand_label = _source_label(cit)
                if not is_low_tier_source(raw_url or cand_label, self._settings):
                    verified_label = cand_label
                    if raw_url.startswith(("http://", "https://")):
                        scene.source_url = raw_url
                        if raw_url not in seen_urls:
                            seen_urls.add(raw_url)
                            collected_links.append(
                                {
                                    "label": verified_label
                                    or _domain_from_url(raw_url)
                                    or "Source",
                                    "url": raw_url,
                                }
                            )
                scene.visual_source = verified_label or None
            else:
                if is_closing_cta:
                    scene.visual_source = None
                    scene.source_url = None
                else:
                    # Analytical or unreferenced scene: keep visual_source ONLY if it matches a verified
                    # source in the brief; strip any LLM-invented report/matrix name.
                    cur_vs = (scene.visual_source or "").strip()
                    matched = verified_pool.get(cur_vs.lower(), "") if cur_vs else ""
                    scene.visual_source = matched or None

            if _stat_count(scene.narration) == 0:
                continue
            if not verified_label:
                continue  # creator-supplied or sourceless point — never invent a source stamp
            caption = (scene.on_screen_text or "").strip()
            if _has_source(caption, verified_label):
                continue
            scene.on_screen_text = (
                f"{caption} · Source: {verified_label}" if caption else f"Source: {verified_label}"
            )
        if collected_links:
            script.source_links = collected_links
        return script

    def _ensure_comment_friction(self, script: Script) -> Script:
        """Guarantee one sharp mid-video Comment Friction beat (~60% mark) with a <= 6-word
        ``discussion_question`` when ``enable_comment_friction_beat`` is active on long-form."""
        if (
            not getattr(self._settings, "enable_comment_friction_beat", False)
            or getattr(self._settings, "is_short", False)
            or len(script.scenes) < 3
        ):
            return script
        scenes = script.scenes
        n = len(scenes)
        ratio = float(getattr(self._settings, "comment_friction_position_ratio", 0.60))
        target_pos = max(1, min(n - 2, round((n - 1) * ratio)))

        marked = [i for i, s in enumerate(scenes) if s.is_comment_friction]
        if marked:
            chosen_pos = min(marked, key=lambda i: abs(i - target_pos))
        else:
            question_scenes = [
                i
                for i in range(1, n - 1)
                if "?" in (scenes[i].narration or "") or "?" in (scenes[i].on_screen_text or "")
            ]
            chosen_pos = (
                min(question_scenes, key=lambda i: abs(i - target_pos))
                if question_scenes
                else target_pos
            )

        for i, sc in enumerate(scenes):
            if i != chosen_pos:
                sc.is_comment_friction = False
                sc.discussion_question = None
                continue
            sc.is_comment_friction = True
            raw_q = (sc.discussion_question or "").strip()
            if not raw_q:
                callout = re.sub(
                    r"\s*·?\s*Source:.*$", "", sc.on_screen_text or "", flags=re.I
                ).strip()
                if callout and "?" in callout and len(callout.split()) <= 6:
                    raw_q = callout
                else:
                    raw_q = "Agree or hard disagree?"
            words = raw_q.split()
            if len(words) > 6:
                raw_q = " ".join(words[:6]).rstrip(".,;:-")
                if not raw_q.endswith("?"):
                    raw_q += "?"
            sc.discussion_question = raw_q
        return script

    def _stamp_affiliate(self, script: Script, candidates) -> Script:
        """Persist the affiliate links for the description: the resolved resources the narration NAMES
        (name-scan), or — when it named none — the single top resolved (relevance-gated) resource as a
        safety-net, so a relevant video always monetizes. URLs come from the pre-resolved candidates,
        never the model, so a link the script promises is guaranteed present, and vice-versa."""
        if not candidates:
            return script
        text = " ".join(s.narration or "" for s in script.scenes)
        used = select_used(self._settings, candidates=candidates, script_text=text)
        script.affiliate_links = [
            {"label": lk.label, "url": lk.url, "blurb": lk.blurb, "mention": lk.mention}
            for lk in used
        ]
        return script

    def _design_sound(self, script: Script) -> Script:
        """Guarantee a tasteful sprinkle of sound effects when SFX is enabled — the same 'never rely
        on the model alone' guarantee used for source stamping. Local models almost always return
        sfx=null for every scene, so assign resolvable cues by scene role (opening, money, myth, data
        reveal) at ~1-in-3 spacing, leaving any the model DID author untouched."""
        if not self._settings.sfx_enabled:
            return script
        scenes = script.scenes
        n = len(scenes)
        if n == 0:
            return script
        authored = sum(1 for s in scenes if s.sfx)
        if authored >= max(2, n // 3):
            return script  # the model already designed enough sound; respect it
        last, prev, added = n - 1, "", 0
        for i, scene in enumerate(scenes):
            if scene.sfx:
                prev = scene.sfx
                continue
            text = scene.narration or ""
            strong = bool(_MONEY_RE.search(text) or _MYTH_RE.search(text))
            if not (strong or i == 0 or i == last or i % 3 == 0):
                continue
            kw = _auto_sfx(scene, is_first=(i == 0), is_last=(i == last), position=i)
            if kw == prev:  # never play the same effect twice in a row
                kw = next((c for c in _SFX_CYCLE if c != prev), kw)
            scene.sfx = kw
            prev = kw
            added += 1
        self._log.info("sound_designed", authored=authored, added=added, scenes=n)
        return script


_SOURCE_LABELS = {
    "adzuna": "Adzuna",
    "layoffs": "Layoffs.fyi",
    "news": "News",
    "bls": "U.S. BLS",
}


def _domain_from_url(url: str | None) -> str:
    """The bare site domain from a URL: 'https://online.msoe.edu/blog/x?y=1' -> 'online.msoe.edu'."""
    if not url:
        return ""
    from urllib.parse import urlparse

    host = urlparse(url).netloc.lower()
    return host[4:] if host.startswith("www.") else host


def _source_label(citation) -> str:
    """A short, human-readable source for the on-screen citation. Facts without a fixed label (e.g.
    web-search results) show the site's domain from the URL — 'Source: msoe.edu' beats a generic
    'Source: Search' — falling back to the capitalised source name only when there is no URL.

    Returns "" when the fact carries NO source (a creator data point that named none), so the caller
    skips the stamp instead of printing a meaningless 'Source: Source'.
    """
    key = (citation.source or "").lower()
    if key in _SOURCE_LABELS:
        return _SOURCE_LABELS[key]
    domain = _domain_from_url(getattr(citation, "url", None))
    if domain:
        return domain
    source = (citation.source or "").strip()
    if key in {"research", "search", "creator", "null", "none"}:
        return ""
    # A one-word internal key ("research") reads better capitalised, but a creator's own wording is
    # left exactly as typed so acronyms survive — .title() would turn "internal ATS export" into
    # "Internal Ats Export".
    return source.title() if source.islower() and " " not in source else source


def _has_source(caption: str, label: str) -> bool:
    text = (caption or "").lower()
    return "source" in text or label.lower() in text


def _coerce_int(value):
    """LLMs occasionally return an int field as a list of indices ([3, 5]) or a stringified number.
    Normalise to a single int (the first usable one) or None so model validation never blows up."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        v = value.strip()
        return int(v) if v.lstrip("-").isdigit() else None
    if isinstance(value, list):
        for item in value:
            ref = _coerce_int(item)
            if ref is not None:
                return ref
    return None


def _str_or_none(value) -> str | None:
    """Accept only a non-empty string (some models return null / lists for optional cue fields)."""
    return (value.strip() or None) if isinstance(value, str) else None


# Sound-design fallback: every keyword below resolves against the default data/sounds library, so a
# script always gets audible effects even when the model authors none (see _design_sound).
_MONEY_RE = re.compile(
    r"\$|\b(?:salar(?:y|ies)|paycheck|income|compensation|wages?|bonus(?:es)?|six[- ]figure|raise)\b",
    re.IGNORECASE,
)
_MYTH_RE = re.compile(
    r"\b(?:myth|mistake|blunder|pitfall|red flag|deal ?breaker|avoid|reject|worst)\b", re.IGNORECASE
)
_SFX_CYCLE = ("whoosh", "pop", "notification", "click")


def _auto_sfx(scene, *, is_first: bool, is_last: bool, position: int) -> str:
    """Pick a resolvable sound-effect keyword for a scene from its role/content."""
    text = scene.narration or ""
    if _MONEY_RE.search(text):
        return "cash register"
    if _MYTH_RE.search(text):
        return "wrong answer"
    if is_first:
        return "whoosh"
    if scene.fact_ref is not None or STAT_RE.search(text):
        return "notification"  # a data reveal
    if is_last:
        return "pop"
    return _SFX_CYCLE[position % len(_SFX_CYCLE)]


# Structured-field annotations a model sometimes leaks INTO the spoken narration — a JSON key written
# inline, e.g. "(fact_ref: 0)" or "[b_roll: laptop]". These are never speech, so they must never be
# voiced or captioned. The prompt forbids them at the source; this is the in-code safety net.
_META_KEYS = "fact_ref|fact ref|factref|on_screen_text|b_roll_keywords|b_roll|b-roll|sfx|index"
# Bracketed form can also safely drop a leaked source/attribution — the brackets bound it, so there's
# no risk of mangling real prose (unlike a bare "Source:" whose label may contain periods).
_BRACKET_KEYS = _META_KEYS + "|sources?|according to|data from"
_META_BRACKET_RE = re.compile(
    r"\s*[(\[{]\s*(?:" + _BRACKET_KEYS + r")\b[^)\]}]*[)\]}]", re.IGNORECASE
)
_META_BARE_RE = re.compile(
    r"\s*\b(?:fact_ref|factref|on_screen_text|b_roll_keywords)\b\s*[:#=]?\s*\d*", re.IGNORECASE
)

# Textbook-style section LABELS a model sometimes announces out loud ("Why this works:", "The
# mechanism:", "Step 1:") when told to explain the how/why. They make narration sound like a read-out
# outline, so we drop the label lead-in and keep the sentence after it. Bounded to a label at the
# START of a sentence AND punctuated like a heading (a colon/period + a following word), so ordinary
# prose ("that's exactly why this works so well") is never touched. The prompt asks for natural
# phrasing; this backstops it.
_LABEL_LEADIN_RE = re.compile(
    r"(?im)(?:^|(?<=[.!?]\s))"
    r"(?:here(?:'|\u2019)?s\s+)?"
    r"(?:(?:why|how)\s+(?:this|it|that)\s+works"
    r"|the\s+(?:mechanism|reason|trick|catch|takeaway|payoff|key|point)(?:\s+(?:here|is))?"
    r"|step\s+(?:one|two|three|four|five|\d+))"
    r"\s*[:.]\s+([A-Za-z])"
)

# Company voice is a legal risk: the model must never speak AS a named company ("At Expedia Group we
# ..."). We rewrite first-person-plural that asserts affiliation with a proper-noun company to the
# third person. Bounded to the "at/with/here at <Company> ... we/our" shape so ordinary advice
# ("we've all been there", "tailor your resume") is untouched. The prompt forbids it; this backstops.
_THIRD_PERSON = {
    "we": "they",
    "we're": "they're",
    "we've": "they've",
    "we'll": "they'll",
    "our": "their",
    "ours": "theirs",
    "us": "them",
    "ourselves": "themselves",
}
_COMPANY = (
    r"[A-Z][\w&.\-]*"
    r"(?:\s+(?:[A-Z][\w&.\-]*|(?i:group|inc|llc|corp|co|ltd|labs|technologies|systems|software"
    r"|studios|holdings|ventures)))"
    r"{0,3}"
)
_AFFIL_AFTER_RE = re.compile(
    r"((?i:at|for|with|here at|join us at)\s+" + _COMPANY + r"[,:]?\s+)"
    r"((?i:we're|we've|we'll|we|ours|our|us|ourselves))\b"
)
_AFFIL_BEFORE_RE = re.compile(
    r"\b((?i:we're|we've|we'll|we))(\s+(?i:at|here at)\s+" + _COMPANY + r")"
)


def _to_third_person(pron: str) -> str:
    out = _THIRD_PERSON.get(pron.lower(), pron)
    return out[:1].upper() + out[1:] if pron[:1].isupper() else out


def _neutralize_company_voice(text: str) -> str:
    """Rewrite first-person company voice ('At Expedia Group we...') to the third person so the video
    never implies affiliation with any named company."""
    if not text:
        return text
    text = _AFFIL_AFTER_RE.sub(lambda m: m.group(1) + _to_third_person(m.group(2)), text)
    text = _AFFIL_BEFORE_RE.sub(lambda m: _to_third_person(m.group(1)) + m.group(2), text)
    return text


# HARD RULE: an em dash never appears in the script. Match the em dash and its lookalikes (the
# horizontal bar, and 2+ hyphens used as an em-dash substitute); a single hyphen in "well-known" is
# left alone. Replaced with a comma, the natural spoken/written pause, then spacing is tidied.
_EM_DASH_RE = re.compile(r"\s*(?:\u2014|\u2015|-{2,})\s*")


def _replace_em_dashes(text):
    """Replace every em dash with a comma (the appropriate substitute for a spoken pause) and tidy
    the surrounding spacing. Non-string / empty input is returned unchanged."""
    if not isinstance(text, str) or not text:
        return text
    out = _EM_DASH_RE.sub(", ", text)
    out = re.sub(r"\s+([,.!?;:])", r"\1", out)  # no space before punctuation
    out = re.sub(r",\s*(?=[,.!?;:])", "", out)  # drop a comma butting against other punctuation
    out = re.sub(r"^\s*,\s*", "", out)  # no leading comma
    return re.sub(r"\s{2,}", " ", out).strip()


# A time-sensitive script may name the year "at most once" (prompt rule). A model sometimes complies
# by DELETING the year mid-clause yet leaving the temporal preposition + comma orphaned behind: the
# hook reads "In 2026, the vast majority ..." but the scene body comes back as "In , the vast
# majority ...". Only the sentence-OPENING "<temporal preposition> ," is repaired (an opening like
# that always expected a year), so ordinary prose ("plugged in, the light came on") is never touched.
_ORPHAN_YEAR_RE = re.compile(
    r"(?i)(^|[.!?]\s+)(?:back\s+in|come|in|by|for|since|during|around|throughout|through)"
    r"(?:\s+the\s+year)?\s*,\s*(\w)"
)


def _repair_dropped_year(text: str) -> str:
    """Repair the orphan a model leaves when it drops the year but keeps the preposition and comma
    ('In , the vast majority ...' -> 'The vast majority ...'). Removes the dangling
    '<temporal preposition> ,' at a sentence start and restores the opening capital."""
    if not text or "," not in text:
        return text

    def _fix(m: re.Match) -> str:
        head, nxt = m.group(1), m.group(2)
        return f"{head}{nxt.upper()}"  # the orphan opened the sentence -> restore its capital

    return _ORPHAN_YEAR_RE.sub(_fix, text)


# "Hiring Manager (HM)", "Leadership Principles (LPs)" -- a written convention for defining an
# acronym on first use, which the writer keeps importing into SPOKEN narration.
_DEFINED_ACRONYM_RE = re.compile(r"((?:\b[A-Z][\w-]*\s+){1,5})\(([A-Z]{2,6})(s?)\)")


def _drop_defined_acronyms(text: str) -> str:
    """Remove a parenthetical acronym that is just the initials of the words right before it.

    Defining an acronym in brackets is correct on the page and absurd out loud: run 0034 shipped
    "The Hiring Manager (HM)" and "Leadership Principles (LPs)", which the voice reads as "Hiring
    Manager H M" and "Leadership Principles L pees". The spoken words already carry the meaning, so
    the bracket is pure redundancy. Only stripped when the letters REALLY are the initials, which
    leaves a genuinely informative aside like "(Prime Day)" alone.
    """
    if not text or "(" not in text:
        return text

    def _fix(m: re.Match) -> str:
        phrase, acronym = m.group(1), m.group(2)
        words = [w for w in re.findall(r"[A-Za-z][\w-]*", phrase) if w[:1].isupper()]
        # Match the acronym against the TAIL of the phrase, since the capitalised run can start
        # earlier than the definition does ("The Amazon Applied Scientist (AS)").
        for start in range(len(words)):
            initials = "".join(w[0] for w in words[start:]).upper()
            hyphenated = "".join(p[0] for w in words[start:] for p in w.split("-")).upper()
            if acronym in (initials, hyphenated):
                return phrase.rstrip()
        return m.group(0)

    return _DEFINED_ACRONYM_RE.sub(_fix, text)


_SPOKEN_CITATION_RE = re.compile(
    r"(^|[.!?]\s+)(?:According to|Per|Based on data from|In a report by)\s+"
    r"(?:the\s+|a\s+)?([^,.;:!?]{4,68}?),\s+([A-Za-z0-9$])",
    re.IGNORECASE,
)


def _offload_spoken_citation(narration: str, visual_source: str | None) -> tuple[str, str | None]:
    """Strip formal spoken source lead-ins ('According to the October 2026 Clearinghouse report, ...')
    from ``narration`` and preserve the extracted citation in ``visual_source``."""
    if not narration:
        return narration, visual_source
    extracted: list[str] = []

    def _repl(m: re.Match) -> str:
        prefix, src_name, first_ch = m.group(1), m.group(2).strip(), m.group(3)
        if src_name:
            extracted.append(src_name)
        return f"{prefix}{first_ch.upper()}"

    updated = _SPOKEN_CITATION_RE.sub(_repl, narration)
    final_src = visual_source or (extracted[0] if extracted else None)
    return updated, final_src


_SPOKEN_META_TRANSITION_RE = re.compile(
    r"\b(?:leads?\s+(?:us\s+)?(?:straight\s+)?to|brings?\s+us\s+(?:straight\s+)?to|takes?\s+us\s+to|"
    r"triggers?|opens?)\s+(?:our|the|this|a)\s+"
    r"(?:comment\s+friction(?:\s+beat)?|friction\s+beat|open[- ]loop|micro[- ]loop|"
    r"retention\s+(?:hook|pulse|beat)|pattern\s+interrupt|curiosity\s+gap|call[- ]to[- ]action|cta\s+beat)"
    r"(?=\s+(?:because|since|as|where|when)\b)",
    re.IGNORECASE,
)
_SPOKEN_META_INLINE_RE = re.compile(
    r"\b(?:in\s+|for\s+|at\s+|during\s+)?(?:our|the|this|a)?\s*"
    r"(?:comment\s+friction(?:\s+beat)?|friction\s+beat|open[- ]loop|micro[- ]loop|"
    r"retention\s+(?:hook|pulse|beat|trick)|pattern\s+interrupt|curiosity\s+gap|"
    r"b[- ]roll(?:\s+keywords?)?|call[- ]to[- ]action|cta\s+beat|"
    r"on[- ]screen\s+(?:text|caption|graphic)|(?:visual|scene|audio|sfx)\s+cue|"
    r"(?:video|script|structural|narrative|scene)\s+template|template\s+beat)\b[,:\s]*",
    re.IGNORECASE,
)


def scrub_prompt_meta_language(text: str) -> str:
    """Strip internal prompt/pipeline meta-terminology leaked into spoken narration."""
    if not text:
        return text
    out = _SPOKEN_META_TRANSITION_RE.sub("matters", text)
    out = _SPOKEN_META_INLINE_RE.sub(" ", out)
    out = re.sub(r"\s+([.,!?;:])", r"\1", out)
    out = re.sub(r"(^|[.!?]\s+)([a-z])", lambda m: m.group(1) + m.group(2).upper(), out)
    return re.sub(r"\s{2,}", " ", out).strip()


def _clean_narration(text: str) -> str:
    """Make narration safe to speak: strip leaked structured-field annotations, prompt meta-language,
    neutralize first-person company voice, and remove em dashes."""
    if not text:
        return text
    cleaned = _META_BRACKET_RE.sub("", text)
    cleaned = _META_BARE_RE.sub("", cleaned)
    cleaned = scrub_prompt_meta_language(cleaned)
    cleaned = _LABEL_LEADIN_RE.sub(lambda m: m.group(1).upper(), cleaned)
    cleaned = _neutralize_company_voice(cleaned)
    cleaned = _replace_em_dashes(cleaned)
    cleaned = _drop_defined_acronyms(cleaned)  # "Hiring Manager (HM)" is written, not spoken
    cleaned = _repair_dropped_year(cleaned)  # fix an orphaned "In , ..." left when the year was cut
    cleaned = re.sub(r"\s+([.,!?;:])", r"\1", cleaned)  # tidy any space left before punctuation
    return re.sub(r"\s{2,}", " ", cleaned).strip()


def _strip_stats(text: str) -> str:
    cleaned = STAT_RE.sub("", text)
    return " ".join(cleaned.split())


def _word_count(script: Script) -> int:
    words = len(script.hook.split())
    for scene in script.scenes:
        words += len(scene.narration.split())
    return words


_HOOK_STOP = frozenset(
    {
        "the",
        "a",
        "an",
        "and",
        "or",
        "to",
        "of",
        "in",
        "on",
        "for",
        "with",
        "at",
        "by",
        "as",
        "is",
        "are",
        "was",
        "were",
        "you",
        "your",
        "they",
        "them",
        "then",
        "than",
        "this",
        "that",
        "these",
        "those",
        "it",
        "its",
        "into",
        "from",
        "about",
        "just",
        "so",
        "but",
        "if",
        "not",
        "will",
        "have",
        "has",
        "had",
        "do",
        "does",
        "did",
        "what",
        "when",
        "who",
        "why",
        "how",
        "we",
        "our",
        "my",
        "me",
        "be",
        "can",
        "get",
    }
)


def _hook_content_words(text: str) -> set[str]:
    """The salient (non-stopword, 3+ char) words of a line — used to measure whether two openings say
    the same thing."""
    return {
        w
        for w in re.findall(r"[a-z0-9]+", (text or "").lower())
        if len(w) >= 3 and w not in _HOOK_STOP
    }


def _hook_already_spoken(hook: str, narration: str) -> bool:
    """True when ``narration`` already OPENS with ``hook`` — either as a normalized verbatim lead, or
    as a clearly reworded restatement of it (most of the hook's content words already sit in the
    scene's opening window) — so prepending the hook would only repeat what is already said."""

    def _norm(t: str) -> str:
        return " ".join(re.findall(r"[a-z0-9]+", (t or "").lower()))

    h, n = _norm(hook), _norm(narration)
    if not h:
        return True
    lead = " ".join(h.split()[:8])  # first ~8 words of the hook
    if lead and n.startswith(lead):
        return True  # the writer opened verbatim ON the hook
    hw = _hook_content_words(hook)
    if not hw:
        return True
    window = " ".join(n.split()[: len(h.split()) + 25])  # the scene's opening, ~ the hook's length
    return len(hw & _hook_content_words(window)) / len(hw) >= 0.6  # a reworded restatement
