"""
outcomes_writer.py — Research-isolated outcome computation for v8.0 ForwardSignals.

Writes to fs_outcome_research (NOT to forward_signals).
Pre-defined research version: 'v8.0_outcomes_v1'

DESIGN CONSTRAINTS
------------------
- Do NOT modify forward_signals table (read-only source)
- Returns are net of ROUND_TRIP_COST (0.585%)
- Exit price: close on execution_date + N trading days of THAT STOCK
- Benchmark: 0050 close on same calendar exit date (calendar-aligned)
- Alpha = stock_net_return - benchmark_gross_return (cost charged to stock side only)
- MAE/MFE: computed over execution_date+1 → exit_date_20d using daily high/low
- Stop/target: daily low ≤ stop_price, daily high ≥ target1 (conservative)
- Same-day stop+target ambiguity: recorded, NOT resolved in favor of either side
- 60D horizon: not computed (Oct 28 + 60TD ≈ Jan 15 2027, not yet mature)
- V2 approximation: daily low touches entry range? EXPLICITLY labeled as proxy.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

RESEARCH_VERSION = "v8.0_outcomes_v2"  # v2: corrected alpha formula
RESEARCH_VERSION_V1 = "v8.0_outcomes_v1"  # v1: buggy (gross excess) — kept for audit
ROUND_TRIP_COST = 0.585  # mirrors production
HORIZONS = (5, 10, 20)  # 60D deferred — windows not mature


# ── Outcome status codes ──────────────────────────────────────
class OutcomeStatus:
    COMPUTED = "COMPUTED"
    EXPIRED_NO_ENTRY = "EXPIRED_NO_ENTRY"  # no execution_price
    NO_OPEN_PRICE = "NO_OPEN_PRICE"  # execution_price is None
    BENCHMARK_MISSING = "BENCHMARK_MISSING"  # 0050 data gap
    DATA_SHORT = "DATA_SHORT"  # < N TD available
    CONTAMINATED = "CONTAMINATED"  # is_valid=False signals


@dataclass
class SignalOutcome:
    signal_id: int
    stock_id: str
    trade_date: str
    trade_signal: str
    pt_score: Optional[float]
    ma20_gap: Optional[float]
    ma60_gap: Optional[float]
    ma60_slope: Optional[float]
    vol_ratio: Optional[float]
    market_regime: Optional[str]
    entry_convention: str
    entry_date: Optional[str]
    entry_price: Optional[float]
    stop_price: Optional[float]
    target1: Optional[float]
    return_5d: Optional[float] = None
    alpha_5d: Optional[float] = None
    return_10d: Optional[float] = None
    alpha_10d: Optional[float] = None
    return_20d: Optional[float] = None
    alpha_20d: Optional[float] = None
    mae_20d: Optional[float] = None
    mfe_20d: Optional[float] = None
    stop_hit_date: Optional[str] = None
    target1_hit_date: Optional[str] = None
    stop_target_ambiguous_date: Optional[str] = None
    exit_date_20d: Optional[str] = None
    benchmark_exit_date_20d: Optional[str] = None
    v2_approx_entry_date: Optional[str] = None
    v2_approx_entry_price: Optional[float] = None
    v2_approx_outcome_status: Optional[str] = None
    outcome_status: str = OutcomeStatus.EXPIRED_NO_ENTRY
    research_version: str = RESEARCH_VERSION
    computed_at: str = ""


def _net_return(
    entry: float, exit_price: float, cost_pct: float = ROUND_TRIP_COST
) -> float:
    """Net return % including round-trip transaction cost."""
    gross = (exit_price / entry - 1.0) * 100.0
    return gross - cost_pct


def _bench_return(entry_0050: float, exit_0050: float) -> Optional[float]:
    if entry_0050 is None or exit_0050 is None or entry_0050 <= 0:
        return None
    return (exit_0050 / entry_0050 - 1.0) * 100.0


def _load_price_map(
    cur,
    stock_id: str,
    start_date: str,
    end_date: str,
) -> Tuple[List[date], Dict[date, float], Dict[date, float], Dict[date, float]]:
    """Return (sorted_dates, close_map, high_map, low_map) for a stock."""
    cur.execute(
        "SELECT date, close, high, low FROM daily_prices "
        "WHERE stock_id = ? AND date >= ? AND date <= ? ORDER BY date",
        (stock_id, start_date, end_date),
    )
    dates, close_map, high_map, low_map = [], {}, {}, {}
    for row in cur.fetchall():
        d = date.fromisoformat(row[0])
        dates.append(d)
        if row[1] is not None:
            close_map[d] = float(row[1])
        if row[2] is not None:
            high_map[d] = float(row[2])
        if row[3] is not None:
            low_map[d] = float(row[3])
    return dates, close_map, high_map, low_map


def _compute_horizons(
    entry_price: float,
    entry_date: date,
    stock_dates: List[date],
    close_map: Dict[date, float],
    high_map: Dict[date, float],
    low_map: Dict[date, float],
    bench_close: Dict[date, float],
    stop_price: Optional[float],
    target1: Optional[float],
) -> dict:
    """
    Compute returns, alpha, MAE/MFE, stop/target hits.
    Returns dict with all computed fields.
    """
    result: dict = {}

    # Find entry_date in stock_dates
    try:
        idx_entry = stock_dates.index(entry_date)
    except ValueError:
        return {"outcome_status": OutcomeStatus.DATA_SHORT}

    # Horizons
    for n in HORIZONS:
        exit_idx = idx_entry + n
        if exit_idx >= len(stock_dates):
            result[f"outcome_status_{n}d"] = OutcomeStatus.DATA_SHORT
            continue
        exit_date = stock_dates[exit_idx]
        exit_price = close_map.get(exit_date)
        if exit_price is None:
            result[f"outcome_status_{n}d"] = OutcomeStatus.DATA_SHORT
            continue
        ret = _net_return(entry_price, exit_price)
        result[f"return_{n}d"] = round(ret, 4)
        result[f"exit_date_{n}d"] = str(exit_date)
        # Alpha
        bench_exit = bench_close.get(exit_date)
        bench_entry = bench_close.get(entry_date)
        b_ret = _bench_return(bench_entry, bench_exit)
        if b_ret is not None:
            # alpha = stock_net_return − benchmark_gross_return
            # (transaction cost charged to stock side only; benchmark uses price return)
            result[f"alpha_{n}d"] = round(ret - b_ret, 4)
            result[f"benchmark_exit_date_{n}d"] = str(exit_date)

    # MAE/MFE over execution_date+1 to 20D exit
    exit_20d_str = result.get("exit_date_20d")
    if exit_20d_str:
        exit_20d = date.fromisoformat(exit_20d_str)
        mae = 0.0
        mfe = 0.0
        for d in stock_dates[idx_entry + 1 :]:
            if d > exit_20d:
                break
            lo = low_map.get(d)
            hi = high_map.get(d)
            if lo is not None:
                adverse = (entry_price - lo) / entry_price * 100.0
                mae = max(mae, adverse)
            if hi is not None:
                favorable = (hi - entry_price) / entry_price * 100.0
                mfe = max(mfe, favorable)
        result["mae_20d"] = round(mae, 4)
        result["mfe_20d"] = round(mfe, 4)

    # Stop/target hit detection
    stop_hit_d: Optional[date] = None
    t1_hit_d: Optional[date] = None
    ambiguous_d: Optional[date] = None

    if stop_price is not None or target1 is not None:
        for d in stock_dates[idx_entry + 1 :]:
            if exit_20d_str and d > date.fromisoformat(exit_20d_str):
                break
            lo = low_map.get(d)
            hi = high_map.get(d)
            if (
                stop_price is not None
                and stop_hit_d is None
                and lo is not None
                and lo <= stop_price
            ):
                stop_hit_d = d
            if (
                target1 is not None
                and t1_hit_d is None
                and hi is not None
                and hi >= target1
            ):
                t1_hit_d = d

        if stop_hit_d is not None and t1_hit_d is not None and stop_hit_d == t1_hit_d:
            ambiguous_d = stop_hit_d
            result["stop_target_ambiguous_date"] = str(ambiguous_d)

        if stop_hit_d is not None:
            result["stop_hit_date"] = str(stop_hit_d)
        if t1_hit_d is not None:
            result["target1_hit_date"] = str(t1_hit_d)

    return result


def _v2_approx(
    entry_low: Optional[float],
    entry_high: Optional[float],
    stock_dates: List[date],
    low_map: Dict[date, float],
    close_map: Dict[date, float],
    trade_date: date,
    max_wait_td: int = 10,
) -> Tuple[Optional[str], Optional[float], str]:
    """
    Daily-candle proxy for V2 conditional entry.
    Returns (approx_entry_date, approx_entry_price, approx_status).

    CAUTION: Uses daily low to infer intraday entry — cannot determine exact sequence.
    This is explicitly an approximation, NOT true intraday V2 confirmation.
    """
    if entry_low is None or entry_high is None:
        return None, None, "V2_NO_ENTRY_RANGE"

    try:
        idx_signal = stock_dates.index(trade_date)
    except ValueError:
        return None, None, "V2_SIGNAL_DATE_MISSING"

    # Look at the N days after trade_date
    for d in stock_dates[idx_signal + 1 : idx_signal + 1 + max_wait_td]:
        lo = low_map.get(d)
        if lo is not None and lo <= entry_high:
            # Daily low touched entry range — conservative: use entry_high as entry
            approx_price = entry_high
            return str(d), approx_price, "V2_APPROX_TOUCHED_DAILY_CANDLE"

    return None, None, "V2_NEVER_TOUCHED_WITHIN_10TD"


class OutcomeWriter:
    """
    Computes research outcomes for valid ForwardSignals.
    Writes to fs_outcome_research (research-isolated, NOT forward_signals).
    """

    CREATE_TABLE_SQL = """
    CREATE TABLE IF NOT EXISTS fs_outcome_research (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        signal_id INTEGER NOT NULL,
        stock_id TEXT NOT NULL,
        trade_date TEXT NOT NULL,
        trade_signal TEXT NOT NULL,
        pt_score REAL,
        ma20_gap REAL,
        ma60_gap REAL,
        ma60_slope REAL,
        vol_ratio REAL,
        market_regime TEXT,
        entry_convention TEXT NOT NULL,
        entry_date TEXT,
        entry_price REAL,
        stop_price REAL,
        target1 REAL,
        return_5d REAL,
        alpha_5d REAL,
        return_10d REAL,
        alpha_10d REAL,
        return_20d REAL,
        alpha_20d REAL,
        mae_20d REAL,
        mfe_20d REAL,
        stop_hit_date TEXT,
        target1_hit_date TEXT,
        stop_target_ambiguous_date TEXT,
        exit_date_20d TEXT,
        benchmark_exit_date_20d TEXT,
        v2_approx_entry_date TEXT,
        v2_approx_entry_price REAL,
        v2_approx_outcome_status TEXT,
        outcome_status TEXT NOT NULL,
        research_version TEXT NOT NULL,
        computed_at TEXT NOT NULL,
        UNIQUE (signal_id, research_version)
    )
    """

    def __init__(self, db_path: str = "data/platform.db"):
        self.db_path = db_path

    def _get_conn(self):
        import sqlite3

        conn = sqlite3.connect(self.db_path)
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def migrate(self) -> None:
        """Create fs_outcome_research table if not exists."""
        conn = self._get_conn()
        conn.execute(self.CREATE_TABLE_SQL)
        conn.commit()
        conn.close()

    def compute_all(self, dry_run: bool = False) -> dict:
        """
        Compute outcomes for all valid ForwardSignals.
        Returns summary statistics.
        """

        conn = self._get_conn()
        cur = conn.cursor()

        if not dry_run:
            conn.execute(self.CREATE_TABLE_SQL)
            conn.commit()

        # Pre-load 0050 benchmark
        cur.execute(
            "SELECT date, open, close FROM daily_prices WHERE stock_id = '0050' ORDER BY date"
        )
        bench_rows = cur.fetchall()
        bench_close: Dict[date, float] = {}
        bench_open: Dict[date, float] = {}
        for row in bench_rows:
            d = date.fromisoformat(row[0])
            if row[2] is not None:
                bench_close[d] = float(row[2])
            if row[1] is not None:
                bench_open[d] = float(row[1])

        # Load valid ForwardSignals
        cur.execute(
            """
            SELECT
                id, stock_id, trade_date, trade_signal, pt_score,
                ma20_gap, ma60_gap, ma60_slope, vol_ratio,
                market_regime_at_signal,
                execution_date, execution_price,
                stop_price, target1, entry_low, entry_high
            FROM forward_signals
            WHERE (is_valid IS NOT 0 OR is_valid IS NULL)
            ORDER BY trade_date, stock_id
            """,
        )
        signals = cur.fetchall()

        # Pre-load daily prices for all stocks (batch for performance)
        # Determine overall date range
        min_exec_date = "2026-10-15"
        max_exit_date = "2026-12-08"

        stock_ids = list({row[1] for row in signals})
        cur.execute(
            f"SELECT stock_id, date, close, high, low FROM daily_prices "
            f"WHERE stock_id IN ({','.join(['?']*len(stock_ids))}) "
            f"AND date >= ? AND date <= ? ORDER BY stock_id, date",
            stock_ids + [min_exec_date, max_exit_date],
        )
        price_rows = cur.fetchall()

        # Build per-stock price maps
        stock_price_data: Dict[str, Tuple] = {}
        cur_stock = None
        cur_dates: List[date] = []
        cur_close: Dict[date, float] = {}
        cur_high: Dict[date, float] = {}
        cur_low: Dict[date, float] = {}
        for row in price_rows:
            sid = row[0]
            if sid != cur_stock:
                if cur_stock is not None:
                    stock_price_data[cur_stock] = (
                        cur_dates,
                        cur_close,
                        cur_high,
                        cur_low,
                    )
                cur_stock = sid
                cur_dates, cur_close, cur_high, cur_low = [], {}, {}, {}
            d = date.fromisoformat(row[1])
            cur_dates.append(d)
            if row[2] is not None:
                cur_close[d] = float(row[2])
            if row[3] is not None:
                cur_high[d] = float(row[3])
            if row[4] is not None:
                cur_low[d] = float(row[4])
        if cur_stock is not None:
            stock_price_data[cur_stock] = (cur_dates, cur_close, cur_high, cur_low)

        # Also need full range for trade_date lookup (V2 approx)
        cur.execute(
            f"SELECT stock_id, date, low FROM daily_prices "
            f"WHERE stock_id IN ({','.join(['?']*len(stock_ids))}) "
            f"AND date >= '2026-10-14' AND date <= '2026-12-08' ORDER BY stock_id, date",
            stock_ids,
        )
        full_price_rows = cur.fetchall()
        stock_full_data: Dict[str, Tuple] = {}
        cur_stock = None
        cur_dates_full: List[date] = []
        cur_close_full: Dict[date, float] = {}
        cur_low_full: Dict[date, float] = {}
        for row in full_price_rows:
            sid = row[0]
            if sid != cur_stock:
                if cur_stock is not None:
                    stock_full_data[cur_stock] = (
                        cur_dates_full,
                        cur_close_full,
                        cur_low_full,
                    )
                cur_stock = sid
                cur_dates_full, cur_close_full, cur_low_full = [], {}, {}
            d = date.fromisoformat(row[1])
            cur_dates_full.append(d)
            if row[2] is not None:
                cur_low_full[d] = float(row[2])
        if cur_stock is not None:
            stock_full_data[cur_stock] = (cur_dates_full, cur_close_full, cur_low_full)

        now_str = datetime.now(timezone.utc).isoformat()
        stats = {
            "COMPUTED": 0,
            "EXPIRED_NO_ENTRY": 0,
            "NO_OPEN_PRICE": 0,
            "BENCHMARK_MISSING": 0,
            "DATA_SHORT": 0,
        }
        rows_to_insert = []

        for sig in signals:
            (
                sig_id,
                stock_id,
                trade_date_str,
                trade_signal,
                pt_score,
                ma20_gap,
                ma60_gap,
                ma60_slope,
                vol_ratio,
                market_regime,
                exec_date_str,
                exec_price,
                stop_price,
                target1,
                entry_low,
                entry_high,
            ) = sig

            base = dict(
                signal_id=sig_id,
                stock_id=stock_id,
                trade_date=trade_date_str,
                trade_signal=trade_signal,
                pt_score=pt_score,
                ma20_gap=ma20_gap,
                ma60_gap=ma60_gap,
                ma60_slope=ma60_slope,
                vol_ratio=vol_ratio,
                market_regime=market_regime,
                stop_price=stop_price,
                target1=target1,
                research_version=RESEARCH_VERSION,
                computed_at=now_str,
                # defaults — overwritten by update() below when computed
                entry_convention=None,
                entry_date=None,
                entry_price=None,
                return_5d=None,
                alpha_5d=None,
                return_10d=None,
                alpha_10d=None,
                return_20d=None,
                alpha_20d=None,
                mae_20d=None,
                mfe_20d=None,
                stop_hit_date=None,
                target1_hit_date=None,
                stop_target_ambiguous_date=None,
                exit_date_20d=None,
                benchmark_exit_date_20d=None,
                v2_approx_entry_date=None,
                v2_approx_entry_price=None,
                v2_approx_outcome_status=None,
                outcome_status=OutcomeStatus.EXPIRED_NO_ENTRY,
            )

            if exec_price is None:
                base.update(
                    entry_convention="EXPIRED_NO_ENTRY",
                    entry_date=None,
                    entry_price=None,
                    outcome_status=OutcomeStatus.EXPIRED_NO_ENTRY,
                )
                stats["EXPIRED_NO_ENTRY"] += 1
                rows_to_insert.append(base)
                continue

            exec_date = date.fromisoformat(exec_date_str)
            entry_price = float(exec_price)

            # Check benchmark on entry date
            if exec_date not in bench_close:
                base.update(
                    entry_convention="V1_NEXT_OPEN",
                    entry_date=exec_date_str,
                    entry_price=entry_price,
                    outcome_status=OutcomeStatus.BENCHMARK_MISSING,
                )
                stats["BENCHMARK_MISSING"] += 1
                rows_to_insert.append(base)
                continue

            # Get stock price data
            pd_data = stock_price_data.get(stock_id)
            if pd_data is None:
                base.update(
                    entry_convention="V1_NEXT_OPEN",
                    entry_date=exec_date_str,
                    entry_price=entry_price,
                    outcome_status=OutcomeStatus.DATA_SHORT,
                )
                stats["DATA_SHORT"] += 1
                rows_to_insert.append(base)
                continue

            stock_dates, close_map, high_map, low_map = pd_data

            # Compute returns
            computed = _compute_horizons(
                entry_price=entry_price,
                entry_date=exec_date,
                stock_dates=stock_dates,
                close_map=close_map,
                high_map=high_map,
                low_map=low_map,
                bench_close=bench_close,
                stop_price=stop_price,
                target1=target1,
            )

            if (
                "outcome_status" in computed
                and computed["outcome_status"] == OutcomeStatus.DATA_SHORT
            ):
                base.update(
                    entry_convention="V1_NEXT_OPEN",
                    entry_date=exec_date_str,
                    entry_price=entry_price,
                    outcome_status=OutcomeStatus.DATA_SHORT,
                )
                stats["DATA_SHORT"] += 1
                rows_to_insert.append(base)
                continue

            # V2 approximation (daily candle proxy)
            trade_date_d = date.fromisoformat(trade_date_str)
            full_data = stock_full_data.get(stock_id, ([], {}, {}))
            v2_dates, _, v2_low_map = full_data
            v2_entry_date_str, v2_entry_price, v2_status = _v2_approx(
                entry_low=float(entry_low) if entry_low else None,
                entry_high=float(entry_high) if entry_high else None,
                stock_dates=v2_dates,
                low_map=v2_low_map,
                close_map={},  # not needed for V2 approx
                trade_date=trade_date_d,
            )

            outcome_status = OutcomeStatus.COMPUTED
            # Mark DATA_SHORT if 20D window not available
            if "return_20d" not in computed:
                outcome_status = OutcomeStatus.DATA_SHORT
                stats["DATA_SHORT"] += 1
            else:
                stats["COMPUTED"] += 1

            base.update(
                entry_convention="V1_NEXT_OPEN",
                entry_date=exec_date_str,
                entry_price=entry_price,
                return_5d=computed.get("return_5d"),
                alpha_5d=computed.get("alpha_5d"),
                return_10d=computed.get("return_10d"),
                alpha_10d=computed.get("alpha_10d"),
                return_20d=computed.get("return_20d"),
                alpha_20d=computed.get("alpha_20d"),
                mae_20d=computed.get("mae_20d"),
                mfe_20d=computed.get("mfe_20d"),
                stop_hit_date=computed.get("stop_hit_date"),
                target1_hit_date=computed.get("target1_hit_date"),
                stop_target_ambiguous_date=computed.get("stop_target_ambiguous_date"),
                exit_date_20d=computed.get("exit_date_20d"),
                benchmark_exit_date_20d=computed.get("benchmark_exit_date_20d"),
                v2_approx_entry_date=v2_entry_date_str,
                v2_approx_entry_price=v2_entry_price,
                v2_approx_outcome_status=v2_status,
                outcome_status=outcome_status,
            )
            rows_to_insert.append(base)

        if not dry_run and rows_to_insert:
            cur.executemany(
                """
                INSERT OR IGNORE INTO fs_outcome_research (
                    signal_id, stock_id, trade_date, trade_signal,
                    pt_score, ma20_gap, ma60_gap, ma60_slope, vol_ratio, market_regime,
                    entry_convention, entry_date, entry_price, stop_price, target1,
                    return_5d, alpha_5d, return_10d, alpha_10d, return_20d, alpha_20d,
                    mae_20d, mfe_20d,
                    stop_hit_date, target1_hit_date, stop_target_ambiguous_date,
                    exit_date_20d, benchmark_exit_date_20d,
                    v2_approx_entry_date, v2_approx_entry_price, v2_approx_outcome_status,
                    outcome_status, research_version, computed_at
                ) VALUES (
                    :signal_id, :stock_id, :trade_date, :trade_signal,
                    :pt_score, :ma20_gap, :ma60_gap, :ma60_slope, :vol_ratio, :market_regime,
                    :entry_convention, :entry_date, :entry_price, :stop_price, :target1,
                    :return_5d, :alpha_5d, :return_10d, :alpha_10d, :return_20d, :alpha_20d,
                    :mae_20d, :mfe_20d,
                    :stop_hit_date, :target1_hit_date, :stop_target_ambiguous_date,
                    :exit_date_20d, :benchmark_exit_date_20d,
                    :v2_approx_entry_date, :v2_approx_entry_price, :v2_approx_outcome_status,
                    :outcome_status, :research_version, :computed_at
                )
                """,
                rows_to_insert,
            )
            conn.commit()

        conn.close()
        stats["total_signals"] = len(signals)
        stats["rows_prepared"] = len(rows_to_insert)
        return stats
