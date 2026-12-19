"""Personal credentials must come AFTER 0:30, stay SHORT (one role only), and NEVER become a slide.

`creator_bio` is a config string ("Senior Data Platform Engineer at Contoso, previously Data
Platform Engineer at Northwind"). Earlier runs failed in three ways:
  1. Placing the credential in Scene 0 (~12s mark, inside the initial 30s hook window).
  2. Reciting both employers by inserting a word ('Senior Data Platform AI Engineer at Contoso and
     previously as a Data Platform AI Engineer at Northwind'), bypassing consecutive-word matching.
  3. Promoting that beat into an 8-second motion-graphics slide ('Industry Background'), tanking
     early retention.

The bio here is deliberately fictional: this repo is public, and a real one would tie it to a person.
"""

from __future__ import annotations

import pytest

from content_foundry.agents.judge_checks import (
    _longest_shared_run,
    credential_recital_report,
    parse_creator_bio,
    scrub_credential_clauses,
)
from content_foundry.agents.storyboard_critic import (
    StoryboardCritic,
    validate_storyboard_deterministic,
)
from content_foundry.agents.visuals import Visuals
from content_foundry.models import Provenance, SceneCue, SceneTiming, VoiceoverAsset, WordTiming
from content_foundry.production.visual_router import (
    PlannedBeat,
    build_planned_beats,
    classify_beat_override,
    is_creator_credential_copy,
    is_valid_graphic_copy,
    route_visual_storyboard,
)

BIO = "Senior Data Platform Engineer at Contoso, previously Data Platform Engineer at Northwind"


def _script_at_scene(good_script, line: str, *, scene_idx: int = 1):
    s = good_script.model_copy(deep=True)
    s.scenes[scene_idx].narration = line
    return s


@pytest.mark.parametrize(
    "recital",
    [
        # Verbatim config recital
        "As a Senior Data Platform Engineer at Contoso, previously a Data Platform Engineer at "
        "Northwind, I can tell you that big tech cares about live traffic.",
        "Speaking as a Senior Data Platform Engineer at Contoso, previously Data Platform Engineer "
        "at Northwind, here is the truth.",
        # Run 0051 paraphrase bypass (inserted 'AI' so consecutive shared word run was only 3!)
        "As someone who spent years as a Senior Data Platform AI Engineer at Contoso and previously "
        "as a Data Platform AI Engineer at Northwind, I watched internal teams wrestle with exact "
        "cloud compute margins.",
        # Chaining both roles even in natural prose
        "During my time at Contoso and previously at Northwind, teams hit this exact margin wall.",
    ],
)
def test_recited_or_multi_role_bio_is_a_hard_fail(good_script, recital):
    ok, note = credential_recital_report(_script_at_scene(good_script, recital, scene_idx=1), BIO)
    assert not ok
    assert "RECITAL" in note
    assert "ONE role" in note


@pytest.mark.parametrize(
    "disclaimer",
    [
        "I am not at Northwind anymore, but internal teams wrestle with exact cloud margins.",
        "I'm not at Northwind right now, yet that ingestion queue behaves the same way.",
        "I no longer work at Northwind, so here is how that pricing tier actually works.",
        "I don't work at Northwind anymore, and here is what that cost model hides.",
    ],
)
def test_negative_status_disclaimers_are_rejected(good_script, disclaimer):
    ok, note = credential_recital_report(
        _script_at_scene(good_script, disclaimer, scene_idx=1), BIO
    )
    assert not ok
    assert "DISCLAIMER" in note
    assert "during my time at" in note


@pytest.mark.parametrize(
    "later_line",
    [
        "During my time at Northwind as a Data Engineer, I watched internal teams wrestle with exact cloud margins.",
        "When I was at Northwind as a Data Engineer, nobody once asked me to derive backprop.",
        "When I was a Data Engineer at Northwind, nobody once asked me to derive backprop.",
        "And I know that number is wrong, because I spent years as a Data Engineer at Northwind watching those dashboards during peak.",
        "Every promo packet I reviewed at Contoso told the same story.",
    ],
)
def test_short_single_role_past_tense_credential_in_later_scene_passes(good_script, later_line):
    """One short, natural single-employer clause in Scene 1+ passes cleanly."""
    ok, note = credential_recital_report(
        _script_at_scene(good_script, later_line, scene_idx=1), BIO
    )
    assert ok, note


def test_third_person_company_mentions_do_not_trigger_multi_employer_or_early_fail(good_script):
    """A video ABOUT Contoso and Northwind in 3rd person + ONE short 1st-person Northwind clause in Scene 1 passes."""
    s = good_script.model_copy(deep=True)
    s.hook = "Why did Northwind pour 50 billion dollars into Contoso partnerships?"
    s.scenes[0].narration = (
        "Why did Northwind pour 50 billion dollars into Contoso partnerships? "
        "Northwind engineers themselves use frontier models while Contoso expands cloud capacity."
    )
    s.scenes[1].narration = (
        "During my time at Northwind as a Data Engineer, I watched internal teams wrestle with "
        "these exact cloud margins while postings fell 31%."
    )
    ok, note = credential_recital_report(s, BIO)
    assert ok, note


def test_credential_in_hook_or_scene_0_or_before_30s_is_hard_fail(good_script):
    # 1. Credential in Scene 0 -> HARD FAIL
    early_sc0 = _script_at_scene(
        good_script,
        "During my time at Northwind as a Data Engineer, I watched internal teams hit this wall.",
        scene_idx=0,
    )
    ok0, note0 = credential_recital_report(early_sc0, BIO)
    assert not ok0 and "TOO EARLY" in note0

    # 2. Credential in hook -> HARD FAIL
    hook_bad = good_script.model_copy(deep=True)
    hook_bad.hook = "When I was at Northwind as a Data Engineer, postings dropped 31%."
    ok_h, note_h = credential_recital_report(hook_bad, BIO)
    assert not ok_h and "TOO EARLY" in note_h

    # 3. Full-length long-form script (>=200 words) where Scene 0 is tiny (20 words, ~8s) and Scene 1
    #    immediately drops the credential at ~8s (<72 words / 30s) -> HARD FAIL; moving past 75 words passes.
    long_s = good_script.model_copy(deep=True)
    filler_80 = " ".join(
        ["Concrete infrastructure latency and token margin analysis."] * 13
    )  # 91 words
    long_s.scenes = [
        SceneCue(
            index=0,
            narration="Short twenty word cold open hook on cloud margins and GPU fleet utilization across enterprise clusters today.",
            fact_ref=0,
        ),
        SceneCue(
            index=1,
            narration="During my time at Northwind as a Data Engineer, teams hit this exact wall. "
            + filler_80,
            fact_ref=1,
        ),
        SceneCue(
            index=2,
            narration=filler_80 + " Drop a like and subscribe, see you in the next one.",
            fact_ref=2,
        ),
    ]
    ok_fast, note_fast = credential_recital_report(
        long_s, BIO, is_short=False, min_opening_sec=30.0
    )
    assert not ok_fast and "TOO EARLY" in note_fast

    long_ok = long_s.model_copy(deep=True)
    long_ok.scenes[0].narration = filler_80
    ok_after_30s, note_after_30s = credential_recital_report(
        long_ok, BIO, is_short=False, min_opening_sec=30.0
    )
    assert ok_after_30s, note_after_30s


def test_citing_different_bio_employers_across_two_scenes_or_repeating_credentials_fails(
    good_script,
):
    both = good_script.model_copy(deep=True)
    both.scenes[
        1
    ].narration = "During my time at Northwind as a Data Engineer, teams hit this queue limit."
    both.scenes[2].narration = "Every promo packet I reviewed at Contoso told the exact same story."
    ok, note = credential_recital_report(both, BIO)
    assert not ok and "multiple employers" in note.lower()

    repeated = good_script.model_copy(deep=True)
    repeated.scenes[
        1
    ].narration = "During my time at Northwind as a Data Engineer, teams hit this queue limit."
    repeated.scenes[
        2
    ].narration = "When I was at Northwind as a Data Engineer, latency budgets were strict."
    ok_rep, note_rep = credential_recital_report(repeated, BIO)
    assert not ok_rep and "OVERUSE" in note_rep


def test_parse_creator_bio_and_scrub_credential_clauses():
    roles = parse_creator_bio(BIO)
    assert len(roles) == 2
    assert (
        roles[0].employer == "Contoso"
        and roles[0].core_role == "Data Platform Engineer"
        and not roles[0].is_past
    )
    assert (
        roles[1].employer == "Northwind"
        and roles[1].core_role == "Data Platform Engineer"
        and roles[1].is_past
    )

    raw = (
        "During my time at Northwind as a Data Engineer, I watched internal teams wrestle with "
        "the exact cloud margins this release targets."
    )
    scrubbed = scrub_credential_clauses(raw, BIO)
    assert "Northwind" not in scrubbed
    assert "Data Engineer" not in scrubbed
    assert "internal teams wrestle with the exact cloud margins" in scrubbed


def test_visual_firewall_never_turns_credentials_into_a_slide(monkeypatch, tmp_path, good_script):
    """End-to-end visual firewall check across router, critic, and offline/429 fallback."""
    monkeypatch.setenv("CREATOR_BIO", BIO)
    monkeypatch.setenv("ENABLE_PROGRAMMATIC_GRAPHICS", "true")
    monkeypatch.setenv("ENABLE_STORYBOARD_CRITIC", "true")
    monkeypatch.setenv("IMAGE_PROVIDER", "none")
    from content_foundry.config import get_settings, reset_settings_cache

    reset_settings_cache()
    s = get_settings()

    # 1. Even with architecture/comparison/stat keywords, a credential beat NEVER triggers graphic override.
    cred_beat = PlannedBeat(
        global_index=2,
        scene_index=1,
        shot_index=0,
        audio_start=35.0,
        audio_end=42.0,
        audio_duration=7.0,
        viewer_start=35.0,
        viewer_end=42.0,
        viewer_duration=7.0,
        spoken_text=(
            "During my time at Northwind as a Data Engineer, I watched the retrieval pipeline "
            "versus cache margins drop 31%."
        ),
        beat_query="server rack corridor",
        is_credential_beat=True,
    )
    assert classify_beat_override(cred_beat, s) == (False, "")

    # 2. Run 0051's exact slide shape ('AI Scientist Industry Background' / multi-employer stages) is blocked.
    bad_slide_props = {
        "title": "Data Engineer Industry Background",
        "subtitle": "Direct engineering experience across cloud giants",
        "nodes": [
            {
                "tag": "STAGE 1",
                "name": "Northwind Engineer",
                "detail": "Built early features",
                "highlight": False,
            },
            {
                "tag": "STAGE 2",
                "name": "Contoso Engineer",
                "detail": "Evaluated AI systems",
                "highlight": False,
            },
            {
                "tag": "STAGE 3",
                "name": "Cloud Margins",
                "detail": "Analyzed cost economics",
                "highlight": True,
            },
        ],
        "source": "",
    }
    is_cred_copy, _ = is_creator_credential_copy(bad_slide_props, BIO)
    assert is_cred_copy
    ok_copy, _ = is_valid_graphic_copy(
        "architecture_flow", bad_slide_props, cred_beat, creator_bio=BIO
    )
    assert not ok_copy

    # 3. Full Visuals.run with IMAGE_PROVIDER=none & ENABLE_PROGRAMMATIC_GRAPHICS=true NEVER promotes
    #    the credential beat into a programmatic_graphic slide (even when no B-roll is available).
    sc = good_script.model_copy(deep=True)
    sc.scenes[
        0
    ].narration = (
        "Cloud infrastructure capex jumped 50% across enterprise GPU clusters this quarter."
    )
    sc.scenes[1].narration = (
        "During my time at Northwind as a Data Engineer, I watched internal teams wrestle with "
        "these exact cloud compute margins. Managed endpoints price input tokens aggressively to "
        "lock workloads onto custom silicon."
    )
    sc.scenes[
        2
    ].narration = "Benchmark wall-clock latency versus cost per merged pull request. Subscribe and see you next time."
    vo = VoiceoverAsset(
        run_id="R0051",
        audio_path="assets/narration.mp3",
        duration_sec=60.0,
        sample_rate=22050,
        voice_id="Rachel",
        provider="elevenlabs",
        word_timings=[WordTiming(word="cloud", start=0.0, end=0.5)],
        scene_timings=[
            SceneTiming(scene_index=0, start=0.0, end=18.0),
            SceneTiming(scene_index=1, start=18.0, end=42.0),
            SceneTiming(scene_index=2, start=42.0, end=60.0),
        ],
        provenance=Provenance(produced_by="test", config_hash=s.config_hash),
    )

    planned = build_planned_beats(
        sc,
        vo,
        s,
        narration_windows_fn=lambda txt, n: [txt],
        cut_pace_fn=lambda _: 1.0,
        broll_enabled=False,
    )
    routed = route_visual_storyboard(planned, s)
    cred_planned = [b for b in routed if b.is_credential_beat]
    assert cred_planned, "Expected credential beat to be flagged"
    assert all(b.visual_type != "programmatic_graphic" for b in cred_planned)

    critic = StoryboardCritic(s, None)
    critic.audit_and_repair(routed, video_title="Cloud Margin Trap")
    assert all(b.visual_type != "programmatic_graphic" for b in routed if b.is_credential_beat)
    _, shot_issues = validate_storyboard_deterministic(routed, s)
    assert not any(
        "credential" in msg for msgs in shot_issues.values() for msg in msgs
    ), f"Unexpected credential issues: {shot_issues}"

    # Stub out Playwright Chromium video encode for non-credential graphic shots so unit test runs in <0.1s.
    from content_foundry.production.motion_graphics import TemplateRegistry

    monkeypatch.setattr(
        TemplateRegistry,
        "render_template",
        lambda self, tid, props, dur, out_path: out_path.write_bytes(b"fake-mp4"),
    )

    # Verify Visuals._build_storyboard fallback with image_provider=None never promotes credential beat to MP4 graphic.
    vis_pkg = Visuals(s, image_provider=None, broll_client=None, llm_provider=None).run(
        "R0051", sc, vo, run_root=tmp_path
    )
    sc1_shots = vis_pkg.scenes[1].shots
    assert sc1_shots
    # Shot 0 of scene 1 is the credential beat ("During my time at Northwind..."); it MUST NOT be programmatic_graphic.
    assert sc1_shots[0].visual_type != "programmatic_graphic"
    assert sc1_shots[0].template_id is None


def test_a_blank_bio_can_never_fail(good_script):
    assert credential_recital_report(good_script, "") == (True, "")


def test_threshold_sits_above_every_legitimate_use_with_headroom():
    """Locks the calibration: legitimate phrasings must stay well under the cap."""
    legit = "because I spent years as a Data Engineer at Northwind watching those dashboards"
    assert _longest_shared_run(BIO, legit) <= 3
    recital = "As a Senior Data Platform Engineer at Contoso, previously a Data Platform Engineer"
    assert _longest_shared_run(BIO, recital) >= 6
