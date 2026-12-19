## 11. Agent 5 — Visuals & Thumbnail

### 11.1 Purpose
Produce every visual the renderer needs: a click-worthy **thumbnail**, one **visual per scene** (AI-generated image or stock B-roll), and a **time-synced captions** track. Visuals are chosen to reinforce the specific data points, not generic stock fluff.

> **3-Tier Visual Router, 7 Dark-Mode Animated Templates & Pre-Render `StoryboardCritic` (`ENABLE_PROGRAMMATIC_GRAPHICS=true`, default on).**
> Every narrative-aligned beat (capped at `MAX_TEMPLATE_DURATION_SEC=8.0s`) is deterministically routed across three tiers (`production/visual_router.py`):
> 1. **`programmatic_graphic` (`production/motion_graphics.py`):** 1080p30 animated HTML/CSS/SVG dark-mode templates rendered via Playwright Headless Chromium → FFmpeg (`yuv420p` TV range): `big_stat_card`, `evidence_card` (strictly gated to verified sources/quotes), `split_comparison` (explicit `left_polarity`/`right_polarity`), `rubric_checklist` (free-form domain tags + `discussion_prompt` bound to the exact Comment Friction question beat), `animated_chart`, `architecture_flow`, and `code_ide_mockup`. Covers `0:00–0:08` silent feed previews, `0:00–0:30` opening beats (without adjacent family ping-pong), concrete data/code/flow overrides, and `45–60s` periodic anchors. `source` badges are strictly optional (`null` allowed) and verified against brief citations.
> 2. **`broll` (`providers/broll.py`):** literal stock clips clearing `BROLL_RELEVANCE_THRESHOLD` (`0.78`), spoken-moment overlap, and `has_broll_cliche` (`CLICHE_BANLIST` + `BROLL_STYLE_BANLIST` blocking neon tunnels, stock candlesticks, cyberpunk/matrix tropes).
> 3. **`ai_image` (`agents/scene_image_director.py` + `agents/storyboard_critic.py`):** dual-channel anti-collapse editorial photography (`<prev2..post2>` script window + rolling `visual_history` + camera rotation `wide_environment → medium_human_action → tight_physical_detail` + video-wide `MAX_SETTING_ARCHETYPE_REPEATS=2` + `MIN_HUMAN_PRESENCE_RATIO=0.35` + zero floating or physical printed/embossed/engraved text). Audited and selectively repaired by `StoryboardCritic` *before* paid image API calls; if `IMAGE_PROVIDER=none` or an image API paywalls, slots cascade to real B-roll or Playwright motion graphics (never static slides).

> **Camera motion on stills (`IMAGE_MOTION`, default `auto`).** A generated still sitting frozen between
> moving clips reads as a broken video, so each one gets a slow move matched to its own composition —
> the director's prompt already states the camera it composed for (macro, flat-lay, corridor), so the
> move is chosen deterministically from that text with no vision model. Real stock footage and animated
> Playwright motion graphics (`source == "programmatic_graphic"`) are never given synthetic `zoompan`.

### 11.2 Inputs / outputs
- **Input:** approved `Script` + `VoiceoverAsset` (for caption timing).
- **Output:** `VisualPackage` artifact → `output/runs/<run_id>/visuals.json`, plus `assets/thumbnail.png`, `assets/scenes/scene_<n>_shot_<k>.{png|mp4}`, `assets/captions.srt`.

### 11.3 Processing flow
```mermaid
flowchart TD
    A[Build narrative-aligned beats] --> B[3-Tier Visual Router]
    B -->|programmatic_graphic| C[Playwright 1080p30 animated HTML/CSS/SVG -> MP4]
    B -->|broll| D[Pexels + Pixabay verified stock clip]
    B -->|ai_image| E[Dual-Channel SceneImageDirector + StoryboardCritic -> GoogleImage]
    C --> F[Assemble SceneVisuals + captions.srt]
    D --> F
    E --> F
    F --> G[Compose thumbnail via ThumbnailDirector + GoogleImage (or Pillow fallback card)]
    G --> H[Persist VisualPackage + provenance]
```
- **Moment-matched B-roll:** `b_roll_keywords` (upgraded across the whole script by `BrollDirector` when `BROLL_DIRECTOR_ENABLED=true`) drives per-beat stock searches across **Pexels + Pixabay** (`MultiBrollClient`), chosen by a **run-seeded picker** that biases toward the top-ranked relevant result, rejects `has_broll_cliche` matches, de-dups, never repeats a clip back-to-back, and caps reuse at 2/video.
- **Captions:** generated directly from `word_timings`, grouped into ≤ 7-word cues; written as `captions.srt` (style applied at render time).
- **Thumbnail.** The image ships **exactly as generated**: text is drawn only on the Pillow *fallback* card when no `ImageProvider` is configured. Sized to `effective_thumbnail_size` (vertical 9:16 for a Short via `SHORTS_THUMBNAIL_SIZE`, else `THUMBNAIL_SIZE`).
  - The prompt is written by the **Thumbnail Director (Agent 5.6, `THUMBNAIL_DIRECTOR_ENABLED`)**, driven by worked EXAMPLES rather than a rulebook. It receives the video's `description`, its spoken `hook` as the **only permitted source of figures**, and `Script.thumbnail_text` as an **offered** headline.
  - **Career-rank words are stripped in code** (`strip_career_rank`) on both the director path and the saved/explicit-prompt path — quoted spans are masked first, so a drawn label reading `"Senior Signal"` survives untouched.
  - The draft is polished for up to `THUMBNAIL_REFINE_TURNS` rounds of **surgical find/replace edits** (never a rewrite) and saved to editable `assets/thumbnail_prompt.txt` (`content-foundry thumbnail` reuses it unless `--reset` is passed).

### 11.4 `VisualPackage` schema (Pydantic)
```python
class VisualShot(BaseModel):       # one beat clip/still within a scene
    path: str                  # assets/scenes/scene_<n>_shot_<k>.{mp4|png}
    duration_sec: float
    source: str                # programmatic_graphic|pexels|pixabay|google|card
    query: str                 # prompt or stock search query
    motion: str | None = None
    template_id: str | None = None
    props: dict[str, Any] | None = None
    visual_meta: dict[str, Any] | None = None

class SceneVisual(BaseModel):
    scene_index: int
    kind: Literal["image", "broll"]
    path: str
    source: str                # programmatic_graphic|pexels|pixabay|google|card
    prompt_or_query: str
    on_screen_text: str | None # caption / source citation burned on the frame
    sfx: str | None            # sound-effect keyword mixed at this scene's start
    duration_sec: float        # mirrors scene timing
    shots: list[VisualShot]    # ordered per-beat clips/stills

class VisualPackage(BaseModel):
    schema_version: str = "1.0"
    run_id: str
    stage: Literal["visuals"] = "visuals"
    thumbnail_path: str        # assets/thumbnail.png
    thumbnail_text: str
    captions_path: str         # assets/captions.srt
    scenes: list[SceneVisual]
    visual_style: str
    provenance: Provenance
```

### 11.5 Provider abstraction
- **`ImageProvider`** → `GoogleImage` (best-first model chain, isolated `GOOGLE_IMAGE_API_KEY`), or `None` (`IMAGE_PROVIDER=none`).
- **B-roll** → `broll.py`: `PexelsBrollClient` (`PEXELS_API_KEY`) + `PixabayBrollClient` (`PIXABAY_API_KEY`) aggregated by `MultiBrollClient`; `NullBrollClient` when no key is set.
- **Max-savings option:** `IMAGE_PROVIDER=none` skips paid image generation completely — every beat uses verified Pexels/Pixabay B-roll or an animated 1080p30 Playwright motion graphic (`ENABLE_PROGRAMMATIC_GRAPHICS=true`), or clean Pillow cards when headless Chromium is disabled.

### 11.6 Resumability hooks
- Each asset is an independent file; the operator can replace a single `scene_<n>.png` or the thumbnail and resume at the renderer.
- `visuals.json` is editable (e.g., swap a scene from `broll` to `image`); re-running only regenerates missing/changed assets.

### 11.7 Failure modes
| Failure | Handling |
|---------|----------|
| Image gen refusal / error | Retry with simplified prompt; then fall back to a neutral B-roll or solid-color card |
| No Pexels match | Fall back to generated image |
| Caption timing gaps | Clamp to scene bounds; never overlap cues |
| Thumbnail text overflow | Auto-shrink font / wrap to fit safe area |

---

---
[← Index](README.md) · [← Prev](10-agent-4-voiceover-tts.md) · [Next →](12-agent-6-video-renderer.md)
