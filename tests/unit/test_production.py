"""Unit: captions (.srt) + render timeline (Ch. 11.3, 12.3)."""

from __future__ import annotations

from content_foundry.models import (
    Provenance,
    SceneTiming,
    SceneVisual,
    VisualPackage,
    VisualShot,
    VoiceoverAsset,
    WordTiming,
)
from content_foundry.production.captions import build_srt, citation_label
from content_foundry.production.timeline import build_timeline


def test_build_srt_groups_and_formats():
    words = [WordTiming(word=f"w{i}", start=float(i), end=float(i) + 0.5) for i in range(9)]
    srt = build_srt(words, max_words=7)
    assert "1\n00:00:00,000 --> " in srt
    # 9 words / 7 per cue => 2 cues
    assert "2\n" in srt


def test_citation_label_shows_domain_without_tld_or_prefix():
    assert citation_label("Junior postings -31% · Source: msoe.edu") == "msoe"
    assert citation_label("Median $112k · Source: www.bls.gov") == "bls"
    assert citation_label("Layoffs up · Source: nytimes.com") == "nytimes"
    # A named source (no dotted domain) is shown as-is; a callout with no source yields nothing.
    assert citation_label("Postings fell · Source: Adzuna") == "Adzuna"
    assert (
        citation_label("Bureau data · Source: Bureau of Labor Statistics")
        == "Bureau of Labor Statistics"
    )
    assert citation_label("No source here") == ""


def test_build_timeline_locks_to_scene_timings():
    vo = VoiceoverAsset(
        run_id="r",
        audio_path="assets/narration.mp3",
        duration_sec=6.0,
        sample_rate=16000,
        voice_id="v",
        provider="fake",
        word_timings=[],
        scene_timings=[
            SceneTiming(scene_index=0, start=0.0, end=3.0),
            SceneTiming(scene_index=1, start=3.0, end=6.0),
        ],
        provenance=Provenance(produced_by="voiceover"),
    )
    visuals = VisualPackage(
        run_id="r",
        thumbnail_path="assets/thumbnail.png",
        thumbnail_text="t",
        captions_path="assets/captions.srt",
        visual_style="clean",
        scenes=[
            SceneVisual(
                scene_index=0,
                kind="image",
                path="assets/scenes/scene_0.png",
                source="card",
                prompt_or_query="p",
                duration_sec=3.0,
            ),
            SceneVisual(
                scene_index=1,
                kind="broll",
                path="assets/scenes/scene_1.mp4",
                source="pexels",
                prompt_or_query="q",
                duration_sec=3.0,
            ),
        ],
        provenance=Provenance(produced_by="visuals"),
    )
    timeline = build_timeline(vo, visuals)
    assert [s.index for s in timeline] == [0, 1]
    assert timeline[0].duration == 3.0
    assert timeline[1].visual_kind == "broll"


def test_build_timeline_carries_and_rescales_beat_clips():
    vo = VoiceoverAsset(
        run_id="r",
        audio_path="assets/narration.mp3",
        duration_sec=6.0,
        sample_rate=16000,
        voice_id="v",
        provider="fake",
        word_timings=[],
        scene_timings=[SceneTiming(scene_index=0, start=0.0, end=6.0)],
        provenance=Provenance(produced_by="voiceover"),
    )
    visuals = VisualPackage(
        run_id="r",
        thumbnail_path="assets/thumbnail.png",
        thumbnail_text="t",
        captions_path="assets/captions.srt",
        visual_style="clean",
        scenes=[
            SceneVisual(
                scene_index=0,
                kind="broll",
                path="assets/scenes/scene_0_shot_0.mp4",
                source="pexels",
                prompt_or_query="q",
                duration_sec=6.0,
                shots=[
                    VisualShot(
                        path="assets/scenes/scene_0_shot_0.mp4",
                        duration_sec=1.0,
                        source="pexels",
                        query="a",
                    ),
                    VisualShot(
                        path="assets/scenes/scene_0_shot_1.mp4",
                        duration_sec=1.0,
                        source="pixabay",
                        query="b",
                    ),
                ],
            )
        ],
        provenance=Provenance(produced_by="visuals"),
    )
    seg = build_timeline(vo, visuals)[0]
    assert [p for p, _ in seg.clips] == [
        "assets/scenes/scene_0_shot_0.mp4",
        "assets/scenes/scene_0_shot_1.mp4",
    ]
    # shots were 1.0 + 1.0; rescaled to fill the 6s scene -> 3.0 each (stays audio-locked)
    assert [round(d, 3) for _, d in seg.clips] == [3.0, 3.0]


def test_shots_cut_where_their_words_are_spoken_not_on_an_even_split():
    """A scene's span opens with the silence the voiceover reserves for the sound effect. Splitting
    the span evenly hands a slice of that silence to every shot, so each image lands ahead of the
    words it illustrates — measured at a full second early on the first shot of every scene. Cutting
    on the real word timestamps fixes it; the first shot keeps the silence so a picture is up from
    frame one."""
    # 1s of reserved silence, then 8 evenly spoken words.
    words = [WordTiming(word=f"w{i}", start=1.0 + i * 0.5, end=1.4 + i * 0.5) for i in range(8)]
    vo = VoiceoverAsset(
        run_id="r",
        audio_path="assets/narration.mp3",
        duration_sec=5.0,
        sample_rate=16000,
        voice_id="v",
        provider="fake",
        word_timings=words,
        scene_timings=[SceneTiming(scene_index=0, start=0.0, end=5.0)],
        provenance=Provenance(produced_by="voiceover"),
    )
    shots = [
        VisualShot(
            path=f"assets/scenes/scene_0_shot_{i}.mp4", duration_sec=1.0, source="s", query="q"
        )
        for i in range(2)
    ]
    visuals = VisualPackage(
        run_id="r",
        thumbnail_path="assets/thumbnail.png",
        thumbnail_text="t",
        captions_path="assets/captions.srt",
        visual_style="clean",
        scenes=[
            SceneVisual(
                scene_index=0,
                kind="broll",
                path=shots[0].path,
                source="s",
                prompt_or_query="q",
                duration_sec=5.0,
                shots=shots,
            )
        ],
        provenance=Provenance(produced_by="visuals"),
    )
    seg = build_timeline(vo, visuals)[0]
    # The second shot illustrates words 4-7, the first of which is spoken at 3.0s.
    assert [round(d, 3) for _, d in seg.clips] == [3.0, 2.0]
    # An even split would have swapped it to the wrong side of the line.
    assert seg.clips[0][1] != seg.duration / 2
    # Whatever the cut, the shots still fill the audio-locked scene exactly.
    assert round(sum(d for _, d in seg.clips), 6) == round(seg.duration, 6)


def test_shot_cuts_fall_back_to_an_even_split_without_usable_word_timings():
    """Not every voice provider returns word timings, and a scene can be pure sound effect. Neither
    may produce a zero-length beat, which would drop the shot from the render entirely."""
    vo = VoiceoverAsset(
        run_id="r",
        audio_path="assets/narration.mp3",
        duration_sec=4.0,
        sample_rate=16000,
        voice_id="v",
        provider="fake",
        word_timings=[WordTiming(word="only", start=0.5, end=0.9)],
        scene_timings=[SceneTiming(scene_index=0, start=0.0, end=4.0)],
        provenance=Provenance(produced_by="voiceover"),
    )
    shots = [
        VisualShot(
            path=f"assets/scenes/scene_0_shot_{i}.mp4", duration_sec=1.0, source="s", query="q"
        )
        for i in range(4)
    ]
    visuals = VisualPackage(
        run_id="r",
        thumbnail_path="assets/thumbnail.png",
        thumbnail_text="t",
        captions_path="assets/captions.srt",
        visual_style="clean",
        scenes=[
            SceneVisual(
                scene_index=0,
                kind="broll",
                path=shots[0].path,
                source="s",
                prompt_or_query="q",
                duration_sec=4.0,
                shots=shots,
            )
        ],
        provenance=Provenance(produced_by="visuals"),
    )
    seg = build_timeline(vo, visuals)[0]
    assert [round(d, 3) for _, d in seg.clips] == [1.0, 1.0, 1.0, 1.0]


def test_timeline_moves_stills_but_never_touches_real_footage():
    """A still between moving clips reads as a stall, so it gets a slow camera move. Stock footage
    already moves — adding a move there would double up and look wrong."""
    from content_foundry.production.motion import NONE

    vo = VoiceoverAsset(
        run_id="r",
        audio_path="assets/narration.mp3",
        duration_sec=6.0,
        sample_rate=16000,
        voice_id="v",
        provider="fake",
        word_timings=[],
        scene_timings=[SceneTiming(scene_index=0, start=0.0, end=6.0)],
        provenance=Provenance(produced_by="voiceover"),
    )
    visuals = VisualPackage(
        run_id="r",
        thumbnail_path="assets/thumbnail.png",
        thumbnail_text="t",
        captions_path="assets/captions.srt",
        visual_style="clean",
        scenes=[
            SceneVisual(
                scene_index=0,
                kind="broll",
                path="assets/scenes/scene_0_shot_0.mp4",
                source="pexels",
                prompt_or_query="q",
                duration_sec=6.0,
                shots=[
                    VisualShot(
                        path="assets/scenes/scene_0_shot_0.mp4",
                        duration_sec=1.0,
                        source="pexels",
                        query="a",
                    ),
                    VisualShot(
                        path="assets/scenes/scene_0_shot_1.png",
                        duration_sec=1.0,
                        source="google",
                        query="b",
                        prompt="An extreme macro shot of a fibre panel, razor-thin depth",
                    ),
                ],
            )
        ],
        provenance=Provenance(produced_by="visuals"),
    )
    seg = build_timeline(vo, visuals)[0]
    assert len(seg.motions) == len(seg.clips)
    assert seg.motions[0] == NONE, "a real clip must never be given a camera move"
    assert seg.motions[1] != NONE, "the still must move so it doesn't freeze between clips"

    # And the whole feature switches off cleanly.
    off = build_timeline(vo, visuals, motion_enabled=False)[0]
    assert set(off.motions) == {NONE}


def test_build_timeline_preserves_beat_weighted_shot_durations_and_leading_silence():
    """Beat-planned shots carry distinct durations (e.g. a sub-split opening pair 4.4s + 4.4s
    followed by 7.8s beats). build_timeline must NOT discard those weights for an equal 1/N split,
    and must keep Shot 0's reserved leading silence exact even after a minor scene re-voice."""
    words = [WordTiming(word=f"w{i}", start=1.0 + i * 0.5, end=1.4 + i * 0.5) for i in range(30)]
    vo = VoiceoverAsset(
        run_id="r",
        audio_path="assets/narration.mp3",
        duration_sec=16.0,
        sample_rate=22050,
        voice_id="v",
        provider="indextts",
        word_timings=words,
        scene_timings=[SceneTiming(scene_index=0, start=0.0, end=16.0)],
        provenance=Provenance(produced_by="voiceover"),
    )
    shots = [
        VisualShot(
            path="assets/scenes/scene_0_shot_0.mp4",
            duration_sec=4.0,
            source="programmatic_graphic",
            query="q0",
            visual_type="programmatic_graphic",
            template_id="big_stat_card",
        ),
        VisualShot(
            path="assets/scenes/scene_0_shot_1.mp4",
            duration_sec=4.0,
            source="programmatic_graphic",
            query="q1",
            visual_type="programmatic_graphic",
            template_id="split_comparison",
        ),
        VisualShot(
            path="assets/scenes/scene_0_shot_2.png",
            duration_sec=8.0,
            source="google",
            query="q2",
            visual_type="ai_image",
        ),
    ]
    visuals = VisualPackage(
        run_id="r",
        thumbnail_path="assets/thumbnail.png",
        thumbnail_text="t",
        captions_path="assets/captions.srt",
        visual_style="clean",
        scenes=[
            SceneVisual(
                scene_index=0,
                kind="broll",
                path=shots[0].path,
                source="programmatic_graphic",
                prompt_or_query="q",
                duration_sec=16.0,
                shots=shots,
            )
        ],
        provenance=Provenance(produced_by="visuals"),
    )
    seg = build_timeline(vo, visuals)[0]
    assert [round(d, 3) for _, d in seg.clips] == [4.0, 4.0, 8.0]

    # Selective re-voice adds +1.5s of speech while keeping the 1.0s leading silence intact:
    # spoken weights [3.0, 4.0, 8.0] = 15.0s scale by 16.5/15.0 = 1.1x -> [1.0+3.3, 4.4, 8.8].
    vo_revoiced = vo.model_copy(
        update={
            "duration_sec": 17.5,
            "scene_timings": [SceneTiming(scene_index=0, start=0.0, end=17.5)],
        }
    )
    seg_revoiced = build_timeline(vo_revoiced, visuals)[0]
    assert [round(d, 3) for _, d in seg_revoiced.clips] == [4.3, 4.4, 8.8]


def test_window_audio_spans_locks_unequal_sentences_to_word_boundaries():
    from content_foundry.production.visual_router import (
        _pick_comment_friction_shot_index,
        window_audio_spans,
    )

    # 3 windows of 4 words, 2 words, and 10 words over 16 words starting after a 1.0s SFX gap.
    starts = [1.0 + i * 0.5 for i in range(16)]
    windows = [
        "One two three four.",
        "Short win.",
        "Ten words here to finish out the entire spoken scene.",
    ]
    spans = window_audio_spans(windows, starts, 0.0, 9.0)
    assert spans == [(0.0, 3.0), (3.0, 4.0), (4.0, 9.0)]

    # Audience question setup ("raises an aggressive question ... watching right now") wins over
    # an earlier declarative sentence that merely shares a topic word.
    cf_wins = [
        "When a company offers unsweetened severance, top engineers take the bonus.",
        "But that raises an aggressive question for every engineer watching right now.",
    ]
    assert _pick_comment_friction_shot_index(cf_wins, "Would you take unsweetened buyout?") == 1


def test_sentence_aligned_windows_splits_longest_clause_instead_of_tearing_all_sentences():
    from content_foundry.agents.visuals import narration_windows
    from content_foundry.production.visual_router import sentence_aligned_windows

    narration = (
        "Short opening claim here. "
        "Microsoft rolled out its Voluntary Exit Offer across the US, India, the UK, and Canada for roughly 60,000 eligible staff. "
        "Final punchy takeaway."
    )
    # 3 sentences asked for 4 windows: sentences 0 and 2 must remain completely intact while only
    # the long middle sentence splits cleanly at a comma boundary.
    wins = sentence_aligned_windows(narration, 4, narration_windows)
    assert len(wins) == 4
    assert wins[0] == "Short opening claim here."
    assert wins[-1] == "Final punchy takeaway."
    assert " ".join(wins).split() == narration.split()
