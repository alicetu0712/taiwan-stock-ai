"""
scripts/live_entry_collection.py — Standalone intraday observation collector.

Runs independently of main.py during market hours (09:00-13:35 CST).
Reads active hybrid_forward_decision signals, fetches TWSE MIS quotes,
and records observations to live_entry_observations.

DESIGN CONSTRAINTS
------------------
- Never modifies forward_signals, recommendations, analysis_results, daily_prices
- Market hours guard: refuses to run outside 09:00-13:35 CST
- Idempotent: UNIQUE(forward_signal_id, observed_at) prevents duplicates
- Independent of Dashboard — runs as a separate launchd job
- Source: TWSE MIS API (mis.twse.com.tw) — free, no auth required
- Only records `is_trading=True` quotes (z field has actual price, not "-")
- Logs to stderr; no return value indicates success/failure via exit code

Usage (manual test):
    python3 scripts/live_entry_collection.py --dry-run

Scheduled via launchd plist at ~/Library/LaunchAgents/
    StartInterval: 300  (every 5 minutes during market hours)
"""
from __future__ import annotations

import argparse
import fcntl
import logging
import sqlite3
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.collectors.intraday_collector import (
    best_price,
    fetch_intraday,
    quote_date_status,
)
from src.research.live_entry_observer import (
    EntryObservation,
    LiveEntryObserver,
    get_market_phase,
    is_market_hours,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("live_collection")

DB_PATH = Path(__file__).parent.parent / "data" / "platform.db"
LOCK_FILE = Path(__file__).parent.parent / "data" / ".live_collection.lock"
MODEL_VERSION = "v8.0"
# 5-minute dedup window: skip a stock if it was already observed this many seconds ago
_DEDUP_SECONDS = 290  # slightly under StartInterval=300 for safety


def _load_active_signals(conn: sqlite3.Connection, trade_date: str) -> list[dict]:
    """
    Load DIRECT_NEXT_OPEN hybrid forward decisions for a given trade_date.
    These are the stocks that the model recommended entry for on trade_date.
    Returns list of {stock_id, entry_low, entry_high, stop_price, target1}.
    """
    rows = conn.execute(
        """
        SELECT hfd.stock_id,
               fs.id AS forward_signal_id,
               fs.entry_low, fs.entry_high, fs.stop_price, fs.target1
        FROM hybrid_forward_decision hfd
        LEFT JOIN forward_signals fs
            ON fs.stock_id = hfd.stock_id
           AND fs.trade_date = hfd.trade_date
           AND fs.trade_signal IN ('buy', 'strong_buy')
        WHERE hfd.trade_date = ?
          AND hfd.hybrid_action = 'DIRECT_NEXT_OPEN'
        """,
        (trade_date,),
    ).fetchall()
    return [
        {
            "stock_id": r[0],
            "forward_signal_id": r[1],
            "entry_low": r[2],
            "entry_high": r[3],
            "stop_price": r[4],
            "target1": r[5],
        }
        for r in rows
    ]


def _load_market_map(conn: sqlite3.Connection, stock_ids: list[str]) -> dict[str, str]:
    """Load {stock_id: 'TWSE'/'TPEx'} for a list of stocks."""
    placeholders = ",".join("?" * len(stock_ids))
    rows = conn.execute(
        f"SELECT stock_id, market FROM stocks WHERE stock_id IN ({placeholders})",
        stock_ids,
    ).fetchall()
    mmap = {r[0]: r[1] for r in rows if r[1]}
    # Default to TWSE for unknowns
    return {sid: mmap.get(sid, "TWSE") for sid in stock_ids}


def _already_observed_recently(
    conn: sqlite3.Connection, stock_id: str, signal_date: str
) -> bool:
    """Return True if this stock was observed within the last _DEDUP_SECONDS seconds."""
    cutoff = (datetime.utcnow() - timedelta(seconds=_DEDUP_SECONDS)).isoformat()
    row = conn.execute(
        "SELECT 1 FROM live_entry_observations "
        "WHERE stock_id=? AND signal_date=? AND observed_at > ? LIMIT 1",
        (stock_id, signal_date, cutoff),
    ).fetchone()
    return row is not None


def run_collection(dry_run: bool = False) -> int:
    """
    Main collection loop for one invocation.
    Returns number of observations recorded (0 during dry-run or outside hours).

    Single-process guarantee: acquires an exclusive file lock before proceeding.
    StartInterval=300 in launchd means only one instance runs at a time, but the
    file lock provides an explicit safety net for edge cases (hang recovery, manual
    invocation).
    """
    # ── Explicit single-process file lock ─────────────────────────────────────
    try:
        lock_fd = open(LOCK_FILE, "w")
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        logger.warning("Another live_collection instance is running (lock held) — exiting")
        return 0

    try:
        return _run_collection_locked(dry_run)
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        lock_fd.close()


def _run_collection_locked(dry_run: bool = False) -> int:
    if not is_market_hours():
        phase = get_market_phase()
        logger.info("Outside market hours (phase=%s) — skipping collection", phase)
        return 0

    today = date.today().isoformat()
    phase = get_market_phase()
    logger.info("Collection run: %s phase=%s dry_run=%s", today, phase, dry_run)

    try:
        conn = sqlite3.connect(str(DB_PATH))
        signals = _load_active_signals(conn, today)
        if not signals:
            logger.info("No DIRECT_NEXT_OPEN signals for %s", today)
            conn.close()
            return 0

        stock_ids = [s["stock_id"] for s in signals]
        market_map = _load_market_map(conn, stock_ids)

        logger.info("Fetching quotes for %d stocks", len(stock_ids))
        quotes = fetch_intraday(stock_ids, market_map=market_map, force=True)

        observer = LiveEntryObserver(
            db_path=str(DB_PATH),
            enable_collection=(not dry_run),
            force_market_hours=False,  # respect actual market hours
        )
        observer.migrate()

        recorded = 0
        dedup_skipped = 0
        for sig in signals:
            sid = sig["stock_id"]

            # 5-minute sampling dedup: skip if already observed in last ~5 minutes
            if not dry_run and _already_observed_recently(conn, sid, today):
                dedup_skipped += 1
                continue

            q = quotes.get(sid)
            if q is None:
                logger.debug("No quote for %s", sid)
                continue

            q_status = quote_date_status(q)
            if q_status == "stale":
                logger.debug("Stale quote for %s (%s) — skipping", sid, q.trade_date)
                continue

            lp = best_price(q)
            if lp is None:
                logger.debug("No best_price for %s (z='-') — skipping", sid)
                continue

            entry_low = sig.get("entry_low")
            entry_high = sig.get("entry_high")
            stop_price = sig.get("stop_price")
            target1 = sig.get("target1")

            # Check V2 conditions
            in_range = int(
                bool(entry_low and entry_high and entry_low <= lp <= entry_high)
            )
            # Volume condition: not computable from MIS (no live volume ratio) → None
            # Momentum: not computable without tick history → None

            obs = EntryObservation(
                stock_id=sid,
                signal_date=today,
                forward_signal_id=sig.get("forward_signal_id"),
                model_version=MODEL_VERSION,
                market_phase=phase,
                last_price=lp,
                bid_price=None,
                ask_price=None,
                spread_pct=None,
                entry_low=entry_low,
                entry_high=entry_high,
                stop_price=stop_price,
                target1=target1,
                v2_price_in_range=in_range,
                v2_volume_confirmed=None,
                v2_momentum_ok=None,
                v2_all_conditions=None,
                signal_status="active",
                quote_source="twse_mis",
                quote_latency_ms=None,
                is_delayed=0 if q_status == "valid" else 1,
                notes=f"phase={phase} q_status={q_status}",
            )

            if dry_run:
                logger.info("[DRY-RUN] Would record %s @ %.1f in_range=%d", sid, lp, in_range)
                recorded += 1
            else:
                ok = observer.record(obs)
                if ok:
                    recorded += 1
                    logger.info("Recorded %s @ %.1f in_range=%d", sid, lp, in_range)
                else:
                    logger.debug("Throttled or skipped %s", sid)

        conn.close()
        logger.info(
            "Collection complete: %d recorded / %d dedup-skipped / %d signals",
            recorded, dedup_skipped, len(signals),
        )
        return recorded

    except Exception as e:
        logger.exception("Collection run failed: %s", e)
        return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Live Entry Observation Collector")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Log what would be recorded without writing to DB",
    )
    args = parser.parse_args()
    n = run_collection(dry_run=args.dry_run)
    sys.exit(0 if n >= 0 else 1)


if __name__ == "__main__":
    main()
