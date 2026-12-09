"""
tests/test_rr_calculator.py — shared gross/net R/R calculator (B M1-M10)

Expected values derived by hand from the documented formulas.
"""

from __future__ import annotations

import pytest

from src.services.rr_calculator import (
    DEFAULT_ROUND_TRIP_COST_PCT,
    compute_rr,
    compute_rr_gross,
)


class TestRR01_Basic:
    def test_RR01_gross_rr_2x(self):
        # entry=100, stop=96 → risk=4; target=108 → reward=8; gross=2.0
        r = compute_rr(100.0, 96.0, 108.0)
        assert r.rr_gross == pytest.approx(2.0, abs=0.01)

    def test_RR02_net_below_gross(self):
        # net subtracts round-trip cost (100 * 0.585% = 0.585) from reward
        r = compute_rr(100.0, 96.0, 108.0)
        # reward_net = 8 - 0.585 = 7.415; net = 7.415/4 = 1.85
        assert r.rr_net == pytest.approx(1.85, abs=0.01)
        assert r.rr_net < r.rr_gross

    def test_RR03_risk_and_reward_fields(self):
        r = compute_rr(100.0, 96.0, 108.0)
        assert r.risk_per_share == pytest.approx(4.0, abs=0.001)
        assert r.reward_gross_per_share == pytest.approx(8.0, abs=0.001)
        assert r.round_trip_cost_pct == DEFAULT_ROUND_TRIP_COST_PCT


class TestRR04_EdgeCases:
    def test_RR04_zero_risk_returns_none(self):
        r = compute_rr(100.0, 100.0, 108.0)  # risk=0
        assert r.rr_gross is None and r.rr_net is None

    def test_RR05_negative_risk_returns_none(self):
        r = compute_rr(100.0, 105.0, 108.0)  # stop above entry
        assert r.rr_gross is None

    def test_RR06_none_inputs(self):
        r = compute_rr(None, 96.0, 108.0)
        assert r.rr_gross is None and r.rr_net is None

    def test_RR07_custom_cost(self):
        # With 0 cost, net == gross
        r = compute_rr(100.0, 96.0, 108.0, round_trip_cost_pct=0.0)
        assert r.rr_net == r.rr_gross


class TestRR08_BackwardCompat:
    def test_RR08_gross_helper_matches(self):
        # compute_rr_gross must equal the old _compute_rr behavior
        assert compute_rr_gross(100.0, 96.0, 108.0) == pytest.approx(2.0, abs=0.01)

    def test_RR09_gross_helper_none_on_invalid(self):
        assert compute_rr_gross(100.0, 100.0, 108.0) is None

    def test_RR10_main_delegates_to_shared(self):
        # main._compute_rr must delegate to the shared helper and agree.
        from main import _compute_rr

        assert _compute_rr(100.0, 96.0, 108.0) == compute_rr_gross(100.0, 96.0, 108.0)
