"""Regression suite for all 7 bugs documented in Future_Plans.txt (post-cleanup audit)."""

from __future__ import annotations

from content_foundry.agents.broll_director import BrollDirector
from content_foundry.agents.judge import Judge
from content_foundry.agents.judge_checks import find_prompt_meta_leaks, prompt_meta_leak_report
from content_foundry.agents.scene_image_director import (
    build_editorial_fallback_prompt,
    classify_subject_archetype,
    scrub_cliche_phrases,
    scrub_physical_text_cues,
)
from content_foundry.agents.script_generator import _clean_narration
from content_foundry.agents.storyboard_critic import (
    StoryboardCritic,
    validate_storyboard_deterministic,
)
from content_foundry.agents.visuals import _cut_pace, is_chroma_key_rgb24, narration_windows
from content_foundry.cli import _NEXT_STAGE
from content_foundry.config import get_settings, reset_settings_cache
from content_foundry.models import (
    Citation,
    DataBrief,
    KeyFact,
    Provenance,
    RunState,
    SceneCue,
    SceneTiming,
    Script,
    Verdict,
    VoiceoverAsset,
    utcnow,
)
from content_foundry.pipeline.orchestrator import Orchestrator
from content_foundry.production.motion_graphics import (
    build_template_html,
    format_chart_value,
    validate_template_props,
)
from content_foundry.production.visual_router import (
    PlannedBeat,
    build_planned_beats,
    disallowed_templates_for_beat,
    is_valid_big_stat_value,
    is_valid_chart_props,
    is_valid_code_ide_props,
    is_valid_evidence_card_props,
    route_visual_storyboard,
)
from content_foundry.providers import build_publisher
from content_foundry.providers.broll import _clip_ok, has_broll_cliche, moment_terms
from content_foundry.providers.youtube import DryRunPublisher


# --------------------------------------------------------------------------- Bug A: publish & Settings
def test_publish_and_settings_load_cleanly_even_with_legacy_env_keys(monkeypatch) -> None:
    monkeypatch.setenv("NOTIFY_EVENTS", "run_complete,video_uploaded")
    monkeypatch.setenv("NOTIFY_ENABLED", "true")
    monkeypatch.setenv("SCHEDULE_CRON", "0 9 * * MON")
    reset_settings_cache()
    s = get_settings()
    pub = build_publisher(s, dry_run=True)
    assert isinstance(pub, DryRunPublisher)


# --------------------------------------------------------------------------- Bug B: Redo production gate
def test_redo_existing_run_blocks_production_gate_when_judge_fails_even_with_force(
    settings, sample_signals, fakes, generic_payload
) -> None:
    assert _NEXT_STAGE["JUDGED"] == "generate"
    assert _NEXT_STAGE["APPROVED"] == "voiceover"

    # Phase 1: Initial run PASSes and renders cleanly (persisting PASS judge_report + approved_attempt_id).
    orch_pass = Orchestrator(
        settings,
        dry_run=True,
        llm_provider=fakes.LLM(),
        sources=[fakes.DataSource("search", sample_signals)],
        tts_provider=fakes.TTS(with_timings=True),
        image_provider=None,
        render_backend=fakes.Render(),
        publisher=DryRunPublisher(),
    )
    r1 = orch_pass.run(run_id="0050", from_stage="fetch", to_stage="render", niche="tech careers")
    assert r1.verdict == Verdict.PASS
    assert r1.final_state == RunState.RENDERED

    # Phase 2: Operator redoes the SAME run_id with `force=True`, and Judge fails every attempt.
    low_judge = {
        "actionability": {"justification": "weak", "evidence": "x", "score_1_5": 1},
        "insight": {"justification": "shallow", "evidence": "x", "score_1_5": 1},
    }
    tts_spy = fakes.TTS(with_timings=True)
    orch_fail = Orchestrator(
        settings,
        dry_run=True,
        llm_provider=fakes.LLM(script_json=generic_payload, judge_json=low_judge),
        sources=[fakes.DataSource("search", sample_signals)],
        tts_provider=tts_spy,
        image_provider=None,
        render_backend=fakes.Render(),
        publisher=DryRunPublisher(),
    )
    r2 = orch_fail.run(
        run_id="0050",
        from_stage="generate",
        to_stage="render",
        force=True,
        niche="tech careers",
    )
    # Must NOT leak past the production gate into voiceover/visuals/render!
    assert r2.verdict == Verdict.FAIL
    assert r2.final_state == RunState.FAILED
    assert "voiceover" not in r2.artifacts
    assert "video" not in r2.artifacts
    assert tts_spy.calls == 0
    db_run = orch_fail.repo.get_run("0050")
    assert db_run is not None and db_run.approved_attempt_id is None


# --------------------------------------------------------------------------- Bug 1: Chroma-key & subscribe B-roll
def test_bug1_chroma_key_frames_and_subscribe_button_broll_blocked(
    settings, fakes, good_script
) -> None:
    # 1. Stock queries & tags for green-screen / subscribe-button / thumbs-up animations are banned.
    assert has_broll_cliche("youtube subscribe button animation", "pixabay")
    assert has_broll_cliche("modern office", "green screen, chroma key, subscribe")
    assert has_broll_cliche("thumbs up icon animation", "button, like")

    # 2. BrollDirector scrubs any LLM-generated subscribe/chroma query before stock search runs.
    llm = fakes.LLM(
        script_json={
            "scenes": [
                {
                    "index": good_script.scenes[0].index,
                    "queries": ["youtube subscribe button animation", "engineer reviewing code"],
                }
            ]
        }
    )
    s_on = settings.model_copy(update={"broll_director_enabled": True})
    directed = BrollDirector(s_on, llm).run(good_script.model_copy(deep=True))
    assert "subscribe" not in directed.scenes[0].b_roll_keywords[0].lower()
    assert directed.scenes[0].b_roll_keywords[1] == "engineer reviewing code"

    # 3. Pure pixel detector catches #00FF00 green-screen and #0000FF blue-screen frames, passes normal office frames.
    green_frame = (
        bytes([10, 245, 15]) * 400 + bytes([220, 30, 30]) * 100
    )  # 80% #00FF00 + red button
    normal_frame = bytes([48, 56, 66]) * 500
    assert is_chroma_key_rgb24(green_frame) is True
    assert is_chroma_key_rgb24(normal_frame) is False


# --------------------------------------------------------------------------- Bug 2: Spoken prompt meta-language
def test_bug2_prompt_meta_language_blocked_in_judge_scrubbed_in_generator_and_critic(
    settings, data_brief, good_script, fakes
) -> None:
    leaked_line = (
        "That exact paradox leads straight to our comment friction beat because this strategy "
        "routinely backfires on executive leadership."
    )
    assert find_prompt_meta_leaks(leaked_line) == ["comment friction beat"]

    # Real domain terminology ("decision rubric") must NEVER false-positive!
    assert (
        find_prompt_meta_leaks("Evaluating the offer requires a cold mathematical decision rubric.")
        == []
    )

    # ScriptGenerator._clean_narration scrubs the leaked transition into clean English.
    scrubbed = _clean_narration(leaked_line)
    assert "comment friction" not in scrubbed.lower()
    assert scrubbed.startswith("That exact paradox matters because")
    assert find_prompt_meta_leaks(scrubbed) == []

    # Judge hard-gates any draft where meta-language survived in narration.
    bad_script = good_script.model_copy(deep=True)
    bad_script.scenes[0].narration = leaked_line + " " + bad_script.scenes[0].narration
    ok, note = prompt_meta_leak_report(bad_script)
    assert ok is False and "PROMPT META-LANGUAGE LEAK" in note
    report = Judge(settings, fakes.LLM()).run("META1", bad_script, data_brief, attempt_number=1)
    assert report.verdict != Verdict.PASS
    assert (
        report.revision_instructions and "PROMPT META-LANGUAGE LEAK" in report.revision_instructions
    )


# --------------------------------------------------------------------------- Bug 3: Numeric & code_ide gates
def test_bug3_chart_unit_scaling_numeric_grounding_and_code_ide_gates(settings) -> None:
    # 1. Unit-multiplier fix: 60000 + 'k' -> 60K (never '60000k').
    assert format_chart_value(60000, "k") == "60K"
    assert format_chart_value(3000, "k") == "3K"
    assert format_chart_value(50, "$B") == "$50B"
    props = validate_template_props(
        "animated_chart",
        {
            "chart_type": "bar",
            "title": "Exit Volume",
            "x_labels": ["Eligible", "Expected"],
            "series": [{"name": "Workers", "values": [60000, 3000]}],
            "y_unit": "k",
        },
    )
    html_out = build_template_html("animated_chart", props)
    assert "60000k" not in html_out.lower()
    assert "60K" in html_out and "3K" in html_out

    # 2. Reject N/A, 0%, 1, and plain words on big_stat_card.
    for bad_val in ("N/A", "0%", "0", "1", "INFRA", "OPEX", "AI"):
        assert is_valid_big_stat_value(bad_val) is False
    assert is_valid_big_stat_value("60,000", "Sixty thousand employees received offers.") is True
    assert (
        is_valid_big_stat_value("39 WEEKS", "Severance provides thirty nine weeks of pay.") is True
    )

    # 3. Reject boolean [1,0], all-zero [0,0], dummy [1,2], and ungrounded invented stats [39, 12].
    assert is_valid_chart_props({"series": [{"values": [1.0, 0.0]}]})[0] is False
    assert is_valid_chart_props({"series": [{"values": [0.0, 0.0]}]})[0] is False
    assert is_valid_chart_props({"series": [{"values": [1.0, 2.0]}]})[0] is False
    assert (
        is_valid_chart_props(
            {"series": [{"values": [39.0, 12.0]}], "y_unit": "%"},
            "Standard severance provides thirty nine weeks of base pay.",
        )[0]
        is False
    )

    # 4. Reject toy business-prose pseudocode & re-route non-coding/non-numeric beats cleanly.
    assert (
        is_valid_code_ide_props(
            {"code_lines": ["if not senior_talent:", "    return 'VELOCITY_CRATERS'"]}
        )[0]
        is False
    )
    non_code_beat = PlannedBeat(
        global_index=0,
        scene_index=0,
        shot_index=0,
        audio_start=0.0,
        audio_end=6.0,
        audio_duration=6.0,
        viewer_start=0.0,
        viewer_end=6.0,
        viewer_duration=6.0,
        spoken_text="Execution velocity craters when experienced architects walk out the door.",
        beat_query="office door",
        visual_type="programmatic_graphic",
        template_id="code_ide_mockup",
        template_props={
            "filename": "velocity.py",
            "code_lines": ["if not senior_talent:", "    return 'VELOCITY_CRATERS'"],
        },
    )
    dis = disallowed_templates_for_beat(non_code_beat, settings)
    assert "code_ide_mockup" in dis
    assert "animated_chart" in dis
    assert "big_stat_card" in dis
    repairs = StoryboardCritic(settings).audit_and_repair_graphics_props(
        [non_code_beat], video_title="Buyout Mechanics"
    )
    assert repairs
    assert non_code_beat.template_id in (
        "split_comparison",
        "architecture_flow",
        "rubric_checklist",
    )


# --------------------------------------------------------------------------- Bug 4: Beat-level SOURCE & anti-self-quote
def test_bug4_source_bound_at_beat_level_and_affiliate_plug_never_quoted_on_evidence_card(
    monkeypatch,
) -> None:
    monkeypatch.setenv("ENABLE_PROGRAMMATIC_GRAPHICS", "true")
    reset_settings_cache()
    s = get_settings()

    brief = DataBrief(
        run_id="B4",
        niche="tech careers",
        key_facts=[
            KeyFact(
                statement="Microsoft shielded Cloud+AI while opting in Xbox across $50B CapEx.",
                citation=Citation(
                    source="search",
                    url="https://www.cnbc.com/2026/10/26/microsoft-veo.html",
                    snippet="Microsoft shielded core Cloud+AI infrastructure teams during its $50B CapEx push.",
                    observed_at=utcnow(),
                ),
            )
        ],
        content_angles=[],
        coverage={"search": True},
        gaps=[],
        generated_at=utcnow(),
        provenance=Provenance(produced_by="test"),
    )
    script = Script(
        run_id="B4",
        template_id="problem_solution",
        title_options=["Why Big Tech Pays Engineers to Quit"],
        hook="Microsoft shielded Cloud+AI during its $50B CapEx push.",
        scenes=[
            SceneCue(
                index=0,
                narration=(
                    "Microsoft shielded core Cloud+AI infrastructure teams during its $50B CapEx push. "
                    "Meanwhile managers quietly restructured adjacent consumer groups. "
                    "If you want top tier mock interview prep across all these domains, Exponent offers "
                    "fantastic role specific courses, and the link is in the description. "
                    "Understanding those incentives protects your career trajectory."
                ),
                on_screen_text="$50B CAPEX SHIFT",
                b_roll_keywords=["server rack", "team meeting", "online course", "desk"],
                fact_ref=0,
                visual_source="cnbc.com",
                source_url="https://www.cnbc.com/2026/10/26/microsoft-veo.html",
            ),
            SceneCue(
                index=1,
                narration=(
                    "Ultimately, voluntary buyouts are calculated financial instruments. "
                    "If this helped, drop a like and subscribe to support the channel. "
                    "Thank you for watching, and see you in the next one."
                ),
                on_screen_text="FINAL TAKEAWAY",
                b_roll_keywords=["closing laptop", "exit doors"],
                fact_ref=0,
                visual_source="cnbc.com",
            ),
        ],
        cta="Subscribe.",
        description="Desc.",
        tags=["tech"],
        affiliate_links=[
            {
                "label": "Exponent",
                "url": "https://www.tryexponent.com/?ref=TEST",
                "blurb": "courses",
                "mention": "Exponent",
            }
        ],
        thumbnail_concept="Laptop",
        thumbnail_text="PAID TO QUIT?",
        word_count=95,
        provenance=Provenance(produced_by="test"),
    )
    vo = VoiceoverAsset(
        run_id="B4",
        audio_path="assets/narration.mp3",
        duration_sec=44.0,
        sample_rate=22050,
        voice_id="v",
        provider="fake",
        word_timings=[],
        scene_timings=[
            SceneTiming(scene_index=0, start=0.0, end=28.0),
            SceneTiming(scene_index=1, start=28.0, end=44.0),
        ],
        provenance=Provenance(produced_by="test"),
    )

    beats = build_planned_beats(
        script,
        vo,
        s,
        narration_windows_fn=narration_windows,
        cut_pace_fn=_cut_pace,
        brief=brief,
    )
    routed = route_visual_storyboard(beats, s, video_title="Why Big Tech Pays Engineers to Quit")

    plug_beats = [b for b in routed if "Exponent" in b.spoken_text]
    assert plug_beats
    for pb in plug_beats:
        assert pb.is_affiliate_or_cta is True
        assert pb.visual_source == ""
        assert pb.template_id != "evidence_card"
        assert is_valid_evidence_card_props({"excerpt": pb.spoken_text}, pb)[0] is False

    outro_beats = [b for b in routed if b.scene_index == 1]
    assert all(b.visual_source == "" for b in outro_beats)


# --------------------------------------------------------------------------- Bug 5: Subject cap & B-roll context
def test_bug5_subject_archetype_cap_negative_clause_safety_and_semantic_broll(settings) -> None:
    # 1. Negative clauses in style bible are never mangled by scrubbers.
    raw = (
        "Sharp 35mm photograph of two engineers in candid side profile at a lab bench, "
        "zero neon glow, zero legible printed text, zero embossed seals or engraved part numbers."
    )
    cleaned = scrub_physical_text_cues(scrub_cliche_phrases(raw, ["printed text", "neon glow"]))
    assert "zero legible printed text" in cleaned
    assert "zero embossed seals" in cleaned
    assert "zero legible clean matte texture" not in cleaned
    assert "zero legible architectural surface" not in cleaned

    # 2. Trench-coat/from-behind subject archetype is classified and capped at <= 2 across the video!
    coat_prompt = (
        "Wide 35mm shot of a lone professional in a dark trench coat seen from behind walking down a hall, "
        "zero neon glow, zero floating UI text."
    )
    assert (
        classify_subject_archetype("professional in trench coat", coat_prompt)
        == "person_from_behind_coat"
    )

    beats = [
        PlannedBeat(
            global_index=0,
            scene_index=0,
            shot_index=0,
            audio_start=0.0,
            audio_end=6.0,
            audio_duration=6.0,
            viewer_start=0.0,
            viewer_end=6.0,
            viewer_duration=6.0,
            spoken_text="60,000 offers sent.",
            beat_query="stat",
            visual_type="programmatic_graphic",
            template_id="big_stat_card",
            template_props={"value": "60,000", "label": "Offers"},
        )
    ]
    distinct_settings = [
        ("campus walkway", "wide_environment"),
        ("rail station platform", "medium_human_action"),
        ("hardware lab bench", "tight_physical_detail"),
    ]
    for i, (st, sh) in enumerate(distinct_settings, start=1):
        beats.append(
            PlannedBeat(
                global_index=i,
                scene_index=1,
                shot_index=i,
                audio_start=30.0 + i * 6.0,
                audio_end=36.0 + i * 6.0,
                audio_duration=6.0,
                viewer_start=30.0 + i * 6.0,
                viewer_end=36.0 + i * 6.0,
                viewer_duration=6.0,
                spoken_text=f"Beat {i}",
                beat_query="walk",
                visual_type="ai_image",
                shot_type=sh,
                prompt=coat_prompt,
                visual_meta={
                    "subject": f"lone figure {i} in dark trench coat seen from behind",
                    "setting": st,
                    "shot_type": sh,
                    "dominant_objects": ["coat"],
                },
            )
        )
    _, s_issues = validate_storyboard_deterministic(beats, settings)
    assert any("subject archetype cap" in msg for msg in s_issues.get(3, []))

    # Editorial fallback across 9 consecutive shots never exceeds cap=2 on any subject OR setting archetype.
    hist: list[dict] = []
    for k in range(9):
        fb = build_editorial_fallback_prompt(
            f"Line {k}",
            ("wide_environment", "medium_human_action", "tight_physical_detail")[k % 3],
            settings,
            visual_history=hist,
        )
        hist.append(fb.visual_meta)
    subj_cts: dict[str, int] = {}
    for h in hist:
        sa = h["subject_archetype"]
        subj_cts[sa] = subj_cts.get(sa, 0) + 1
    assert max(subj_cts.values()) <= 2

    # 3. Literal-noun B-roll traps ("infrastructure" -> rebar grinder, "platform" -> concrete, "gauge" -> CCTV) rejected.
    vocab = {"engineer", "infrastructure", "platform", "gauge", "software", "cloud", "security"}
    assert (
        _clip_ok(
            "infrastructure capital",
            "steel, grinder, rebar, construction, infrastructure",
            vocab,
            moment_terms("shifting capital straight into artificial intelligence infrastructure"),
        )
        is False
    )
    assert (
        _clip_ok(
            "platform teams",
            "concrete, construction, platform",
            vocab,
            moment_terms("divisions like the Copilot Platform and core product groups"),
        )
        is False
    )
    assert (
        _clip_ok(
            "gauge security",
            "traffic, cctv, highway, gauge",
            vocab,
            moment_terms("engineers watch closely to gauge their job security"),
        )
        is False
    )


# --------------------------------------------------------------------------- Bug 6: Deterministic graphic copy & source-URL lock
def test_deterministic_graphic_copy_gate_and_source_url_lock_prevent_fragments_and_off_topic_cards(
    settings,
) -> None:
    from content_foundry.models import ResearchBrief, ResearchPoint
    from content_foundry.production.motion_graphics import clamp_text
    from content_foundry.production.visual_router import (
        _resolve_scene_source_snippet,
        build_deterministic_template_props,
        is_valid_graphic_copy,
    )

    video_title = "Why Big Tech Pays Engineers to Quit Instead of Layoffs"

    # 1. Source snippet resolves strictly by URL/domain (never raw unaugmented fact_ref index).
    unrelated_brief = DataBrief(
        run_id="U1",
        niche="tech careers",
        key_facts=[
            KeyFact(
                statement="Why Engineers Leave FAANG for 12-Person Startups",
                citation=Citation(
                    source="search",
                    url="https://medium.com/fonzi-ai/startups",
                    snippet="Engineers are walking away from FAANG compensation to bet on small startups.",
                    observed_at=utcnow(),
                ),
            ),
            KeyFact(
                statement="Data scientist interview mistakes",
                citation=Citation(
                    source="search",
                    url="https://interviewkickstart.com/ds-mistakes",
                    snippet="Overemphasizing Machine Learning and Overlooking Statistics.",
                    observed_at=utcnow(),
                ),
            ),
        ],
        content_angles=[],
        coverage={"search": True},
        gaps=[],
        generated_at=utcnow(),
        provenance=Provenance(produced_by="test"),
    )
    research = ResearchBrief(
        run_id="U1",
        niche="tech careers",
        idea=video_title,
        points=[
            ResearchPoint(
                point="Corporate HR exclusion lists act as explicit organizational blueprints.",
                evidence="Google explicitly excluded DeepMind and Google Cloud globally from its VEP.",
                source_url="https://tamiltech.in/article/google-voluntary-buyouts-skip-india-2026",
                source_title="TamilTech",
            )
        ],
        provenance=Provenance(produced_by="test"),
    )
    scene = SceneCue(
        index=3,
        narration="Analyze the HR exclusions list because Google explicitly excluded DeepMind and Google Cloud worldwide.",
        on_screen_text="EXCLUSIONS = THE REAL BLUEPRINT",
        b_roll_keywords=["hr blueprint"],
        fact_ref=0,  # Points to unrelated Medium startup post in raw data_brief.json!
        visual_source="tamiltech.in",
        source_url="https://tamiltech.in/article/google-voluntary-buyouts-skip-india-2026",
    )
    snip = _resolve_scene_source_snippet(scene, "tamiltech.in", unrelated_brief, research)
    assert "DeepMind" in snip
    assert "12-Person" not in snip and "startups" not in snip

    # 2. Dangling fragments ("CANADA FOR ROUGHLY 60,000 ELIGIBLE", "act as a") and off-topic copy are rejected!
    beat_1_2 = PlannedBeat(
        global_index=12,
        scene_index=1,
        shot_index=2,
        audio_start=76.0,
        audio_end=83.0,
        audio_duration=7.0,
        viewer_start=73.0,
        viewer_end=80.0,
        viewer_duration=7.0,
        spoken_text="Canada for roughly 60,000 eligible staff up to Level 70. Do not confuse this Voluntary Exit Offer",
        scene_narration="On October 26, 2026, Microsoft rolled out its Voluntary Exit Offer across the US, India, the UK, and Canada for roughly 60,000 eligible staff up to Level 70. Do not confuse this Voluntary Exit Offer with April's Rule-of-70 Voluntary Retirement Program, which required strict age and tenure gates.",
        on_screen_text="LATE-2026 BIG TECH EXIT WAVE",
        beat_query="office",
        visual_type="programmatic_graphic",
        template_id="split_comparison",
        template_props={
            "title": "CANADA FOR ROUGHLY 60,000 ELIGIBLE",
            "left_header": "A",
            "right_header": "B",
            "left_items": ["Canada for roughly 60,000 eligible"],
            "right_items": ["Do not confuse this Voluntary Exit Offer"],
        },
    )
    ok_frag, err_frag = is_valid_graphic_copy(
        "split_comparison", beat_1_2.template_props, beat_1_2, video_title=video_title
    )
    assert ok_frag is False
    assert "dangling" in err_frag or "prefix" in err_frag

    beat_6_1 = PlannedBeat(
        global_index=61,
        scene_index=6,
        shot_index=1,
        audio_start=316.0,
        audio_end=323.0,
        audio_duration=7.0,
        viewer_start=304.0,
        viewer_end=311.0,
        viewer_duration=7.0,
        spoken_text="reality, voluntary buyouts act as a tactical canary in the coal mine.",
        scene_narration="Never make the mistake of viewing a Voluntary Exit Program as a permanent replacement for involuntary cuts. In reality, voluntary buyouts act as a tactical canary in the coal mine.",
        on_screen_text="BUYOUTS PRECEDE FORCED CUTS",
        beat_query="canary",
        visual_type="programmatic_graphic",
        template_id="rubric_checklist",
        template_props={
            "variant": "checklist",
            "title": "IN REALITY, VOLUNTARY BUYOUTS ACT",
            "items": [
                {
                    "label": "In reality, voluntary buyouts act as a",
                    "detail": "",
                    "status": "VERIFIED",
                    "polarity": "positive",
                }
            ],
        },
    )
    assert (
        is_valid_graphic_copy(
            "rubric_checklist", beat_6_1.template_props, beat_6_1, video_title=video_title
        )[0]
        is False
    )

    off_topic_props = {
        "title": "MARKET DEMAND SHIFT",
        "left_header": "MACHINE LEARNING",
        "right_header": "STATISTICAL REASONING",
        "left_items": ["Overemphasizing complex models", "Expecting standard frameworks"],
        "right_items": ["Overlooking core statistics", "Essential for day-to-day functions"],
    }
    assert (
        is_valid_graphic_copy(
            "split_comparison", off_topic_props, beat_6_1, video_title=video_title
        )[0]
        is False
    )

    # 3. Deterministic fallback produces clean, complete, valid props on all templates without LLM!
    for b_test, tid in (
        (beat_1_2, "split_comparison"),
        (beat_6_1, "rubric_checklist"),
        (beat_6_1, "architecture_flow"),
    ):
        repaired_p = build_deterministic_template_props(
            tid, b_test, settings=settings, video_title=video_title
        )
        ok_rep, err_rep = is_valid_graphic_copy(tid, repaired_p, b_test, video_title=video_title)
        assert ok_rep is True, f"{tid} failed: {err_rep} | {repaired_p}"

    # 4. clamp_text prefers complete sentences/clauses before mid-sentence "..." truncation.
    two_sent = "Unsweetened buyouts drive top engineers to competitors. Lower performers stay put because hiring bars are high."
    clamped = clamp_text(two_sent, 90)
    assert clamped == "Unsweetened buyouts drive top engineers to competitors."
    assert not clamped.endswith("...")
