## 25. Budget Cap & Spend Tracking

> **v1.1.0 update:** Outbound Telegram push notifications (`notifications/` / `content-foundry notify-test`) were retired; deterministic monthly spend tracking and the hard `ENFORCE_BUDGET_CAP` circuit breaker live in `src/content_foundry/safeguards/budget.py`.

### 25.1 Purpose
Prevent runaway API spend cleanly in code without external alerting infrastructure. Every LLM call and paid media synthesis can be recorded into SQLite (`spend_ledger`) and checked before starting a new run.

### 25.2 `CreditMonitor` & `estimate_cost` (`safeguards/budget.py`)
```python
def estimate_cost(model: str, prompt_tokens: int, completion_tokens: int) -> float: ...

class CreditMonitor:
    def __init__(self, repo: Repository, settings: Settings) -> None: ...
    def record(self, provider: str, cost_usd: float, run_id: str | None = None, period: str | None = None) -> float: ...
```
- `PRICE_TABLE` maps active Gemini, Claude, and OpenAI model prefixes (per-1K input/output tokens) and treats local/free models (`ollama`, `local`, free Gemini text tier) cleanly.
- `Repository.monthly_spend(period="YYYY-MM")` sums recorded `spend_ledger` rows for the current UTC month.

### 25.3 Hard budget cap (`ENFORCE_BUDGET_CAP`)
- Configured via `.env`:
  - `MONTHLY_BUDGET_USD=25.0`
  - `ENFORCE_BUDGET_CAP=false` (set `true` to enforce a hard pre-run stop)
- When `ENFORCE_BUDGET_CAP=true` and `MONTHLY_BUDGET_USD > 0`, `Orchestrator._check_budget()` queries `monthly_spend(period)` at run start and raises `BudgetExceededError` before any paid LLM, TTS, or image call executes if the monthly ceiling has been reached.

---
[← Index](README.md) · [← Prev](24-sample-output-examples.md) · [Next →](26-shorts-support.md)
