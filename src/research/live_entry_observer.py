"""
live_entry_observer.py — Intraday entry observation schema.

Records intraday observations for V2 prospective research.
Shadow only — no auto-trading.

DESIGN CONSTRAINTS
------------------
- Only records observations; never triggers orders
- Research-isolated: writes only to live_entry_observations
  (NOT forward_signals / daily_prices / recommendations / analysis_results)
- Requires explicit enable_collection=True; default OFF
- Cannot retroactively reconstruct intraday from daily candles
- Must not affect official 16:30 CST pipeline
- Idempotent: UNIQUE(forward_signal_id, observed_at)
- Retention: auto-purge rows older than RETENTION_DAYS
- Rate limit: min THROTTLE_SECONDS between records per stock
- Auto-stop: reject writes outside market hours unless force=True
"""

from __future__ import annotations

import logging
import zoneinfo
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta, timezone
from typing import Optional

logger = logging.getLogger(__name__)

COLLECTION_VERSION = "live_entry_v1"
MARKET_TZ = zoneinfo.ZoneInfo("Asia/Taipei")
MARKET_OPEN = time(9, 0)
MARKET_CLOSE = time(13, 35)
THROTTLE_SECONDS = 30
RETENTION_DAYS = 90
PROTECTED_TABLES = frozenset(
    {"forward_signals", "daily_prices", "recommendations", "analysis_results"}
)

COLLECTION_VERSION = "live_entry_v1"


CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS live_entry_observations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    -- Source signal linkage
    forward_signal_id INTEGER,          -- FK to forward_signals.id (nullable if no match yet)
    stock_id TEXT NOT NULL,
    signal_date TEXT NOT NULL,          -- trade_date from forward_signals
    model_version TEXT,                 -- e.g. 'v8.0'
    collection_version TEXT NOT NULL,   -- e.g. 'live_entry_v1'

    -- Timing
    observed_at TEXT NOT NULL,          -- ISO8601 UTC, when this row was written
    market_phase TEXT,                  -- pre_open / open / continuous / close_auction

    -- Price at time of observation
    last_price REAL,                    -- bid/ask midpoint or last trade
    bid_price REAL,
    ask_price REAL,
    spread_pct REAL,                    -- (ask - bid) / mid * 100

    -- Entry range reference (from forward_signals at signal_date)
    entry_low REAL,
    entry_high REAL,
    stop_price REAL,
    target1 REAL,

    -- V2 condition checks (all three must hold simultaneously)
    v2_price_in_range INTEGER,          -- 0/1: last_price within [entry_low, entry_high]
    v2_volume_confirmed INTEGER,        -- 0/1: intraday volume ratio exceeds threshold
    v2_momentum_ok INTEGER,             -- 0/1: price not falling through entry range
    v2_all_conditions INTEGER,          -- 0/1: all three conditions simultaneously TRUE

    -- State snapshots
    signal_status TEXT,                 -- active / expired / cancelled
    first_range_touch_at TEXT,          -- ISO8601: first time last_price <= entry_high
    first_full_condition_at TEXT,       -- ISO8601: first time all v2 conditions TRUE
    assumed_entry_price REAL,           -- hypothetical fill if entered at this observation
    assumed_entry_time TEXT,            -- ISO8601 UTC

    -- Data quality
    quote_source TEXT,                  -- e.g. 'twse_realtime', 'manual', 'delayed_15m'
    quote_latency_ms INTEGER,           -- approximate latency
    is_delayed INTEGER DEFAULT 0,       -- 1 if data is > 15 minutes delayed

    -- Administrative
    notes TEXT,
    UNIQUE (forward_signal_id, observed_at)
)
"""

CREATE_INDEX_SQL = [
    "CREATE INDEX IF NOT EXISTS ix_leo_signal_date ON live_entry_observations(signal_date)",
    "CREATE INDEX IF NOT EXISTS ix_leo_stock_id ON live_entry_observations(stock_id)",
    "CREATE INDEX IF NOT EXISTS ix_leo_observed_at ON live_entry_observations(observed_at)",
]


@dataclass
class EntryObservation:
    stock_id: str
    signal_date: str
    observed_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    forward_signal_id: Optional[int] = None
    model_version: Optional[str] = None
    collection_version: str = COLLECTION_VERSION
    market_phase: Optional[str] = None
    last_price: Optional[float] = None
    bid_price: Optional[float] = None
    ask_price: Optional[float] = None
    spread_pct: Optional[float] = None
    entry_low: Optional[float] = None
    entry_high: Optional[float] = None
    stop_price: Optional[float] = None
    target1: Optional[float] = None
    v2_price_in_range: Optional[int] = None
    v2_volume_confirmed: Optional[int] = None
    v2_momentum_ok: Optional[int] = None
    v2_all_conditions: Optional[int] = None
    signal_status: Optional[str] = None
    first_range_touch_at: Optional[str] = None
    first_full_condition_at: Optional[str] = None
    assumed_entry_price: Optional[float] = None
    assumed_entry_time: Optional[str] = None
    quote_source: Optional[str] = None
    quote_latency_ms: Optional[int] = None
    is_delayed: int = 0
    notes: Optional[str] = None

    def check_v2_conditions(self) -> bool:
        """Evaluate all three V2 conditions atomically."""
        if self.last_price is None or self.entry_low is None or self.entry_high is None:
            return False
        self.v2_price_in_range = int(
            self.entry_low <= self.last_price <= self.entry_high
        )
        # Caller must set v2_volume_confirmed and v2_momentum_ok externally
        if self.v2_volume_confirmed is None or self.v2_momentum_ok is None:
            self.v2_all_conditions = None
            return False
        all_ok = bool(
            self.v2_price_in_range and self.v2_volume_confirmed and self.v2_momentum_ok
        )
        self.v2_all_conditions = int(all_ok)
        return all_ok


def _now_taipei() -> datetime:
    return datetime.now(MARKET_TZ)


def is_market_hours(dt: Optional[datetime] = None, *, force: bool = False) -> bool:
    """Return True if currently within Taiwan market hours (09:00-13:35 CST)."""
    if force:
        return True
    t = (dt or _now_taipei()).astimezone(MARKET_TZ).time()
    return MARKET_OPEN <= t <= MARKET_CLOSE


def get_market_phase(dt: Optional[datetime] = None) -> str:
    """Return coarse market phase string based on current Taipei time."""
    t = (dt or _now_taipei()).astimezone(MARKET_TZ).time()
    if t < time(9, 0):
        return "pre_open"
    if t <= time(9, 5):
        return "open_auction"
    if t < time(13, 25):
        return "continuous"
    if t <= time(13, 35):
        return "close_auction"
    return "after_hours"


class LiveEntryObserver:
    """
    Records intraday V2 entry observations to live_entry_observations.

    Usage:
        obs = LiveEntryObserver("data/platform.db", enable_collection=True)
        obs.migrate()
        # During market hours, record observations:
        entry = EntryObservation(stock_id="2330", signal_date="2026-12-10", ...)
        obs.record(entry)
    """

    def __init__(
        self,
        db_path: str = "data/platform.db",
        enable_collection: bool = False,
        force_market_hours: bool = False,
    ):
        self.db_path = db_path
        self.enable_collection = enable_collection
        self.force_market_hours = force_market_hours
        self._last_record_at: dict = {}  # stock_id -> datetime (throttle)
        if not enable_collection:
            logger.info(
                "LiveEntryObserver: collection disabled (enable_collection=False)"
            )

    def _get_conn(self):
        import sqlite3

        conn = sqlite3.connect(self.db_path)
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def migrate(self) -> None:
        """Create live_entry_observations table and indexes. Idempotent."""
        conn = self._get_conn()
        conn.execute(CREATE_TABLE_SQL)
        for idx_sql in CREATE_INDEX_SQL:
            conn.execute(idx_sql)
        conn.commit()
        conn.close()
        logger.info("LiveEntryObserver: table migration complete")

    def purge_old_rows(self, retention_days: int = RETENTION_DAYS) -> int:
        """Remove rows older than retention_days. Returns number of rows deleted."""
        cutoff = (
            datetime.now(timezone.utc) - timedelta(days=retention_days)
        ).isoformat()
        try:
            conn = self._get_conn()
            cur = conn.execute(
                "DELETE FROM live_entry_observations WHERE observed_at < ?", (cutoff,)
            )
            count = cur.rowcount
            conn.commit()
            conn.close()
            if count:
                logger.info(
                    "LiveEntryObserver: purged %d rows older than %d days",
                    count,
                    retention_days,
                )
            return count
        except Exception as e:
            logger.error("LiveEntryObserver.purge_old_rows failed: %s", e)
            return 0

    def record(self, obs: EntryObservation, force: bool = False) -> bool:
        """
        Write one observation row. Returns True if written, False if skipped/disabled.
        Never raises — log errors instead.

        Guards:
        - enable_collection must be True
        - Market must be open (unless force=True or force_market_hours=True)
        - Throttle: THROTTLE_SECONDS between records per stock_id
        """
        if not self.enable_collection:
            logger.debug("LiveEntryObserver: skipping record (collection disabled)")
            return False

        force_hours = force or self.force_market_hours
        if not is_market_hours(force=force_hours):
            logger.debug("LiveEntryObserver: outside market hours, skipping")
            return False

        # Rate limiting per stock
        now = _now_taipei()
        last = self._last_record_at.get(obs.stock_id)
        if last is not None:
            elapsed = (now - last).total_seconds()
            if elapsed < THROTTLE_SECONDS:
                logger.debug(
                    "LiveEntryObserver: throttled %s (%.0fs < %ds)",
                    obs.stock_id,
                    elapsed,
                    THROTTLE_SECONDS,
                )
                return False

        try:
            conn = self._get_conn()
            conn.execute(
                """INSERT OR IGNORE INTO live_entry_observations (
                    forward_signal_id, stock_id, signal_date, model_version,
                    collection_version, observed_at, market_phase,
                    last_price, bid_price, ask_price, spread_pct,
                    entry_low, entry_high, stop_price, target1,
                    v2_price_in_range, v2_volume_confirmed, v2_momentum_ok, v2_all_conditions,
                    signal_status, first_range_touch_at, first_full_condition_at,
                    assumed_entry_price, assumed_entry_time,
                    quote_source, quote_latency_ms, is_delayed, notes
                ) VALUES (
                    :forward_signal_id, :stock_id, :signal_date, :model_version,
                    :collection_version, :observed_at, :market_phase,
                    :last_price, :bid_price, :ask_price, :spread_pct,
                    :entry_low, :entry_high, :stop_price, :target1,
                    :v2_price_in_range, :v2_volume_confirmed, :v2_momentum_ok, :v2_all_conditions,
                    :signal_status, :first_range_touch_at, :first_full_condition_at,
                    :assumed_entry_price, :assumed_entry_time,
                    :quote_source, :quote_latency_ms, :is_delayed, :notes
                )""",
                obs.__dict__,
            )
            conn.commit()
            conn.close()
            self._last_record_at[obs.stock_id] = now
            return True
        except Exception as e:
            logger.error("LiveEntryObserver.record failed: %s", e)
            return False

    def get_today_summary(self, signal_date: str) -> dict:
        """Read-only summary of observations for a given signal_date."""
        conn = self._get_conn()
        cur = conn.cursor()
        cur.execute(
            """SELECT stock_id, COUNT(*) as n_obs,
               SUM(v2_all_conditions) as n_conditions_met,
               MIN(first_range_touch_at) as first_touch,
               MIN(first_full_condition_at) as first_full
               FROM live_entry_observations WHERE signal_date=?
               GROUP BY stock_id""",
            (signal_date,),
        )
        rows = cur.fetchall()
        conn.close()
        return {
            "signal_date": signal_date,
            "stocks_observed": len(rows),
            "details": [
                {
                    "stock_id": r[0],
                    "n_observations": r[1],
                    "n_v2_conditions_met": r[2],
                    "first_range_touch": r[3],
                    "first_full_condition": r[4],
                }
                for r in rows
            ],
        }
