"""Map approved scenes to timed media segments for the renderer (Ch. 12.3)."""

from __future__ import annotations

from dataclasses import dataclass

from ..models import VisualPackage, VoiceoverAsset
from .motion import NONE, pick_motion

_STILL_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp")


@dataclass(frozen=True)
class RenderSegment:
    index: int
    start: float
    end: float
    duration: float
    visual_path: str
    visual_kind: str  # image | broll | card
    on_screen_text: str | None = None
    sfx: str | None = None
    clips: tuple[tuple[str, float], ...] = ()  # ordered (path, seconds) beats; empty => single clip
    # Camera move per entry in ``clips``. Stills get one so they don't sit frozen between moving
    # B-roll; real footage already moves, so it is always "none" there.
    motions: tuple[str, ...] = ()
    # Marks programmatic motion-graphic beats so FfmpegBackend skips the 4% stock-clip reframe crop.
    is_graphic: tuple[bool, ...] = ()


def _shot_durations(shots, word_starts: list[float], start: float, end: float) -> list[float]:
    """Seconds per shot, locked to each shot's planned beat duration or spoken word boundary.

    Two regimes exist:
      1. Beat-planned ``shots`` (from ``visual_router.build_planned_beats``) already carry unequal
         ``duration_sec`` aligned to each beat's exact sentence/clause window (with shot 0 owning
         the scene's leading SFX/lead-in silence). Re-slicing those equally by ``1/N`` word count
         destroys sub-splits and unequal sentence beats by 5-8s. Instead, keep shot 0's leading
         silence ``lead = word_starts[0] - start`` exact and scale the spoken portions to
         ``(end - start) - lead`` (exact 1:1 when the voiceover is unchanged, and drift-free if the
         scene was selectively re-voiced).
      2. Uniform ``shots`` (legacy assets or uniform fixtures where all ``duration_sec`` are equal)
         cut on ``word_starts[round(j * len(word_starts) / len(shots))]`` so shot 0 absorbs the
         reserved silence and every cut lands on its spoken word.

    Falls back to proportional scaling when ``word_starts`` are absent or degenerate.
    """
    span = max(0.0, end - start)
    weights = [max(float(getattr(s, "duration_sec", 0.0) or 0.0), 0.0) for s in shots]
    total = sum(weights)
    proportional = (
        [span * w / total for w in weights]
        if total > 0.0
        else [span / max(len(shots), 1)] * len(shots)
    )
    if not span or not shots:
        return proportional

    has_distinct_weights = total > 0.0 and len(weights) > 1 and (max(weights) - min(weights)) > 1e-3
    if has_distinct_weights:
        if word_starts:
            lead = max(0.0, float(word_starts[0]) - start)
            if 0.0 < lead < span - 0.05 * len(shots) and weights[0] > lead + 0.05:
                speech_w = [weights[0] - lead, *weights[1:]]
                speech_tot = sum(speech_w) or 1.0
                speech_span = span - lead
                durations = [lead + speech_span * speech_w[0] / speech_tot] + [
                    speech_span * w / speech_tot for w in speech_w[1:]
                ]
                if all(d > 0.05 for d in durations):
                    return durations
        return proportional

    if len(word_starts) < len(shots):
        return proportional
    per = len(word_starts) / len(shots)
    # Each shot begins on its first word; the first begins at the scene edge, covering the silence.
    edges = [start] + [word_starts[round(j * per)] for j in range(1, len(shots))] + [end]
    durations = [max(0.0, edges[j + 1] - edges[j]) for j in range(len(shots))]
    # A pathological timing set (out of order, or all in one instant) must never produce a zero-length
    # or negative beat — that would drop a shot from the render entirely.
    return durations if all(d > 0.05 for d in durations) else proportional


def build_timeline(
    voiceover: VoiceoverAsset, visuals: VisualPackage, *, motion_enabled: bool = True
) -> list[RenderSegment]:
    """Lock visuals to audio: each scene's duration comes from ``VoiceoverAsset.scene_timings``."""
    by_scene = {sv.scene_index: sv for sv in visuals.scenes}
    segments: list[RenderSegment] = []
    previous_motion = ""
    for timing in sorted(voiceover.scene_timings, key=lambda s: s.scene_index):
        visual = by_scene.get(timing.scene_index)
        scene_dur = max(0.0, timing.end - timing.start)
        clips: tuple[tuple[str, float], ...] = ()
        motions: tuple[str, ...] = ()
        is_graphic: tuple[bool, ...] = ()
        if visual and visual.shots:
            spoken = [
                w.start for w in voiceover.word_timings if timing.start <= w.start < timing.end
            ]
            durations = _shot_durations(visual.shots, spoken, timing.start, timing.end)
            clips = tuple((s.path, dur) for s, dur in zip(visual.shots, durations, strict=True))
            picked: list[str] = []
            graphic_flags: list[bool] = []
            for i, shot in enumerate(visual.shots):
                prog = (
                    getattr(shot, "visual_type", "") == "programmatic_graphic"
                    or getattr(shot, "source", "") == "programmatic_graphic"
                )
                graphic_flags.append(prog)
                still = shot.path.lower().endswith(_STILL_SUFFIXES)
                if prog or not (motion_enabled and still):
                    picked.append(NONE)
                    continue
                # The prompt states the camera the image was composed for, so the move can match it.
                move = pick_motion(
                    shot.prompt or shot.query or "", index=i, previous=previous_motion
                )
                picked.append(move)
                previous_motion = move
            motions = tuple(picked)
            is_graphic = tuple(graphic_flags)
        segments.append(
            RenderSegment(
                index=timing.scene_index,
                start=timing.start,
                end=timing.end,
                duration=scene_dur,
                visual_path=visual.path if visual else "",
                visual_kind=visual.kind if visual else "card",
                on_screen_text=visual.on_screen_text if visual else None,
                sfx=visual.sfx if visual else None,
                clips=clips,
                motions=motions,
                is_graphic=is_graphic,
            )
        )
    return segments
