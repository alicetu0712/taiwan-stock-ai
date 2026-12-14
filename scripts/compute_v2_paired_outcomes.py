"""
scripts/compute_v2_paired_outcomes.py — V2 paired outcome computation.

RESEARCH DESIGN
---------------
Population: 1,021 v2_shadow_signals (research_version='v2_research_v2', is_legacy=False)
            representing 1,021 signal/trade-date pairs where V1 generated BUY/STRONG_BUY.

V2 portfolio  : 152 ENTRY_READY signals only — these are the ones V2 says
                "enter at next open unconditionally" (no additional conditions).

V1 portfolio  : all 1,021 signals — V1 enters at next open unconditionally for all.

Paired subset : 152 ENTRY_READY signals appear in BOTH portfolios.
                For these, V1 and V2 use the same NEXT_OPEN entry price.
                Any return difference comes from stop_price/target_price differences
                stored in v2_shadow_signals vs forward_signals.

WAIT_* exclusion:
  WAIT_FOR_BREAKOUT / WAIT_FOR_PULLBACK / RISK_REWARD_UNFAVORABLE / TOO_EXTENDED /
  NO_VALID_SETUP: V2 did NOT enter these. We have no intraday confirmation data
  to determine if conditions were later met. These signals are:
    — INCLUDED in V1 portfolio (V1 enters unconditionally)
    — EXCLUDED from V2 portfolio (V2 did not confirm entry)
  "WAIT does not equal confirmed non-entry" — but without intraday data,
  we cannot compute a V2 return for these signals. We acknowledge this limitation.

Return computation (both V1 and V2):
  — Entry: open price of the FIRST bar in the DailyPrice window after trade_date
  — Horizon: 20 trading days
  — Stop-first: if any bar's low ≤ stop_price, exit at stop_price on that day
  — Cost: 0.585% one-way (deducted once from gross return)
  — "Missing data ≠ zero return": signals with <20 bars are SKIPPED (not zeroed)

Scope of Neon write: max 152 rows to v2_shadow_outcomes.
ON CONFLICT (trade_date, stock_id): DO NOTHING (append-only; no UPDATE).
Rollback (per-batch): DELETE FROM v2_shadow_outcomes WHERE (trade_date, stock_id)
  IN (list of this batch's keys) — not a full table wipe.

Usage:
    python3 scripts/compute_v2_paired_outcomes.py --dry-run
    python3 scripts/compute_v2_paired_outcomes.py
"""
from __future__ import annotations

import argparse
import math
import sqlite3
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Optional

sys.path.insert(0, str(Path(__file__).parent.parent))

# load_dotenv must come BEFORE any config import so NEON_URL and USE_NEON are set
from dotenv import load_dotenv

load_dotenv(override=True)

from config import DATABASE_URL  # noqa: E402  (must come after load_dotenv)

ROUND_TRIP_COST_PCT = 0.00585
DB_PATH = Path(__file__).parent.parent / "data" / "platform.db"


# ── DailyPrice helpers (read from local SQLite) ────────────────────────────────


def _next_trading_day(
    conn: sqlite3.Connection, after: date, stock_id: str
) -> Optional[date]:
    row = conn.execute(
        "SELECT date FROM daily_prices WHERE stock_id=? AND date>? ORDER BY date LIMIT 1",
        (stock_id, after.isoformat()),
    ).fetchone()
    return date.fromisoformat(row[0]) if row else None


def _load_bars(
    conn: sqlite3.Connection,
    stock_id: str,
    entry_date: date,
    n_days: int = 25,
) -> list[tuple[date, float, float, float, float]]:
    """Return (date, open, high, low, close) rows on/after entry_date."""
    rows = conn.execute(
        "SELECT date, open, high, low, close FROM daily_prices "
        "WHERE stock_id=? AND date>=? ORDER BY date LIMIT ?",
        (stock_id, entry_date.isoformat(), n_days),
    ).fetchall()
    return [(date.fromisoformat(r[0]), r[1], r[2], r[3], r[4]) for r in rows]


def _compute_return(
    bars: list[tuple[date, float, float, float, float]],
    stop_price: Optional[float],
    target_price: Optional[float],
) -> tuple[float, bool, bool, float]:
    """
    Stop-first 20D net return.

    Entry = open of first bar (NEXT_OPEN convention).
    Stop: if any bar's low ≤ stop_price → exit at stop_price on that day.
    Target: recorded if close ≥ target_price, but NOT used for early exit
            (conservative — cannot determine intraday sequence).
    Same-day ambiguity (low ≤ stop AND high ≥ target): stop wins (conservative).
    Returns (net_return, stop_hit, target_hit, max_adverse_excursion_pct).
    """
    if not bars:
        return 0.0, False, False, 0.0

    entry_price = bars[0][1]  # open of first bar
    if not entry_price or entry_price <= 0:
        entry_price = bars[0][4]  # fallback to close if open is 0

    exit_price = bars[min(19, len(bars) - 1)][4]  # 20th bar close (default)
    stop_hit = False
    target_hit = False
    max_adverse = 0.0

    for bar_date, bar_open, bar_high, bar_low, bar_close in bars[:20]:
        # Stop-first check (conservative: stop wins same-day over target)
        if stop_price and bar_low <= stop_price:
            exit_price = stop_price
            stop_hit = True
            break

        if target_price and bar_close >= target_price:
            target_hit = True

        if entry_price > 0:
            adv = (bar_low - entry_price) / entry_price
            if adv < max_adverse:
                max_adverse = adv

    gross = (exit_price - entry_price) / entry_price if entry_price > 0 else 0.0
    net = gross - ROUND_TRIP_COST_PCT
    return net, stop_hit, target_hit, abs(max_adverse)


# ── Neon helpers (via SQLAlchemy using DATABASE_URL from config) ───────────────


def _load_all_shadow_signals() -> list[dict]:
    """Load ALL v2_shadow_signals (v2_research_v2, non-legacy) from Neon."""
    from sqlalchemy import text

    from src.database import connect_db, get_session

    engine = connect_db()
    session = get_session(engine)
    try:
        rows = session.execute(
            text(
                "SELECT trade_date, stock_id, entry_label, entry_price, "
                "stop_price, target_price "
                "FROM v2_shadow_signals "
                "WHERE research_version='v2_research_v2' AND is_legacy=FALSE "
                "ORDER BY trade_date, stock_id"
            )
        ).fetchall()
        return [
            {
                "trade_date": r[0] if isinstance(r[0], date) else date.fromisoformat(str(r[0])),
                "stock_id": r[1],
                "entry_label": r[2],
                "entry_price": r[3],
                "stop_price": r[4],
                "target_price": r[5],
            }
            for r in rows
        ]
    finally:
        session.close()


def _write_outcomes(rows: list[dict]) -> tuple[int, list[tuple]]:
    """
    Insert into v2_shadow_outcomes. Returns (inserted_count, inserted_keys).
    ON CONFLICT (trade_date, stock_id) → DO NOTHING (idempotent).
    """
    from sqlalchemy import text

    from src.database import connect_db, get_session

    engine = connect_db()
    session = get_session(engine)
    inserted_keys: list[tuple] = []
    try:
        for r in rows:
            result = session.execute(
                text(
                    "INSERT INTO v2_shadow_outcomes "
                    "(trade_date, stock_id, fwd_return_20d, v1_fwd_return_20d, "
                    "stop_hit, target_hit, max_drawdown_pct, filled_at) "
                    "VALUES (:td, :sid, :r20, :v1r20, :sh, :th, :mad, :fa) "
                    "ON CONFLICT (trade_date, stock_id) DO NOTHING"
                ),
                {
                    "td": r["trade_date"],
                    "sid": r["stock_id"],
                    "r20": r["fwd_return_20d"],
                    "v1r20": r.get("v1_fwd_return_20d"),
                    "sh": r["stop_hit"],
                    "th": r["target_hit"],
                    "mad": r["max_drawdown_pct"],
                    "fa": datetime.now(timezone.utc),
                },
            )
            if result.rowcount > 0:
                inserted_keys.append((r["trade_date"], r["stock_id"]))
        session.commit()
        return len(inserted_keys), inserted_keys
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


# ── Statistics helpers ─────────────────────────────────────────────────────────


def _stats(returns: list[float], label: str) -> dict:
    n = len(returns)
    if n == 0:
        return {"n": 0, "label": label}
    mean = sum(returns) / n
    if n > 1:
        variance = sum((r - mean) ** 2 for r in returns) / (n - 1)
        std = math.sqrt(variance)
        se = std / math.sqrt(n)
    else:
        std = se = 0.0
    ci_lo = mean - 1.96 * se
    ci_hi = mean + 1.96 * se
    sorted_r = sorted(returns)
    return {
        "label": label,
        "n": n,
        "mean_pct": mean * 100,
        "std_pct": std * 100,
        "se_pct": se * 100,
        "ci_95_lo_pct": ci_lo * 100,
        "ci_95_hi_pct": ci_hi * 100,
        "median_pct": sorted_r[n // 2] * 100,
        "p25_pct": sorted_r[n // 4] * 100,
        "p75_pct": sorted_r[3 * n // 4] * 100,
    }


def _print_stats(s: dict) -> None:
    if s["n"] == 0:
        print(f"  {s['label']}: N=0")
        return
    print(
        f"  {s['label']:40s} N={s['n']:4d}  "
        f"mean={s['mean_pct']:+.2f}%  "
        f"std={s['std_pct']:.2f}%  "
        f"95%CI=[{s['ci_95_lo_pct']:+.2f}%, {s['ci_95_hi_pct']:+.2f}%]  "
        f"median={s['median_pct']:+.2f}%"
    )


# ── Main ───────────────────────────────────────────────────────────────────────


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Compute and report without writing to Neon",
    )
    args = parser.parse_args()

    print("Loading v2_shadow_signals from Neon (v2_research_v2, non-legacy)...")
    all_signals = _load_all_shadow_signals()
    entry_ready = [s for s in all_signals if s["entry_label"] == "ENTRY_READY"]
    wait_signals = [s for s in all_signals if s["entry_label"] != "ENTRY_READY"]

    print(f"  Total population : {len(all_signals)}")
    print(f"  ENTRY_READY (V2) : {len(entry_ready)}")
    print(f"  WAIT_*/other (869): {len(wait_signals)}")

    # Count by entry_label
    from collections import Counter
    label_counts = Counter(s["entry_label"] for s in all_signals)
    for label, cnt in sorted(label_counts.items(), key=lambda x: -x[1]):
        print(f"    {label}: {cnt}")

    sqlite_conn = sqlite3.connect(str(DB_PATH))

    # ── V2 portfolio: ENTRY_READY signals ─────────────────────────────────────
    print(f"\nComputing V2 portfolio returns ({len(entry_ready)} ENTRY_READY)...")
    v2_rows = []
    v2_returns = []
    v2_stop_hits = 0
    v2_target_hits = 0
    skipped_v2 = 0

    for sig in entry_ready:
        td = sig["trade_date"]
        sid = sig["stock_id"]
        entry_date = _next_trading_day(sqlite_conn, td, sid)
        if entry_date is None:
            skipped_v2 += 1
            continue
        bars = _load_bars(sqlite_conn, sid, entry_date, n_days=25)
        if len(bars) < 20:
            skipped_v2 += 1
            continue
        net, sh, th, mad = _compute_return(bars, sig["stop_price"], sig["target_price"])
        v2_returns.append(net)
        if sh:
            v2_stop_hits += 1
        if th:
            v2_target_hits += 1
        v2_rows.append(
            {
                "trade_date": td,
                "stock_id": sid,
                "fwd_return_20d": round(net, 6),
                "stop_hit": sh,
                "target_hit": th,
                "max_drawdown_pct": round(mad, 6),
                "v1_fwd_return_20d": None,  # filled below in paired section
            }
        )

    print(f"  Computed: {len(v2_returns)}  Skipped (<20 bars): {skipped_v2}")
    print(f"  Stop hit: {v2_stop_hits}/{len(v2_returns)}")
    print(f"  Target hit: {v2_target_hits}/{len(v2_returns)}")

    # ── V1 portfolio: ALL 1,021 signals ───────────────────────────────────────
    print(f"\nComputing V1 portfolio returns ({len(all_signals)} signals)...")
    v1_returns_all = []
    v1_map: dict[tuple, float] = {}
    skipped_v1 = 0
    v1_stop_hits = 0

    for sig in all_signals:
        td = sig["trade_date"]
        sid = sig["stock_id"]
        entry_date = _next_trading_day(sqlite_conn, td, sid)
        if entry_date is None:
            skipped_v1 += 1
            continue
        bars = _load_bars(sqlite_conn, sid, entry_date, n_days=25)
        if len(bars) < 20:
            skipped_v1 += 1
            continue
        # V1 uses same stop/target as stored in v2_shadow_signals
        # (copied from ForwardSignal at signal generation time)
        net, sh, _, _ = _compute_return(bars, sig["stop_price"], sig["target_price"])
        v1_returns_all.append(net)
        v1_map[(td, sid)] = net
        if sh:
            v1_stop_hits += 1

    print(f"  Computed: {len(v1_returns_all)}  Skipped: {skipped_v1}")
    print(f"  Stop hit: {v1_stop_hits}/{len(v1_returns_all)}")

    # ── Backfill V1 reference into V2 rows ────────────────────────────────────
    for row in v2_rows:
        key = (row["trade_date"], row["stock_id"])
        row["v1_fwd_return_20d"] = round(v1_map[key], 6) if key in v1_map else None

    sqlite_conn.close()

    # ── Statistics ─────────────────────────────────────────────────────────────
    print("\n── Portfolio-level comparison ─────────────────────────────────────")
    _print_stats(_stats(v2_returns, "V2 portfolio (ENTRY_READY, N=152)"))
    _print_stats(_stats(v1_returns_all, "V1 portfolio (all 1,021 signals)"))

    # Paired subset (152 ENTRY_READY: V2 vs V1)
    paired_v2 = [r["fwd_return_20d"] for r in v2_rows if r["v1_fwd_return_20d"] is not None]
    paired_v1 = [r["v1_fwd_return_20d"] for r in v2_rows if r["v1_fwd_return_20d"] is not None]
    if paired_v2 and paired_v1:
        paired_diffs = [v2 - v1 for v2, v1 in zip(paired_v2, paired_v1)]
        print("\n── Paired comparison (ENTRY_READY signals only) ───────────────────")
        print("  Note: same NEXT_OPEN entry price — differences only from stop/target variants")
        _print_stats(_stats(paired_v2, "V2 on ENTRY_READY subset"))
        _print_stats(_stats(paired_v1, "V1 on ENTRY_READY subset"))
        diff_stats = _stats(paired_diffs, "Paired difference (V2 − V1)")
        _print_stats(diff_stats)
        n_diff = diff_stats["n"]
        mean_diff = diff_stats["mean_pct"]
        std_diff = diff_stats["std_pct"]
        if n_diff > 1:
            d = (mean_diff / 100) / (std_diff / 100) if std_diff > 0 else 0
            print(f"  Cohen's d: {d:.3f} ({'small' if abs(d) < 0.3 else 'medium' if abs(d) < 0.5 else 'large'})")
        print()
        print("  Key distinction: 配對淨報酬差異 (NOT alpha vs benchmark)")
        print("  True alpha requires comparison vs 0050 benchmark return in same window")

    # ── WAIT_* population context ───────────────────────────────────────────────
    wait_in_v1 = [v1_map.get((s["trade_date"], s["stock_id"])) for s in wait_signals]
    wait_in_v1 = [r for r in wait_in_v1 if r is not None]
    if wait_in_v1:
        print("\n── WAIT_* signals in V1 portfolio (V2 excluded) ──────────────────")
        _print_stats(_stats(wait_in_v1, "V1 returns for WAIT_* signals"))
        print("  V2 decision: 'do not enter yet' — but we have no intraday data to verify")
        print("  whether conditions were later met within the 20D window.")
        print("  WAIT returns above = what V1 achieved that V2 avoided.")

    # ── Dry-run summary ────────────────────────────────────────────────────────
    if args.dry_run:
        print(f"\n[DRY-RUN] Would write {len(v2_rows)} rows to Neon v2_shadow_outcomes")
        print("Rollback (per-batch, NOT full table):")
        # Print first few keys as example
        examples = [(r["trade_date"], r["stock_id"]) for r in v2_rows[:3]]
        example_str = ", ".join(f"('{d}', '{s}')" for d, s in examples)
        print(f"  DELETE FROM v2_shadow_outcomes WHERE (trade_date, stock_id) IN")
        print(f"  ({example_str}, ... {len(v2_rows)-3} more)")
        return

    # ── Write to Neon ──────────────────────────────────────────────────────────
    print(f"\nWriting {len(v2_rows)} rows to Neon v2_shadow_outcomes...")
    n_inserted, inserted_keys = _write_outcomes(v2_rows)
    print(f"Inserted: {n_inserted}  Conflicts skipped: {len(v2_rows) - n_inserted}")

    if inserted_keys:
        # Print rollback command scoped to this batch
        key_list = ", ".join(
            f"('{k[0]}', '{k[1]}')" for k in inserted_keys[:10]
        )
        more = f" --+{len(inserted_keys)-10} more" if len(inserted_keys) > 10 else ""
        print(f"\nRollback (this batch only — NOT full table DELETE):")
        print(f"  psql $NEON_URL -c \"DELETE FROM v2_shadow_outcomes")
        print(f"    WHERE (trade_date::text, stock_id) IN ({key_list}{more})\"")


if __name__ == "__main__":
    main()
