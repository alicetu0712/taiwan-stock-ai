"""
scripts/compute_v2_paired_outcomes.py — V2 paired outcome computation.

Reads ENTRY_READY signals from Neon v2_shadow_signals (research_version='v2_research_v2'),
computes 20D stop-first net returns using local DailyPrice,
joins V1 20D returns from local fs_outcome_research (research_version='v8.0_outcomes_v2'),
writes results to Neon v2_shadow_outcomes.

Scope: max 152 rows (ENTRY_READY, v2_research_v2).
Rollback: psql $NEON_URL -c "DELETE FROM v2_shadow_outcomes WHERE research_version='v8.0_outcomes_v2'"

Usage:
    python3 scripts/compute_v2_paired_outcomes.py --dry-run   # print what would be written
    python3 scripts/compute_v2_paired_outcomes.py             # write to Neon
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Optional

sys.path.insert(0, str(Path(__file__).parent.parent))

ROUND_TRIP_COST_PCT = 0.00585  # 0.585% one-way commission + tax approximation
RESEARCH_VERSION = "v8.0_outcomes_v2"
DB_PATH = Path(__file__).parent.parent / "data" / "platform.db"


def _load_v2_entry_ready(neon_url: str) -> list[dict]:
    """Load ENTRY_READY signals from Neon v2_shadow_signals."""
    import psycopg2

    conn = psycopg2.connect(neon_url)
    cur = conn.cursor()
    cur.execute(
        """
        SELECT trade_date, stock_id, entry_price, stop_price, target_price
        FROM v2_shadow_signals
        WHERE entry_label = 'ENTRY_READY'
          AND research_version = 'v2_research_v2'
          AND is_legacy = FALSE
        ORDER BY trade_date, stock_id
        """
    )
    rows = cur.fetchall()
    conn.close()
    return [
        {
            "trade_date": r[0],
            "stock_id": r[1],
            "entry_price": r[2],
            "stop_price": r[3],
            "target_price": r[4],
        }
        for r in rows
    ]


def _next_trading_day(conn: sqlite3.Connection, after: date, stock_id: str) -> Optional[date]:
    """Find next date with DailyPrice data after `after`."""
    row = conn.execute(
        "SELECT date FROM daily_prices WHERE stock_id=? AND date>? ORDER BY date LIMIT 1",
        (stock_id, after.isoformat()),
    ).fetchone()
    return date.fromisoformat(row[0]) if row else None


def _load_prices_window(
    conn: sqlite3.Connection, stock_id: str, entry_date: date, n_days: int = 25
) -> list[tuple[date, float, float, float]]:
    """Return (date, open, low, close) rows for n_days after entry_date inclusive."""
    rows = conn.execute(
        """
        SELECT date, open, low, close FROM daily_prices
        WHERE stock_id=? AND date>=? ORDER BY date LIMIT ?
        """,
        (stock_id, entry_date.isoformat(), n_days),
    ).fetchall()
    return [(date.fromisoformat(r[0]), r[1], r[2], r[3]) for r in rows]


def _compute_20d_return(
    entry_price: float,
    stop_price: Optional[float],
    target_price: Optional[float],
    prices: list[tuple[date, float, float, float]],
) -> tuple[float, bool, bool, float]:
    """
    Compute net 20D return with stop-first priority.

    Returns (net_return, stop_hit, target_hit, max_drawdown_pct).
    If fewer than 20 price bars: use last available bar.
    Stop-first: if low ≤ stop_price on a day, exit at stop.
    Target: if high ≥ target_price, record target_hit but continue to full 20D
            (conservative: don't early-exit at target unless stop also hit).
    """
    if not prices:
        return 0.0, False, False, 0.0

    # Use first bar's open as actual entry if entry_price is None (fallback)
    actual_entry = entry_price if entry_price else prices[0][2]  # use close
    max_adverse = 0.0
    stop_hit = False
    target_hit = False
    exit_price = prices[-1][3]  # default: last close

    for bar_date, bar_open, bar_low, bar_close in prices[:20]:
        # Check stop
        if stop_price and bar_low <= stop_price and not stop_hit:
            exit_price = stop_price
            stop_hit = True
            break  # stop-first exit

        # Check target (record but don't exit early — conservative)
        if target_price and bar_close >= target_price:
            target_hit = True

        # Track max adverse excursion
        if actual_entry > 0:
            drawdown = (bar_low - actual_entry) / actual_entry
            max_adverse = min(max_adverse, drawdown)

    gross_return = (exit_price - actual_entry) / actual_entry
    net_return = gross_return - ROUND_TRIP_COST_PCT

    return net_return, stop_hit, target_hit, abs(max_adverse)


def _load_v1_returns(conn: sqlite3.Connection) -> dict[tuple[str, str], float]:
    """Load V1 20D net returns from fs_outcome_research keyed by (trade_date_str, stock_id)."""
    rows = conn.execute(
        """
        SELECT fs.trade_date, fs.stock_id, fo.return_20d
        FROM forward_signals fs
        JOIN fs_outcome_research fo ON fo.signal_id = fs.id
        WHERE fo.research_version = ?
          AND fo.outcome_status = 'COMPUTED'
          AND fo.return_20d IS NOT NULL
        """,
        (RESEARCH_VERSION,),
    ).fetchall()
    return {(r[0], r[1]): r[2] for r in rows}


def _write_to_neon(neon_url: str, rows: list[dict]) -> int:
    """Write outcome rows to Neon v2_shadow_outcomes. Returns inserted count."""
    import psycopg2

    conn = psycopg2.connect(neon_url)
    cur = conn.cursor()

    inserted = 0
    for r in rows:
        cur.execute(
            """
            INSERT INTO v2_shadow_outcomes
              (trade_date, stock_id, fwd_return_20d, v1_fwd_return_20d,
               stop_hit, target_hit, max_drawdown_pct, filled_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (trade_date, stock_id) DO NOTHING
            """,
            (
                r["trade_date"],
                r["stock_id"],
                r["fwd_return_20d"],
                r.get("v1_fwd_return_20d"),
                r["stop_hit"],
                r["target_hit"],
                r["max_drawdown_pct"],
                datetime.now(timezone.utc),
            ),
        )
        if cur.rowcount > 0:
            inserted += 1

    conn.commit()
    conn.close()
    return inserted


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    neon_url = os.environ.get("NEON_URL")
    if not neon_url:
        print("ERROR: NEON_URL environment variable not set", file=sys.stderr)
        sys.exit(1)

    print(f"Loading ENTRY_READY signals from Neon (research_version=v2_research_v2)...")
    signals = _load_v2_entry_ready(neon_url)
    print(f"Found {len(signals)} ENTRY_READY signals")

    sqlite_conn = sqlite3.connect(str(DB_PATH))
    v1_returns = _load_v1_returns(sqlite_conn)
    print(f"Loaded {len(v1_returns)} V1 reference returns from fs_outcome_research")

    computed_rows = []
    skipped = 0

    for sig in signals:
        td = sig["trade_date"]
        sid = sig["stock_id"]
        entry_p = sig["entry_price"]
        stop_p = sig["stop_price"]
        target_p = sig["target_price"]

        # Entry is next trading day after trade_date
        entry_date = _next_trading_day(sqlite_conn, td, sid)
        if entry_date is None:
            skipped += 1
            continue

        prices = _load_prices_window(sqlite_conn, sid, entry_date, n_days=25)
        if len(prices) < 20:
            # Window not mature yet — skip
            skipped += 1
            continue

        v2_return, stop_hit, target_hit, max_dd = _compute_20d_return(
            entry_p, stop_p, target_p, prices
        )
        v1_ret = v1_returns.get((td.isoformat() if hasattr(td, "isoformat") else td, sid))

        row = {
            "trade_date": td,
            "stock_id": sid,
            "fwd_return_20d": round(v2_return, 6),
            "v1_fwd_return_20d": round(v1_ret, 6) if v1_ret is not None else None,
            "stop_hit": stop_hit,
            "target_hit": target_hit,
            "max_drawdown_pct": round(max_dd, 6),
        }
        computed_rows.append(row)

        if args.dry_run:
            alpha = (v2_return - v1_ret) if v1_ret else None
            alpha_str = f"{alpha*100:+.2f}pp" if alpha is not None else "n/a"
            print(
                f"  {sid} {td} entry={entry_p} v2={v2_return*100:.2f}% "
                f"v1={v1_ret*100:.2f}% α={alpha_str} stop={stop_hit}"
                if v1_ret else
                f"  {sid} {td} entry={entry_p} v2={v2_return*100:.2f}% stop={stop_hit}"
            )

    sqlite_conn.close()

    print(f"\nComputed: {len(computed_rows)}  Skipped (no data): {skipped}")

    if computed_rows:
        v2_mean = sum(r["fwd_return_20d"] for r in computed_rows) / len(computed_rows)
        paired = [
            (r["fwd_return_20d"], r["v1_fwd_return_20d"])
            for r in computed_rows
            if r["v1_fwd_return_20d"] is not None
        ]
        if paired:
            v1_mean = sum(p[1] for p in paired) / len(paired)
            v2_paired_mean = sum(p[0] for p in paired) / len(paired)
            alpha_mean = v2_paired_mean - v1_mean
            stop_hits = sum(1 for r in computed_rows if r["stop_hit"])
            print(f"V2 mean 20D net: {v2_mean*100:.2f}%")
            print(f"V1 mean 20D net (paired N={len(paired)}): {v1_mean*100:.2f}%")
            print(f"V2 vs V1 alpha: {alpha_mean*100:+.2f}pp")
            print(f"Stop hit: {stop_hits}/{len(computed_rows)}")

    if args.dry_run:
        print(f"\n[DRY-RUN] Would write {len(computed_rows)} rows to Neon v2_shadow_outcomes")
        print("Rollback: DELETE FROM v2_shadow_outcomes WHERE research_version is not needed")
        print("         (table has no research_version — rollback: DELETE FROM v2_shadow_outcomes)")
        return

    print(f"\nWriting {len(computed_rows)} rows to Neon v2_shadow_outcomes...")
    n_inserted = _write_to_neon(neon_url, computed_rows)
    print(f"Inserted: {n_inserted}  (conflicts skipped: {len(computed_rows) - n_inserted})")
    print(
        "\nRollback if needed:\n"
        "  psql $NEON_URL -c \"DELETE FROM v2_shadow_outcomes\"\n"
        "  (table has no other users — full DELETE is safe rollback)"
    )


if __name__ == "__main__":
    main()
