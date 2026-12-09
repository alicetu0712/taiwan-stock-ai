"""
tests/test_live_entry_observer.py — Live Entry Observer safety tests.
LEO01-LEO20: covers schema, safety guards, idempotency, throttle, purge.
"""

from __future__ import annotations

import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.research.live_entry_observer import (
    COLLECTION_VERSION,
    PROTECTED_TABLES,
    THROTTLE_SECONDS,
    EntryObservation,
    LiveEntryObserver,
    get_market_phase,
)


def _make_observer(
    tmp_path, enable: bool = False, force_hours: bool = False
) -> LiveEntryObserver:
    obs = LiveEntryObserver(
        db_path=str(tmp_path / "leo_test.db"),
        enable_collection=enable,
        force_market_hours=force_hours,
    )
    obs.migrate()
    return obs


def _make_obs(
    stock_id="2330", signal_date="2026-12-10", observed_at=None, **kwargs
) -> EntryObservation:
    return EntryObservation(
        stock_id=stock_id,
        signal_date=signal_date,
        observed_at=observed_at or datetime.now(timezone.utc).isoformat(),
        last_price=100.0,
        entry_low=98.0,
        entry_high=102.0,
        quote_source="test",
        **kwargs,
    )


# ── LEO01-LEO04: Table safety ─────────────────────────────────────────────────


def test_LEO01_migrate_creates_table(tmp_path):
    _make_observer(tmp_path)
    conn = sqlite3.connect(str(tmp_path / "leo_test.db"))
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='live_entry_observations'"
    ).fetchone()
    conn.close()
    assert row is not None


def test_LEO02_migrate_idempotent(tmp_path):
    """migrate() can be called multiple times without error."""
    obs = _make_observer(tmp_path)
    obs.migrate()
    obs.migrate()


def test_LEO03_protected_tables_defined():
    assert "forward_signals" in PROTECTED_TABLES
    assert "daily_prices" in PROTECTED_TABLES
    assert "recommendations" in PROTECTED_TABLES
    assert "analysis_results" in PROTECTED_TABLES


def test_LEO04_migrate_does_not_create_protected_tables(tmp_path):
    _make_observer(tmp_path)
    conn = sqlite3.connect(str(tmp_path / "leo_test.db"))
    tables = {
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }
    conn.close()
    for t in PROTECTED_TABLES:
        assert t not in tables


# ── LEO05-LEO07: Collection disabled guard ───────────────────────────────────


def test_LEO05_disabled_does_not_write(tmp_path):
    obs = _make_observer(tmp_path, enable=False, force_hours=True)
    obs.record(_make_obs(), force=True)
    conn = sqlite3.connect(str(tmp_path / "leo_test.db"))
    count = conn.execute("SELECT COUNT(*) FROM live_entry_observations").fetchone()[0]
    conn.close()
    assert count == 0


def test_LEO06_enabled_writes_during_market(tmp_path):
    obs = _make_observer(tmp_path, enable=True, force_hours=True)
    result = obs.record(_make_obs())
    assert result is True
    conn = sqlite3.connect(str(tmp_path / "leo_test.db"))
    count = conn.execute("SELECT COUNT(*) FROM live_entry_observations").fetchone()[0]
    conn.close()
    assert count == 1


def test_LEO07_outside_market_hours_blocked(tmp_path):
    """Outside market hours without force → rejected."""
    obs = _make_observer(tmp_path, enable=True, force_hours=False)
    # Patch _now_taipei to return a time outside market hours
    import zoneinfo

    from src.research import live_entry_observer as leo_mod

    midnight = datetime(2026, 12, 10, 0, 0, 0, tzinfo=zoneinfo.ZoneInfo("Asia/Taipei"))
    with patch.object(leo_mod, "_now_taipei", return_value=midnight):
        result = obs.record(_make_obs())
    assert result is False


# ── LEO08-LEO10: Idempotency ──────────────────────────────────────────────────


def test_LEO08_duplicate_observed_at_ignored(tmp_path):
    obs = _make_observer(tmp_path, enable=True, force_hours=True)
    fixed_ts = "2026-12-10T05:00:00+00:00"
    entry = _make_obs(forward_signal_id=1, observed_at=fixed_ts)
    obs.record(entry)
    obs.record(entry)  # duplicate
    conn = sqlite3.connect(str(tmp_path / "leo_test.db"))
    count = conn.execute("SELECT COUNT(*) FROM live_entry_observations").fetchone()[0]
    conn.close()
    assert count == 1


def test_LEO09_different_observed_at_both_written(tmp_path):
    obs = _make_observer(tmp_path, enable=True, force_hours=True)
    obs._last_record_at = {}  # clear throttle
    ts1 = "2026-12-10T05:00:00+00:00"
    ts2 = "2026-12-10T05:01:00+00:00"
    obs.record(_make_obs(forward_signal_id=1, observed_at=ts1))
    obs._last_record_at = {}  # bypass throttle for test
    obs.record(_make_obs(forward_signal_id=1, observed_at=ts2))
    conn = sqlite3.connect(str(tmp_path / "leo_test.db"))
    count = conn.execute("SELECT COUNT(*) FROM live_entry_observations").fetchone()[0]
    conn.close()
    assert count == 2


def test_LEO10_collection_version_stored(tmp_path):
    obs = _make_observer(tmp_path, enable=True, force_hours=True)
    obs.record(_make_obs())
    conn = sqlite3.connect(str(tmp_path / "leo_test.db"))
    cv = conn.execute(
        "SELECT collection_version FROM live_entry_observations"
    ).fetchone()[0]
    conn.close()
    assert cv == COLLECTION_VERSION


# ── LEO11-LEO13: Throttle ────────────────────────────────────────────────────


def test_LEO11_throttle_blocks_rapid_records(tmp_path):
    obs = _make_observer(tmp_path, enable=True, force_hours=True)
    obs.record(_make_obs(observed_at="2026-12-10T05:00:00+00:00"))
    result2 = obs.record(_make_obs(observed_at="2026-12-10T05:00:05+00:00"))  # 5s apart
    assert result2 is False  # throttled


def test_LEO12_throttle_allows_different_stocks(tmp_path):
    obs = _make_observer(tmp_path, enable=True, force_hours=True)
    obs.record(_make_obs(stock_id="2330", observed_at="2026-12-10T05:00:00+00:00"))
    result2 = obs.record(
        _make_obs(stock_id="2454", observed_at="2026-12-10T05:00:01+00:00")
    )
    assert result2 is True  # different stock, not throttled


def test_LEO13_throttle_seconds_constant():
    assert THROTTLE_SECONDS >= 15


# ── LEO14-LEO16: Purge ───────────────────────────────────────────────────────


def test_LEO14_purge_old_rows(tmp_path):
    obs = _make_observer(tmp_path, enable=True, force_hours=True)
    old_ts = (datetime.now(timezone.utc) - timedelta(days=100)).isoformat()
    new_ts = datetime.now(timezone.utc).isoformat()
    obs.record(_make_obs(stock_id="2330", observed_at=old_ts))
    obs._last_record_at = {}
    obs.record(_make_obs(stock_id="2454", observed_at=new_ts))
    deleted = obs.purge_old_rows(retention_days=90)
    assert deleted == 1
    conn = sqlite3.connect(str(tmp_path / "leo_test.db"))
    count = conn.execute("SELECT COUNT(*) FROM live_entry_observations").fetchone()[0]
    conn.close()
    assert count == 1


def test_LEO15_purge_empty_table_safe(tmp_path):
    obs = _make_observer(tmp_path)
    deleted = obs.purge_old_rows()
    assert deleted == 0


def test_LEO16_purge_does_not_delete_recent(tmp_path):
    obs = _make_observer(tmp_path, enable=True, force_hours=True)
    obs.record(_make_obs())
    deleted = obs.purge_old_rows(retention_days=90)
    assert deleted == 0


# ── LEO17-LEO20: Market phase and get_today_summary ──────────────────────────


def test_LEO17_market_phase_pre_open():
    import zoneinfo

    dt = datetime(2026, 12, 10, 8, 0, tzinfo=zoneinfo.ZoneInfo("Asia/Taipei"))
    assert get_market_phase(dt) == "pre_open"


def test_LEO18_market_phase_continuous():
    import zoneinfo

    dt = datetime(2026, 12, 10, 10, 30, tzinfo=zoneinfo.ZoneInfo("Asia/Taipei"))
    assert get_market_phase(dt) == "continuous"


def test_LEO19_market_phase_after_hours():
    import zoneinfo

    dt = datetime(2026, 12, 10, 14, 0, tzinfo=zoneinfo.ZoneInfo("Asia/Taipei"))
    assert get_market_phase(dt) == "after_hours"


def test_LEO20_get_today_summary_empty(tmp_path):
    obs = _make_observer(tmp_path)
    result = obs.get_today_summary("2026-12-10")
    assert result["signal_date"] == "2026-12-10"
    assert result["stocks_observed"] == 0
    assert result["details"] == []
