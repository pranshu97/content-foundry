"""Unit: budget spend estimator and CreditMonitor hard-cap tracking."""

from __future__ import annotations

from content_foundry.safeguards import CreditMonitor, estimate_cost


def test_estimate_cost_positive():
    assert estimate_cost("claude-sonnet-4-20250514", 1000, 1000) > 0
    assert estimate_cost("unknown-model", 1000, 0) > 0


def test_credit_monitor_records_spend_and_computes_percentage():
    monitor = CreditMonitor(budget_usd=10.0, month_to_date_usd=2.5)
    assert monitor.pct_used == 25.0
    added = monitor.record("claude-sonnet-4-20250514", 1000, 1000)
    assert added > 0
    assert monitor.month_to_date_usd > 2.5


def test_credit_monitor_over_budget_flag():
    monitor = CreditMonitor(budget_usd=1.0, month_to_date_usd=0.5)
    assert monitor.over_budget is False
    monitor.month_to_date_usd = 1.0
    assert monitor.over_budget is True
