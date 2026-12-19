"""Token spend estimation and monthly budget cap tracking."""

from __future__ import annotations

# Rough USD per 1K tokens (input, output). Used for estimated monthly spend tracking.
PRICE_TABLE: dict[str, tuple[float, float]] = {
    "claude-sonnet-4-20250514": (0.003, 0.015),
    "claude-3-5-haiku-20241022": (0.0008, 0.004),
    "gpt-4o": (0.005, 0.015),
    "gpt-4o-mini": (0.00015, 0.0006),
    "default": (0.003, 0.015),
}


def estimate_cost(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    in_price, out_price = PRICE_TABLE.get(model, PRICE_TABLE["default"])
    return (prompt_tokens / 1000.0) * in_price + (completion_tokens / 1000.0) * out_price


class CreditMonitor:
    """Storage-agnostic monthly spend tracker driving ``ENFORCE_BUDGET_CAP``."""

    def __init__(
        self,
        *,
        budget_usd: float,
        month_to_date_usd: float = 0.0,
    ) -> None:
        self._budget = max(budget_usd, 0.0001)
        self.month_to_date_usd = month_to_date_usd

    @property
    def pct_used(self) -> float:
        return 100.0 * self.month_to_date_usd / self._budget

    @property
    def over_budget(self) -> bool:
        """True once estimated month-to-date spend has reached the budget (drives the hard cap)."""
        return self.month_to_date_usd >= self._budget

    def record(self, model: str, prompt_tokens: int, completion_tokens: int) -> float:
        cost = estimate_cost(model, prompt_tokens, completion_tokens)
        self.month_to_date_usd += cost
        return cost
