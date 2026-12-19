"""VisualPackage artifact — thumbnail, per-scene visuals, captions (Ch. 11.4)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from .provenance import Provenance


class VisualShot(BaseModel):
    """One B-roll clip, programmatic motion graphic, or generated AI still covering a single beat."""

    path: str  # assets/scenes/scene_<n>_shot_<k>.{mp4|png}
    duration_sec: float
    source: str  # pexels | pixabay | stock | programmatic_graphic | google | card
    query: str  # the shot description used to find it
    prompt: str = ""  # for a GENERATED shot: the exact image prompt used (blank for stock clips)
    # 3-tier visual router & motion-graphics metadata (backward-compatible defaults for older runs).
    visual_type: Literal["programmatic_graphic", "broll", "ai_image"] = "ai_image"
    override_to_graphic: bool = False
    template_id: str | None = None
    template_props: dict[str, Any] | None = None
    shot_type: str = ""  # wide_environment | medium_human_action | tight_physical_detail
    visual_meta: dict[str, Any] | None = None  # {subject, setting, shot_type, dominant_objects}


class SceneVisual(BaseModel):
    scene_index: int
    kind: Literal["image", "broll"]
    path: str  # assets/scenes/scene_<n>_shot_0.{png|mp4}
    source: str  # google | pexels | pixabay | programmatic_graphic | card
    prompt_or_query: str
    on_screen_text: str | None = None  # caption / source citation to burn onto the frame
    sfx: str | None = None  # sound-effect keyword to mix at this scene's start
    duration_sec: float  # mirrors scene timing
    shots: list[VisualShot] = Field(default_factory=list)  # ordered beats (sub-clips) within scene


class VisualPackage(BaseModel):
    schema_version: str = "1.0"
    run_id: str
    stage: Literal["visuals"] = "visuals"
    thumbnail_path: str  # assets/thumbnail.png
    thumbnail_text: str
    captions_path: str  # assets/captions.srt
    scenes: list[SceneVisual] = Field(default_factory=list)
    visual_style: str
    provenance: Provenance
