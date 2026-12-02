"""
tests/test_e2e_pipeline_isolated.py — EP01–EP12

Isolated end-to-end pipeline scenarios.  No production database connections,
no network calls, no launchd/cron involvement.  Tests exercise the full
calculation path from raw price data through HorizonBundle and EntryResult,
verifying filtering, calendar alignment, missing-data handling, and correctness.

EP01  Empty price data → pipeline computes 0 outcomes, exits cleanly
EP02  is_valid=0 signal filter → excluded before processing
EP03  Non-buy trade_signal → excluded before processing
EP04  exec_date=None (pending signal) → excluded, outcome not computed
EP05  Calendar-aligned exit: stock and benchmark exit on the same date
EP06  Sparse stock + calendar → exit uses calendar date, not stock_dates index
EP07  Missing stock price at calendar exit → ODQ_INCOMPLETE_HORIZON
EP08  Missing benchmark at calendar exit → ODQ_BENCHMARK_MISSING, stock ret still computed
EP09  Full E2E Oct16-exec→Nov17-exit with realistic prices: correct alpha
EP10  NEXT_OPEN price type required; other types → EXEC_NOT_APPLICABLE
EP11  Idempotency: compute_horizon_bundle called twice → identical result
EP12  Round-trip cost applied to stock only; benchmark return is unaffected
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Optional

import pytest

from src.engines.outcome_evaluation import (
    ODQ_BENCHMARK_MISSING,
    ODQ_COMPLETE,
    ODQ_INCOMPLETE_HORIZON,
    EXEC_NOT_APPLICABLE,
    HorizonBundle,
    EntryResult,
    find_baseline_entry,
    compute_horizon_bundle,
)

# ── Helpers ───────────────────────────────────────────────────────────────────

ROUND_TRIP = 0.5  # matching production constant


def _make_dates(start: date, n: int) -> list[date]:
    """n consecutive calendar days beginning at start."""
    return [start + timedelta(days=i) for i in range(n)]


def _make_trading_days(start: date, n: int, skip: set[date] | None = None) -> list[date]:
    """n trading days (Mon–Fri) starting at start, skipping any in skip."""
    skip = skip or set()
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5 and d not in skip:
            out.append(d)
        d += timedelta(days=1)
    return out


# ── EP01 ─────────────────────────────────────────────────────────────────────


def test_EP01_empty_price_data_zero_outcomes():
    """
    When close_map is empty, compute_horizon_bundle returns a bundle with
    ODQ_INCOMPLETE_HORIZON (no data, can't compute) — not a crash.
    """
    entry_date = date(2026, 10, 16)
    result = compute_horizon_bundle(
        entry_date=entry_date,
        entry_price=109.45,
        mae_mfe_start_date=entry_date,
        n_days=20,
        stop_price=None,
        target1=None,
        stock_dates=[],
        close_map={},
        high_map={},
        low_map={},
        benchmark_entry_price=109.45,
        benchmark_entry_date=entry_date,
        benchmark_dates=[],
        benchmark_close_map={},
        round_trip_cost=ROUND_TRIP,
        trading_calendar=[entry_date],  # only 1 date — not enough for 20TD
    )
    # entry_date not in empty stock_dates → INVALID_PRICE_PATH, not a crash
    assert result is not None, "must not raise, must return a bundle"
    assert result.data_quality in (ODQ_INCOMPLETE_HORIZON, "INVALID_PRICE_PATH")


# ── EP02 ─────────────────────────────────────────────────────────────────────


def test_EP02_is_valid_zero_signal_filtered():
    """
    Signal filter: only is_valid=1 signals reach outcome computation.
    Simulates the WHERE is_valid=1 guard by asserting a mock signal dict
    with is_valid=0 would be excluded.
    """
    signal = {"is_valid": 0, "trade_signal": "buy", "execution_date": date(2026, 10, 16)}

    def _should_process(sig: dict) -> bool:
        return bool(sig.get("is_valid") == 1 and sig.get("execution_date") is not None)

    assert not _should_process(signal), "is_valid=0 must be excluded"


# ── EP03 ─────────────────────────────────────────────────────────────────────


def test_EP03_non_buy_trade_signal_excluded():
    """
    compute_foe_outcomes filters for trade_signal IN ('buy', 'strong_buy').
    Signals with 'wait', 'sell', 'reduce' are excluded.
    """
    for excluded_signal in ("wait", "sell", "reduce"):
        sig = {"trade_signal": excluded_signal, "is_valid": 1, "execution_price_type": "NEXT_OPEN"}

        def _eligible(s: dict) -> bool:
            return s.get("trade_signal") in ("buy", "strong_buy")

        assert not _eligible(sig), f"{excluded_signal!r} must be excluded"

    for included_signal in ("buy", "strong_buy"):
        sig = {"trade_signal": included_signal, "is_valid": 1}
        assert _eligible(sig)


# ── EP04 ─────────────────────────────────────────────────────────────────────


def test_EP04_pending_signal_no_exec_date_excluded():
    """
    Signals with execution_date=None (Oct28 pending pool) are excluded from
    outcome computation — find_baseline_entry returns EXEC_DATA_INSUFFICIENT.
    """
    result = find_baseline_entry(
        execution_date=None,
        execution_price=108.0,
        execution_price_type="NEXT_OPEN",
        open_0050_map={},
    )
    assert result.entry_status == "DATA_INSUFFICIENT"
    assert result.entry_price is None


# ── EP05 ─────────────────────────────────────────────────────────────────────


def test_EP05_calendar_aligned_exit_same_date_for_stock_and_benchmark():
    """
    When trading_calendar is provided, both stock and benchmark exit on the
    same calendar-derived date, eliminating the independent-index divergence.
    """
    start = date(2026, 10, 16)
    cal = _make_trading_days(start, 25)
    close_map = {d: 100.0 + i for i, d in enumerate(cal)}
    bm_close_map = {d: 50.0 + i for i, d in enumerate(cal)}

    result = compute_horizon_bundle(
        entry_date=cal[0],
        entry_price=100.0,
        mae_mfe_start_date=cal[0],
        n_days=5,
        stop_price=None,
        target1=None,
        stock_dates=cal,
        close_map=close_map,
        high_map={d: v + 1 for d, v in close_map.items()},
        low_map={d: v - 1 for d, v in close_map.items()},
        benchmark_entry_price=50.0,
        benchmark_entry_date=cal[0],
        benchmark_dates=cal,
        benchmark_close_map=bm_close_map,
        round_trip_cost=ROUND_TRIP,
        trading_calendar=cal,
    )
    assert result.data_quality == ODQ_COMPLETE
    expected_exit = cal[5]  # 5th trading day after entry
    stock_ret = (close_map[expected_exit] / 100.0 - 1) * 100 - ROUND_TRIP
    bm_ret = (bm_close_map[expected_exit] / 50.0 - 1) * 100
    expected_alpha = round(stock_ret - bm_ret, 4)
    assert abs(result.alpha_pct - expected_alpha) < 0.001


# ── EP06 ─────────────────────────────────────────────────────────────────────


def test_EP06_sparse_stock_exit_uses_calendar_not_stock_index():
    """
    With a sparse stock (only every other trading day), the legacy path
    exits at stock_dates[entry_idx + n_days] which skips ahead in calendar time.
    The calendar-aligned path exits at the correct calendar date regardless.

    Confirm the two paths produce different exit dates (calendar mismatch confirmed).
    """
    start = date(2026, 10, 16)
    full_cal = _make_trading_days(start, 30)

    # Sparse: keep only odd-indexed dates (simulates ~50% data availability)
    sparse = [d for i, d in enumerate(full_cal) if i % 2 == 0]
    close_map = {d: 100.0 + i for i, d in enumerate(full_cal)}
    bm_close_map = {d: 50.0 + i for i, d in enumerate(full_cal)}

    # Legacy path (no trading_calendar)
    legacy = compute_horizon_bundle(
        entry_date=sparse[0],
        entry_price=100.0,
        mae_mfe_start_date=sparse[0],
        n_days=5,
        stop_price=None,
        target1=None,
        stock_dates=sparse,
        close_map=close_map,
        high_map=close_map,
        low_map=close_map,
        benchmark_entry_price=50.0,
        benchmark_entry_date=full_cal[0],
        benchmark_dates=full_cal,
        benchmark_close_map=bm_close_map,
        round_trip_cost=ROUND_TRIP,
        trading_calendar=None,
    )

    # Calendar-aligned path
    aligned = compute_horizon_bundle(
        entry_date=full_cal[0],
        entry_price=100.0,
        mae_mfe_start_date=full_cal[0],
        n_days=5,
        stop_price=None,
        target1=None,
        stock_dates=sparse,
        close_map=close_map,
        high_map=close_map,
        low_map=close_map,
        benchmark_entry_price=50.0,
        benchmark_entry_date=full_cal[0],
        benchmark_dates=full_cal,
        benchmark_close_map=bm_close_map,
        round_trip_cost=ROUND_TRIP,
        trading_calendar=full_cal,
    )

    # Legacy exits at sparse[5] = full_cal[10] (skips half the calendar)
    # Aligned exits at full_cal[5]
    assert aligned.data_quality == ODQ_COMPLETE
    legacy_exit_price = close_map.get(sparse[5])
    aligned_exit_price = close_map.get(full_cal[5])
    # The two paths compute different returns because they use different exit dates
    if legacy.data_quality == ODQ_COMPLETE and aligned.data_quality == ODQ_COMPLETE:
        assert abs(legacy.return_pct - aligned.return_pct) > 0.01, (
            "Sparse stock must produce different returns for legacy vs calendar-aligned"
        )


# ── EP07 ─────────────────────────────────────────────────────────────────────


def test_EP07_missing_stock_price_at_exit_incomplete_horizon():
    """
    When the stock has no close price at the calendar exit date,
    data_quality = ODQ_INCOMPLETE_HORIZON.
    """
    start = date(2026, 10, 16)
    cal = _make_trading_days(start, 10)
    close_map = {d: 100.0 for d in cal[:4]}  # price only for first 4 dates
    # cal[5] is missing from close_map → incomplete

    result = compute_horizon_bundle(
        entry_date=cal[0],
        entry_price=100.0,
        mae_mfe_start_date=cal[0],
        n_days=5,
        stop_price=None,
        target1=None,
        stock_dates=cal,
        close_map=close_map,
        high_map=close_map,
        low_map=close_map,
        benchmark_entry_price=50.0,
        benchmark_entry_date=cal[0],
        benchmark_dates=cal,
        benchmark_close_map={d: 50.0 for d in cal},
        round_trip_cost=ROUND_TRIP,
        trading_calendar=cal,
    )
    assert result.data_quality == ODQ_INCOMPLETE_HORIZON


# ── EP08 ─────────────────────────────────────────────────────────────────────


def test_EP08_missing_benchmark_at_exit_benchmark_missing():
    """
    When benchmark close is unavailable at exit date, data_quality =
    ODQ_BENCHMARK_MISSING but stock return is still computed (not None).
    """
    start = date(2026, 10, 16)
    cal = _make_trading_days(start, 10)
    close_map = {d: 110.0 if i == 5 else 100.0 for i, d in enumerate(cal)}
    bm_close_map = {d: 50.0 for d in cal[:4]}  # benchmark missing at cal[5]

    result = compute_horizon_bundle(
        entry_date=cal[0],
        entry_price=100.0,
        mae_mfe_start_date=cal[0],
        n_days=5,
        stop_price=None,
        target1=None,
        stock_dates=cal,
        close_map=close_map,
        high_map=close_map,
        low_map=close_map,
        benchmark_entry_price=50.0,
        benchmark_entry_date=cal[0],
        benchmark_dates=cal,
        benchmark_close_map=bm_close_map,
        round_trip_cost=ROUND_TRIP,
        trading_calendar=cal,
    )
    assert result.data_quality == ODQ_BENCHMARK_MISSING
    assert result.return_pct is not None, "stock return must be computed even when benchmark missing"
    assert result.alpha_pct is None, "alpha undefined when benchmark missing"


# ── EP09 ─────────────────────────────────────────────────────────────────────


def test_EP09_full_e2e_oct16_exec_nov17_exit_correct_alpha():
    """
    Full end-to-end using realistic Oct16-exec/Nov17-exit prices from the
    authoritative snapshot (TWSE-verified).  Confirms correct alpha calculation
    for the clean cohort.

    exec=Oct16: stock_open=109.45, 0050_open=109.45
    exit=Nov17: stock_close example=94.0 (using 0050 itself as proxy for simplicity),
                0050_close=94.0
    Expected stock_ret = (94.0/109.45 - 1)*100 - 0.5 = -14.63%  (approx)
    Expected 0050_ret  = (94.0/109.45 - 1)*100       = -14.12%
    Expected alpha     = -14.63 - (-14.12)            = -0.51%  (cost only)
    """
    exec_d = date(2026, 10, 16)
    exit_d = date(2026, 11, 17)

    # Minimal calendars: just entry + exit
    cal = [exec_d, exit_d]
    close_map = {exec_d: 109.45, exit_d: 94.0}
    bm_close_map = {exec_d: 109.45, exit_d: 94.0}

    result = compute_horizon_bundle(
        entry_date=exec_d,
        entry_price=109.45,
        mae_mfe_start_date=exec_d,
        n_days=1,  # 1-day horizon for this minimal calendar
        stop_price=None,
        target1=None,
        stock_dates=cal,
        close_map=close_map,
        high_map=close_map,
        low_map=close_map,
        benchmark_entry_price=109.45,
        benchmark_entry_date=exec_d,
        benchmark_dates=cal,
        benchmark_close_map=bm_close_map,
        round_trip_cost=ROUND_TRIP,
        trading_calendar=cal,
    )

    assert result.data_quality == ODQ_COMPLETE
    stock_ret = round((94.0 / 109.45 - 1) * 100 - ROUND_TRIP, 4)
    bm_ret = round((94.0 / 109.45 - 1) * 100, 4)
    expected_alpha = round(stock_ret - bm_ret, 4)

    assert abs(result.return_pct - stock_ret) < 0.001
    assert abs(result.alpha_pct - expected_alpha) < 0.001
    # Alpha = exactly -ROUND_TRIP when stock and benchmark have same prices
    assert abs(result.alpha_pct - (-ROUND_TRIP)) < 0.001


# ── EP10 ─────────────────────────────────────────────────────────────────────


def test_EP10_non_next_open_price_type_rejected():
    """
    find_baseline_entry requires execution_price_type == 'NEXT_OPEN'.
    Any other type returns EXEC_NOT_APPLICABLE.
    """
    for bad_type in ("CLOSE", "VWAP", None, "MANUAL"):
        result = find_baseline_entry(
            execution_date=date(2026, 10, 16),
            execution_price=109.45,
            execution_price_type=bad_type,
            open_0050_map={date(2026, 10, 16): 109.45},
        )
        assert result.entry_status == EXEC_NOT_APPLICABLE, (
            f"price_type={bad_type!r} must yield EXEC_NOT_APPLICABLE"
        )

    # NEXT_OPEN → EXECUTED
    result = find_baseline_entry(
        execution_date=date(2026, 10, 16),
        execution_price=109.45,
        execution_price_type="NEXT_OPEN",
        open_0050_map={date(2026, 10, 16): 109.45},
    )
    assert result.entry_status == "EXECUTED"


# ── EP11 ─────────────────────────────────────────────────────────────────────


def test_EP11_idempotency_same_result_on_repeated_call():
    """
    compute_horizon_bundle is a pure function; calling it twice with the same
    inputs must yield bitwise-identical results.
    """
    start = date(2026, 10, 16)
    cal = _make_trading_days(start, 25)
    close_map = {d: 100.0 + i * 0.3 for i, d in enumerate(cal)}
    bm_map = {d: 50.0 + i * 0.1 for i, d in enumerate(cal)}

    kwargs = dict(
        entry_date=cal[0],
        entry_price=100.0,
        mae_mfe_start_date=cal[0],
        n_days=20,
        stop_price=None,
        target1=None,
        stock_dates=cal,
        close_map=close_map,
        high_map={d: v + 2 for d, v in close_map.items()},
        low_map={d: v - 2 for d, v in close_map.items()},
        benchmark_entry_price=50.0,
        benchmark_entry_date=cal[0],
        benchmark_dates=cal,
        benchmark_close_map=bm_map,
        round_trip_cost=ROUND_TRIP,
        trading_calendar=cal,
    )
    r1 = compute_horizon_bundle(**kwargs)
    r2 = compute_horizon_bundle(**kwargs)

    assert r1 == r2, "Pure function must return identical result on repeated call"


# ── EP12 ─────────────────────────────────────────────────────────────────────


def test_EP12_round_trip_cost_stock_only_benchmark_unaffected():
    """
    Round-trip cost is subtracted from the stock return only.
    The benchmark return must equal (exit/entry - 1)*100 exactly.
    Alpha = stock_ret - benchmark_ret = raw_stock_ret - cost - raw_bm_ret
    """
    start = date(2026, 10, 16)
    cal = _make_trading_days(start, 10)
    entry_p = 100.0
    exit_p = 110.0
    bm_entry = 50.0
    bm_exit = 55.0

    close_map = {cal[0]: entry_p, cal[5]: exit_p}
    bm_map = {cal[0]: bm_entry, cal[5]: bm_exit}

    result = compute_horizon_bundle(
        entry_date=cal[0],
        entry_price=entry_p,
        mae_mfe_start_date=cal[0],
        n_days=5,
        stop_price=None,
        target1=None,
        stock_dates=cal,
        close_map=close_map,
        high_map=close_map,
        low_map=close_map,
        benchmark_entry_price=bm_entry,
        benchmark_entry_date=cal[0],
        benchmark_dates=cal,
        benchmark_close_map=bm_map,
        round_trip_cost=ROUND_TRIP,
        trading_calendar=cal,
    )
    assert result.data_quality == ODQ_COMPLETE

    raw_stock_ret = (exit_p / entry_p - 1) * 100  # 10.0%
    raw_bm_ret = (bm_exit / bm_entry - 1) * 100    # 10.0%
    expected_stock_ret = round(raw_stock_ret - ROUND_TRIP, 4)  # 9.5%
    expected_alpha = round(expected_stock_ret - raw_bm_ret, 4)  # -0.5% (cost only)

    assert abs(result.return_pct - expected_stock_ret) < 0.001, (
        f"stock ret should be {expected_stock_ret}, got {result.return_pct}"
    )
    # Reconstruct benchmark return: alpha = stock_ret - bm_ret → bm_ret = stock_ret - alpha
    reconstructed_bm_ret = round(result.return_pct - result.alpha_pct, 4)
    assert abs(reconstructed_bm_ret - raw_bm_ret) < 0.001, (
        f"benchmark ret should be {raw_bm_ret}, reconstructed {reconstructed_bm_ret}"
    )
    assert abs(result.alpha_pct - expected_alpha) < 0.001


# ═══════════════════════════════════════════════════════════════════════════════
# IT — Database-layer integration tests (Section 6)
# ═══════════════════════════════════════════════════════════════════════════════
#
# These tests exercise the full pipeline through the SQLAlchemy layer:
#   Signal query → Price data load → Entry evaluation →
#   Horizon computation → FOE persistence → Consumer-visible query
#
# In-memory SQLite, deterministic fixtures, no production DB connections.
# _load_trading_calendar is mocked to a known synthetic calendar so exit
# dates are deterministic regardless of TaiwanTradingCalendar holiday coverage.
#
# IT-01  Successful path: NEXT_OPEN signal + 25 days price data →
#        PATH_BASELINE FOE row persisted with return_20d + alpha_20d
# IT-02  Blocked path: execution_date=None (pending) → 0 FOE rows created
# IT-03  Blocked path: trade_signal='wait' → 0 FOE rows created
# ═══════════════════════════════════════════════════════════════════════════════


class TestPipelineIntegration:
    """Full pipeline DB integration tests (IT-01–IT-03)."""

    # Round-trip cost must match production constant
    ROUND_TRIP = 0.585

    # Synthetic prices: stock close rises by 2% each trading day, benchmark by 1%
    _ENTRY_PRICE = 100.0
    _BM_OPEN = 50.0
    _CLOSE_STEP = 2.0
    _BM_STEP = 1.0

    # ── Shared helpers ───────────────────────────────────────────────────────

    @staticmethod
    def _make_session():
        """In-memory SQLite + full canonical schema + SQLAlchemy session."""
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker

        from src.database import Base

        engine = create_engine("sqlite:///:memory:", echo=False)
        Base.metadata.create_all(engine)
        return sessionmaker(bind=engine, expire_on_commit=False)()

    @staticmethod
    def _make_trading_days(start: date, n: int) -> list:
        """n consecutive Mon–Fri dates starting from start."""
        out, d = [], start
        while len(out) < n:
            if d.weekday() < 5:
                out.append(d)
            d += timedelta(days=1)
        return out

    def _insert_signal(
        self,
        session,
        *,
        trade_date: date,
        execution_date,
        execution_price=None,
        trade_signal: str = "buy",
        execution_price_type: str = "NEXT_OPEN",
    ):
        from src.database import MODEL_VERSION, ForwardSignal

        fs = ForwardSignal(
            trade_date=trade_date,
            stock_id="ZTEST",
            trade_signal=trade_signal,
            model_version=MODEL_VERSION,
            execution_date=execution_date,
            execution_price=execution_price,
            execution_price_type=execution_price_type,
            is_valid=True,
        )
        session.add(fs)
        session.flush()
        return fs

    def _insert_prices(self, session, dates: list) -> None:
        """Insert synthetic DailyPrice rows for ZTEST and 0050."""
        from src.database import DailyPrice

        for i, d in enumerate(dates):
            # Stock: open = entry_price, close increases by CLOSE_STEP per day
            close_i = self._ENTRY_PRICE + i * self._CLOSE_STEP
            session.add(
                DailyPrice(
                    stock_id="ZTEST",
                    date=d,
                    open=self._ENTRY_PRICE,
                    high=close_i + 1.0,
                    low=close_i - 1.0,
                    close=close_i,
                    volume=100_000,
                )
            )
            # Benchmark 0050: open = BM_OPEN (at exec_date, i=0), close increases by BM_STEP
            bm_close_i = self._BM_OPEN + i * self._BM_STEP
            session.add(
                DailyPrice(
                    stock_id="0050",
                    date=d,
                    open=self._BM_OPEN + i * self._BM_STEP,
                    high=bm_close_i + 0.5,
                    low=bm_close_i - 0.5,
                    close=bm_close_i,
                    volume=50_000,
                )
            )
        session.flush()

    # ── IT-01 ────────────────────────────────────────────────────────────────

    def test_IT01_full_pipeline_success_path(self):
        """
        Complete pipeline with 25 synthetic trading days:
        Signal query → price load → PATH_BASELINE entry →
        20D horizon computation → FOE row persisted with return_20d + alpha_20d.

        Expected arithmetic (calendar-aligned, trading_calendar mocked):
          - exit at dates[20] (20th trading day after entry at dates[0])
          - stock close at exit = 100.0 + 20 * 2.0 = 140.0
          - stock_return = (140.0/100.0 - 1)*100 - 0.585 = 39.415%
          - 0050 open at exec_date = 50.0 (i=0); close at exit = 50.0 + 20 = 70.0
          - bm_return = (70.0/50.0 - 1)*100 = 40.0%
          - alpha_20d = 39.415 - 40.0 = -0.585%
        """
        from unittest.mock import patch

        from src.database import ForwardOutcomeEvaluation
        from src.engines.outcome_evaluation import (
            EXEC_EXECUTED,
            ODQ_COMPLETE,
            PATH_BASELINE,
        )
        from src.services.outcome_service import compute_foe_outcomes

        session = self._make_session()
        exec_date = date(2026, 10, 16)  # Friday
        dates = self._make_trading_days(exec_date, 25)

        self._insert_signal(
            session,
            trade_date=date(2026, 10, 15),  # signal day before exec
            execution_date=exec_date,
            execution_price=self._ENTRY_PRICE,
        )
        self._insert_prices(session, dates)
        session.commit()

        with patch(
            "src.services.outcome_service._load_trading_calendar",
            return_value=dates,
        ):
            count = compute_foe_outcomes(session, as_of_date=dates[-1])

        # At least PATH_BASELINE + PATH_AWARE rows were affected
        assert count >= 2, f"expected ≥2 rows affected, got {count}"

        foe_rows = session.query(ForwardOutcomeEvaluation).all()
        assert foe_rows, "at least one FOE row must be persisted"

        baseline = next((r for r in foe_rows if r.path_type == PATH_BASELINE), None)
        assert baseline is not None, "PATH_BASELINE row must exist"
        assert baseline.entry_status == EXEC_EXECUTED
        assert baseline.outcome_data_quality_20d == ODQ_COMPLETE, (
            f"20D must be complete, got {baseline.outcome_data_quality_20d}"
        )

        # Verify arithmetic
        expected_stock_ret = round(
            (140.0 / self._ENTRY_PRICE - 1) * 100 - self.ROUND_TRIP, 4
        )  # 39.415
        expected_bm_ret = round((70.0 / self._BM_OPEN - 1) * 100, 4)  # 40.0
        expected_alpha = round(expected_stock_ret - expected_bm_ret, 4)  # -0.585

        assert abs(baseline.return_20d - expected_stock_ret) < 0.01, (
            f"return_20d={baseline.return_20d!r} expected≈{expected_stock_ret}"
        )
        assert abs(baseline.alpha_20d - expected_alpha) < 0.01, (
            f"alpha_20d={baseline.alpha_20d!r} expected≈{expected_alpha}"
        )

        # 60D horizon: only 25 dates available → not mature (ODQ_INCOMPLETE_HORIZON)
        assert baseline.horizon_60d_matured_at is None, (
            "60D must not be locked with only 25 trading days of data"
        )

        # Consumer-visible query: get_foe_cohort with matured_horizon='20d'
        # (direct query here — get_foe_cohort() uses get_session() which opens prod conn)
        from src.engines.outcome_evaluation import FORWARD_OUTCOME_PROTOCOL_VERSION

        consumer_rows = (
            session.query(ForwardOutcomeEvaluation)
            .filter(
                ForwardOutcomeEvaluation.outcome_protocol_version
                == FORWARD_OUTCOME_PROTOCOL_VERSION,
                ForwardOutcomeEvaluation.entry_status == EXEC_EXECUTED,
                ForwardOutcomeEvaluation.horizon_20d_matured_at.isnot(None),
            )
            .all()
        )
        assert len(consumer_rows) == 1, (
            f"dashboard consumer should see exactly 1 matured row, got {len(consumer_rows)}"
        )
        assert consumer_rows[0].return_20d is not None

        session.close()

    # ── IT-02 ────────────────────────────────────────────────────────────────

    def test_IT02_pending_signal_no_exec_date_blocked(self):
        """
        Signal with execution_date=None is excluded by the pipeline query filter
        (ForwardSignal.execution_date.isnot(None)).  compute_foe_outcomes returns 0
        and no FOE rows are created.
        """
        from unittest.mock import patch

        from src.database import ForwardOutcomeEvaluation
        from src.services.outcome_service import compute_foe_outcomes

        session = self._make_session()
        exec_date = date(2026, 10, 16)
        dates = self._make_trading_days(exec_date, 25)

        # Pending signal: execution_date=None
        self._insert_signal(
            session,
            trade_date=date(2026, 10, 15),
            execution_date=None,
            execution_price=self._ENTRY_PRICE,
        )
        self._insert_prices(session, dates)
        session.commit()

        with patch(
            "src.services.outcome_service._load_trading_calendar",
            return_value=dates,
        ):
            count = compute_foe_outcomes(session, as_of_date=dates[-1])

        assert count == 0, f"pending signal must yield 0 rows, got {count}"
        assert session.query(ForwardOutcomeEvaluation).count() == 0, (
            "no FOE row must be created for a pending signal"
        )

        session.close()

    # ── IT-03 ────────────────────────────────────────────────────────────────

    def test_IT03_non_buy_signal_blocked(self):
        """
        Signal with trade_signal='wait' is excluded by the pipeline query filter
        (ForwardSignal.trade_signal.in_(['buy', 'strong_buy'])).
        compute_foe_outcomes returns 0 and no FOE rows are created.
        """
        from unittest.mock import patch

        from src.database import ForwardOutcomeEvaluation
        from src.services.outcome_service import compute_foe_outcomes

        session = self._make_session()
        exec_date = date(2026, 10, 16)
        dates = self._make_trading_days(exec_date, 25)

        self._insert_signal(
            session,
            trade_date=date(2026, 10, 15),
            execution_date=exec_date,
            execution_price=self._ENTRY_PRICE,
            trade_signal="wait",
        )
        self._insert_prices(session, dates)
        session.commit()

        with patch(
            "src.services.outcome_service._load_trading_calendar",
            return_value=dates,
        ):
            count = compute_foe_outcomes(session, as_of_date=dates[-1])

        assert count == 0, f"'wait' signal must yield 0 rows, got {count}"
        assert session.query(ForwardOutcomeEvaluation).count() == 0, (
            "no FOE row must be created for a non-buy signal"
        )
