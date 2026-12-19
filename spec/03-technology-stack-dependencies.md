## 3. Technology Stack & Dependencies

### 3.1 Language & runtime
- **Python 3.11+** (required for modern typing + `tomllib`). Single-language codebase keeps the agent/LLM ecosystem first-class.

### 3.2 Core libraries
| Concern | Library | Why |
|---------|---------|-----|
| LLM — Google Gemini | `httpx` (REST) | Primary model-chain provider (`GoogleProvider`, best-first fallback across free/pro tiers) |
| LLM — Anthropic | `anthropic` | Alternative primary/fallback provider (Claude) |
| LLM — OpenAI / Local | `openai` | OpenAI + any OpenAI-compatible local server (Ollama, LM Studio, vLLM) |
| Data validation / schemas | `pydantic>=2` | All artifacts are Pydantic models ⇒ free JSON (de)serialization + validation |
| Settings / config | `pydantic-settings` | Typed env-var loading from `.env` |
| HTTP client | `httpx` | Async-capable, modern, used by providers & search |
| Database ORM | `SQLAlchemy>=2` | Run/artifact metadata persistence |
| DB engine (default) | `sqlite3` (stdlib) | Zero-config, file-based, single-operator friendly |
| CLI framework | `typer` | Declarative, typed CLI with great UX |
| Retry/backoff | `tenacity` | Resilient network + LLM calls |
| Structured logging | `structlog` | JSON logs, run-scoped context |
| Rich CLI output | `rich` | Tables, progress, readable reports in terminal |
| IDs | `python-ulid` | Sortable `attempt_id`/`artifact_id` (the `run_id` is a sequential 4-digit number) |
| TTS narration | `elevenlabs`, `edge-tts` (free) | Voiceover with word-level timings |
| Voice cloning (TTS) | `chatterbox-tts` + `torch`/`torchaudio` | Free zero-shot cloning of your own voice (MIT); GPU via the CUDA `cu124` torch build |
| Voice cloning (TTS, alt) | `indextts` (IndexTTS-2, Apache-2.0) | Free cloning with emotion disentangled from timbre. Installed in a **separate venv** and driven through a subprocess worker: it needs numpy>=2 while this package pins numpy<2 for Chatterbox/diffusers |
| Number & year prosody | `num2words` | Expands numerals, currencies, calendar years (`2026` → `"twenty twenty six"`), and compounds cleanly for neural TTS |
| Animated motion graphics | `playwright` (headless Chromium) | Renders all 7 deterministic 1080p30 dark-mode HTML/CSS/SVG templates directly into FFmpeg (`yuv420p` TV range) |
| Image generation | Google AI Studio REST (`httpx`) | Thumbnail + per-scene visuals (`GoogleImage`, isolated `GOOGLE_IMAGE_API_KEY`) |
| Stock B-roll | Pexels + Pixabay APIs via `httpx` | Free background footage (multi-source, aggregated for variety) |
| Web search (data source) | `ddgs` (DuckDuckGo) + Tavily/Brave via `httpx` | Domain-agnostic topic research |
| Sound effects & studio bed | `pydub` | Overlay SFX, UI ticks, and `-30 dB` ambient bed onto lossless PCM WAV |
| Image/text overlay | `Pillow` | Thumbnail & badge composition |
| Video assembly | `ffmpeg` via `ffmpeg-python` | Render hardware/CPU H.264 + `48 kHz` AAC + captions/overlays |
| YouTube upload | `google-api-python-client`, `google-auth-oauthlib` | OAuth + Data API v3 `videos.insert` |

### 3.3 Dev / test tooling
| Concern | Library |
|---------|---------|
| Test runner | `pytest` |
| Mocking | `pytest-mock` |
| HTTP mocking | `respx` (httpx-native) |
| Coverage | `pytest-cov` |
| Formatting | `ruff format` |
| Linting | `ruff` |
| Type checking | `mypy` |
| Pre-commit hooks | `pre-commit` + `scripts/check_no_secrets.py` |

### 3.4 Provider abstraction (no vendor lock-in)
All model access goes through an internal `LLMProvider` protocol with four concrete implementations (`GoogleProvider`, `AnthropicProvider`, `OpenAIProvider`, `LocalLLMProvider`) and a `FallbackProvider` that tries primary then secondary. Agents depend on the protocol, **never** on a vendor SDK directly. Swapping models is a config change, not a code change.

### 3.5 Data-source abstraction
All external data access goes through a `DataSource` protocol (`fetch() -> list[NormalizedSignal]`):
- **Web search (`search` — domain-agnostic):** queries the run's topic (niche + idea) across relevance-ranked facets so **any** niche works out of the box. Free via DuckDuckGo (no key); optional Tavily/Brave keys chain automatically on rate-limit or empty results.

### 3.5a Media & publishing abstractions
Production agents depend only on these protocols, never on a concrete vendor:
- **`TTSProvider`** → `ElevenLabsTTS`, `EdgeTTS` (free), `ChatterboxTTS` (free zero-shot **voice cloning**, MIT; local CPU/CUDA), `IndexTTS2` (out-of-process emotion-disentangled voice cloning). Returns audio bytes + optional word timings.
- **`ImageProvider`** → `GoogleImage` (best-first model chain, isolated `GOOGLE_IMAGE_API_KEY`), or `None` (`IMAGE_PROVIDER=none`).
- **`RenderBackend`** → `FfmpegBackend` (`h264_nvenc`/`h264_qsv`/`h264_amf` → `libx264` auto-fallback, `loudnorm`, `atempo`, `zoompan`, spatial B-roll reframe, Like/Subscribe/avatar overlays).
- **`BrollClient`** → `PexelsBrollClient` + `PixabayBrollClient` aggregated by `MultiBrollClient` (`NullBrollClient` when no key is set).
- **`SearchProvider`** → `DuckDuckGoProvider` (default, no key), `TavilyProvider`, `BraveProvider`, chained via `FallbackSearchProvider`.
- **`SfxClient`** → `SfxLibrary` (local `data/sounds` match + optional Freesound download) or `NullSfxClient`, gated by `SFX_ENABLED`.
- **`Publisher`** → `YouTubePublisher` (OAuth, privacy-gated upload, disclosure flag, post-privacy comments).

> **System dependencies:** `ffmpeg` must be installed and on `PATH` (or set `FFMPEG_PATH`), and `playwright install chromium` run once for the 7 motion-graphics templates.

### 3.6 `requirements.txt` (authoritative)
See root [`requirements.txt`](../requirements.txt) and [`pyproject.toml`](../pyproject.toml) for the exact pinned runtime and dev dependencies.

### 3.7 External accounts / keys required
- Google AI Studio key (`GOOGLE_API_KEY`, free tier) — or Anthropic / OpenAI / local Ollama.
- Optional isolated Google image key (`GOOGLE_IMAGE_API_KEY`) if using `IMAGE_PROVIDER=google`.
- Optional Tavily / Brave search keys (`TAVILY_API_KEY`, `BRAVE_API_KEY`).
- Optional ElevenLabs API key (`ELEVENLABS_API_KEY`) if using `TTS_PROVIDER=elevenlabs` (Edge / Chatterbox / IndexTTS-2 are free).
- Optional Pexels / Pixabay keys (`PEXELS_API_KEY`, `PIXABAY_API_KEY`) for stock B-roll.
- Google OAuth client secrets (`client_secrets.json`) for YouTube Data API v3 uploads, plus optional read-only `YOUTUBE_API_KEY` for outlier idea mining.
All keys are supplied via environment variables (see [Chapter 6](06-environment-variables-configuration.md#6-environment-variables--configuration)); none are hard-coded.

---

---
[← Index](README.md) · [← Prev](02-system-architecture.md) · [Next →](04-full-file-directory-structure.md)
