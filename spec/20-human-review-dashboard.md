## 20. Human Review & Inspection

> **v1.1.0 update:** The standalone Streamlit app (`dashboard/app.py` / `content-foundry dashboard`) was retired in favor of direct CLI inspection plus each run's self-contained `package.md` + YouTube Studio draft review.

### 20.1 Review workflow
The operator stays out of the writing loop and spot-checks finished runs in seconds using three built-in surfaces:
1. **CLI run overview & rubric report:**
   - `content-foundry list` — recent runs with state, niche, template, and timestamps.
   - `content-foundry status --run-id <id>` — run state, attempt count, and artifact paths.
   - `content-foundry report --run-id <id>` — per-dimension Judge scores, weighted total, hard-gate flags, and specific justifications.
2. **Self-contained run bundle (`output/runs/<run_id>/package.md`):**
   - Contains the chosen title, copy-paste YouTube description (with timestamps, Fenzo AI & curated resource links, and bottom `Sources:` URLs), full spoken script with citation map, `assets/thumbnail.png`, and `assets/video.mp4`.
3. **Final go-live in YouTube Studio:**
   - `content-foundry publish --run-id <id>` uploads as a **Private** draft (`PUBLISH_MODE=draft`, `selfDeclaredMadeForKids=false`, `containsSyntheticMedia=true`). The operator previews the draft in YouTube Studio and flips visibility to Public when satisfied.

---

---
[← Index](README.md) · [← Prev](19-output-package-format-specification.md) · [Next →](21-error-handling-strategy.md)
