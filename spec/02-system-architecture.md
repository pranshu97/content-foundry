## 2. System Architecture

### 2.1 Architectural style
A **linear, artifact-passing pipeline** with seven stages (three content stages + four production/publishing stages). Each stage is a pure function of its input artifact plus configuration: `stage(input_artifact, config) -> output_artifact`. Stages communicate **only** through versioned JSON artifacts (and referenced media files) persisted to disk and the database. This is what makes the system resumable, testable, and inspectable.

### 2.2 Data flow diagram

```mermaid
flowchart TD
    subgraph Sources["External Data Sources"]
        A1[DuckDuckGo Web Search]
        A2[Tavily / Brave Fallback]
        A3[Creator --data / --instructions]
    end

    Sources --> DF["Agent 1: Data Fetcher"]
    DF -->|data_brief.json| SG["Agent 2: Script Generator"]
    SG -->|script.json| JG["Agent 3: Judge"]
    JG -->|judge_report.json| DEC{Verdict}

    DEC -->|REVISE| SG
    DEC -->|FAIL / Template Fatigue| SG2["Regenerate w/ forced structural shift"]
    SG2 --> JG
    JG -.->|report / package.md| HUMAN["Operator Review (CLI + Studio)"]

    DEC -->|PASS gate| TTS["Agent 4: Voiceover / TTS"]
    TTS -->|voiceover.json + narration.mp3| VIS["Agent 5: Visuals & Thumbnail"]
    VIS -->|visuals.json + images/captions| REN["Agent 6: Video Renderer"]
    REN -->|video.mp4| PUB["Agent 7: YouTube Publisher"]
    PUB -->|publish_result.json| YT["YouTube (Private/Unlisted draft + disclosure set)"]
    YT -.->|final go-live OK| HUMAN
```

> **Pre-pipeline idea selection (optional):** before Agent 1, an idea step chooses the run's topic — the
> Brainstormer proposes candidate angles and, when `IDEA_MINING_ENABLED=true`, the Idea Miner adds
> *proven* outlier topics discovered via the YouTube Data API (videos whose views far exceed their own
> channel's median). The chosen idea (persisted to `ideas.json`) focuses the Data Fetcher and Script
> Generator. Best-effort: any failure falls back to the brainstormed / `--idea` topic and never blocks a run.

### 2.3 The artifact contract (resumability backbone)
Every stage reads one artifact and writes one artifact. Because each artifact is a self-contained, schema-validated JSON file, the operator can:
1. Run only stage 1, inspect/edit `DataBrief.json`, then run stage 2 with that file as input.
2. Skip stage 1 entirely by hand-authoring a `DataBrief.json`.
3. Re-run only the Judge against an externally edited `Script.json`.

Each artifact carries a `schema_version`, the `run_id`, the producing `stage`, and a `provenance` block (what produced it, when, with which model/config hash).

### 2.4 Run lifecycle
- A **Run** = one end-to-end effort to produce a published video, identified by a short sequential `run_id` (4 digits, e.g. `0001`, `0002` — the next number after the highest existing run folder). `attempt_id`/`artifact_id` remain ULIDs internally.
- A run moves through states: `CREATED → FETCHED → GENERATED → JUDGED → APPROVED → VOICED → VISUALIZED → RENDERED → PUBLISHED`, with `REVISING` (Generator⇄Judge loop) and `FAILED` as branches.
- The Judge verdict `PASS` is a **hard gate**: the production stages (4–7) run only after approval.
- The **revision loop** (Generator ⇄ Judge) is bounded by `MAX_REVISIONS` (default 3). Each revision is a new attempt linked to the same run, preserving full history — and **edits the previous draft** (the Generator is given its last script + the Judge's targeted feedback) rather than regenerating from scratch, so fixes accumulate instead of oscillating.
- All artifacts and media for a run live under `output/runs/<run_id>/` (JSON artifacts at the top level, media under `assets/`).

### 2.5 Component responsibilities
| Component | Responsibility | Key boundary |
|-----------|----------------|--------------|
| **Orchestrator** | Sequences stages, manages run state, enforces revision loop, budget cap & resumability | Knows nothing about *how* each agent works |
| **Agents** | Each owns one transformation; LLM-backed where relevant | Pure-ish: input artifact → output artifact |
| **LLM Provider layer** | Abstracts Gemini/Claude/OpenAI/Local behind one interface; retries, fallback | Agents never call SDKs directly |
| **Data Source layer** | Domain-agnostic web search behind a `DataSource` interface | Generator/Judge never touch the network |
| **Media Provider layer** | Abstracts TTS, Google image-gen, B-roll & FFmpeg render behind interfaces | Production agents never call vendor SDKs directly |
| **Publishing layer** | YouTube OAuth + `videos.insert`; sets privacy, disclosure & post-privacy comments | The only component that touches the channel |
| **Persistence** | DB (run/artifact metadata) + filesystem (artifact & media bodies) | Single source of truth for run state |
| **CLI** | Thin Typer entry points (`run`, `report`, `status`, `shots`, `thumbnail`, …) | Thin — no business logic |
| **Safeguards** | Grounding, synthetic-content disclosure gate & `CreditMonitor` hard budget cap | Enforced deterministically in code |

### 2.6 Design principles
- **Determinism where possible:** Fixed seeds/temperature config, content-hash provenance, so a run is reproducible and auditable.
- **LLM only where it adds value (cost discipline):** The expensive LLM is reserved for the one task it is uniquely good at — **creative script writing (Agent 2)**. Data distillation (Agent 1), most of the Judge's rubric, and visual-prompt building are **deterministic code**: free, faster, and hallucination-proof. The Judge's four subjective dimensions use a single optional LLM call (`JUDGE_MODE`), skipped entirely when a deterministic gate already fails.
- **Fail loud, fail isolated:** A failing data source degrades gracefully (partial brief) rather than crashing the run; an LLM failure retries then surfaces a clear error.
- **Separation of concerns:** Network ⊥ generation ⊥ evaluation ⊥ orchestration. Each is independently testable with mocks.
- **Everything is an artifact:** If it matters, it is a persisted, schema-validated JSON file you can read, diff, and edit by hand.

---

---
[← Index](README.md) · [← Prev](01-project-overview-goals.md) · [Next →](03-technology-stack-dependencies.md)
