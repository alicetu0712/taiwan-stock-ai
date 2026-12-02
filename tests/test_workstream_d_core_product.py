"""
tests/test_workstream_d_core_product.py — AUTH-78C10-C Workstream D

Core product correctness assessment using synthetic deterministic datasets.
Expected values computed independently from the production functions under test.

Coverage:
  D1  Market data / technical calculations (MA, RSI, scoring)
  D2  Screening / Decision Center (decision_label, entry_quality)
  D3  Risk management deductions (_technical_risk, _liquidity_risk, _company_risk)
  D4  Backtest / return calculations (compute_horizon_bundle, scoring buckets)
  D5  Live monitor / execution guidance (evaluate_execution_guidance)

Design constraints:
  - All expected values are derived by hand from the documented formulas.
  - No production database access.
  - No production functions used to generate their own expected results.
"""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

# ---------------------------------------------------------------------------
# D1 — Market Data / Technical Calculations
# ---------------------------------------------------------------------------


class TestD1MACalculations:
    """
    D1-01 to D1-04: Verify MA5/10/20/60 values and structure-scoring branch.

    Synthetic data: linearly increasing close [1, 2, ..., 65] (n=65).

    Independently-derived expected values:
      MA5  = mean([61..65]) = 63.0
      MA10 = mean([56..65]) = 60.5
      MA20 = mean([46..65]) = 55.5
      MA60 = mean([6..65])  = 35.5

    MA structure branch: ma5(63) > ma10(60.5) > ma20(55.5) > ma60(35.5)
      → "完美多頭排列" → score += 7, trend = "bullish"
    """

    _CLOSE = np.arange(1.0, 66.0)  # [1.0, 2.0, ..., 65.0], n=65

    def _analyzer(self):
        from src.analyzers.technical import TechnicalAnalyzer

        return TechnicalAnalyzer()

    def test_D1_01_ma5_value(self):
        ta = self._analyzer()
        _, _, ma_vals, _, _ = ta._analyze_ma(self._CLOSE)
        expected_ma5 = float(np.mean(self._CLOSE[-5:]))  # 63.0
        assert ma_vals["ma5"] == pytest.approx(expected_ma5, rel=1e-9)

    def test_D1_02_ma20_value(self):
        ta = self._analyzer()
        _, _, ma_vals, _, _ = ta._analyze_ma(self._CLOSE)
        expected_ma20 = float(np.mean(self._CLOSE[-20:]))  # 55.5
        assert ma_vals["ma20"] == pytest.approx(expected_ma20, rel=1e-9)

    def test_D1_03_ma60_value(self):
        ta = self._analyzer()
        _, _, ma_vals, _, _ = ta._analyze_ma(self._CLOSE)
        expected_ma60 = float(np.mean(self._CLOSE[-60:]))  # 35.5
        assert ma_vals["ma60"] == pytest.approx(expected_ma60, rel=1e-9)

    def test_D1_04_bullish_alignment_gives_trend_bullish(self):
        """Perfect bullish MA alignment must yield trend='bullish' and score >= 7."""
        ta = self._analyzer()
        score, trend, _, _, _ = ta._analyze_ma(self._CLOSE)
        assert trend == "bullish"
        # Score starts at 7 for structure; price above MA20 adds 2, above MA60 adds 2
        # MA slope up adds 2+1; deviation 17% subtracts 2 → total = 12
        assert score == pytest.approx(12.0, abs=0.1)

    def test_D1_05_deviation_calculated_correctly(self):
        """Deviation = (close - MA20) / MA20 * 100.  With linear [1..65]: expect 17.12%."""
        ta = self._analyzer()
        _, _, ma_vals, deviation, _ = ta._analyze_ma(self._CLOSE)
        expected_dev = round(
            (65.0 - float(np.mean(self._CLOSE[-20:])))
            / float(np.mean(self._CLOSE[-20:]))
            * 100,
            2,
        )
        assert deviation == pytest.approx(expected_dev, rel=1e-5)

    def test_D1_06_slope_direction_up_on_rising_data(self):
        """Rising data must produce slope_direction='up'."""
        ta = self._analyzer()
        _, _, _, _, slope = ta._analyze_ma(self._CLOSE)
        assert slope == "up"

    def test_D1_07_bearish_alignment_gives_trend_bearish(self):
        """Perfectly declining sequence must yield trend='bearish'."""
        ta = self._analyzer()
        # Declining [65, 64, ..., 1]
        declining = np.arange(65.0, 0.0, -1.0)  # n=65
        _, trend, _, _, _ = ta._analyze_ma(declining)
        assert trend == "bearish"


class TestD1RSI:
    """D1-08 to D1-10: RSI boundary conditions."""

    def _analyzer(self):
        from src.analyzers.technical import TechnicalAnalyzer

        return TechnicalAnalyzer()

    def test_D1_08_all_gains_returns_100(self):
        """When every day is a gain, RSI must equal 100.0."""
        ta = self._analyzer()
        # 16 elements: 15 deltas, all positive
        close = np.arange(100.0, 116.0)
        rsi = ta._calc_rsi(close)
        assert rsi == 100.0

    def test_D1_09_all_losses_returns_0(self):
        """When every day is a loss, RSI must equal 0.0."""
        ta = self._analyzer()
        close = np.arange(115.0, 99.0, -1.0)  # declining
        rsi = ta._calc_rsi(close)
        assert rsi == 0.0

    def test_D1_10_insufficient_data_returns_none(self):
        """With fewer than period+1 (15) data points, RSI must return None."""
        ta = self._analyzer()
        close = np.arange(100.0, 114.0)  # 14 elements: only 13 deltas
        rsi = ta._calc_rsi(close)
        assert rsi is None

    def test_D1_11_rsi_in_valid_range(self):
        """RSI must be in [0, 100] for any well-formed input."""
        ta = self._analyzer()
        # Alternating up/down
        close = np.array([100.0 + (i % 2) * 2 for i in range(30)])
        rsi = ta._calc_rsi(close)
        assert rsi is not None
        assert 0.0 <= rsi <= 100.0


# ---------------------------------------------------------------------------
# D2 — Screening / Decision Center
# ---------------------------------------------------------------------------


class TestD2DecisionLabel:
    """
    D2-01 to D2-08: Verify decision_label() translation logic.

    Expected behavior (PRD Decision Center):
      sell OR breakdown → SELL
      reduce            → REDUCE
      buy/strong_buy + ma20_gap > 5% → WAIT_PULLBACK (is_override=True)
      buy/strong_buy + ma20_gap ≤ 5% → BUY / STRONG_BUY
      anything else     → WAIT
    """

    def _label(self, r: dict) -> dict:
        from src.engines.decision import decision_label

        return decision_label(r)

    def test_D2_01_sell_signal_gives_sell(self):
        r = {"trade_signal": "sell", "setup_type": "none", "ma20_gap": 0.0}
        result = self._label(r)
        assert result["code"] == "sell"
        assert result["is_override"] is False

    def test_D2_02_breakdown_setup_gives_sell(self):
        """breakdown setup must give SELL regardless of trade_signal."""
        r = {"trade_signal": "buy", "setup_type": "breakdown", "ma20_gap": 0.0}
        result = self._label(r)
        assert result["code"] == "sell"
        assert result["is_override"] is False

    def test_D2_03_reduce_signal_gives_reduce(self):
        r = {"trade_signal": "reduce", "setup_type": "none", "ma20_gap": 0.0}
        result = self._label(r)
        assert result["code"] == "reduce"
        assert result["is_override"] is False

    def test_D2_04_strong_buy_above_chase_threshold_gives_wait_pullback(self):
        """strong_buy + ma20_gap > 5% (chase threshold) → WAIT_PULLBACK with override."""
        r = {
            "trade_signal": "strong_buy",
            "setup_type": "breakout",
            "ma20_gap": 5.1,
            "vol_ratio": 1.5,
        }
        result = self._label(r)
        assert result["code"] == "wait_pullback"
        assert result["is_override"] is True

    def test_D2_05_strong_buy_below_chase_threshold_gives_strong_buy(self):
        """strong_buy + ma20_gap = 4.9 (< 5% threshold) → STRONG_BUY, no override."""
        r = {
            "trade_signal": "strong_buy",
            "setup_type": "breakout",
            "ma20_gap": 4.9,
            "vol_ratio": 1.5,
        }
        result = self._label(r)
        assert result["code"] == "strong_buy"
        assert result["is_override"] is False

    def test_D2_06_buy_below_threshold_gives_buy(self):
        r = {"trade_signal": "buy", "setup_type": "pullback_buy", "ma20_gap": 2.0}
        result = self._label(r)
        assert result["code"] == "buy"
        assert result["is_override"] is False

    def test_D2_07_wait_signal_gives_wait(self):
        r = {"trade_signal": "wait", "setup_type": "none", "ma20_gap": 0.0}
        result = self._label(r)
        assert result["code"] == "wait"

    def test_D2_08_chase_threshold_boundary_exact(self):
        """ma20_gap exactly equal to chase_gap_pct (5.0) must NOT trigger override."""
        r = {
            "trade_signal": "strong_buy",
            "setup_type": "trending",
            "ma20_gap": 5.0,
            "vol_ratio": 0.0,
        }
        result = self._label(r)
        # 5.0 > 5.0 is False — boundary is strict, so no override
        assert result["code"] == "strong_buy"
        assert result["is_override"] is False

    def test_D2_09_result_has_required_keys(self):
        r = {"trade_signal": "buy", "setup_type": "none", "ma20_gap": 1.0}
        result = self._label(r)
        for key in ("code", "label", "color", "reason", "is_override"):
            assert key in result, f"Missing key: {key}"


# ---------------------------------------------------------------------------
# D3 — Risk Management
# ---------------------------------------------------------------------------


class TestD3RiskTechnical:
    """
    D3-01 to D3-07: Verify _technical_risk() deduction arithmetic.

    Expected deductions (PRD §12.6):
      RSI > 80  → 25
      RSI > 75  → 15 (elif, mutually exclusive with > 80)
      MA20 dev > 20% → 20
      MA20 dev > 15% → 10 (elif)
      bearish MA trend → 15
    """

    def _analyzer(self):
        from src.analyzers.risk import RiskAnalyzer

        return RiskAnalyzer()

    def _tech(self, **kwargs):
        defaults = dict(
            rsi=None,
            close=None,
            ma20=None,
            resistance=None,
            ma_trend="neutral",
            risk_signals=[],
        )
        defaults.update(kwargs)
        return SimpleNamespace(**defaults)

    def test_D3_01_rsi_above_80_deducts_25(self):
        ra = self._analyzer()
        tech = self._tech(rsi=85.0)
        deduct, factors = ra._technical_risk(tech)
        assert deduct == 25
        assert any("80" in f for f in factors)

    def test_D3_02_rsi_between_75_80_deducts_15(self):
        ra = self._analyzer()
        tech = self._tech(rsi=77.0)
        deduct, factors = ra._technical_risk(tech)
        assert deduct == 15
        assert any("75" in f for f in factors)

    def test_D3_03_rsi_at_80_exact_deducts_15_not_25(self):
        """RSI == 80 is NOT > 80, so it falls into the > 75 branch (deduct 15)."""
        ra = self._analyzer()
        tech = self._tech(rsi=80.0)
        deduct, _ = ra._technical_risk(tech)
        assert deduct == 15

    def test_D3_04_ma20_deviation_above_20pct_deducts_20(self):
        """close=130, ma20=100 → dev=30% → deduct 20."""
        ra = self._analyzer()
        tech = self._tech(close=130.0, ma20=100.0)
        deduct, factors = ra._technical_risk(tech)
        assert deduct == 20
        assert any("追高" in f or "偏離" in f for f in factors)

    def test_D3_05_ma20_deviation_between_15_20pct_deducts_10(self):
        """close=117, ma20=100 → dev=17% → deduct 10."""
        ra = self._analyzer()
        tech = self._tech(close=117.0, ma20=100.0)
        deduct, _ = ra._technical_risk(tech)
        assert deduct == 10

    def test_D3_06_bearish_trend_deducts_15(self):
        ra = self._analyzer()
        tech = self._tech(ma_trend="bearish")
        deduct, factors = ra._technical_risk(tech)
        assert deduct == 15
        assert any("空頭" in f or "bearish" in f.lower() for f in factors)

    def test_D3_07_combination_rsi85_bearish_deducts_40(self):
        """RSI=85 (25) + bearish trend (15) = total 40."""
        ra = self._analyzer()
        tech = self._tech(rsi=85.0, ma_trend="bearish")
        deduct, _ = ra._technical_risk(tech)
        assert deduct == 40

    def test_D3_08_no_risk_no_deduction(self):
        """Healthy tech result: no deduction at all."""
        ra = self._analyzer()
        tech = self._tech(rsi=55.0, close=100.0, ma20=98.0, ma_trend="bullish")
        deduct, factors = ra._technical_risk(tech)
        assert deduct == 0
        assert factors == []


class TestD3RiskLiquidity:
    """D3-09 to D3-11: Verify _liquidity_risk() deduction arithmetic."""

    def _analyzer(self):
        from src.analyzers.risk import RiskAnalyzer

        return RiskAnalyzer()

    def test_D3_09_avg_volume_below_100_deducts_25(self):
        ra = self._analyzer()
        deduct, factors = ra._liquidity_risk(volume=50, avg_volume=50)
        assert deduct >= 25
        assert any("流動性" in f or "成交量" in f for f in factors)

    def test_D3_10_avg_volume_between_100_500_deducts_10(self):
        ra = self._analyzer()
        deduct, factors = ra._liquidity_risk(volume=200, avg_volume=200)
        assert deduct == 10

    def test_D3_11_normal_volume_no_deduction(self):
        ra = self._analyzer()
        deduct, _ = ra._liquidity_risk(volume=1000, avg_volume=1000)
        assert deduct == 0

    def test_D3_12_none_volume_no_deduction(self):
        ra = self._analyzer()
        deduct, factors = ra._liquidity_risk(volume=None, avg_volume=None)
        assert deduct == 0
        assert factors == []


class TestD3RiskCompany:
    """D3-13 to D3-15: Verify _company_risk() deduction arithmetic."""

    def _analyzer(self):
        from src.analyzers.risk import RiskAnalyzer

        return RiskAnalyzer()

    def test_D3_13_eps_down_deducts_20(self):
        ra = self._analyzer()
        deduct, factors = ra._company_risk({"eps_trend": "down"})
        assert deduct == 20
        assert any("EPS" in f or "eps" in f.lower() for f in factors)

    def test_D3_14_roe_down_deducts_15(self):
        ra = self._analyzer()
        deduct, factors = ra._company_risk({"roe_trend": "down"})
        assert deduct == 15

    def test_D3_15_debt_above_70pct_deducts_15(self):
        ra = self._analyzer()
        deduct, factors = ra._company_risk({"debt_ratio": 75.0})
        assert deduct == 15

    def test_D3_16_healthy_financials_no_deduction(self):
        ra = self._analyzer()
        deduct, _ = ra._company_risk(
            {"eps_trend": "up", "roe_trend": "up", "debt_ratio": 30.0}
        )
        assert deduct == 0


# ---------------------------------------------------------------------------
# D4 — Backtest / Return Calculations
# ---------------------------------------------------------------------------


class TestD4ReturnBuckets:
    """D4-01 to D4-07: Verify pt_bucket / ma20_bracket / ma60_bracket classification.

    Expected values derived from documented breakpoints in research_backtest_service.
    """

    def test_D4_01_pt_bucket_boundaries(self):
        from src.services.research_backtest_service import pt_bucket

        assert pt_bucket(39.9) == "<40"
        assert pt_bucket(40.0) == "40-50"  # boundary: 40 ≥ 40 → "40-50"
        assert pt_bucket(50.0) == "50-60"
        assert pt_bucket(70.0) == "70-80"
        assert pt_bucket(80.0) == "80+"
        assert pt_bucket(None) == "N/A"

    def test_D4_02_ma20_bracket_boundaries(self):
        from src.services.research_backtest_service import ma20_bracket

        assert ma20_bracket(-10.0) == "< -10%"  # exactly -10 → first bucket
        assert ma20_bracket(-5.0) == "-10% to -5%"  # exactly -5 → second bucket
        assert ma20_bracket(0.0) == "-5% to 0%"
        assert ma20_bracket(5.0) == "0% to 5%"
        assert ma20_bracket(10.0) == "5% to 10%"
        assert ma20_bracket(10.001) == "> 10%"
        assert ma20_bracket(None) == "N/A"

    def test_D4_03_ma60_bracket_boundaries(self):
        from src.services.research_backtest_service import ma60_bracket

        assert ma60_bracket(-5.0) == "< -5%"
        assert ma60_bracket(-4.9) == "-5% to 0%"
        assert ma60_bracket(0.0) == "0% to 3%"
        assert ma60_bracket(3.0) == "3% to 5%"  # exactly 3 is NOT < 3 → "3% to 5%"
        assert ma60_bracket(5.0) == "> 5%"
        assert ma60_bracket(None) == "N/A"

    def test_D4_04_round_trip_cost_constant(self):
        """ROUND_TRIP_COST must be 0.585 (broker fee + STT)."""
        from src.services.research_backtest_service import ROUND_TRIP_COST

        assert ROUND_TRIP_COST == pytest.approx(0.585)


class TestD4HorizonReturnCalculation:
    """D4-05 to D4-08: Verify compute_horizon_bundle return arithmetic.

    Synthetic:
      entry_price = 100.0, entry_date = d0
      n_days = 5
      exit_date = d5, exit_close = 110.0
      stock_ret = round((110/100-1)*100 - 0.585, 4) = 9.415

      benchmark_entry = 50.0, benchmark_exit = 52.0
      bmark_ret = round((52/50-1)*100, 4) = 4.0
      alpha = round(9.415 - 4.0, 4) = 5.415
    """

    _ENTRY_PRICE = 100.0
    _ENTRY_DATE = date(2026, 1, 2)
    _N_DAYS = 5

    def _make_stock_dates(self):
        # 6 consecutive calendar dates (weekend-free for simplicity)
        return [date(2026, 1, 2 + i) for i in range(6)]

    def _make_close_map(self, dates):
        # Steadily rising: 100, 102, 104, 106, 108, 110
        return {d: 100.0 + 2.0 * i for i, d in enumerate(dates)}

    def _make_high_map(self, close_map):
        return {d: v + 1 for d, v in close_map.items()}

    def _make_low_map(self, close_map):
        return {d: v - 1 for d, v in close_map.items()}

    def test_D4_05_stock_return_formula(self):
        """Return = (exit_close/entry_price - 1)*100 - ROUND_TRIP_COST."""
        from src.engines.outcome_evaluation import compute_horizon_bundle
        from src.services.research_backtest_service import ROUND_TRIP_COST

        stock_dates = self._make_stock_dates()
        close_map = self._make_close_map(stock_dates)
        high_map = self._make_high_map(close_map)
        low_map = self._make_low_map(close_map)

        bundle = compute_horizon_bundle(
            entry_price=self._ENTRY_PRICE,
            entry_date=self._ENTRY_DATE,
            mae_mfe_start_date=self._ENTRY_DATE,
            n_days=self._N_DAYS,
            stop_price=None,
            target1=None,
            stock_dates=stock_dates,
            close_map=close_map,
            high_map=high_map,
            low_map=low_map,
            benchmark_entry_price=None,
            benchmark_entry_date=None,
            benchmark_dates=[],
            benchmark_close_map={},
            round_trip_cost=ROUND_TRIP_COST,
        )

        # exit_close = 110.0 (5th date after entry)
        expected = round((110.0 / 100.0 - 1) * 100 - ROUND_TRIP_COST, 4)
        assert bundle.return_pct == pytest.approx(expected, abs=1e-9)

    def test_D4_06_alpha_calculation(self):
        """Alpha = stock_return_net_of_cost - benchmark_raw_return."""
        from src.engines.outcome_evaluation import compute_horizon_bundle
        from src.services.research_backtest_service import ROUND_TRIP_COST

        stock_dates = self._make_stock_dates()
        close_map = self._make_close_map(stock_dates)
        high_map = self._make_high_map(close_map)
        low_map = self._make_low_map(close_map)

        bmark_dates = stock_dates[:]
        bmark_close = {d: 50.0 + i * 0.4 for i, d in enumerate(bmark_dates)}
        # bmark exit close = 50.0 + 5*0.4 = 52.0

        bundle = compute_horizon_bundle(
            entry_price=self._ENTRY_PRICE,
            entry_date=self._ENTRY_DATE,
            mae_mfe_start_date=self._ENTRY_DATE,
            n_days=self._N_DAYS,
            stop_price=None,
            target1=None,
            stock_dates=stock_dates,
            close_map=close_map,
            high_map=high_map,
            low_map=low_map,
            benchmark_entry_price=50.0,
            benchmark_entry_date=self._ENTRY_DATE,
            benchmark_dates=bmark_dates,
            benchmark_close_map=bmark_close,
            round_trip_cost=ROUND_TRIP_COST,
        )

        stock_ret = round((110.0 / 100.0 - 1) * 100 - ROUND_TRIP_COST, 4)
        bmark_ret = round((52.0 / 50.0 - 1) * 100, 4)
        expected_alpha = round(stock_ret - bmark_ret, 4)
        assert bundle.alpha_pct == pytest.approx(expected_alpha, abs=1e-9)

    def test_D4_07_incomplete_horizon_returns_incomplete_quality(self):
        """When stock_dates has only n_days elements, exit is out of range → INCOMPLETE."""
        from src.engines.outcome_evaluation import (
            ODQ_INCOMPLETE_HORIZON,
            compute_horizon_bundle,
        )
        from src.services.research_backtest_service import ROUND_TRIP_COST

        # Only 3 dates available, requesting n_days=5
        short_dates = [date(2026, 1, 2 + i) for i in range(3)]
        close_map = {d: 100.0 + i * 2 for i, d in enumerate(short_dates)}
        high_map = {d: v + 1 for d, v in close_map.items()}
        low_map = {d: v - 1 for d, v in close_map.items()}

        bundle = compute_horizon_bundle(
            entry_price=self._ENTRY_PRICE,
            entry_date=self._ENTRY_DATE,
            mae_mfe_start_date=self._ENTRY_DATE,
            n_days=5,
            stop_price=None,
            target1=None,
            stock_dates=short_dates,
            close_map=close_map,
            high_map=high_map,
            low_map=low_map,
            benchmark_entry_price=None,
            benchmark_entry_date=None,
            benchmark_dates=[],
            benchmark_close_map={},
            round_trip_cost=ROUND_TRIP_COST,
        )

        assert bundle.data_quality == ODQ_INCOMPLETE_HORIZON
        assert bundle.return_pct is None

    def test_D4_08_benchmark_cost_asymmetry(self):
        """Benchmark return must NOT deduct ROUND_TRIP_COST (cost is stock-side only)."""
        from src.engines.outcome_evaluation import compute_horizon_bundle
        from src.services.research_backtest_service import ROUND_TRIP_COST

        stock_dates = self._make_stock_dates()
        close_map = self._make_close_map(stock_dates)
        high_map = self._make_high_map(close_map)
        low_map = self._make_low_map(close_map)

        # Benchmark entry=100, exit=100 (flat) → bmark_ret=0, so alpha = stock_ret - 0
        bmark_dates = stock_dates[:]
        bmark_close = {d: 100.0 for d in bmark_dates}

        bundle = compute_horizon_bundle(
            entry_price=self._ENTRY_PRICE,
            entry_date=self._ENTRY_DATE,
            mae_mfe_start_date=self._ENTRY_DATE,
            n_days=self._N_DAYS,
            stop_price=None,
            target1=None,
            stock_dates=stock_dates,
            close_map=close_map,
            high_map=high_map,
            low_map=low_map,
            benchmark_entry_price=100.0,
            benchmark_entry_date=self._ENTRY_DATE,
            benchmark_dates=bmark_dates,
            benchmark_close_map=bmark_close,
            round_trip_cost=ROUND_TRIP_COST,
        )

        # alpha = stock_ret(net) - bmark_ret(raw=0) = stock_ret
        # If benchmark ALSO deducted cost, alpha would be stock_ret - (-cost) = stock_ret + cost
        expected_alpha = round((110.0 / 100.0 - 1) * 100 - ROUND_TRIP_COST, 4)
        assert bundle.alpha_pct == pytest.approx(expected_alpha, abs=1e-9)


# ---------------------------------------------------------------------------
# D5 — Live Monitor / Execution Guidance
# ---------------------------------------------------------------------------


class TestD5ExecutionGuidance:
    """
    D5-01 to D5-10: Verify evaluate_execution_guidance() table correctness.

    PRD §10 explicit specifications:
      BUY + GREEN + IN_RANGE   → PROCEED
      BUY + YELLOW + IN_RANGE  → WAIT_OPEN_CONFIRMATION
      BUY + RED + IN_RANGE     → WAIT_STABILIZATION
      BUY + RED + RAPID_DROP   → WAIT_STABILIZATION
      BUY + RED + WATCHING_LOW → WAIT_RECONFIRMATION
      BUY + RED + ENTRY_RECONFIRMED → PROCEED (caution=True)
      ABOVE_RANGE (any risk)   → DO_NOT_CHASE
      non-BUY signal           → NOT_APPLICABLE
      CANCEL status            → INVALIDATED
    """

    def _guide(self, trade_signal, live_status, overnight_risk):
        from src.engines.execution_guidance import evaluate_execution_guidance

        return evaluate_execution_guidance(trade_signal, live_status, overnight_risk)

    def _statuses(self):
        from src.engines.live_decision import LiveStatus

        return LiveStatus

    def _risks(self):
        from src.engines.overnight_risk import (
            RISK_GREEN,
            RISK_RED,
            RISK_UNKNOWN,
            RISK_YELLOW,
        )

        return RISK_GREEN, RISK_YELLOW, RISK_RED, RISK_UNKNOWN

    def test_D5_01_non_buy_gives_not_applicable(self):
        from src.engines.execution_guidance import ExecutionGuidance
        from src.engines.live_decision import LiveStatus
        from src.engines.overnight_risk import RISK_GREEN

        result = self._guide("wait", LiveStatus.IN_RANGE, RISK_GREEN)
        assert result.guidance == ExecutionGuidance.NOT_APPLICABLE

    def test_D5_02_cancel_gives_invalidated(self):
        from src.engines.execution_guidance import ExecutionGuidance
        from src.engines.live_decision import LiveStatus
        from src.engines.overnight_risk import RISK_GREEN

        result = self._guide("buy", LiveStatus.CANCEL, RISK_GREEN)
        assert result.guidance == ExecutionGuidance.INVALIDATED

    def test_D5_03_buy_in_range_green_gives_proceed(self):
        from src.engines.execution_guidance import ExecutionGuidance
        from src.engines.live_decision import LiveStatus
        from src.engines.overnight_risk import RISK_GREEN

        result = self._guide("buy", LiveStatus.IN_RANGE, RISK_GREEN)
        assert result.guidance == ExecutionGuidance.PROCEED
        assert result.caution is False

    def test_D5_04_buy_in_range_yellow_gives_wait_open(self):
        from src.engines.execution_guidance import ExecutionGuidance
        from src.engines.live_decision import LiveStatus
        from src.engines.overnight_risk import RISK_YELLOW

        result = self._guide("buy", LiveStatus.IN_RANGE, RISK_YELLOW)
        assert result.guidance == ExecutionGuidance.WAIT_OPEN_CONFIRMATION

    def test_D5_05_buy_in_range_red_gives_wait_stabilization(self):
        from src.engines.execution_guidance import ExecutionGuidance
        from src.engines.live_decision import LiveStatus
        from src.engines.overnight_risk import RISK_RED

        result = self._guide("buy", LiveStatus.IN_RANGE, RISK_RED)
        assert result.guidance == ExecutionGuidance.WAIT_STABILIZATION

    def test_D5_06_above_range_always_do_not_chase(self):
        """ABOVE_RANGE must yield DO_NOT_CHASE regardless of overnight risk."""
        from src.engines.execution_guidance import ExecutionGuidance
        from src.engines.live_decision import LiveStatus
        from src.engines.overnight_risk import (
            RISK_GREEN,
            RISK_RED,
            RISK_UNKNOWN,
            RISK_YELLOW,
        )

        for risk in (RISK_GREEN, RISK_YELLOW, RISK_RED, RISK_UNKNOWN):
            result = self._guide("buy", LiveStatus.ABOVE_RANGE, risk)
            assert (
                result.guidance == ExecutionGuidance.DO_NOT_CHASE
            ), f"Expected DO_NOT_CHASE for ABOVE_RANGE + {risk}, got {result.guidance}"

    def test_D5_07_entry_reconfirmed_red_gives_proceed_with_caution(self):
        """ENTRY_RECONFIRMED + RED → PROCEED, caution=True (live strength not blocked by overnight)."""
        from src.engines.execution_guidance import ExecutionGuidance
        from src.engines.live_decision import LiveStatus
        from src.engines.overnight_risk import RISK_RED

        result = self._guide("buy", LiveStatus.ENTRY_RECONFIRMED, RISK_RED)
        assert result.guidance == ExecutionGuidance.PROCEED
        assert result.caution is True
        assert len(result.caution_text) > 0

    def test_D5_08_entry_reconfirmed_green_gives_proceed_no_caution(self):
        from src.engines.execution_guidance import ExecutionGuidance
        from src.engines.live_decision import LiveStatus
        from src.engines.overnight_risk import RISK_GREEN

        result = self._guide("buy", LiveStatus.ENTRY_RECONFIRMED, RISK_GREEN)
        assert result.guidance == ExecutionGuidance.PROCEED
        assert result.caution is False

    def test_D5_09_watching_low_red_gives_wait_reconfirmation(self):
        from src.engines.execution_guidance import ExecutionGuidance
        from src.engines.live_decision import LiveStatus
        from src.engines.overnight_risk import RISK_RED

        result = self._guide("buy", LiveStatus.WATCHING_LOW, RISK_RED)
        assert result.guidance == ExecutionGuidance.WAIT_RECONFIRMATION

    def test_D5_10_rapid_drop_all_risks_give_wait_stabilization(self):
        """RAPID_DROP must yield WAIT_STABILIZATION for all risk levels."""
        from src.engines.execution_guidance import ExecutionGuidance
        from src.engines.live_decision import LiveStatus
        from src.engines.overnight_risk import (
            RISK_GREEN,
            RISK_RED,
            RISK_UNKNOWN,
            RISK_YELLOW,
        )

        for risk in (RISK_GREEN, RISK_YELLOW, RISK_RED, RISK_UNKNOWN):
            result = self._guide("strong_buy", LiveStatus.RAPID_DROP, risk)
            assert (
                result.guidance == ExecutionGuidance.WAIT_STABILIZATION
            ), f"Expected WAIT_STABILIZATION for RAPID_DROP + {risk}"

    def test_D5_11_unknown_risk_normalized(self):
        """An unrecognized risk string must be normalized to UNKNOWN behavior (not crash)."""
        from src.engines.execution_guidance import ExecutionGuidance
        from src.engines.live_decision import LiveStatus

        result = self._guide("buy", LiveStatus.IN_RANGE, "INVALID_RISK_LEVEL")
        # UNKNOWN maps to WAIT_OPEN_CONFIRMATION for IN_RANGE
        assert result.guidance == ExecutionGuidance.WAIT_OPEN_CONFIRMATION

    def test_D5_12_strong_buy_treated_same_as_buy_for_guidance(self):
        """strong_buy and buy must both activate guidance (not NOT_APPLICABLE)."""
        from src.engines.execution_guidance import ExecutionGuidance
        from src.engines.live_decision import LiveStatus
        from src.engines.overnight_risk import RISK_GREEN

        for signal in ("buy", "strong_buy"):
            result = self._guide(signal, LiveStatus.IN_RANGE, RISK_GREEN)
            assert (
                result.guidance != ExecutionGuidance.NOT_APPLICABLE
            ), f"signal={signal} should activate guidance"
