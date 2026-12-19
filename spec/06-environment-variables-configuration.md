## 6. Environment Variables & Configuration

Configuration is loaded by a single typed `Settings` object (`config.py`, built on `pydantic-settings`). Values come from environment variables / `.env`. **No secret is ever hard-coded.** Missing required keys fail fast at startup with a clear message.

> **One place for every credential.** All API keys, bot tokens, and passwords live in exactly **one file** — `.env` (loaded automatically). Nothing else in the codebase reads secrets from anywhere else. To rotate or add a credential, edit that single file; run `content-foundry config check` to validate it (§6.6).

### 6.1 `.env.example` (authoritative template)
```dotenv
# ---------- LLM Providers ----------
ANTHROPIC_API_KEY=sk-ant-xxxxxxxx          # required (primary)
OPENAI_API_KEY=sk-xxxxxxxx                 # optional (fallback / judge cross-check)
PRIMARY_PROVIDER=anthropic                 # anthropic | openai
FALLBACK_PROVIDER=openai                   # anthropic | openai | none
GENERATOR_MODEL=claude-sonnet-4-20250514   # model for Agent 2 (the one always-on LLM)
JUDGE_MODEL=claude-sonnet-4-20250514       # model for the Judge (used only in hybrid/llm mode)
# FETCHER_MODEL removed - Agent 1 distillation is now deterministic (no LLM)
LLM_TEMPERATURE=0.7                        # generator creativity
JUDGE_TEMPERATURE=0.0                      # judge determinism
LLM_MAX_TOKENS=4096

# ---------- Data Sources ----------
ENABLED_SOURCES=search                     # domain-agnostic web search (works on any niche)
SEARCH_PROVIDER=duckduckgo                 # duckduckgo (no key) | tavily | brave (chains fallbacks automatically)
TAVILY_API_KEY=                            # optional search key / automatic fallback
BRAVE_API_KEY=                             # optional search key / automatic fallback
SEARCH_MAX_RESULTS=8                       # web results fetched per query
SEARCH_QUERY_COUNT=6                       # multi-query fan-out: total searches/run (base topic query + facets)
SEARCH_FACETS=statistics,data,case study,...
RESEARCH_ENABLED=true                      # false skips the research agent
RESEARCH_MAX_SOURCES=4                     # pages fetched + read per run
RESEARCH_MAX_POINTS=6                      # depth points synthesized
RESEARCH_MAX_CHARS_PER_SOURCE=4000         # chars kept per fetched page
RESEARCH_FETCH_TIMEOUT_SEC=10              # per-page fetch timeout (seconds)
SIGNAL_CACHE_TTL_MIN=720                   # reuse cached signals within 12h

# ---------- Pipeline Behavior ----------
MAX_REVISIONS=3                            # generator<->judge loop bound
JUDGE_MODE=hybrid                          # hybrid | deterministic | llm  (cost control)
PASS_THRESHOLD=3.9                         # min weighted rubric total (0-5) to PASS (weights sum to 1.0)
INSIGHT_MIN=3.5                            # hard floor on Insight (0-5): a genuine 4/5; keep <= 4.0
ENGAGEMENT_MIN=2.5                         # hard floor on Engagement/Retention (0-5)
WITTINESS_MIN=2.5                          # hard floor on Wittiness (0-5, a 3/5); a dry script revises
ENDING_MIN=3.0                             # hard floor on Ending (0-5): needs BOTH a subscribe nudge AND a sign-off
GROUNDING_MIN=4.0                          # hard floor on factual grounding (0-5)
MAX_SCENE_SIMILARITY=0.5                   # two scenes more alike than this (0-1) = duplicate padding -> REVISE
FATIGUE_LOOKBACK=5                         # # of recent runs checked for template repetition
TARGET_NICHE=tech careers                  # default content domain
BRAINSTORM_ENABLED=false                   # `run --brainstorm` opts into Agent 0 per run
BRAINSTORM_IDEA_COUNT=5                    # ideas proposed per run (interactive pick on a TTY, else first)
REQUIRE_SCRIPT_APPROVAL=false              # true = pause after a PASS for sign-off, then resume
SCRIPT_TARGET_WORDS=900                    # ~6-7 min video
MIN_FACTS=3                                # min grounded facts Agent 1 must produce (else the run fails)
MAX_FACTS=12                               # max grounded facts kept in the brief (more angles = less repetition)
MIN_SCENES=3                               # completeness gate: reject scripts with fewer scenes
MIN_SCRIPT_WORD_RATIO=0.5                  # completeness gate: reject drafts < this x SCRIPT_TARGET_WORDS
GATE_RELIEF_SCORE=4.5                      # drafts scoring >= this (0-5) get slack on insight+length floors (>5 disables)
GATE_RELIEF_RATIO=0.20                     # slack amount (20%); never grounding/compliance/fatigue

# ---------- Voiceover (TTS) ----------
TTS_PROVIDER=elevenlabs                     # elevenlabs | edge (free) | chatterbox (free voice clone) | indextts (free clone, own venv)
ELEVENLABS_API_KEY=xxxx                     # required if TTS_PROVIDER=elevenlabs
TTS_VOICE_ID=Rachel                         # provider voice id / name
TTS_MODEL=eleven_multilingual_v2
TTS_FORMAT=mp3_44100_128
TTS_REFERENCE_CLIP=                         # path to your reference clip (required if chatterbox/indextts)
TTS_CLONE_DEVICE=auto                       # auto | cuda | cpu
TTS_CLONE_EXAGGERATION=0.5                  # 0.5 neutral; higher = more expressive
TTS_CLONE_CFG=0.5                           # lower (~0.3) = steadier pacing
TTS_SILENCE_PAD_MS=150                      # silence kept each side of a chunk when trimming dead air
TTS_MAX_PAUSE_MS=400                        # ceiling on compressed internal pauses; 0 disables
TTS_EDGE_PAD_MS=55                          # head safety pad (ms)
TTS_TAIL_PAD_MS=85                          # tail safety pad (ms)
TTS_MICRO_FADE_MS=15                        # raised-cosine micro-fade (ms)
TTS_SENTENCE_PAUSE_MS=300                   # pause after "."; scaled per punctuation
TTS_REFERENCE_WINDOW_SEC=12
TTS_TONE=auto                               # auto | neutral | authoritative | punchy | energetic
INDEXTTS_PYTHON=                            # <index-tts venv>/Scripts/python.exe
INDEXTTS_MODEL_DIR=                         # <index-tts>/checkpoints
INDEXTTS_CFG_PATH=                          # blank = <model_dir>/config.yaml
INDEXTTS_FP16=true                          # half precision
INDEXTTS_PRECISION=fp16                     # fp16 | bf16 | fp32
INDEXTTS_EMOTION=off                        # off | auto
INDEXTTS_EMO_ALPHA=0.6

# ---------- Visuals ----------
IMAGE_PROVIDER=none                         # google | none (none = stock B-roll + animated motion graphics)
GOOGLE_IMAGE_MODEL=gemini-2.5-flash-image
GOOGLE_IMAGE_MODELS=
GOOGLE_IMAGE_API_KEY=                       # isolated billed project key (text LLM never reads it)
GOOGLE_IMAGE_USE_PAID_KEY=true
PEXELS_API_KEY=xxxx                         # optional B-roll
PIXABAY_API_KEY=                            # optional 2nd free B-roll source
VISUAL_STYLE=clean infographic, high-contrast, bold text
SCENES_PER_VIDEO=10
THUMBNAIL_SIZE=1280x720
THUMBNAIL_DIRECTOR_ENABLED=true
THUMBNAIL_REFINE_TURNS=2

# ---------- Content format: long-form video vs vertical Shorts ----------
CONTENT_FORMAT=long                         # long | short
SHORTS_RESOLUTION=1080x1920
SHORTS_THUMBNAIL_SIZE=1080x1920
SHORTS_TARGET_WORDS=100
SHORTS_SCENES=4
SHORTS_MAX_DURATION_SEC=50
SHORTS_BURN_CAPTIONS=true
SHORTS_INTRO_ENABLED=false
SHORTS_SCENE_TRANSITION=none
SHORTS_HASHTAG=#Shorts

# ---------- Render ----------
RENDER_BACKEND=ffmpeg
VIDEO_RESOLUTION=1920x1080
VIDEO_FPS=30
CAPTIONS_ENABLED=false                      # off: YouTube auto-generates synced CC free. Enable burned captions only with timing-capable voices (ElevenLabs/Edge). Source citations burn regardless.

# ---------- Scene polish ----------
SCENE_TRANSITION=none                         # none | fade | fadewhite | dissolve | slideleft ...
SCENE_TRANSITION_SEC=0.5                      # crossfade length between scenes (0.1-2.0s)
COLOR_WARMTH=0.0                              # warm colour grade: 0 = neutral, 1 = strongly warm
SUBSCRIBE_NUDGE_ENABLED=false                 # small "Subscribe" badge at the video's midpoint
SUBSCRIBE_NUDGE_SEC=4                         # seconds the badge stays on screen
SUBSCRIBE_NUDGE_POSITION=bottom-center        # corners or *-center
SUBSCRIBE_BELL_ENABLED=true                   # ring a bell as the badge fades in (needs SFX_ENABLED)
SUBSCRIBE_BELL_SOUND=bell                     # SFX keyword for the chime (bell -> bell.mp3 in SFX_DIR)

# ---------- Sound effects ----------
SFX_ENABLED=false                             # true = author 'sfx' cues in the script + mix them in
SFX_DIR=data/sounds                           # local library of .mp3/.wav/.ogg/.m4a/.flac clips
FREESOUND_API_KEY=                            # optional: fetch missing effects from freesound.org
SFX_VOLUME_DB=-8.0                            # gain per effect relative to narration (-40..+6 dB)

# ---------- Publishing (YouTube) ----------
YOUTUBE_CLIENT_SECRETS_FILE=secrets/client_secrets.json
YOUTUBE_TOKEN_FILE=secrets/youtube_token.json
PUBLISH_MODE=draft                            # draft | auto  (draft = upload then stop for approval)
YOUTUBE_PRIVACY_STATUS=private                # private | unlisted | public
YOUTUBE_CATEGORY_ID=27                        # 27 = Education, 28 = Science & Technology, 22 = People & Blogs, 24 = Entertainment
YOUTUBE_DEFAULT_LANGUAGE=en
REQUIRE_MANUAL_DISCLOSURE_BEFORE_PUBLIC=true  # hard gate: never auto-publish public without disclosure
# Viewer pull: append a subscribe + explore CTA to EVERY description (long and Short); opt-in comment.
CHANNEL_CTA_ENABLED=true                       # append the CTA block to every description
YOUTUBE_CHANNEL_URL=                           # your channel/handle URL (blank => generic subscribe line)
CHANNEL_CTA_TEXT=Subscribe for more, and explore the channel for the full deep-dive videos.
PUBLISH_TOP_COMMENT=false                      # also post the CTA as a top comment (needs force-ssl scope; re-consent)

# ---------- Proven-idea mining (optional; read-only YouTube Data API v3) ----------
# Surfaces REAL outlier videos (views far above a channel's own median) as proof-tagged options in the
# idea picker. Needs only a read-only Data-API key (NOT the OAuth publish creds). Blank key OR
# IDEA_MINING_ENABLED=false leaves the picker unchanged.
IDEA_MINING_ENABLED=false
YOUTUBE_API_KEY=                              # read-only Data-API key (blank = mining off)
IDEA_MINING_CHANNELS=                         # blank = search videos by your topic; or pin @handles/URLs/UC ids
IDEA_MINING_SEARCH_RESULTS=25                 # topical video candidates vetted (blank-channels mode)
IDEA_MINING_MAX_CHANNELS=6                    # channels sampled ONLY when you pin channels
IDEA_MINING_VIDEOS_PER_CHANNEL=30             # recent uploads sampled per channel for its median
IDEA_MINING_OUTLIER_MULTIPLE=3.0              # a video qualifies at >= N x its channel's median views
IDEA_MINING_MAX_IDEAS=5                       # cap on proven ideas shown in the picker

# ---------- Credit / Budget Cap ----------
MONTHLY_BUDGET_USD=25.0                     # monthly USD cap checked by CreditMonitor
ENFORCE_BUDGET_CAP=false                    # true = hard-stop before a run when monthly spend >= MONTHLY_BUDGET_USD

# ---------- Storage ----------
DATABASE_URL=sqlite:///data/content_foundry.db
OUTPUT_DIR=output/runs

# ---------- Safeguards / Compliance ----------
# Grounding is enforced by the Judge's hard GROUNDING_MIN floor; disclosure is enforced by
# REQUIRE_MANUAL_DISCLOSURE_BEFORE_PUBLIC + safeguards/disclosure.py.

# ---------- Ops ----------
LOG_LEVEL=INFO                             # DEBUG|INFO|WARNING|ERROR
LOG_FORMAT=json                            # json|console
RUN_LOG_ENABLED=true                       # tee every run's logs to output/runs/<id>/run.log

# ---------- Retention, Programmatic Motion Graphics & Storyboard Critic ----------
ENABLE_PROGRAMMATIC_GRAPHICS=true          # 7 animated 1080p dark-mode templates via Playwright -> FFmpeg
ENABLE_STORYBOARD_CRITIC=true              # pre-render storyboard validator + selective AI prompt repair
PROGRAMMATIC_SFX_ENABLED=true              # subtle UI tick/whoosh synced to graphic entrances (-14 dB)
ENABLE_AMBIENT_MUSIC=true                  # vocal-carved dark ambient studio bed (-30 dB)
ENABLE_COMMENT_FRICTION_BEAT=true          # ~60% mark falsifiable claim + <=6-word discussion question
TARGET_PROGRAMMATIC_RATIO=0.30             # target fraction of beats rendered as motion graphics
MIN_PROGRAMMATIC_RATIO=0.20
MAX_PROGRAMMATIC_RATIO=0.45
SILENT_PREVIEW_WINDOW_SEC=8.0              # 0:00-0:08 muted feed preview hook graphic
OPENING_PEAK_WINDOW_SEC=30.0               # 0:00-0:30 brisk opening cuts
MAX_TEMPLATE_DURATION_SEC=8.0              # max hold (s) per programmatic template clip
PROGRAMMATIC_ANCHOR_MIN_SEC=45.0           # periodic mid-video anchor interval (45-60s)
PROGRAMMATIC_ANCHOR_MAX_SEC=60.0
TPL_<ID>_{ENABLED,WEIGHT,MAX_CHARS}=...    # per-template controls across all 7 templates
BROLL_RELEVANCE_THRESHOLD=0.78             # strict lexical/moment match score for stock B-roll
BROLL_STYLE_BANLIST=neon,futuristic,...    # style/cliche terms blocked on stock queries & tags
MAX_SETTING_ARCHETYPE_REPEATS=2            # video-wide cap per architectural motif (no office/library loop)
MIN_HUMAN_PRESENCE_RATIO=0.35              # minimum AI-scene human-presence ratio
LOW_TIER_SOURCE_DOMAINS=amazingworkplaces.co,... # excluded from research & SOURCE // badges
CLICHE_BANLIST=...                         # banned AI/B-roll cliches + physical/printed/engraved text
IMAGE_STYLE_BIBLE=...                      # cohesive 35mm natural-light editorial aesthetic
```

> **Authoritative key count:** `Settings` currently defines **271 typed fields** (`config.py`), kept at **zero drift** with `.env`, `.env.example`, and `src/content_foundry/data/env.example` via automated test gates (`test_env_examples_cover_every_settings_field_with_zero_drift` and `test_every_settings_field_is_referenced_in_source`). See root `.env.example` for the complete 271-key reference.

### 6.2 `Settings` model (shape)
`config.py` defines a `Settings(BaseSettings)` with typed, validated fields grouped to mirror the sections above. Highlights:
- **Enums** for `PRIMARY_PROVIDER` (`google|anthropic|openai|local`), `FALLBACK_PROVIDER`, `LOG_FORMAT`.
- **`ENABLED_SOURCES`** parsed into `list[str]`; validator enforces `VALID_SOURCES = {"search"}`.
- **Cross-field validators:** active LLM providers must have their corresponding API key set (`GOOGLE_API_KEY`, `ANTHROPIC_API_KEY`, or `OPENAI_API_KEY`).
- **Threshold bounds:** `PASS_THRESHOLD`, `INSIGHT_MIN`, `ENGAGEMENT_MIN`, `WITTINESS_MIN`, `ENDING_MIN`, `GROUNDING_MIN` constrained to `0–5`.
- A module-level `settings = Settings()` singleton; everything imports from it. A `config_hash` property (sha256 of the resolved, secret-redacted config) is written into every artifact's provenance for reproducibility.
- **Media/publishing validators:** if `TTS_PROVIDER=elevenlabs`, `ELEVENLABS_API_KEY` is required; if `TTS_PROVIDER=chatterbox`, `TTS_REFERENCE_CLIP` is required; if `TTS_PROVIDER=indextts`, `TTS_REFERENCE_CLIP`, `INDEXTTS_PYTHON`, and `INDEXTTS_MODEL_DIR` are required; if `IMAGE_PROVIDER=google`, `GOOGLE_IMAGE_API_KEY` (or `GOOGLE_API_KEY` when `GOOGLE_IMAGE_USE_PAID_KEY=false`) is required; if `PUBLISH_MODE=auto` and `YOUTUBE_PRIVACY_STATUS=public`, then `REQUIRE_MANUAL_DISCLOSURE_BEFORE_PUBLIC` **must** be `false` — otherwise startup fails (disclosure is non-negotiable).

### 6.3 Configuration precedence
1. Explicit CLI flags (highest) — e.g., `--max-revisions`, `--template`, `--niche`.
2. Environment variables / `.env`.
3. Built-in defaults in `Settings`.

### 6.4 Secrets handling
- `.env` is gitignored; only `.env.example` is committed.
- Secrets are **redacted** in logs and in any `provenance`/`config_hash` output (keys replaced with `***`).

### 6.5 Profiles (optional convenience)
Two suggested presets, selectable via `--profile`:
- **`cheap`** — fast generator, `JUDGE_MODE=deterministic` (zero judge tokens), `IMAGE_PROVIDER=none`, `MAX_REVISIONS=1` (for testing/iteration).
- **`quality`** — heavy-tier generator, `JUDGE_MODE=hybrid`, image generation on, `MAX_REVISIONS=3` (for publishing).

### 6.6 Centralized credentials (single source of truth)
- **One file, every secret:** `.env` holds all keys/tokens (LLM, Tavily/Brave, ElevenLabs, Google Image, Pexels/Pixabay, Freesound, Google OAuth, YouTube Data API). Grouped by `# ----------` sections for readability.
- **Optional split:** set `ENV_FILE=secrets/credentials.env` to keep secrets outside the repo root; `Settings` reads whichever path `ENV_FILE` points to (defaults to `.env`).
- **`content-foundry config check`** ([Ch. 17](17-cli-interface.md#17-cli-interface)) loads `Settings`, runs all validators, and prints a **redacted** table (each secret shown as `set ✓` / `missing ✗`, never the value) so you can confirm everything is wired without leaking anything.
- **Never committed:** `.env`, `secrets/`, and `*.env` are gitignored; only `.env.example` is tracked.

---

---
[← Index](README.md) · [← Prev](05-database-schema.md) · [Next →](07-agent-1-data-fetcher.md)
