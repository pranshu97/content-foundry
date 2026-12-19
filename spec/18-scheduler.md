## 18. Scheduler (External OS / CI Cron)

> **v1.1.0 update:** The in-process `APScheduler` daemon (`scheduler.py` / `content-foundry schedule`) was retired in favor of standard OS or CI cron invoking `content-foundry run` directly — eliminating a persistent background Python daemon and the `APScheduler` dependency while keeping the exact same single-command contract.

### 18.1 Recommended unattended setup
Invoke the CLI directly from `systemd` timer, Linux/macOS `crontab`, Windows Task Scheduler, or GitHub Actions schedule:
```bash
# Example weekly cron (Mondays 09:00) — uploads as Private draft for Studio review
0 9 * * 1 cd /path/to/content-foundry && content-foundry run --publish
```
- Keep `PUBLISH_MODE=draft` (and `YOUTUBE_PRIVACY_STATUS=private`) in unattended mode so uploads stay **Private** awaiting the operator's go-live review in YouTube Studio.
- Each run writes its full state, attempts, and spend into `data/content_foundry.db` and `output/runs/<run_id>/package.md`.

---

---
[← Index](README.md) · [← Prev](17-cli-interface.md) · [Next →](19-output-package-format-specification.md)
