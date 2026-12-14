"""Tests for candidate_outcome_calculator — P1 outcome metrics."""

import math
from datetime import date

from src.research.candidate_outcome_calculator import (
    MIN_SAMPLE_FOR_CI,
    TRADING_COST_BUY_PCT,
    TRADING_COST_SELL_PCT,
    SignalOutcome,
    _compute_metrics_for_returns,
    _jackknife_ci,
    compute_strategy_metrics,
    load_outcomes_from_db,
)

TOTAL_COST = TRADING_COST_BUY_PCT + TRADING_COST_SELL_PCT


# ── Trading cost constants ─────────────────────────────────────────────────────


class TestTradingCosts:
    def test_buy_cost_is_1425bps(self):
        assert abs(TRADING_COST_BUY_PCT - 0.001425) < 1e-9

    def test_sell_cost_includes_tax(self):
        # sell = commission (0.1425%) + tax (0.3%)
        assert abs(TRADING_COST_SELL_PCT - 0.004425) < 1e-9

    def test_total_round_trip_cost(self):
        assert abs(TOTAL_COST - 0.00585) < 1e-9


# ── SignalOutcome properties ───────────────────────────────────────────────────


class TestSignalOutcomeStatus:
    def _make(self, entry=100.0, c20=None, c60=None, bench=None, b20=None, b60=None):
        return SignalOutcome(
            signal_id=1,
            stock_id="2330",
            strategy_ids=["C2"],
            signal_date=date(2026, 12, 15),
            execution_price=entry,
            close_20td=c20,
            close_60td=c60,
            bench_entry=bench,
            bench_close_20td=b20,
            bench_close_60td=b60,
        )

    def test_no_entry_price_gives_no_entry_status(self):
        o = self._make(entry=None)
        assert o.status_20td == "NO_ENTRY_PRICE"
        assert o.status_60td == "NO_ENTRY_PRICE"

    def test_no_close_gives_not_mature(self):
        o = self._make(entry=100.0, c20=None)
        assert o.status_20td == "NOT_MATURE"

    def test_both_prices_gives_mature(self):
        o = self._make(entry=100.0, c20=110.0)
        assert o.status_20td == "MATURE"


class TestSignalOutcomeNetReturn:
    def _make(self, entry, c20=None, c60=None, bench=None, b20=None, b60=None):
        return SignalOutcome(
            signal_id=1,
            stock_id="2330",
            strategy_ids=["C2"],
            signal_date=date(2026, 12, 15),
            execution_price=entry,
            close_20td=c20,
            close_60td=c60,
            bench_entry=bench,
            bench_close_20td=b20,
            bench_close_60td=b60,
        )

    def test_net_return_zero_gain(self):
        o = self._make(100.0, c20=100.0)
        # gross 0, minus TOTAL_COST
        expected = -TOTAL_COST * 100
        assert abs(o.net_return_20td - expected) < 0.001

    def test_net_return_10pct_gain(self):
        o = self._make(100.0, c20=110.0)
        gross_pct = 10.0
        expected = gross_pct - TOTAL_COST * 100
        assert abs(o.net_return_20td - expected) < 0.001

    def test_net_return_none_when_not_mature(self):
        o = self._make(100.0, c20=None)
        assert o.net_return_20td is None

    def test_net_return_none_when_no_entry(self):
        o = self._make(None, c20=110.0)
        assert o.net_return_20td is None

    def test_alpha_requires_benchmark(self):
        # With bench, alpha = net_ret - bench_ret
        o = self._make(100.0, c20=110.0, bench=200.0, b20=200.0)
        # bench return = 0%, alpha = net_return - 0
        assert abs(o.alpha_20td - o.net_return_20td) < 0.001

    def test_alpha_positive_vs_flat_bench(self):
        o = self._make(100.0, c20=110.0, bench=200.0, b20=204.0)
        # bench 2%, net ~9.42%, alpha = net - 2 ≈ 7.42
        alpha = o.alpha_20td
        assert alpha is not None
        assert alpha > 5.0

    def test_alpha_none_when_no_bench(self):
        o = self._make(100.0, c20=110.0, bench=None)
        assert o.alpha_20td is None


# ── _compute_metrics_for_returns ──────────────────────────────────────────────


class TestComputeMetrics:
    def test_empty_returns_empty_dict(self):
        assert _compute_metrics_for_returns([]) == {}

    def test_all_wins(self):
        m = _compute_metrics_for_returns([10.0, 5.0, 8.0])
        assert m["win_rate"] == 100.0
        assert m["avg_loss"] is None
        assert m["profit_factor"] is None  # no losses → denominator = 0

    def test_all_losses(self):
        m = _compute_metrics_for_returns([-5.0, -3.0])
        assert m["win_rate"] == 0.0
        assert m["avg_win"] is None
        assert m["profit_factor"] == 0.0  # 0 wins / some losses

    def test_mixed_win_rate(self):
        m = _compute_metrics_for_returns([10.0, -5.0, 10.0, -5.0])
        assert m["win_rate"] == 50.0

    def test_expectancy_basic(self):
        m = _compute_metrics_for_returns([10.0, -5.0])
        # WR=50%, avgWin=10, avgLoss=-5 → E = 0.5*10 + 0.5*(-5) = 2.5
        assert abs(m["expectancy"] - 2.5) < 0.001

    def test_profit_factor_2to1(self):
        m = _compute_metrics_for_returns([10.0, -5.0])
        assert abs(m["profit_factor"] - 2.0) < 0.001

    def test_max_drawdown_zero_on_all_wins(self):
        m = _compute_metrics_for_returns([5.0, 5.0, 5.0])
        assert m["max_drawdown"] == 0.0

    def test_max_drawdown_negative_on_loss(self):
        m = _compute_metrics_for_returns([10.0, -20.0, 5.0])
        assert m["max_drawdown"] < 0.0

    def test_avg_matches_mean(self):
        vals = [3.0, 7.0, 5.0]
        m = _compute_metrics_for_returns(vals)
        assert abs(m["avg"] - 5.0) < 0.001


# ── _jackknife_ci ──────────────────────────────────────────────────────────────


class TestJackknifeCi:
    def test_below_min_sample_returns_nan(self):
        lo, hi = _jackknife_ci([1.0, 2.0])  # < MIN_SAMPLE_FOR_CI
        assert math.isnan(lo) and math.isnan(hi)

    def test_at_min_sample_returns_finite(self):
        vals = [1.0, 2.0, 3.0, 4.0, 5.0]  # exactly MIN_SAMPLE_FOR_CI
        lo, hi = _jackknife_ci(vals)
        assert not math.isnan(lo)
        assert lo < hi

    def test_ci_contains_mean(self):
        vals = [2.0, 4.0, 6.0, 8.0, 10.0, 3.0, 5.0]
        lo, hi = _jackknife_ci(vals)
        mean = sum(vals) / len(vals)
        assert lo < mean < hi

    def test_larger_spread_gives_wider_ci(self):
        tight = [5.0, 5.0, 5.0, 5.0, 5.0, 5.0]
        spread = [1.0, 10.0, 2.0, 9.0, 3.0, 8.0]
        lo_t, hi_t = _jackknife_ci(tight)
        lo_s, hi_s = _jackknife_ci(spread)
        assert (hi_s - lo_s) > (hi_t - lo_t)


# ── compute_strategy_metrics ───────────────────────────────────────────────────


def _make_outcome(strategy_ids, entry, c20, bench=200.0, b20=200.0):
    return SignalOutcome(
        signal_id=1,
        stock_id="2330",
        strategy_ids=strategy_ids,
        signal_date=date(2026, 12, 15),
        execution_price=entry,
        close_20td=c20,
        close_60td=None,
        bench_entry=bench,
        bench_close_20td=b20,
        bench_close_60td=None,
    )


class TestComputeStrategyMetrics:
    def test_empty_outcomes_gives_insufficient(self):
        m = compute_strategy_metrics([], "C2")
        assert m.data_status == "INSUFFICIENT_DATA"
        assert m.n_total == 0

    def test_non_matching_strategy_ignored(self):
        outcomes = [_make_outcome(["C1"], 100.0, 110.0)]
        m = compute_strategy_metrics(outcomes, "C2")
        assert m.n_total == 0

    def test_mature_outcomes_populate_metrics(self):
        outcomes = [_make_outcome(["C2"], 100.0, 110.0) for _ in range(5)]
        m = compute_strategy_metrics(outcomes, "C2")
        assert m.n_mature_20td == 5
        assert m.avg_net_return_20td is not None
        assert m.win_rate_20td == 100.0

    def test_insufficient_data_threshold(self):
        outcomes = [_make_outcome(["C2"], 100.0, 110.0) for _ in range(5)]
        m = compute_strategy_metrics(outcomes, "C2")
        assert m.data_status == "INSUFFICIENT_DATA"  # < 10

    def test_preliminary_threshold(self):
        outcomes = [_make_outcome(["C2"], 100.0, 110.0) for _ in range(15)]
        m = compute_strategy_metrics(outcomes, "C2")
        assert m.data_status == "PRELIMINARY"

    def test_sufficient_threshold(self):
        outcomes = [_make_outcome(["C2"], 100.0, 110.0) for _ in range(30)]
        m = compute_strategy_metrics(outcomes, "C2")
        assert m.data_status == "SUFFICIENT"

    def test_not_mature_excluded_from_stats(self):
        outcomes = [
            _make_outcome(["C2"], 100.0, 110.0),  # mature
            _make_outcome(["C2"], 100.0, None),  # not mature
        ]
        m = compute_strategy_metrics(outcomes, "C2")
        assert m.n_mature_20td == 1
        assert m.n_total == 2

    def test_no_entry_price_excluded(self):
        outcomes = [_make_outcome(["C2"], None, 110.0)]
        m = compute_strategy_metrics(outcomes, "C2")
        assert m.n_no_entry == 1
        assert m.n_mature_20td == 0

    def test_ci_populated_above_min_sample(self):
        outcomes = [
            _make_outcome(["C2"], 100.0, 110.0) for _ in range(MIN_SAMPLE_FOR_CI)
        ]
        m = compute_strategy_metrics(outcomes, "C2")
        assert m.ci_alpha_20td_lo is not None
        assert m.ci_alpha_20td_hi is not None

    def test_ci_not_populated_below_min_sample(self):
        outcomes = [
            _make_outcome(["C2"], 100.0, 110.0) for _ in range(MIN_SAMPLE_FOR_CI - 1)
        ]
        m = compute_strategy_metrics(outcomes, "C2")
        assert m.ci_alpha_20td_lo is None


# ── load_outcomes_from_db with SQLite ─────────────────────────────────────────


class TestLoadOutcomesFromDb:
    def _make_session(self, rows=None):
        """Create minimal in-memory SQLite session with candidate_strategy_signals."""
        from sqlalchemy import create_engine
        from sqlalchemy import text as sa_text
        from sqlalchemy.orm import sessionmaker

        engine = create_engine("sqlite:///:memory:")
        with engine.connect() as conn:
            conn.execute(sa_text("""
                CREATE TABLE candidate_strategy_signals (
                    id INTEGER PRIMARY KEY,
                    strategy_id TEXT NOT NULL,
                    stock_id TEXT NOT NULL,
                    signal_date TEXT NOT NULL,
                    maturity_20td TEXT,
                    maturity_60td TEXT,
                    is_opportunity INTEGER DEFAULT 0
                )
            """))
            conn.execute(sa_text("""
                CREATE TABLE forward_signals (
                    id INTEGER PRIMARY KEY,
                    stock_id TEXT NOT NULL,
                    trade_date TEXT NOT NULL,
                    execution_price REAL,
                    model_version TEXT DEFAULT 'v8.0',
                    is_valid INTEGER DEFAULT 1
                )
            """))
            conn.execute(sa_text("""
                CREATE TABLE daily_prices (
                    id INTEGER PRIMARY KEY,
                    stock_id TEXT NOT NULL,
                    date TEXT NOT NULL,
                    close REAL
                )
            """))
            if rows:
                for r in rows:
                    conn.execute(
                        sa_text("""
                        INSERT INTO candidate_strategy_signals
                            (strategy_id, stock_id, signal_date, maturity_20td, maturity_60td)
                        VALUES (:sid, :stock, :dt, :m20, :m60)
                    """),
                        r,
                    )
            conn.commit()

        Session = sessionmaker(bind=engine)
        return Session()

    def test_empty_table_returns_empty_list(self):
        session = self._make_session()
        result = load_outcomes_from_db(session)
        assert result == []

    def test_missing_table_returns_empty_list(self):
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker

        engine = create_engine("sqlite:///:memory:")
        session = sessionmaker(bind=engine)()
        result = load_outcomes_from_db(session)
        assert result == []

    def test_one_row_returns_one_outcome(self):
        rows = [
            {
                "sid": "C2",
                "stock": "2330",
                "dt": "2026-12-15",
                "m20": "2027-01-14",
                "m60": None,
            },
        ]
        session = self._make_session(rows)
        result = load_outcomes_from_db(session)
        assert len(result) == 1
        assert result[0].stock_id == "2330"
        assert result[0].strategy_ids == ["C2"]

    def test_opp_row_gives_empty_strategy_ids(self):
        rows = [
            {
                "sid": "OPP",
                "stock": "2330",
                "dt": "2026-12-15",
                "m20": None,
                "m60": None,
            },
        ]
        session = self._make_session(rows)
        result = load_outcomes_from_db(session)
        assert len(result) == 1
        assert result[0].strategy_ids == []  # OPP excluded from strategy_ids

    def test_multiple_strategies_same_signal_grouped(self):
        rows = [
            {
                "sid": "C1",
                "stock": "2330",
                "dt": "2026-12-15",
                "m20": None,
                "m60": None,
            },
            {
                "sid": "C2",
                "stock": "2330",
                "dt": "2026-12-15",
                "m20": None,
                "m60": None,
            },
            {
                "sid": "OPP",
                "stock": "2330",
                "dt": "2026-12-15",
                "m20": None,
                "m60": None,
            },
        ]
        session = self._make_session(rows)
        result = load_outcomes_from_db(session)
        assert len(result) == 1  # grouped by (stock, date)
        assert set(result[0].strategy_ids) == {"C1", "C2"}
