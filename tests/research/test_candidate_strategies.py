"""Tests for candidate strategy pre-registration and eligibility logic."""

from datetime import date

import pytest

from src.research.candidate_strategies import (
    REGISTRATION_DATE,
    REQUIRED_SIGNAL,
    RS60_Q1_THRESHOLD,
    SCORE_Q3_HIGH,
    SCORE_Q3_LOW,
    STRATEGIES,
    STRATEGY_VERSION,
    PriceHistory,
    check_eligibility,
)

# ── Registration constants ─────────────────────────────────────────────────────


class TestRegistrationConstants:
    def test_registration_date_set(self):
        assert REGISTRATION_DATE == date(2026, 12, 14)

    def test_rs60_threshold_is_round_number(self):
        assert RS60_Q1_THRESHOLD == 5.0

    def test_score_q3_range(self):
        assert SCORE_Q3_LOW == 68.0
        assert SCORE_Q3_HIGH == 72.0

    def test_required_signal_is_strong_buy(self):
        assert REQUIRED_SIGNAL == "strong_buy"

    def test_strategy_version(self):
        assert STRATEGY_VERSION == "v1.0"

    def test_all_strategies_defined(self):
        assert set(STRATEGIES.keys()) == {"C1", "C2", "C3"}

    def test_c1_has_concentration_warning(self):
        assert "EXTREME CONCENTRATION" in STRATEGIES["C1"]["warning"]

    def test_all_strategies_have_in_sample_alpha(self):
        for sid, s in STRATEGIES.items():
            assert "in_sample_alpha_pct" in s, f"{sid} missing in_sample_alpha_pct"
            assert "in_sample_n" in s, f"{sid} missing in_sample_n"


# ── Eligibility: buy signal always rejected ───────────────────────────────────


class TestEligibilityBuyRejected:
    def test_buy_signal_rejected_regardless_of_rs60(self):
        result = check_eligibility(
            "2603", date(2026, 12, 15), "buy", "pullback_buy", 70.0, -10.0
        )
        assert result == {"C1": False, "C2": False, "C3": False}

    def test_buy_signal_rejected_regardless_of_score(self):
        result = check_eligibility(
            "2603", date(2026, 12, 15), "buy", "breakout", 70.0, 3.0
        )
        assert result == {"C1": False, "C2": False, "C3": False}


# ── C2: strong_buy + RS60 Q1 ──────────────────────────────────────────────────


class TestC2Eligibility:
    def test_sb_rs60_below_threshold_qualifies(self):
        result = check_eligibility(
            "2603", date(2026, 12, 15), "strong_buy", "breakout", 65.0, 4.0
        )
        assert result["C2"] is True

    def test_sb_rs60_exactly_at_threshold_qualifies(self):
        result = check_eligibility(
            "2603", date(2026, 12, 15), "strong_buy", "breakout", 65.0, 5.0
        )
        assert result["C2"] is True

    def test_sb_rs60_above_threshold_disqualifies(self):
        result = check_eligibility(
            "2603", date(2026, 12, 15), "strong_buy", "breakout", 65.0, 5.1
        )
        assert result["C2"] is False

    def test_sb_rs60_missing_disqualifies(self):
        result = check_eligibility(
            "2603", date(2026, 12, 15), "strong_buy", "breakout", 65.0, None
        )
        assert result["C2"] is False

    def test_sb_rs60_strongly_negative_qualifies(self):
        result = check_eligibility(
            "2603", date(2026, 12, 15), "strong_buy", "trending", 70.0, -18.5
        )
        assert result["C2"] is True


# ── C1: strong_buy + pullback_buy + RS60 Q1 ──────────────────────────────────


class TestC1Eligibility:
    def test_triple_match_qualifies(self):
        result = check_eligibility(
            "2603", date(2026, 12, 15), "strong_buy", "pullback_buy", 70.0, -5.0
        )
        assert result["C1"] is True
        assert result["C2"] is True  # C1 is subset of C2

    def test_sb_rs60q1_but_not_pullback_buy(self):
        result = check_eligibility(
            "2603", date(2026, 12, 15), "strong_buy", "breakout", 70.0, -5.0
        )
        assert result["C1"] is False
        assert result["C2"] is True

    def test_sb_pullback_buy_but_rs60_above_threshold(self):
        result = check_eligibility(
            "2603", date(2026, 12, 15), "strong_buy", "pullback_buy", 70.0, 10.0
        )
        assert result["C1"] is False

    def test_c1_requires_rs60_not_missing(self):
        result = check_eligibility(
            "2603", date(2026, 12, 15), "strong_buy", "pullback_buy", 70.0, None
        )
        assert result["C1"] is False


# ── C3: strong_buy + score 68-72 ─────────────────────────────────────────────


class TestC3Eligibility:
    def test_score_in_range_qualifies(self):
        for score in [68.0, 70.0, 72.0]:
            result = check_eligibility(
                "2603", date(2026, 12, 15), "strong_buy", "breakout", score, 20.0
            )
            assert result["C3"] is True, f"score {score} should qualify"

    def test_score_below_range_disqualifies(self):
        result = check_eligibility(
            "2603", date(2026, 12, 15), "strong_buy", "breakout", 67.9, 20.0
        )
        assert result["C3"] is False

    def test_score_above_range_disqualifies(self):
        result = check_eligibility(
            "2603", date(2026, 12, 15), "strong_buy", "breakout", 72.1, 20.0
        )
        assert result["C3"] is False

    def test_score_missing_disqualifies(self):
        result = check_eligibility(
            "2603", date(2026, 12, 15), "strong_buy", "breakout", None, 20.0
        )
        assert result["C3"] is False

    def test_c3_independent_of_rs60(self):
        # C3 does not require RS60 Q1
        result = check_eligibility(
            "2603", date(2026, 12, 15), "strong_buy", "trending", 70.0, 50.0
        )
        assert result["C3"] is True
        assert result["C2"] is False  # RS60 too high


# ── Independence: C1/C2/C3 can fire independently ────────────────────────────


class TestStrategyIndependence:
    def test_c3_only(self):
        # score in Q3, RS60 too high for C2
        result = check_eligibility(
            "1234", date(2026, 12, 15), "strong_buy", "trending", 70.0, 30.0
        )
        assert result == {"C1": False, "C2": False, "C3": True}

    def test_c2_only(self):
        # RS60 Q1, score NOT in 68-72
        result = check_eligibility(
            "1234", date(2026, 12, 15), "strong_buy", "trending", 65.0, -5.0
        )
        assert result == {"C1": False, "C2": True, "C3": False}

    def test_all_three_simultaneously(self):
        # pullback_buy + SB + RS60 Q1 + score in Q3
        result = check_eligibility(
            "1234", date(2026, 12, 15), "strong_buy", "pullback_buy", 70.0, -5.0
        )
        assert result == {"C1": True, "C2": True, "C3": True}

    def test_none_qualify(self):
        result = check_eligibility(
            "1234", date(2026, 12, 15), "strong_buy", "breakout", 65.0, 20.0
        )
        assert result == {"C1": False, "C2": False, "C3": False}


# ── PriceHistory: RS computation ──────────────────────────────────────────────


class TestPriceHistory:
    def _make_ph(self, sid_data: dict) -> PriceHistory:
        """Build a PriceHistory with synthetic data."""
        ph = PriceHistory()
        for sid, prices in sid_data.items():
            ph._sid_prices[sid] = prices
            ph._sid_dates[sid] = sorted(prices.keys())
        return ph

    def _make_dates(self, n: int, start="2026-01-01"):
        """Generate n sequential dates."""
        from datetime import date, timedelta

        d = date.fromisoformat(start)
        result = {}
        for i in range(n):
            result[d + timedelta(days=i)] = 100.0 + i * 0.1
        return result

    def _seq_prices(self, n: int, base_price: float = 100.0, step: float = 0.1) -> dict:
        """Generate n sequential dates starting from 2026-07-01."""
        from datetime import timedelta

        start = date(2026, 7, 1)
        return {start + timedelta(days=i): base_price + i * step for i in range(n)}

    def test_rs_zero_when_same_return(self):
        prices = self._seq_prices(70, 100.0, 0.1)
        ph = self._make_ph({"2603": prices, "0050": dict(prices)})
        sig = sorted(prices.keys())[69]
        rs = ph.compute_rs("2603", sig, n=60)
        assert rs == pytest.approx(0.0, abs=0.1)

    def test_rs_negative_when_stock_underperforms(self):
        from datetime import timedelta

        start = date(2026, 7, 1)
        stock_prices = {start + timedelta(days=i): 100.0 for i in range(70)}
        bench_prices = {start + timedelta(days=i): 100.0 + i * 0.5 for i in range(70)}
        ph = self._make_ph({"2603": stock_prices, "0050": bench_prices})
        sig = start + timedelta(days=69)
        rs = ph.compute_rs("2603", sig, n=60)
        assert rs is not None and rs < 0

    def test_rs_none_when_insufficient_history(self):
        from datetime import timedelta

        start = date(2026, 10, 1)
        prices = {start + timedelta(days=i): 100.0 + i for i in range(30)}
        ph = self._make_ph({"2603": prices, "0050": dict(prices)})
        sig = start + timedelta(days=29)
        rs = ph.compute_rs("2603", sig, n=60)
        assert rs is None

    def test_rs_none_when_stock_missing(self):
        prices = self._seq_prices(70)
        ph = self._make_ph({"0050": prices})
        sig = sorted(prices.keys())[69]
        rs = ph.compute_rs("MISSING", sig, n=60)
        assert rs is None

    def test_rs_point_in_time_uses_signal_date_only(self):
        from datetime import timedelta

        prices = self._seq_prices(70, 100.0, 0.0)  # flat
        sig = sorted(prices.keys())[69]
        # Inject a future date spike (after sig_date)
        future = sig + timedelta(days=5)
        prices_with_spike = dict(prices)
        prices_with_spike[future] = 999.0
        ph = self._make_ph({"2603": prices_with_spike, "0050": dict(prices)})
        rs = ph.compute_rs("2603", sig, n=60)
        assert rs == pytest.approx(0.0, abs=0.1)
