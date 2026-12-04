"""
full_market_freshness_gate.py — Full-market DailyPrice freshness validation

Distinct from DailyPrice Quality Gate (content validity) and OHLC Continuity Gate
(historical completeness). This gate checks whether TODAY's market data is complete
across the full stock universe before allowing PROSPECTIVE decisions.

Statuses:
  FULL_MARKET_FRESH         0050 + coverage_ratio >= threshold (95%) for today.
  PARTIAL_MARKET_UPDATE     0050 present for today, but coverage ratio < threshold.
  BENCHMARK_ONLY_UPDATED    0050 present for today, non-0050 count = 0 (most severe partial).
  STALE                     0050 not present for today (last date < today).
  PROVIDER_NOT_READY        0050 not present and today is a trading day (data not yet published).
  MARKET_CLOSED             Today is not a trading day.
  UNKNOWN                   Cannot determine status (e.g., DB error, empty DB).

Threshold calibration (Nov 2026, post-RC2 clean universe):
  Reference count: ~1,595 non-0050 stocks (723 TWSE + 872 TPEx, observed Nov24-Dec02 2026)
  Min observed: 1,583 (Nov27) / Max: 1,611 (Nov24)
  90% → ceil(1595×0.90) = 1,435: too permissive (partial TPEx day could pass)
  95% → ceil(1595×0.95) = 1,516: recommended — TWSE-only (723) gives 45%, clearly fails
  98% → ceil(1595×0.98) = 1,563: robust, observed min 1,583 > 1,563
  99% → ceil(1595×0.99) = 1,579: observed min 1,583 barely passes; risk of false positive
  Selected: 95% (CoverageGateConfig default) — strictest operationally defensible

MIN_COVERED_STOCKS is a secondary safety floor for environments without a stocks table
(test fixtures, CLI diagnostics). The primary gate uses dynamic ratio check:
  coverage_ratio = observed / reference_count >= config.overall_threshold (95%)
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date, timedelta
from enum import Enum
from typing import List, Optional

# Secondary safety floor for the no-stocks-table path (test fixtures, CLI diagnostics).
# 1,516 = ceil(1,595 × 0.95) — the strict 95% floor of the Nov 2026 clean universe.
# Primary gate uses dynamic ratio: observed/reference_count >= config.overall_threshold.
# Updated from 5,000 (warrant-era) to 1,516 (post-RC2, Nov 2026).
MIN_COVERED_STOCKS = 1_516


class FreshnessStatus(str, Enum):
    FULL_MARKET_FRESH = "FULL_MARKET_FRESH"
    PARTIAL_MARKET_UPDATE = "PARTIAL_MARKET_UPDATE"
    BENCHMARK_ONLY_UPDATED = "BENCHMARK_ONLY_UPDATED"
    STALE = "STALE"
    PROVIDER_NOT_READY = "PROVIDER_NOT_READY"
    MARKET_CLOSED = "MARKET_CLOSED"
    UNKNOWN = "UNKNOWN"


@dataclass
class FreshnessReport:
    status: FreshnessStatus
    trade_date: date
    benchmark_date: Optional[date]  # max date for 0050
    non_benchmark_count: int  # non-0050 stocks on trade_date
    min_required: int
    detail: str

    @property
    def is_blocked(self) -> bool:
        return self.status not in (
            FreshnessStatus.FULL_MARKET_FRESH,
            FreshnessStatus.MARKET_CLOSED,
        )

    def human_readable(self) -> str:
        if self.status == FreshnessStatus.FULL_MARKET_FRESH:
            return f"全市場資料完整（{self.non_benchmark_count:,} 股，0050={self.benchmark_date}）"
        if self.status == FreshnessStatus.PARTIAL_MARKET_UPDATE:
            return (
                f"0050 已更新，但部分股票行情還沒到齊"
                f"（現有 {self.non_benchmark_count:,} 股，需要 >= {self.min_required:,} 股），"
                "因此暫停產生新的研究決策。"
            )
        if self.status == FreshnessStatus.BENCHMARK_ONLY_UPDATED:
            return (
                f"0050 已更新至 {self.benchmark_date}，但全市場股票資料尚未到齊（0 股）。"
                "TWSE 資料通常在台灣時間 15:30–16:00 發布。"
            )
        if self.status == FreshnessStatus.STALE:
            return (
                f"DailyPrice 已過期：0050 最新日期 {self.benchmark_date}，"
                f"今日為 {self.trade_date}。"
            )
        if self.status == FreshnessStatus.PROVIDER_NOT_READY:
            return "今日為交易日，但 TWSE/TPEx 資料尚未發布（通常 15:30 後可用）。"
        if self.status == FreshnessStatus.MARKET_CLOSED:
            return f"{self.trade_date} 為非交易日（例假日或週末）。"
        return f"無法判斷資料狀態：{self.detail}"


# ── Dynamic coverage gate ─────────────────────────────────────────────────────


@dataclass
class CoverageGateConfig:
    overall_threshold: float = (
        0.95  # fraction of reference required for FULL_MARKET_FRESH
    )
    twse_threshold: float = 0.90
    tpex_threshold: float = 0.85
    reference_window_days: int = 10  # look-back window for TPEx reference denominator
    twse_lookback_days: int = 30  # look-back for TWSE reference (stocks table activity)
    twse_ref_floor: int = 500  # floor if stocks table returns too few active stocks
    tpex_ref_floor: int = 800  # floor if no TPEx reference data available


@dataclass
class FullCoverageReport:
    status: FreshnessStatus
    trade_date: date
    benchmark_present: bool
    benchmark_date: Optional[date]
    # Overall coverage
    observed_count: int  # non-0050 stocks with today's data
    reference_count: int  # denominator (TWSE ref + TPEx ref)
    coverage_ratio: float  # observed_count / reference_count
    threshold_met: bool
    # Per-market
    twse_observed: int
    twse_reference: int
    twse_coverage: float
    tpex_observed: int
    tpex_reference: int
    tpex_coverage: float
    # Anomalies
    missing_known: List[str]  # TWSE stocks (from stocks table) not seen today
    duplicate_count: int  # extra rows beyond one per stock_id on trade_date
    invalid_ohlcv_count: int  # stocks with NULL open or close
    # Source-date
    benchmark_date_matches: bool  # 0050 date == trade_date
    # Human-readable
    detail: str

    @property
    def is_blocked(self) -> bool:
        return self.status not in (
            FreshnessStatus.FULL_MARKET_FRESH,
            FreshnessStatus.MARKET_CLOSED,
        )


def check_market_coverage(
    conn: sqlite3.Connection,
    trade_date: date,
    config: Optional[CoverageGateConfig] = None,
    is_trading_day: Optional[bool] = None,
) -> FullCoverageReport:
    """
    Ratio-based market coverage check.

    Establishes expected denominator from recent observations (not from today's data),
    then computes per-market (TWSE/TPEx) and overall coverage ratios.
    """
    if config is None:
        config = CoverageGateConfig()

    # Short-circuit: explicitly not a trading day
    if is_trading_day is False:
        return FullCoverageReport(
            status=FreshnessStatus.MARKET_CLOSED,
            trade_date=trade_date,
            benchmark_present=False,
            benchmark_date=None,
            observed_count=0,
            reference_count=0,
            coverage_ratio=0.0,
            threshold_met=False,
            twse_observed=0,
            twse_reference=0,
            twse_coverage=0.0,
            tpex_observed=0,
            tpex_reference=0,
            tpex_coverage=0.0,
            missing_known=[],
            duplicate_count=0,
            invalid_ohlcv_count=0,
            benchmark_date_matches=False,
            detail=f"{trade_date} is not a trading day",
        )

    try:
        # 1. Benchmark (0050) check
        row = conn.execute(
            "SELECT MAX(date) FROM daily_prices WHERE stock_id='0050'"
        ).fetchone()
        benchmark_date_str = row[0] if row else None
        benchmark_date = (
            date.fromisoformat(benchmark_date_str) if benchmark_date_str else None
        )
        benchmark_present = benchmark_date is not None
        benchmark_date_matches = (
            benchmark_date == trade_date if benchmark_date else False
        )

        # Check whether stocks table exists; if not, skip per-market split.
        _has_stocks_table = (
            conn.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='stocks'"
            ).fetchone()[0]
            > 0
        )

        if not _has_stocks_table:
            # Simplified path: no stocks table → cannot split TWSE/TPEx
            non_bm_row = conn.execute(
                "SELECT COUNT(DISTINCT stock_id) FROM daily_prices "
                "WHERE stock_id != '0050' AND date = ?",
                (str(trade_date),),
            ).fetchone()
            observed_count = non_bm_row[0] if non_bm_row else 0
            reference_count = max(
                MIN_COVERED_STOCKS, config.twse_ref_floor + config.tpex_ref_floor
            )
            coverage_ratio = (
                observed_count / reference_count if reference_count > 0 else 0.0
            )
            threshold_met = coverage_ratio >= config.overall_threshold
            dup_row = conn.execute(
                "SELECT COALESCE(SUM(dup), 0) FROM (SELECT stock_id, (COUNT(*)-1) AS dup "
                "FROM daily_prices WHERE date=? AND stock_id!='0050' GROUP BY stock_id)",
                (str(trade_date),),
            ).fetchone()
            inv_row = conn.execute(
                "SELECT COUNT(*) FROM daily_prices WHERE date=? AND stock_id!='0050' "
                "AND (open IS NULL OR close IS NULL)",
                (str(trade_date),),
            ).fetchone()
            if not benchmark_present:
                _status = FreshnessStatus.UNKNOWN
                _detail = "No 0050 data in daily_prices"
            elif benchmark_date < trade_date:
                _status = (
                    FreshnessStatus.PROVIDER_NOT_READY
                    if is_trading_day is True
                    else FreshnessStatus.STALE
                )
                _detail = f"0050 last_date={benchmark_date}, today={trade_date}"
            elif observed_count == 0:
                _status = FreshnessStatus.BENCHMARK_ONLY_UPDATED
                _detail = f"0050 updated to {trade_date}, non-0050 count=0"
            elif threshold_met:
                _status = FreshnessStatus.FULL_MARKET_FRESH
                _detail = (
                    f"coverage={coverage_ratio:.1%} ({observed_count}/{reference_count}) "
                    f">= threshold={config.overall_threshold:.0%}"
                )
            else:
                _status = FreshnessStatus.PARTIAL_MARKET_UPDATE
                _detail = (
                    f"coverage={coverage_ratio:.1%} ({observed_count}/{reference_count}) "
                    f"< threshold={config.overall_threshold:.0%}"
                )
            return FullCoverageReport(
                status=_status,
                trade_date=trade_date,
                benchmark_present=benchmark_present,
                benchmark_date=benchmark_date,
                observed_count=observed_count,
                reference_count=reference_count,
                coverage_ratio=coverage_ratio,
                threshold_met=threshold_met,
                twse_observed=0,
                twse_reference=0,
                twse_coverage=0.0,
                tpex_observed=0,
                tpex_reference=0,
                tpex_coverage=0.0,
                missing_known=[],
                duplicate_count=dup_row[0] if dup_row else 0,
                invalid_ohlcv_count=inv_row[0] if inv_row else 0,
                benchmark_date_matches=benchmark_date_matches,
                detail=_detail,
            )

        # 2. TWSE reference: stocks table with activity in last twse_lookback_days
        lookback_start = trade_date - timedelta(days=config.twse_lookback_days)
        twse_ref_row = conn.execute(
            """
            SELECT COUNT(DISTINCT s.stock_id) FROM stocks s
            WHERE s.stock_id != '0050'
              AND EXISTS (
                SELECT 1 FROM daily_prices dp
                WHERE dp.stock_id = s.stock_id AND dp.date >= ?
              )
            """,
            (str(lookback_start),),
        ).fetchone()
        twse_reference = max(
            twse_ref_row[0] if twse_ref_row else 0,
            config.twse_ref_floor,
        )

        # 3. TPEx reference: max non-TWSE stock count over reference window (excluding today)
        ref_window_start = trade_date - timedelta(days=config.reference_window_days)
        tpex_ref_row = conn.execute(
            """
            SELECT MAX(cnt) FROM (
              SELECT date, COUNT(DISTINCT dp.stock_id) AS cnt
              FROM daily_prices dp
              LEFT JOIN stocks s ON s.stock_id = dp.stock_id
              WHERE dp.date >= ? AND dp.date < ? AND dp.stock_id != '0050'
                AND s.stock_id IS NULL
              GROUP BY date
            )
            """,
            (str(ref_window_start), str(trade_date)),
        ).fetchone()
        tpex_ref_raw = tpex_ref_row[0] if tpex_ref_row else None
        tpex_reference = max(
            tpex_ref_raw if tpex_ref_raw is not None else 0,
            config.tpex_ref_floor,
        )

        reference_count = twse_reference + tpex_reference

        # 4. Today's TWSE count (stocks in stocks table)
        twse_obs_row = conn.execute(
            """
            SELECT COUNT(DISTINCT dp.stock_id)
            FROM daily_prices dp
            JOIN stocks s ON s.stock_id = dp.stock_id
            WHERE dp.date = ? AND dp.stock_id != '0050'
            """,
            (str(trade_date),),
        ).fetchone()
        twse_observed = twse_obs_row[0] if twse_obs_row else 0

        # 5. Today's TPEx count (not in stocks table)
        tpex_obs_row = conn.execute(
            """
            SELECT COUNT(DISTINCT dp.stock_id)
            FROM daily_prices dp
            LEFT JOIN stocks s ON s.stock_id = dp.stock_id
            WHERE dp.date = ? AND dp.stock_id != '0050' AND s.stock_id IS NULL
            """,
            (str(trade_date),),
        ).fetchone()
        tpex_observed = tpex_obs_row[0] if tpex_obs_row else 0

        observed_count = twse_observed + tpex_observed
        coverage_ratio = (
            observed_count / reference_count if reference_count > 0 else 0.0
        )
        twse_coverage = twse_observed / twse_reference if twse_reference > 0 else 0.0
        tpex_coverage = tpex_observed / tpex_reference if tpex_reference > 0 else 0.0
        threshold_met = coverage_ratio >= config.overall_threshold

        # 6. Missing known TWSE stocks (capped at 50 to avoid huge lists)
        missing_rows = conn.execute(
            """
            SELECT s.stock_id FROM stocks s
            WHERE s.stock_id != '0050'
              AND NOT EXISTS (
                SELECT 1 FROM daily_prices dp
                WHERE dp.stock_id = s.stock_id AND dp.date = ?
              )
            ORDER BY s.stock_id
            LIMIT 51
            """,
            (str(trade_date),),
        ).fetchall()
        if len(missing_rows) <= 50:
            missing_known = [r[0] for r in missing_rows]
        else:
            missing_known = [r[0] for r in missing_rows[:50]] + ["...truncated"]

        # 7. Duplicate rows
        dup_row = conn.execute(
            """
            SELECT COALESCE(SUM(dup), 0) FROM (
              SELECT stock_id, (COUNT(*) - 1) AS dup
              FROM daily_prices
              WHERE date = ? AND stock_id != '0050'
              GROUP BY stock_id
            )
            """,
            (str(trade_date),),
        ).fetchone()
        duplicate_count = dup_row[0] if dup_row else 0

        # 8. Invalid OHLCV
        inv_row = conn.execute(
            "SELECT COUNT(*) FROM daily_prices "
            "WHERE date = ? AND stock_id != '0050' AND (open IS NULL OR close IS NULL)",
            (str(trade_date),),
        ).fetchone()
        invalid_ohlcv_count = inv_row[0] if inv_row else 0

    except Exception as exc:
        return FullCoverageReport(
            status=FreshnessStatus.UNKNOWN,
            trade_date=trade_date,
            benchmark_present=False,
            benchmark_date=None,
            observed_count=0,
            reference_count=0,
            coverage_ratio=0.0,
            threshold_met=False,
            twse_observed=0,
            twse_reference=0,
            twse_coverage=0.0,
            tpex_observed=0,
            tpex_reference=0,
            tpex_coverage=0.0,
            missing_known=[],
            duplicate_count=0,
            invalid_ohlcv_count=0,
            benchmark_date_matches=False,
            detail=f"DB query error: {exc}",
        )

    # 9. Determine status
    if not benchmark_present:
        status = FreshnessStatus.UNKNOWN
        detail = "No 0050 data in daily_prices"
    elif benchmark_date < trade_date:
        if is_trading_day is True:
            status = FreshnessStatus.PROVIDER_NOT_READY
            detail = (
                f"0050 last_date={benchmark_date}, today={trade_date}; "
                "TWSE data not yet published (expected after 15:30 Taiwan)"
            )
        else:
            status = FreshnessStatus.STALE
            detail = f"0050 last_date={benchmark_date}, today={trade_date}"
    elif reference_count == 0:
        status = FreshnessStatus.UNKNOWN
        detail = "No reference denominator available; cannot assess coverage"
    elif observed_count == 0:
        status = FreshnessStatus.BENCHMARK_ONLY_UPDATED
        detail = (
            f"0050 max_date={benchmark_date}, but non-0050 count on {trade_date}=0; "
            "full market data not yet published"
        )
    elif threshold_met:
        status = FreshnessStatus.FULL_MARKET_FRESH
        detail = (
            f"coverage={coverage_ratio:.1%} ({observed_count:,}/{reference_count:,}) "
            f">= threshold={config.overall_threshold:.0%}; "
            f"TWSE={twse_observed}/{twse_reference}, TPEx={tpex_observed}/{tpex_reference}"
        )
    else:
        status = FreshnessStatus.PARTIAL_MARKET_UPDATE
        detail = (
            f"coverage={coverage_ratio:.1%} ({observed_count:,}/{reference_count:,}) "
            f"< threshold={config.overall_threshold:.0%}; "
            f"TWSE={twse_observed}/{twse_reference}, TPEx={tpex_observed}/{tpex_reference}"
        )

    return FullCoverageReport(
        status=status,
        trade_date=trade_date,
        benchmark_present=benchmark_present,
        benchmark_date=benchmark_date,
        observed_count=observed_count,
        reference_count=reference_count,
        coverage_ratio=coverage_ratio,
        threshold_met=threshold_met,
        twse_observed=twse_observed,
        twse_reference=twse_reference,
        twse_coverage=twse_coverage,
        tpex_observed=tpex_observed,
        tpex_reference=tpex_reference,
        tpex_coverage=tpex_coverage,
        missing_known=missing_known,
        duplicate_count=duplicate_count,
        invalid_ohlcv_count=invalid_ohlcv_count,
        benchmark_date_matches=benchmark_date_matches,
        detail=detail,
    )


def check_market_freshness(
    conn: sqlite3.Connection,
    trade_date: date,
    min_covered_stocks: int = MIN_COVERED_STOCKS,
    is_trading_day: Optional[bool] = None,
) -> FreshnessReport:
    """
    Check whether DailyPrice data for trade_date is fully populated.

    Backward-compatible wrapper around check_market_coverage(). The min_covered_stocks
    parameter is accepted for API compatibility but the actual threshold is determined
    by CoverageGateConfig.overall_threshold (95%) applied to the dynamic reference count.

    Args:
        conn: SQLite connection to platform.db.
        trade_date: The date to check (usually today).
        min_covered_stocks: Kept for API compatibility; not used for threshold logic.
        is_trading_day: Pre-computed trading day flag (skips calendar check if provided).

    Returns:
        FreshnessReport with status and human-readable detail.
    """
    full = check_market_coverage(conn, trade_date, is_trading_day=is_trading_day)
    return FreshnessReport(
        status=full.status,
        trade_date=full.trade_date,
        benchmark_date=full.benchmark_date,
        non_benchmark_count=full.observed_count,
        min_required=full.reference_count,
        detail=full.detail,
    )
