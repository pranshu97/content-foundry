"""Agent 5 — Visuals & Thumbnail. Deterministic prompts + captions + thumbnail (Ch. 11)."""

from __future__ import annotations

import contextlib
import json
import re
import time
from io import BytesIO
from pathlib import Path
from typing import Any

from ..logging import get_logger
from ..models import Provenance, SceneVisual, Script, VisualPackage, VisualShot, VoiceoverAsset
from ..production.captions import write_srt
from ..providers.broll import _STOCK_FILLER

_THUMB_REL = "assets/thumbnail.png"
_CAPTIONS_REL = "assets/captions.srt"
_THUMB_PROMPT_REL = (
    "assets/thumbnail_prompt.txt"  # the editable image prompt used for the thumbnail
)
# A stock clip download is retried before the beat is given up on: a CDN 522/timeout is transient,
# and retrying is free where the fallback (a generated image) costs a paid call.
_CLIP_ATTEMPTS = 3
_CLIP_RETRY_BACKOFF_SEC = 1.5
_MIN_SHOT_SEC = 2.0  # each B-roll beat runs at least this long, to avoid choppiness
# More, shorter beats per scene: slicing a long scene into up to 8 clips (not a few long ones) stops
# any single clip lingering or being slowed to fill the gap — more distinct footage, less stretching.
_MAX_SHOTS_PER_SCENE = 20

# Editor 'cut' hint -> multiplier on the min seconds-per-shot: faster cutting packs MORE, shorter
# shots into a scene; holding uses fewer, longer ones — so the render follows the script's pacing.
_CUT_PACE = {
    "fast": 0.6,
    "quick": 0.6,
    "rapid": 0.55,
    "snappy": 0.6,
    "hard": 0.7,
    "energetic": 0.65,
    "hold": 1.8,
    "slow": 1.6,
    "linger": 1.9,
    "static": 2.0,
    "calm": 1.5,
}


def is_chroma_key_rgb24(raw_rgb: bytes, *, threshold: float = 0.25) -> bool:
    """True when >= ``threshold`` of RGB24 pixels are saturated chroma-key green (`#00FF00`) or blue (`#0000FF`)."""
    n_pixels = len(raw_rgb) // 3
    if n_pixels <= 0:
        return False
    keyed = 0
    for idx in range(0, n_pixels * 3, 3):
        r, g, b = raw_rgb[idx], raw_rgb[idx + 1], raw_rgb[idx + 2]
        if (g > 170 and (g - max(r, b)) > 80) or (b > 180 and (b - max(r, g)) > 95 and r < 45):
            keyed += 1
    return (keyed / n_pixels) >= threshold


def _is_chroma_key_mp4(data: bytes, ffmpeg_path: str = "ffmpeg") -> bool:  # pragma: no cover
    """Probe one downscaled frame of a real MP4 byte buffer to block unkeyed green-screen stock clips."""
    if not data or len(data) < 512 or data[4:8] != b"ftyp":
        return False
    import subprocess
    import tempfile

    from ..providers.render_backend import resolve_ffmpeg

    try:
        ff = resolve_ffmpeg(ffmpeg_path)
    except Exception:
        return False
    if not ff:
        return False
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as tf:
            tf.write(data)
            tmp_path = Path(tf.name)
        for seek in ("1.0", "0.1"):
            proc = subprocess.run(
                [
                    ff,
                    "-v",
                    "error",
                    "-ss",
                    seek,
                    "-i",
                    str(tmp_path),
                    "-frames:v",
                    "1",
                    "-vf",
                    "scale=64:36",
                    "-f",
                    "rawvideo",
                    "-pix_fmt",
                    "rgb24",
                    "-",
                ],
                capture_output=True,
                timeout=8,
                check=False,
            )
            if proc.returncode == 0 and len(proc.stdout) >= 300:
                return is_chroma_key_rgb24(proc.stdout)
    except Exception:
        return False
    finally:
        if tmp_path is not None:
            with contextlib.suppress(OSError):
                tmp_path.unlink(missing_ok=True)
    return False


def _cut_pace(cut: str | None) -> float:
    """Map a scene's 'cut' hint to a min-shot-seconds multiplier (fast => more shots, hold => fewer).
    Unknown/empty => 1.0 (neutral)."""
    key = (cut or "").strip().lower()
    for word, pace in _CUT_PACE.items():
        if word in key:
            return pace
    return 1.0


def build_image_prompt(
    b_roll_keywords: list[str], on_screen_text: str | None, visual_style: str
) -> str:
    """Deterministic per-scene image prompt (Ch. 11.5) — a pure function of its inputs (no LLM)."""
    keywords = ", ".join(b_roll_keywords)
    return (
        f"{visual_style}; cinematic editorial photograph of {keywords}; dramatic directional "
        "lighting, shallow depth of field, rich saturated color grade, sharp detail, professional "
        f"composition with clean negative space; subtle on-screen text '{on_screen_text or ''}'; "
        "no logos, no watermark, no real people"
    )


def _cap_words(text: str, max_words: int) -> str:
    """Keep at most ``max_words`` words so the thumbnail overlay stays scannable at a glance."""
    words = (text or "").split()
    return " ".join(words[:max_words]) if len(words) > max_words else (text or "").strip()


def _fallback_thumb_text(title: str) -> str:
    """A short punchy thumbnail line when the writer supplied none: drop parentheticals + weak
    lead-ins and keep the first few strong words (a whole long title overlaid on a thumbnail is
    unreadable)."""
    text = re.sub(r"\s*\([^)]*\)", "", title or "").strip()
    text = re.sub(r"^(how to|how|why|what|the|a|an)\s+", "", text, flags=re.IGNORECASE).strip()
    words = text.split()
    return " ".join(words[:6]) if words else (title or "").strip()


def _thumbnail_prompt(concept: str) -> str:
    """Turn the script's thumbnail concept into a punchy, high-CTR YouTube-thumbnail image prompt."""
    concept = (concept or "a shocked person reacting to a glowing screen").strip().rstrip(".")
    return (
        f"A real, professional DSLR PHOTOGRAPH used as a high-CTR YouTube thumbnail, 16:9, about: "
        f"{concept}. Stage it in a REAL, topic-relevant setting with concrete props (for a tech-career "
        "video: a modern open-plan tech office, cubicles with coworkers on laptops, a whiteboard of "
        "algorithm diagrams, dual monitors of code, a campus lobby, an interview desk, or a handshake) "
        "so the subject is obvious at a glance. Put ONE main person in the foreground FACING the camera "
        "with ONE huge, instantly-readable emotion; their face is clearly visible, sharp, unobstructed, "
        "well-lit and the largest face in frame (close-up, waist-up, standing, or a medium shot all "
        "work). Set it in a BRIGHT, well-lit or DAYLIT space (big windows / bright office light) and "
        "light the face clean, bright and NEUTRAL — no colored gels, neon, or split light on the face; "
        "use vivid ACCENT colors for pop but AVOID a dark neon-night look. The hero in sharp "
        "focus, the setting in slightly softer focus (shallow depth of field) so it reads without "
        "clutter. Shot on a 50mm f/1.8 lens, natural realistic skin, true photographic detail — a REAL "
        "photo, NOT a 3D render, NOT CGI, NOT digital art, no plastic or over-smoothed skin. A clean, "
        "natural, symmetric face with normal undistorted features — exactly one pair of eyebrows and "
        "two eyes, no doubled/warped/extra facial features. Bright, not "
        "dark or muddy. Leave a calmer area for a large title overlay. Absolutely no text, letters, "
        "numbers, watermark, logos, UI, or real/famous people."
    )


def ensure_upload_safe_thumbnail(path: Path, *, max_bytes: int = 1_900_000) -> bool:
    """Make ``path`` safe for YouTube's ``thumbnails.set`` (a HARD 2 MB limit on custom thumbnails):
    if it's over ``max_bytes``, re-save it optimized and downscale in steps until it fits. Used for
    BOTH the pipeline's own render AND a MANUALLY-swapped thumbnail at publish time (a hand-replaced
    high-res image is the usual reason a custom thumbnail silently fails to upload). Best-effort and in
    place; returns True when it shrank the file, False otherwise. Never raises."""
    try:
        if not path.exists() or path.stat().st_size <= max_bytes:
            return False
        from PIL import Image

        img = Image.open(path)
        img.load()
        if img.mode not in ("RGB", "RGBA"):
            img = img.convert("RGB")
        img.save(path, format="PNG", optimize=True)
        w, h = img.size
        while path.stat().st_size > max_bytes and min(w, h) > 320:
            w, h = int(w * 0.85), int(h * 0.85)
            img = img.resize((w, h), Image.LANCZOS)
            img.save(path, format="PNG", optimize=True)
        return True
    except Exception:  # best-effort: an oversize thumb must never crash render or publish
        return False


def _broll_source(url: str) -> str:
    """Label a clip by the stock library its URL came from (metadata only)."""
    u = (url or "").lower()
    if "pixabay" in u:
        return "pixabay"
    if "pexels" in u:
        return "pexels"
    if "coverr" in u:
        return "coverr"
    return "stock"


# Stock-video engines match short keyword queries far better than long sentences, so trim each beat
# to its salient words before searching (the full description is kept on the shot for provenance).
_QUERY_STOPWORDS = frozenset(
    {
        # articles / conjunctions / prepositions
        "a",
        "an",
        "the",
        "of",
        "and",
        "or",
        "with",
        "at",
        "in",
        "on",
        "to",
        "for",
        "as",
        "by",
        "across",
        "over",
        "into",
        "from",
        "about",
        "after",
        "before",
        "while",
        "because",
        "if",
        "but",
        "yet",
        "than",
        "then",
        # pronouns / determiners
        "this",
        "that",
        "these",
        "those",
        "their",
        "his",
        "her",
        "its",
        "your",
        "yours",
        "our",
        "my",
        "mine",
        "we",
        "us",
        "you",
        "they",
        "them",
        "it",
        "he",
        "she",
        "him",
        "who",
        "whose",
        "which",
        # quantifiers / numbers
        "two",
        "three",
        "four",
        "five",
        "some",
        "many",
        "much",
        "more",
        "most",
        "each",
        "every",
        "any",
        "all",
        "both",
        "few",
        "one",
        # be / auxiliary / modal
        "is",
        "are",
        "am",
        "was",
        "were",
        "be",
        "being",
        "been",
        "do",
        "does",
        "did",
        "has",
        "have",
        "had",
        "can",
        "will",
        "would",
        "should",
        "could",
        "may",
        "might",
        "must",
        # question words / filler adverbs
        "what",
        "when",
        "where",
        "why",
        "how",
        "so",
        "just",
        "very",
        "really",
        "too",
        "also",
        "not",
        "no",
        "there",
        "here",
    }
)


def _search_terms(beat: str, *, min_words: int = 2, max_words: int = 4) -> str:
    """Reduce a beat description to a short, PRECISE, stock-searchable query. Drop articles, pronouns,
    auxiliaries, and filler so only the concrete subject/action words remain, then cap at
    ``max_words`` (over-long queries return nothing). If stripping leaves too few words, keep a SHORT
    raw beat whole for context, but for a LONG beat use the content words (never a run of leading
    filler like "how to get a").

    When there are more words than fit, DISCRIMINATING ones win the remaining slots. Truncating by
    position alone spends them on set dressing and cuts the word that identifies the shot: "tech
    hiring manager reviewing resume laptop" became "tech hiring manager reviewing", dropping
    "resume" — so the search looked for generic office footage and the relevance check had nothing
    specific left to match on."""
    raw = [w for w in re.split(r"[^a-z0-9]+", (beat or "").lower()) if w]
    kept = [w for w in raw if w not in _QUERY_STOPWORDS]
    if len(kept) >= min_words:
        words = kept
    elif len(raw) <= max_words:
        words = raw  # short beat -> keep it whole so a lone content word still has context
    else:
        words = kept or raw  # long beat stripped thin -> the content word(s), not leading filler
    if len(words) > max_words:
        # Stable partition: keep original order within each group, just demote the set dressing.
        words = [w for w in words if w not in _STOCK_FILLER] + [
            w for w in words if w in _STOCK_FILLER
        ]
    return " ".join(words[:max_words]) or (beat or "").strip()


class _BrollPicker:
    """Chooses B-roll clips for one run, ALWAYS taking the single most-relevant eligible clip (kept in
    search-rank order) — deterministic, with NO diversity sampling. A beat that can't get its best clip
    now falls back to a bespoke GENERATED image, so there is never a reason to trade down to a less-
    relevant clip for variety. Every clip is used AT MOST ONCE per video by default (``max_uses=1``) so
    no shot repeats; once taken it leaves the pool and ``pick`` returns None, letting the caller reach
    for a different clip (or generate one)."""

    def __init__(self, *, max_uses: int = 1) -> None:
        self._used: dict[str, int] = {}
        self._prev = ""
        self._max = max_uses

    def pick(self, candidates: list[str]) -> str | None:
        pool = [u for u in dict.fromkeys(candidates) if u]  # de-dup, keep RELEVANCE order
        if not pool:
            return None
        # Prefer a never-used clip; otherwise (only when a caller raises max_uses above 1) an under-cap
        # clip that ISN'T the one just shown, so a repeat is never back-to-back. Within a tier ALWAYS
        # take the FIRST match — i.e. the most relevant (search rank 1) — never a sampled lower rank.
        for eligible in (
            lambda u: self._used.get(u, 0) == 0,
            lambda u: self._used.get(u, 0) < self._max and u != self._prev,
        ):
            for u in pool:
                if eligible(u):
                    self._used[u] = self._used.get(u, 0) + 1
                    self._prev = u
                    return u
        return None


_SHOT_PROMPTS_REL = "shot_prompts.json"
# Every extension a single shot slot can be written as. When a beat switches between stock clip and
# generated image across runs, the losing file must go or the folder shows two answers for one shot.
_SHOT_SUFFIXES = (".mp4", ".png")


def _drop_stale_shot_files(stem: Path) -> None:
    """Delete any previously written file for this shot slot, whatever extension it used.

    Best-effort: a locked/absent file must never break the run, since the artifact that actually
    drives the render is the path recorded in ``visuals.json``, not what happens to be on disk.
    """
    for suffix in _SHOT_SUFFIXES:
        with contextlib.suppress(OSError):
            stem.with_suffix(suffix).unlink(missing_ok=True)


def write_shot_prompts(scene_visuals: list[SceneVisual], run_root: Path) -> int:
    """Write every generated or programmatic shot to ``shot_prompts.json`` as
    ``scene_N_shot_M -> {source, prompt, ...}``.

    Exists so the operator can take a prompt straight to a better image model by hand and drop the
    result back over ``assets/scenes/scene_N_shot_M.png``. Stock B-roll shots carry no prompt and
    are skipped. Best-effort: a write failure must never break the visuals stage.
    """
    out: dict[str, dict[str, object]] = {}
    prior = _read_shot_prompts(run_root)
    for scene in scene_visuals:
        for j, shot in enumerate(scene.shots or []):
            is_prog = getattr(shot, "visual_type", "") == "programmatic_graphic" and bool(
                getattr(shot, "template_id", None)
            )
            if shot.prompt or is_prog:
                key = f"scene_{scene.scene_index}_shot_{j}"
                source = shot.source or ""
                if source == "reused":
                    source = prior.get(key, {}).get("source") or "reused"
                entry: dict[str, object] = {
                    "source": source,
                    "prompt": shot.prompt or "",
                }
                if is_prog:
                    entry["visual_type"] = "programmatic_graphic"
                    entry["template_id"] = shot.template_id
                    if shot.template_props:
                        entry["template_props"] = shot.template_props
                elif getattr(shot, "shot_type", ""):
                    entry["shot_type"] = shot.shot_type
                    if getattr(shot, "visual_meta", None):
                        entry["visual_meta"] = shot.visual_meta
                out[key] = entry
    if not out:
        return 0
    with contextlib.suppress(OSError):
        (run_root / _SHOT_PROMPTS_REL).write_text(
            json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8"
        )
    return len(out)


def _read_shot_prompts(run_root: Path) -> dict[str, dict[str, Any]]:
    """Previous run's ``shot_prompts.json`` as ``scene_N_shot_M -> {source, prompt, ...}``.

    Accepts the legacy flat ``key -> prompt`` shape too, so an older run still restores its prompts
    instead of silently losing them. Best-effort: a missing or corrupt file returns ``{}``.
    """
    try:
        data = json.loads((run_root / _SHOT_PROMPTS_REL).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for key, value in data.items():
        if not isinstance(key, str):
            continue
        if isinstance(value, str):  # legacy flat shape
            out[key] = {"source": "", "prompt": value}
        elif isinstance(value, dict) and isinstance(value.get("prompt"), str):
            source = value.get("source")
            entry: dict[str, Any] = {
                "source": source if isinstance(source, str) else "",
                "prompt": value["prompt"],
            }
            if isinstance(value.get("template_id"), str):
                entry["template_id"] = value["template_id"]
                entry["visual_type"] = "programmatic_graphic"
                if isinstance(value.get("template_props"), dict):
                    entry["template_props"] = value["template_props"]
            if isinstance(value.get("shot_type"), str):
                entry["shot_type"] = value["shot_type"]
            if isinstance(value.get("visual_meta"), dict):
                entry["visual_meta"] = value["visual_meta"]
            out[key] = entry
    return out


def narration_windows(narration: str, count: int) -> list[str]:
    """Split a scene's narration into ``count`` consecutive word-slices, one per shot."""
    words = (narration or "").split()
    if count <= 0:
        return []
    if not words:
        return [""] * count
    per = len(words) / count
    out: list[str] = []
    for j in range(count):
        start, end = round(j * per), round((j + 1) * per)
        out.append(" ".join(words[start:end]) or narration.strip())
    return out


class Visuals:
    def __init__(self, settings, image_provider=None, broll_client=None, llm_provider=None):
        self._settings = settings
        self._image = image_provider
        self._broll = broll_client
        self._llm = llm_provider
        self._relevance_context = ""
        self._video_title = ""  # per-run context for the Scene Image Director
        self._video_description = ""
        self._existing_prompts: dict[str, dict[str, Any]] = {}  # prior shot_prompts.json, for reuse
        self._log = get_logger(component="visuals")

    def run(
        self, run_id: str, script: Script, voiceover: VoiceoverAsset, *, run_root: Path
    ) -> VisualPackage:
        durations = {st.scene_index: (st.end - st.start) for st in voiceover.scene_timings}
        scenes_dir = run_root / "assets" / "scenes"
        scenes_dir.mkdir(parents=True, exist_ok=True)
        self._existing_prompts = _read_shot_prompts(run_root)

        vocab = {
            w
            for scene in script.scenes
            for kw in scene.b_roll_keywords
            for w in re.findall(r"[a-z]{3,}", (kw or "").lower())
        }
        self._relevance_context = " ".join(sorted(vocab)) if len(vocab) >= 8 else ""
        self._video_title = (script.title_options or [""])[0] or ""
        self._video_description = script.description or ""
        picker = _BrollPicker()
        scene_visuals = self._build_storyboard(
            script, voiceover, run_root, durations=durations, picker=picker
        )

        captions_path = run_root / _CAPTIONS_REL
        write_srt(captions_path, voiceover.word_timings)

        thumbnail_text = self.render_thumbnail(script, run_root=run_root)
        write_shot_prompts(scene_visuals, run_root)

        return VisualPackage(
            run_id=run_id,
            thumbnail_path=_THUMB_REL,
            thumbnail_text=thumbnail_text,
            captions_path=_CAPTIONS_REL,
            scenes=scene_visuals,
            visual_style=self._settings.visual_style,
            provenance=Provenance(
                produced_by="visuals", model=None, config_hash=self._settings.config_hash
            ),
        )

    def regenerate_shot_images(
        self, script: Script, visuals: VisualPackage, *, run_root: Path
    ) -> int:
        """Re-generate ONLY the GENERATED (.png) shots of an existing run, in place, using the
        dual-channel SceneImageDirector (with bidirectional script window + visual history).

        Every stock B-roll clip and animated programmatic graphic (.mp4) is left untouched.
        Mutates ``visuals`` and rewrites ``shot_prompts.json``. Returns how many images were redone.
        """
        from ..production.visual_router import SHOT_TYPE_CYCLE
        from .judge_checks import scrub_credential_clauses
        from .scene_image_director import (
            DualPromptResult,
            SceneImageDirector,
            build_editorial_fallback_prompt,
        )

        creator_bio = str(getattr(self._settings, "creator_bio", "") or "").strip()
        self._video_title = (script.title_options or [""])[0] or ""
        self._video_description = script.description or ""
        by_index = {s.index: s for s in script.scenes}

        flat_records: list[tuple[Any, VisualShot, str]] = []
        for scene_visual in visuals.scenes:
            scene = by_index.get(scene_visual.scene_index)
            all_shots = scene_visual.shots or []
            if not all_shots or scene is None:
                continue
            windows = narration_windows(scene.narration, len(all_shots))
            for j, sh in enumerate(all_shots):
                clean_win = (
                    scrub_credential_clauses(windows[j], creator_bio) or sh.query or windows[j]
                )
                flat_records.append((scene, sh, clean_win))

        all_lines = [line for _, _, line in flat_records]
        director = (
            SceneImageDirector(self._settings, self._llm)
            if (self._llm is not None and self._settings.scene_image_director_enabled)
            else None
        )
        rotate = bool(getattr(self._settings, "enforce_shot_type_rotation", True))
        visual_history: list[dict[str, Any]] = []
        ai_counter = 0
        redone = 0

        for g_idx, (scene_cue, shot, spoken_line) in enumerate(flat_records):
            if not shot.path.endswith(".png"):
                continue
            req_shot_type = shot.shot_type or (
                SHOT_TYPE_CYCLE[ai_counter % len(SHOT_TYPE_CYCLE)] if rotate else "wide_environment"
            )
            ai_counter += 1

            res: DualPromptResult | None = None
            if director is not None:
                try:
                    res = director.compose_dual(
                        all_lines=all_lines,
                        target_index=g_idx,
                        required_shot_type=req_shot_type,
                        visual_history=visual_history,
                        title=self._video_title,
                        description=self._video_description,
                        niche=getattr(self._settings, "target_niche", "") or "",
                    )
                except Exception as exc:
                    self._log.warning("compose_dual_failed", beat=g_idx, error=str(exc))
            if res is None:
                res = build_editorial_fallback_prompt(
                    spoken_line or shot.query,
                    req_shot_type,
                    self._settings,
                    visual_history=visual_history,
                )

            shot.source = self._render_shot_image(
                res.prompt,
                run_root / shot.path,
                caption=scene_cue.on_screen_text or shot.query,
            )
            shot.prompt = res.prompt
            shot.shot_type = req_shot_type
            shot.visual_meta = res.visual_meta
            visual_history.append(res.visual_meta)
            redone += 1

        write_shot_prompts(visuals.scenes, run_root)
        self._log.info("shot_images_regenerated", count=redone)
        return redone

    def render_thumbnail(self, script: Script, *, run_root: Path, prompt: str | None = None) -> str:
        """Compose ONLY the thumbnail and return its overlay text. Shared by the visuals stage and the
        standalone `thumbnail` command. The IMAGE prompt actually used is saved to
        ``assets/thumbnail_prompt.txt`` (human-editable) so you can tweak it and regenerate. Resolution
        order for the prompt: an explicit ``prompt`` argument > a saved (edited) prompt file > the
        auto-built prompt from the script's thumbnail_concept."""
        # The overlay text is its OWN punchy line (decoupled from the title); fall back to the first
        # title option when the writer didn't supply one.
        thumbnail_text = (script.thumbnail_text or "").strip() or _fallback_thumb_text(
            (script.title_options or [script.thumbnail_concept or "Career Advice"])[0]
        )
        # Hard cap the overlay to a few big words so it stays readable at thumbnail size (a wall of
        # text is the #1 thumbnail-CTR killer). The year is NOT auto-stamped onto the thumbnail — a
        # tacked-on "(2026)" clutters a punchy hook; the TITLE carries the year for search when the
        # topic is genuinely time-sensitive, and the writer only puts a year in the thumbnail_text
        # itself when the year IS the hook.
        thumbnail_text = _cap_words(thumbnail_text, self._settings.thumbnail_max_words)
        prompt_path = run_root / _THUMB_PROMPT_REL
        image_prompt = prompt
        if image_prompt is None and prompt_path.exists():
            image_prompt = prompt_path.read_text(encoding="utf-8").strip() or None
        if image_prompt:
            # An explicit or SAVED prompt skips the director entirely, so it never sees any of the
            # director's rules -- including the one banning career-rank words, which image models
            # read as age ("a senior AI architect" comes back in their sixties). A prompt saved
            # before that rule existed would keep reproducing the fault on every regenerate, with
            # nothing in the pipeline able to correct it. Scrub it here so the fix reaches the
            # reuse path too; drawn labels inside quotes are left untouched.
            from .thumbnail_director import strip_career_rank

            image_prompt = strip_career_rank(image_prompt)
        used = self._compose_thumbnail(
            script.thumbnail_concept,
            thumbnail_text,
            run_root / _THUMB_REL,
            override_prompt=image_prompt,
            title=(script.title_options or [""])[0],
            description=(script.description or ""),
            # The description is SEO copy and usually carries no figures, so a director working from
            # it alone INVENTS them -- a thumbnail reading "5%" over a script whose first line says
            # "10%" contradicts the video within seconds of the click. The hook is the one line
            # guaranteed to hold the video's real central number.
            claim=(script.hook or ""),
        )
        if used:  # persist the exact prompt used, so it can be inspected and edited for a re-run
            prompt_path.parent.mkdir(parents=True, exist_ok=True)
            prompt_path.write_text(used, encoding="utf-8")
        self._cap_thumbnail_bytes(run_root / _THUMB_REL)
        return thumbnail_text

    def _cap_thumbnail_bytes(self, path: Path, *, max_bytes: int = 1_900_000) -> None:
        """Keep the rendered thumbnail under YouTube's 2 MB custom-thumbnail limit (delegates to the
        shared ``ensure_upload_safe_thumbnail`` helper, which the publisher also runs so a manually-
        swapped thumbnail uploads too). Best-effort."""
        if ensure_upload_safe_thumbnail(path, max_bytes=max_bytes):
            self._log.info("thumbnail_capped", bytes=path.stat().st_size)

    # ------------------------------------------------------------------ scene
    def _broll_candidates(self, keywords: list[str], *, moment: str = "") -> list[str]:
        """Pull a pool per keyword (a few searches, one per 'context') and combine — so each scene
        gets a richer, more on-topic set than a single blended query would; downstream de-dup keeps
        the mix varied. ``moment`` is the narration the shot will sit under, which the provider's
        relevance gate uses to reject a clip that fits the scene-level beat but not the actual line."""
        combined: list[str] = []
        for kw in keywords[:3]:
            term = (kw or "").strip()
            if not term:
                continue
            try:
                combined.extend(
                    self._broll.search(
                        _search_terms(term), context=self._relevance_context, moment=moment
                    )
                )
            except Exception as exc:  # a flaky search must not kill the scene
                self._log.warning("broll_search_failed", query=term, error=str(exc))
        return combined

    def _build_storyboard(
        self,
        script: Script,
        voiceover: VoiceoverAsset,
        run_root: Path,
        *,
        durations: dict[int, float],
        picker: _BrollPicker,
    ) -> list[SceneVisual]:
        """Full 3-tier visual router + dual-channel anti-collapse prompts + StoryboardCritic gate
        + LLM motion-graphics prop authoring + Playwright rendering (with zero-slide fallback)."""
        from ..models import DataBrief, ResearchBrief
        from ..pipeline.artifacts import load_model
        from ..production.visual_router import (
            PlannedBeat,
            author_motion_graphics_props,
            build_deterministic_template_props,
            build_planned_beats,
            can_redirect_beat_to_graphic,
            classify_beat_override,
            disallowed_templates_for_beat,
            pick_enabled_template,
            route_visual_storyboard,
        )
        from ..providers.broll import has_broll_cliche
        from .judge_checks import scrub_credential_clauses
        from .scene_image_director import (
            DualPromptResult,
            SceneImageDirector,
            build_editorial_fallback_prompt,
            infer_visual_meta,
        )
        from .storyboard_critic import StoryboardCritic

        creator_bio = str(getattr(self._settings, "creator_bio", "") or "").strip()
        scene_by_idx = {s.index: s for s in script.scenes}
        broll_enabled = bool(self._broll and getattr(self._broll, "enabled", False))
        prog_enabled = bool(
            getattr(self._settings, "enable_programmatic_graphics", False)
        ) and bool(getattr(self._settings, "enabled_motion_templates", None))

        saved_brief: DataBrief | None = None
        saved_research: ResearchBrief | None = None
        with contextlib.suppress(Exception):
            if (run_root / "data_brief.json").exists():
                saved_brief = load_model(
                    DataBrief, run_root / "data_brief.json", expected_stage="data_brief"
                )
        with contextlib.suppress(Exception):
            if (run_root / "research.json").exists():
                saved_research = load_model(
                    ResearchBrief, run_root / "research.json", expected_stage="research"
                )

        def _lookup_broll(
            beat: PlannedBeat, *, ultra_strict: bool = False
        ) -> tuple[str | None, float]:
            if not broll_enabled or has_broll_cliche(beat.beat_query):
                return (None, 0.0)
            clean_moment = (
                scrub_credential_clauses(beat.spoken_text, creator_bio) or beat.spoken_text
            )
            cands = self._broll_candidates([beat.beat_query], moment=clean_moment)
            picked = picker.pick(cands)
            if not picked:
                return (None, 0.0)
            base_thresh = float(getattr(self._settings, "broll_relevance_threshold", 0.78))
            score = max(base_thresh, 0.88 if ultra_strict else 0.82)
            return (picked, score)

        def _try_fallback_broll(beat: PlannedBeat) -> tuple[str, bytes] | None:
            """When AI image generation is off or failing, try concrete physical stock B-roll first
            (strictly grounded against scrubbed ``beat.spoken_text`` so out-of-context clips never slip in)."""
            if not broll_enabled:
                return None
            meta = beat.visual_meta or {}
            dom = " ".join(
                str(x) for x in (meta.get("dominant_objects") or [])[:2] if str(x).strip()
            )
            sc_obj = scene_by_idx.get(beat.scene_index)
            extra_sc_kws = (
                list(getattr(sc_obj, "b_roll_keywords", None) or [])
                if beat.is_credential_beat
                else []
            )
            queries = [
                q
                for q in (beat.beat_query, str(meta.get("setting") or ""), dom, *extra_sc_kws)
                if q and q.strip() and not has_broll_cliche(q)
            ]
            if not queries:
                return None
            clean_moment = scrub_credential_clauses(beat.spoken_text, creator_bio)
            cands = self._broll_candidates(queries, moment=clean_moment or beat.spoken_text)
            if not cands and beat.is_credential_beat:
                cands = self._broll_candidates(queries, moment="")
            url = picker.pick(cands)
            if not url:
                return None
            data = self._download_clip(url)
            return (url, data) if data is not None else None

        beats = build_planned_beats(
            script,
            voiceover,
            self._settings,
            narration_windows_fn=narration_windows,
            cut_pace_fn=_cut_pace,
            broll_enabled=broll_enabled,
            brief=saved_brief,
            research=saved_research,
        )
        route_visual_storyboard(
            beats,
            self._settings,
            broll_Lookup_fn=_lookup_broll,
            video_title=self._video_title,
        )

        all_lines = [
            scrub_credential_clauses(b.spoken_text, creator_bio) or b.beat_query or b.spoken_text
            for b in beats
        ]
        reuse = not self._settings.visuals_redo_images
        director = (
            SceneImageDirector(self._settings, self._llm)
            if (self._llm is not None and self._settings.scene_image_director_enabled)
            else None
        )

        # Populate dual-channel AI prompts (or reuse saved real images) BEFORE critic & image calls.
        visual_history: list[dict[str, Any]] = []
        reused_keys: set[tuple[int, int]] = set()
        for b in beats:
            if b.visual_type != "ai_image":
                continue
            key = f"scene_{b.scene_index}_shot_{b.shot_index}"
            saved_entry = self._existing_prompts.get(key) or {}
            # Never treat a prior outage fallback 'card' as a real image worth reusing.
            if (
                reuse
                and saved_entry.get("source") != "card"
                and (run_root / f"assets/scenes/{key}.png").exists()
            ):
                reused_keys.add((b.scene_index, b.shot_index))
                b.prompt = str(saved_entry.get("prompt") or "")
                b.visual_meta = infer_visual_meta(
                    b.prompt, b.shot_type, saved_entry.get("visual_meta")
                )
                visual_history.append(b.visual_meta)
                continue

            res: DualPromptResult | None = None
            if director is not None:
                try:
                    res = director.compose_dual(
                        all_lines=all_lines,
                        target_index=b.global_index,
                        required_shot_type=b.shot_type,
                        visual_history=visual_history,
                        title=self._video_title,
                        description=self._video_description,
                        niche=getattr(self._settings, "target_niche", "") or "",
                    )
                except Exception as exc:
                    self._log.warning("compose_dual_failed", beat=b.global_index, error=str(exc))

            if (
                prog_enabled
                and res is not None
                and res.redirect_to_graphic
                and can_redirect_beat_to_graphic(beats, b.global_index, self._settings)
            ):
                dis_b = disallowed_templates_for_beat(b, self._settings)
                tid = pick_enabled_template(
                    res.suggested_template or "architecture_flow",
                    self._settings,
                    disallowed=dis_b,
                )
                if tid:
                    b.visual_type = "programmatic_graphic"
                    b.override_to_graphic = True
                    b.template_id = tid
                    b.template_props = build_deterministic_template_props(
                        tid, b, settings=self._settings, video_title=self._video_title
                    )
                    b.shot_type = ""
                    continue

            if res is None:
                res = build_editorial_fallback_prompt(
                    scrub_credential_clauses(b.spoken_text, creator_bio) or b.beat_query,
                    b.shot_type,
                    self._settings,
                    visual_history=visual_history,
                )
            b.prompt = res.prompt
            b.visual_meta = res.visual_meta
            visual_history.append(b.visual_meta)

        # Pre-render StoryboardCritic validation + selective regeneration gate.
        def _regen_shot(
            failing_beat: PlannedBeat,
            reason: str,
            prior_history: list[dict[str, Any]],
        ) -> DualPromptResult | None:
            if (failing_beat.scene_index, failing_beat.shot_index) in reused_keys:
                return None
            if director is not None:
                try:
                    return director.compose_dual(
                        all_lines=all_lines,
                        target_index=failing_beat.global_index,
                        required_shot_type=failing_beat.shot_type,
                        visual_history=prior_history,
                        title=self._video_title,
                        description=self._video_description,
                        niche=getattr(self._settings, "target_niche", "") or "",
                        critic_feedback=reason,
                    )
                except Exception as exc:
                    self._log.warning(
                        "critic_regen_failed", beat=failing_beat.global_index, error=str(exc)
                    )
            return build_editorial_fallback_prompt(
                scrub_credential_clauses(failing_beat.spoken_text, creator_bio)
                or failing_beat.beat_query,
                failing_beat.shot_type,
                self._settings,
                visual_history=prior_history,
            )

        critic = StoryboardCritic(self._settings, self._llm)
        if getattr(self._settings, "enable_storyboard_critic", True):
            report = critic.audit_and_repair(
                beats,
                regenerate_shot_fn=_regen_shot,
                video_title=self._video_title,
            )
            self._log.info(
                "storyboard_critic_complete",
                ok=report.ok,
                retries=report.retries_used,
                repairs=len(report.repairs_applied),
            )

        resolved_shots: dict[int, VisualShot] = {}
        fallback_tpl_cycle = (
            "architecture_flow",
            "split_comparison",
            "rubric_checklist",
        )
        tpl_usage: dict[str, int] = {}
        for b in beats:
            if b.visual_type == "programmatic_graphic" and b.template_id:
                tpl_usage[b.template_id] = tpl_usage.get(b.template_id, 0) + 1
        last_promoted_tpl: str | None = None
        fb_counter = 0

        # Pass A: Resolve B-roll & AI images first so any unavailable/429 image slot can cleanly
        # fall back to real moving stock B-roll or promote into the LLM-authored Playwright graphic batch!
        for b in beats:
            if b.visual_type == "programmatic_graphic":
                continue
            stem_rel = f"assets/scenes/scene_{b.scene_index}_shot_{b.shot_index}"
            stem_abs = run_root / stem_rel

            if b.visual_type == "broll" and b.broll_url:
                _drop_stale_shot_files(stem_abs)
                clip_bytes = self._download_clip(b.broll_url)
                if clip_bytes is not None:
                    rel_mp4 = f"{stem_rel}.mp4"
                    (run_root / rel_mp4).write_bytes(clip_bytes)
                    resolved_shots[b.global_index] = VisualShot(
                        path=rel_mp4,
                        duration_sec=b.audio_duration,
                        source=_broll_source(b.broll_url),
                        query=b.beat_query,
                        prompt="",
                        visual_type="broll",
                    )
                    continue
                self._log.warning("broll_clip_abandoned", scene=b.scene_index, shot=b.shot_index)
                fb = build_editorial_fallback_prompt(
                    scrub_credential_clauses(b.spoken_text, creator_bio) or b.beat_query,
                    "wide_environment",
                    self._settings,
                )
                b.visual_type = "ai_image"
                b.prompt = b.prompt or fb.prompt
                b.visual_meta = b.visual_meta or fb.visual_meta

            # Editorial AI image (or reused real PNG)
            rel_png = f"{stem_rel}.png"
            if (b.scene_index, b.shot_index) in reused_keys and (run_root / rel_png).exists():
                resolved_shots[b.global_index] = VisualShot(
                    path=rel_png,
                    duration_sec=b.audio_duration,
                    source="reused",
                    query=b.beat_query,
                    prompt=b.prompt,
                    visual_type="ai_image",
                    shot_type=b.shot_type,
                    visual_meta=b.visual_meta or None,
                )
                continue

            if not b.prompt:
                fb = build_editorial_fallback_prompt(
                    scrub_credential_clauses(b.spoken_text, creator_bio) or b.beat_query,
                    b.shot_type or "wide_environment",
                    self._settings,
                )
                b.prompt = fb.prompt
                b.visual_meta = fb.visual_meta

            if self._image is not None:
                try:
                    img_bytes = self._image.generate(
                        b.prompt, size=self._settings.effective_resolution
                    )
                    _drop_stale_shot_files(stem_abs)
                    (run_root / rel_png).parent.mkdir(parents=True, exist_ok=True)
                    (run_root / rel_png).write_bytes(img_bytes)
                    img_src = getattr(self._image, "name", self._settings.image_provider)
                    resolved_shots[b.global_index] = VisualShot(
                        path=rel_png,
                        duration_sec=b.audio_duration,
                        source=img_src,
                        query=b.beat_query,
                        prompt=b.prompt,
                        visual_type="ai_image",
                        shot_type=b.shot_type,
                        visual_meta=b.visual_meta or None,
                    )
                    continue
                except Exception as exc:
                    self._log.warning(
                        "scene_shot_image_failed",
                        scene=b.scene_index,
                        shot=b.shot_index,
                        error=str(exc),
                    )

            # Image provider is None (free test mode) or failed (e.g. 429):
            # 1) Try real moving stock B-roll first ($0 cost).
            fb_broll = _try_fallback_broll(b)
            if fb_broll is not None:
                fb_url, fb_bytes = fb_broll
                _drop_stale_shot_files(stem_abs)
                rel_mp4 = f"{stem_rel}.mp4"
                (run_root / rel_mp4).write_bytes(fb_bytes)
                resolved_shots[b.global_index] = VisualShot(
                    path=rel_mp4,
                    duration_sec=b.audio_duration,
                    source=_broll_source(fb_url),
                    query=b.beat_query,
                    prompt="",
                    visual_type="broll",
                )
                continue

            # 2) Promote to an eligibility-gated 1080p30 Playwright motion graphic (NEVER for credentials)!
            if prog_enabled and not b.is_credential_beat:
                _, inferred_pref = classify_beat_override(b, self._settings)
                dis_fb = disallowed_templates_for_beat(b, self._settings)
                prev_graphic_neighbor = next(
                    (
                        other.template_id
                        for other in reversed(beats[: b.global_index])
                        if other.visual_type == "programmatic_graphic" and other.template_id
                    ),
                    last_promoted_tpl,
                )
                pref_tid = inferred_pref or fallback_tpl_cycle[fb_counter % len(fallback_tpl_cycle)]
                fb_counter += 1
                tid = pick_enabled_template(
                    pref_tid,
                    self._settings,
                    previous_template=prev_graphic_neighbor,
                    usage_counts=tpl_usage,
                    disallowed=dis_fb,
                )
                if tid is not None:
                    b.visual_type = "programmatic_graphic"
                    b.template_id = tid
                    b.template_props = build_deterministic_template_props(
                        tid, b, settings=self._settings, video_title=self._video_title
                    )
                    tpl_usage[tid] = tpl_usage.get(tid, 0) + 1
                    last_promoted_tpl = tid
                    continue

            # 3) Ultimate fallback when programmatic graphics are disabled or all templates are off.
            _drop_stale_shot_files(stem_abs)
            if b.is_credential_beat:
                # Never paint personal credentials as a text card/slide even in offline fallback mode.
                (run_root / rel_png).parent.mkdir(parents=True, exist_ok=True)
                _thumbnail_fallback_bg(self._settings.resolution_wh).save(
                    run_root / rel_png, format="PNG"
                )
            else:
                _write_card(
                    b.spoken_text or b.on_screen_text,
                    self._settings.resolution_wh,
                    run_root / rel_png,
                )
            resolved_shots[b.global_index] = VisualShot(
                path=rel_png,
                duration_sec=b.audio_duration,
                source="card",
                query=b.beat_query,
                prompt=b.prompt,
                visual_type="ai_image",
                shot_type=b.shot_type,
                visual_meta=b.visual_meta or None,
            )

        # Pass B: Batch-author executive LLM template_props across all active programmatic graphics
        # (both planned + fallback-promoted), run post-LLM StoryboardCritic prop validation, then render.
        reused_graphic_indices: set[int] = set()
        pending_graphics: list[PlannedBeat] = []
        for b in beats:
            if b.global_index in resolved_shots:
                continue
            if b.visual_type == "programmatic_graphic" and b.template_id:
                rel_mp4 = f"assets/scenes/scene_{b.scene_index}_shot_{b.shot_index}.mp4"
                if reuse and (run_root / rel_mp4).exists():
                    reused_graphic_indices.add(b.global_index)
                    saved_key = f"scene_{b.scene_index}_shot_{b.shot_index}"
                    prior_props = (self._existing_prompts.get(saved_key) or {}).get(
                        "template_props"
                    )
                    resolved_shots[b.global_index] = VisualShot(
                        path=rel_mp4,
                        duration_sec=b.audio_duration,
                        source="reused",
                        query=b.beat_query,
                        prompt="",
                        visual_type="programmatic_graphic",
                        override_to_graphic=b.override_to_graphic,
                        template_id=b.template_id,
                        template_props=prior_props
                        if isinstance(prior_props, dict)
                        else b.template_props,
                    )
                else:
                    pending_graphics.append(b)

        if pending_graphics:
            from ..production.motion_graphics import TemplateRegistry

            # 1) Finalize template assignments & adjacent-template diversity BEFORE LLM authoring
            #    so post-LLM validation never rotates templates and wipes LLM-authored copy!
            if getattr(self._settings, "enable_storyboard_critic", True):
                critic.audit_and_repair_graphics_props(beats, video_title=self._video_title)

            # 2) Batch-author executive LLM template_props across all active programmatic graphics.
            enriched = author_motion_graphics_props(
                beats,
                self._settings,
                self._llm,
                video_title=self._video_title,
                niche=getattr(self._settings, "target_niche", "") or "",
                skip_indices=reused_graphic_indices,
            )
            if enriched:
                self._log.info("motion_graphics_props_authored", count=enriched)

            # 3) Post-LLM deterministic copy + grounding audit: if any card failed numeric,
            #    source, fragment, or relevance gates, re-author ONLY those beats once via LLM,
            #    then lock with deterministic repair so zero broken copy can ever render.
            if getattr(self._settings, "enable_storyboard_critic", True):
                post_repairs = critic.audit_and_repair_graphics_props(
                    beats, video_title=self._video_title
                )
                if post_repairs and self._llm is not None:
                    repaired_ids = {
                        int(m.group(1))
                        for r in post_repairs
                        if (m := re.search(r"\bbeat\s+(\d+)\b", r))
                    }
                    retry_skip = {
                        b.global_index for b in beats if b.global_index not in repaired_ids
                    } | reused_graphic_indices
                    re_enriched = author_motion_graphics_props(
                        beats,
                        self._settings,
                        self._llm,
                        video_title=self._video_title,
                        niche=getattr(self._settings, "target_niche", "") or "",
                        skip_indices=retry_skip,
                    )
                    if re_enriched:
                        post_repairs.extend(
                            critic.audit_and_repair_graphics_props(
                                beats, video_title=self._video_title
                            )
                        )
                if post_repairs:
                    self._log.info("motion_graphics_props_repaired", count=len(post_repairs))

            width, height = self._settings.resolution_wh
            reg = TemplateRegistry(
                width=width,
                height=height,
                fps=self._settings.video_fps,
                ffmpeg_path=self._settings.ffmpeg_path,
                video_encoder=self._settings.video_encoder,
                settings=self._settings,
            )
            for b in pending_graphics:
                stem_rel = f"assets/scenes/scene_{b.scene_index}_shot_{b.shot_index}"
                stem_abs = run_root / stem_rel
                rel_mp4 = f"{stem_rel}.mp4"
                _drop_stale_shot_files(stem_abs)
                try:
                    assert b.template_id is not None
                    reg.render_template(
                        b.template_id,
                        b.template_props,
                        b.audio_duration,
                        run_root / rel_mp4,
                    )
                    resolved_shots[b.global_index] = VisualShot(
                        path=rel_mp4,
                        duration_sec=b.audio_duration,
                        source="programmatic_graphic",
                        query=b.beat_query,
                        prompt="",
                        visual_type="programmatic_graphic",
                        override_to_graphic=b.override_to_graphic,
                        template_id=b.template_id,
                        template_props=b.template_props,
                    )
                except Exception as exc:
                    self._log.warning(
                        "programmatic_template_render_failed",
                        scene=b.scene_index,
                        shot=b.shot_index,
                        template=b.template_id,
                        error=str(exc),
                    )
                    rel_png = f"{stem_rel}.png"
                    _write_card(
                        b.spoken_text or b.on_screen_text,
                        self._settings.resolution_wh,
                        run_root / rel_png,
                    )
                    resolved_shots[b.global_index] = VisualShot(
                        path=rel_png,
                        duration_sec=b.audio_duration,
                        source="card",
                        query=b.beat_query,
                        prompt=b.prompt,
                        visual_type="ai_image",
                    )

        shots_by_scene: dict[int, list[VisualShot]] = {}
        for b in beats:
            sh = resolved_shots.get(b.global_index)
            if sh is not None:
                shots_by_scene.setdefault(b.scene_index, []).append(sh)

        out_scenes: list[SceneVisual] = []
        for scene in sorted(script.scenes, key=lambda s: s.index):
            sc_shots = shots_by_scene.get(scene.index, [])
            dur = round(durations.get(scene.index, 3.0), 3)
            if sc_shots:
                kind: Any = (
                    "image"
                    if (
                        not broll_enabled
                        and not prog_enabled
                        and len(sc_shots) == 1
                        and sc_shots[0].path.endswith(".png")
                    )
                    else "broll"
                )
                out_scenes.append(
                    SceneVisual(
                        scene_index=scene.index,
                        kind=kind,
                        path=sc_shots[0].path,
                        source=sc_shots[0].source,
                        prompt_or_query=", ".join(
                            (scene.b_roll_keywords or [sc_shots[0].query])[:_MAX_SHOTS_PER_SCENE]
                        ),
                        on_screen_text=scene.on_screen_text,
                        sfx=scene.sfx,
                        duration_sec=dur,
                        shots=sc_shots,
                    )
                )
            else:
                rel = f"assets/scenes/scene_{scene.index}.png"
                _write_card(
                    scene.on_screen_text or scene.narration,
                    self._settings.resolution_wh,
                    run_root / rel,
                )
                out_scenes.append(
                    SceneVisual(
                        scene_index=scene.index,
                        kind="image",
                        path=rel,
                        source="card",
                        prompt_or_query=scene.on_screen_text or "",
                        on_screen_text=scene.on_screen_text,
                        sfx=scene.sfx,
                        duration_sec=dur,
                    )
                )
        return out_scenes

    def _download_clip(self, url: str) -> bytes | None:
        """Fetch a stock B-roll clip, retrying a transient CDN failure, and reject unkeyed chroma-key
        green-screen / blue-screen stock overlays (e.g. `#00FF00` Subscribe animations)."""
        for attempt in range(1, _CLIP_ATTEMPTS + 1):
            try:
                data = self._broll.download(url)
                if _is_chroma_key_mp4(data, getattr(self._settings, "ffmpeg_path", "ffmpeg")):
                    self._log.warning("broll_chroma_key_rejected", url=url[:120])
                    return None
                return data
            except Exception as exc:  # noqa: BLE001 - any transport failure is equally survivable
                self._log.warning(
                    "broll_download_failed", attempt=attempt, error=str(exc)[:200], url=url[:120]
                )
                if attempt < _CLIP_ATTEMPTS:
                    time.sleep(_CLIP_RETRY_BACKOFF_SEC * attempt)
        return None

    def _render_shot_image(self, prompt: str, target: Path, *, caption: str) -> str:
        """Generate a gap-fill image for one shot (at the full video resolution) and return its source
        label. A DESIGNED card is drawn when there is no image provider or generation fails, so a
        missing clip never leaves a hole."""
        target.parent.mkdir(parents=True, exist_ok=True)
        if self._image is not None:
            try:
                data = self._image.generate(prompt, size=self._settings.effective_resolution)
                target.write_bytes(data)
                return getattr(self._image, "name", self._settings.image_provider)
            except Exception as exc:  # a flaky image gen must not kill the scene
                self._log.warning("scene_shot_image_failed", error=str(exc))
        _write_card(caption or prompt, self._settings.resolution_wh, target)
        return "card"

    # -------------------------------------------------------------- thumbnail
    def _compose_thumbnail(
        self,
        concept: str,
        text: str,
        target: Path,
        *,
        override_prompt: str | None = None,
        title: str = "",
        description: str = "",
        claim: str = "",
    ) -> str | None:
        """Render the thumbnail and RETURN the image prompt actually used, so the caller ALWAYS persists
        it to the editable file — even when the AI image failed and only the text card was drawn."""
        size = self._settings.effective_thumbnail_wh
        prompt = override_prompt or self._scene_prompt(
            concept,
            title,
            description=description,
            claim=claim,
            headline=text,
        )
        base = self._generate_image(prompt)
        _write_card(
            text if base is None else "",
            size,
            target,
            base_png=base,
            punchy=True,
        )
        return prompt

    def _generate_image(self, prompt: str) -> bytes | None:
        """Generate a thumbnail-sized image from the configured provider; ``None`` if there is no
        provider or it fails (a thumbnail image failure must never crash the run)."""
        if self._image is None:
            return None
        try:
            return self._image.generate(prompt, size=self._settings.effective_thumbnail_size)
        except Exception as exc:
            self._log.warning("thumbnail_image_failed", error=str(exc))
            return None

    def _scene_prompt(
        self,
        concept: str,
        title: str,
        *,
        description: str = "",
        claim: str = "",
        headline: str = "",
    ) -> str:
        """The thumbnail SCENE image prompt. Uses ThumbnailDirector when enabled, else template."""
        if self._llm is not None and self._settings.thumbnail_director_enabled:
            try:
                from .thumbnail_director import ThumbnailDirector

                directed = ThumbnailDirector(self._settings, self._llm).compose(
                    concept,
                    title=title,
                    niche=self._settings.target_niche,
                    description=description,
                    claim=claim,
                    headline=headline,
                )
            except Exception as exc:  # a thumbnail-prompt failure must never crash the run
                self._log.warning("thumbnail_director_skipped", error=str(exc))
                directed = None
            if directed:
                return directed
            self._log.warning(
                "thumbnail_director_unused",
                hint="the Thumbnail Director produced no prompt (the LLM call likely failed) — using "
                "the built-in template instead; retry, or check the LLM provider",
            )
        return _thumbnail_prompt(concept)


# --------------------------------------------------------------------- Pillow
def _write_card(
    text: str,
    size_wh: tuple[int, int],
    target: Path,
    base_png: bytes | None = None,
    *,
    punchy: bool = False,
):
    """Render a title card. ``punchy`` = a high-CTR YouTube-thumbnail overlay (bold UPPERCASE, a dark
    bottom scrim, a drop shadow + heavy outline, and numbers/the key word highlighted); otherwise a
    clean editorial dark-mode caption card used for scene fallbacks."""
    from PIL import Image, ImageDraw

    target.parent.mkdir(parents=True, exist_ok=True)
    width, height = size_wh
    if base_png:
        img = Image.open(BytesIO(base_png)).convert("RGB").resize(size_wh)
        if punchy:
            img = _punch(img)  # saturation + contrast + sharpness so the scene POPS at small size
            img = Image.blend(img, Image.new("RGB", size_wh, (8, 11, 20)), 0.06)  # keep it BRIGHT
        else:
            img = Image.blend(img, Image.new("RGB", size_wh, (8, 11, 20)), 0.28)
    else:
        img = _thumbnail_fallback_bg(size_wh)  # designed obsidian backdrop with glows + dot-grid

    if punchy:
        if text.strip():
            _draw_punchy_title(img, text, size_wh)
        img.save(target, format="PNG")
        return

    # Editorial dark-mode fallback card: strip inline '· Source: ...' into a clean bottom-left pill
    # badge and draw inside a sleek obsidian glass panel (zero harsh cartoon black stroke).
    raw_txt = (text or "").strip()
    src_match = re.search(r"(?:·|\|)?\s*source:\s*(.+)$", raw_txt, flags=re.IGNORECASE)
    src_badge = src_match.group(1).strip() if src_match else ""
    headline_txt = re.sub(r"\s*(?:·|\|)?\s*source:\s*.+$", "", raw_txt, flags=re.IGNORECASE).strip()

    overlay = Image.new("RGBA", size_wh, (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    pad_x = int(width * 0.07)
    card_top = int(height * 0.18)
    card_bot = int(height * 0.78)
    radius = max(8, int(min(width, height) * 0.022))
    odraw.rounded_rectangle(
        [pad_x, card_top, width - pad_x, card_bot],
        radius=radius,
        fill=(13, 19, 33, 224),
        outline=(148, 163, 184, 58),
        width=max(1, width // 960),
    )
    odraw.rounded_rectangle(
        [pad_x, card_top, width - pad_x, card_top + max(3, height // 240)],
        radius=2,
        fill=(56, 189, 248, 235),
    )

    inner_x = pad_x + int(width * 0.045)
    inner_w = max(40, (width - pad_x) - inner_x - int(width * 0.045))
    eyebrow_font = _load_clean_sans_font(max(10, int(height * 0.022)), mono=True)
    body_font = _load_clean_sans_font(max(14, int(height * 0.052)))
    lines = _wrap_to_width(odraw, headline_txt or "KEY INSIGHT", body_font, inner_w, max_lines=4)
    lh = _line_height(odraw, body_font)
    eyebrow_h = int(height * 0.05)
    total_h = eyebrow_h + lh * len(lines)
    y0 = max(card_top + int(height * 0.04), card_top + ((card_bot - card_top) - total_h) // 2)

    odraw.text((inner_x, y0), "KEY INSIGHT", font=eyebrow_font, fill=(56, 189, 248, 245))
    y = y0 + eyebrow_h
    for ln in lines:
        odraw.text((inner_x + 2, y + 2), ln, font=body_font, fill=(0, 0, 0, 140))
        odraw.text((inner_x, y), ln, font=body_font, fill=(248, 250, 252, 255))
        y += lh

    if src_badge:
        pill_font = _load_clean_sans_font(max(9, int(height * 0.018)), mono=True)
        pill_label = f"SOURCE // {src_badge.upper()[:48]}"
        pw = int(odraw.textbbox((0, 0), pill_label, font=pill_font)[2]) + int(width * 0.03)
        ph = max(18, int(height * 0.042))
        py = int(height * 0.86)
        odraw.rounded_rectangle(
            [pad_x, py, min(int(width * 0.82), pad_x + pw), py + ph],
            radius=ph // 2,
            fill=(15, 23, 42, 235),
            outline=(148, 163, 184, 70),
            width=1,
        )
        odraw.text(
            (pad_x + int(width * 0.015), py + max(2, int(ph * 0.22))),
            pill_label,
            font=pill_font,
            fill=(203, 213, 225, 255),
        )

    out_img = Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")
    out_img.save(target, format="PNG")


_THUMB_ACCENT = (253, 224, 71)  # bright yellow — the number / power-word highlight


def _draw_punchy_title(
    img, text: str, size_wh: tuple[int, int], *, reserve_right: float = 0.0
) -> None:
    """High-CTR thumbnail text: big bold UPPERCASE, bottom-anchored over a dark scrim, a drop shadow
    + heavy outline, and the numbers (or the single strongest word) in a punchy accent color.
    ``reserve_right`` keeps the words clear of a face/figure occupying that fraction of the right."""
    from PIL import ImageDraw

    width, height = size_wh
    draw = ImageDraw.Draw(img, "RGBA")
    title = " ".join((text or "").upper().split()) or "WATCH THIS"
    margin = int(width * 0.06)
    # Reserve the right side (where the face sits) so the words never overlap it.
    text_w = int(width * (1.0 - min(max(reserve_right, 0.0), 0.7)))
    box_w = max(int(width * 0.25), text_w - 2 * margin)

    # Auto-fit: shrink the bold face until the title fits in <= 3 lines within the box and ~60% height.
    size = int(height * 0.11)
    floor = int(height * 0.05)
    font = _load_display_font(size)
    lines = _wrap_to_width(draw, title, font, box_w, max_lines=4)
    while size > floor:
        font = _load_display_font(size)
        lines = _wrap_to_width(draw, title, font, box_w, max_lines=4)
        lh = _line_height(draw, font)
        if (
            len(lines) <= 3
            and lh * len(lines) <= int(height * 0.6)
            and all(draw.textlength(ln, font=font) <= box_w for ln in lines)
        ):
            break
        size -= 4
    lines = _wrap_to_width(draw, title, font, box_w, max_lines=3)
    lh = _line_height(draw, font)
    block_h = lh * len(lines)
    y = height - int(height * 0.07) - block_h  # sit the block near the bottom

    # Dark bottom scrim so the text reads over any image.
    scrim_top = max(0, y - int(height * 0.05))
    for yy in range(scrim_top, height):
        a = int(215 * (yy - scrim_top) / max(1, height - scrim_top))
        draw.line([(0, yy), (width, yy)], fill=(0, 0, 0, a))

    # Highlight words with a digit; if none, the single longest word (usually the key noun).
    tokens = title.split()
    has_num = any(any(c.isdigit() for c in w) for w in tokens)
    longest = max(tokens, key=len) if tokens else ""

    def _hot(word: str) -> bool:
        return any(c.isdigit() for c in word) if has_num else word == longest

    stroke = max(4, int(size * 0.10))
    shadow = max(3, int(size * 0.06))
    for line in lines:
        x = margin
        for word in line.split(" "):
            token = word + " "
            color = _THUMB_ACCENT if _hot(word) else (255, 255, 255)
            draw.text(
                (x + shadow, y + shadow), token, font=font, fill=(0, 0, 0, 190)
            )  # drop shadow
            draw.text(
                (x, y), token, font=font, fill=color, stroke_width=stroke, stroke_fill=(0, 0, 0)
            )
            x += draw.textlength(token, font=font)
        y += lh


def _load_display_font(size: int):
    """A heavy display face for thumbnails (Impact / Arial Black / a bold fallback)."""
    from PIL import ImageFont

    for path in (
        "C:/Windows/Fonts/impact.ttf",
        "C:/Windows/Fonts/ariblk.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
        "arialbd.ttf",
        "DejaVuSans-Bold.ttf",
    ):
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            continue
    return _load_font(size)


def _load_clean_sans_font(size: int, *, mono: bool = False):
    """Crisp editorial sans/monospace face for dark-mode fallback cards."""
    from PIL import ImageFont

    candidates = (
        (
            "C:/Windows/Fonts/consolab.ttf",
            "C:/Windows/Fonts/consola.ttf",
            "DejaVuSansMono-Bold.ttf",
        )
        if mono
        else (
            "C:/Windows/Fonts/segoeuib.ttf",
            "C:/Windows/Fonts/arialbd.ttf",
            "DejaVuSans-Bold.ttf",
        )
    )
    for path in candidates:
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            continue
    return _load_font(size)


def _punch(img):
    """A 'scroll-stopping' pop for an AI thumbnail scene: FIRST lift a dark/neon exposure toward a
    bright target (flux frequently returns dim scenes that die in the feed), then add saturation,
    contrast, and sharpness so it reads bright and crisp at tiny thumbnail size."""
    from PIL import ImageEnhance, ImageStat

    # Exposure lift: best-of-N already keeps the brightest candidate, but when EVERY candidate came
    # back dark (flux is stubborn), brighten toward a bright target so the thumbnail is NEVER dim.
    # Capped so highlights don't blow out; a no-op once the scene is already bright.
    mean = ImageStat.Stat(img.convert("L")).mean[0] or 1.0
    if mean < 130.0:
        img = ImageEnhance.Brightness(img).enhance(min(2.3, 130.0 / mean))
    img = ImageEnhance.Color(img).enhance(1.3)
    img = ImageEnhance.Contrast(img).enhance(1.12)
    img = ImageEnhance.Sharpness(img).enhance(1.6)
    return img


def _thumbnail_fallback_bg(size_wh: tuple[int, int]):
    """A DESIGNED thumbnail background for when no AI image is available (all providers down): a bold
    gradient with soft accent glows, a faint tech dot-grid and an accent wedge — so a provider outage
    still yields a full, intentional thumbnail instead of an empty dark frame."""
    from PIL import Image, ImageDraw, ImageFilter

    width, height = size_wh
    top, bot = (30, 41, 82), (5, 8, 20)  # deep indigo -> near-black
    img = Image.new("RGB", size_wh)
    draw = ImageDraw.Draw(img)
    span = max(1, height - 1)
    for y in range(height):
        t = y / span
        draw.line(
            [(0, y), (width, y)],
            fill=tuple(int(top[i] + (bot[i] - top[i]) * t) for i in range(3)),
        )
    # Soft accent glows for depth (blurred), composited over the gradient.
    over = Image.new("RGBA", size_wh, (0, 0, 0, 0))
    od = ImageDraw.Draw(over)
    od.ellipse(
        [-width * 0.25, -height * 0.45, width * 0.55, height * 0.55], fill=(37, 99, 235, 150)
    )
    od.ellipse([width * 0.55, height * 0.15, width * 1.2, height * 1.05], fill=(13, 110, 138, 95))
    over = over.filter(ImageFilter.GaussianBlur(radius=int(min(width, height) * 0.14)))
    img = Image.alpha_composite(img.convert("RGBA"), over).convert("RGB")
    draw = ImageDraw.Draw(img, "RGBA")
    # Faint tech dot-grid fills the negative space so the frame never reads as empty.
    step = max(18, int(min(width, height) * 0.055))
    for yy in range(step, height, step):
        for xx in range(step, width, step):
            draw.ellipse([xx - 2, yy - 2, xx + 2, yy + 2], fill=(150, 180, 236, 22))
    # A bold accent wedge + bright edge, bottom-left, anchors the composition.
    draw.polygon(
        [(0, height), (0, int(height * 0.55)), (int(width * 0.42), height)], fill=(56, 189, 248, 34)
    )
    draw.line(
        [(0, int(height * 0.55)), (int(width * 0.42), height)],
        fill=(56, 189, 248, 130),
        width=max(2, width // 360),
    )
    return img


def _load_font(size: int):
    from PIL import ImageFont

    try:
        return ImageFont.load_default(size=size)  # scalable DejaVu (Pillow >= 10.1)
    except Exception:  # pragma: no cover - ancient Pillow / no freetype
        return ImageFont.load_default()


def _line_height(draw, font) -> int:
    box = draw.textbbox((0, 0), "Ag", font=font)
    return int((box[3] - box[1]) * 1.45)


def _wrap_to_width(draw, text: str, font, max_w: int, *, max_lines: int = 6) -> list[str]:
    words = (text or "").split()
    if not words:
        return [""]
    lines: list[str] = []
    current = ""
    for word in words:
        trial = f"{current} {word}".strip()
        if draw.textbbox((0, 0), trial, font=font)[2] <= max_w or not current:
            current = trial
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines[:max_lines]
