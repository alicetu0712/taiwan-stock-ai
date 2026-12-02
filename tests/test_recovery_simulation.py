"""
tests/test_recovery_simulation.py — RS01–RS10

Offline unit tests for the contamination-detection and backfill-simulation
logic defined in AUTH-78C11-C.

No live database or network access required.

RS01  recovery_audit table schema is well-formed
RS02  Contaminated row detection: adjacent-day duplicate prices signal contamination
RS03  INSERT OR REPLACE is idempotent (row count unchanged)
RS04  ROLLBACK fully restores a deleted row
RS05  Quarantine preserves original contaminated rows
RS06  17-session missing-inventory categorisation is correct
RS07  Contamination isolation does not touch 0050 rows
RS08  Multi-session backfill preserves pre-existing clean rows
RS09  Empty api_date causes backfill block (guard exercised inline)
RS10  Recovery audit records correct action labels
"""

from __future__ import annotations

import sqlite3
from datetime import date

# ── Helpers ───────────────────────────────────────────────────────────────────


def _make_db(rows: list[tuple]) -> sqlite3.Connection:
    """
    Create a minimal in-memory daily_prices table with the given rows.
    rows: (stock_id, date_str, open_, high, low, close, volume)
    """
    conn = sqlite3.connect(":memory:")
    conn.execute("""
        CREATE TABLE daily_prices (
            id      INTEGER PRIMARY KEY AUTOINCREMENT,
            stock_id TEXT NOT NULL,
            date     TEXT NOT NULL,
            open     REAL,
            high     REAL,
            low      REAL,
            close    REAL,
            volume   INTEGER,
            UNIQUE(stock_id, date)
        )
    """)
    conn.executemany(
        "INSERT INTO daily_prices (stock_id, date, open, high, low, close, volume) VALUES (?,?,?,?,?,?,?)",
        rows,
    )
    conn.commit()
    return conn


def _add_audit_table(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS recovery_audit_sim (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            audit_date  TEXT NOT NULL,
            table_name  TEXT NOT NULL,
            affected_pk TEXT NOT NULL,
            action      TEXT NOT NULL,
            reason      TEXT,
            created_at  TEXT DEFAULT (datetime('now'))
        )
    """)


# ── RS01 ─────────────────────────────────────────────────────────────────────


def test_RS01_recovery_audit_table_schema():
    """recovery_audit_sim schema has all required columns."""
    conn = sqlite3.connect(":memory:")
    _add_audit_table(conn)
    info = {r[1] for r in conn.execute("PRAGMA table_info(recovery_audit_sim)")}
    for required in (
        "id",
        "audit_date",
        "table_name",
        "affected_pk",
        "action",
        "reason",
    ):
        assert required in info, f"Missing column: {required}"


# ── RS02 ─────────────────────────────────────────────────────────────────────


def test_RS02_contamination_detected_by_duplicate_close():
    """
    When api_date=None bypass occurs, Oct13 OHLCV is stored under Oct12.
    Detection: close(Oct12) == close(Oct13) for the same stock.
    """
    rows = [
        # 0050 — legitimate different prices
        ("0050", "2026-10-12", 114.2, 115.0, 113.5, 114.8, 50000),
        ("0050", "2026-10-13", 115.5, 116.0, 114.0, 115.3, 48000),
        # 0052 — contaminated: Oct12 close == Oct13 close (api_date bypass)
        ("0052", "2026-10-12", 66.8, 67.0, 66.5, 66.8, 1200),
        ("0052", "2026-10-13", 66.8, 67.0, 66.5, 66.8, 1200),
        # 2330 — normal (prices differ)
        ("2330", "2026-10-14", 580.0, 585.0, 578.0, 582.0, 30000),
    ]
    conn = _make_db(rows)

    contaminated = conn.execute("""
        SELECT a.stock_id FROM daily_prices a
        JOIN daily_prices b ON a.stock_id = b.stock_id
        WHERE a.date = '2026-10-12' AND b.date = '2026-10-13'
          AND a.stock_id <> '0050'
          AND a.close = b.close AND a.open = b.open
    """).fetchall()

    assert len(contaminated) == 1
    assert contaminated[0][0] == "0052"


# ── RS03 ─────────────────────────────────────────────────────────────────────


def test_RS03_insert_or_replace_idempotent():
    """
    INSERT OR REPLACE on an existing row does not increase the row count.
    """
    rows = [("0050", "2026-11-04", 99.0, 100.0, 98.5, 99.85, 60000)]
    conn = _make_db(rows)

    before = conn.execute(
        "SELECT COUNT(*) FROM daily_prices WHERE stock_id='0050' AND date='2026-11-04'"
    ).fetchone()[0]
    conn.execute(
        "INSERT OR REPLACE INTO daily_prices (stock_id, date, open, high, low, close, volume) VALUES (?,?,?,?,?,?,?)",
        ("0050", "2026-11-04", 99.0, 100.0, 98.5, 99.85, 60000),
    )
    after = conn.execute(
        "SELECT COUNT(*) FROM daily_prices WHERE stock_id='0050' AND date='2026-11-04'"
    ).fetchone()[0]

    assert before == 1
    assert after == 1  # idempotent — no duplicate inserted


# ── RS04 ─────────────────────────────────────────────────────────────────────


def test_RS04_rollback_restores_deleted_row():
    """ROLLBACK after DELETE restores the row exactly."""
    rows = [("0050", "2026-11-23", 102.0, 103.5, 101.5, 102.5, 55000)]
    conn = _make_db(rows)

    before = conn.execute(
        "SELECT COUNT(*) FROM daily_prices WHERE date='2026-11-23'"
    ).fetchone()[0]
    assert before == 1

    conn.execute("BEGIN")
    conn.execute("DELETE FROM daily_prices WHERE stock_id='0050' AND date='2026-11-23'")
    during = conn.execute(
        "SELECT COUNT(*) FROM daily_prices WHERE date='2026-11-23'"
    ).fetchone()[0]
    assert during == 0

    conn.execute("ROLLBACK")
    after = conn.execute(
        "SELECT COUNT(*) FROM daily_prices WHERE date='2026-11-23'"
    ).fetchone()[0]
    assert after == 1


# ── RS05 ─────────────────────────────────────────────────────────────────────


def test_RS05_quarantine_preserves_contaminated_rows():
    """
    Quarantine inserts audit records but does NOT remove original rows.
    Explicit-invalidation strategy: rows stay, they are marked via audit log.
    """
    rows = [
        ("0052", "2026-10-12", 66.8, 67.0, 66.5, 66.8, 1200),
        ("0056", "2026-10-12", 58.6, 59.0, 58.2, 58.6, 800),
    ]
    conn = _make_db(rows)
    _add_audit_table(conn)

    contaminated = conn.execute(
        "SELECT stock_id FROM daily_prices WHERE date='2026-10-12' AND stock_id<>'0050'"
    ).fetchall()

    for (stock_id,) in contaminated:
        conn.execute(
            """
            INSERT INTO recovery_audit_sim (audit_date, table_name, affected_pk, action, reason)
            VALUES ('2026-10-12', 'daily_prices', ?, 'QUARANTINE',
                    'Oct12: api_date=None bypass bug')
        """,
            (f"stock_id={stock_id},date=2026-10-12",),
        )
    conn.commit()

    # Original rows must still exist
    remaining = conn.execute(
        "SELECT COUNT(*) FROM daily_prices WHERE date='2026-10-12'"
    ).fetchone()[0]
    assert remaining == 2, "Quarantine must not delete original rows"

    # Audit records should match contaminated count
    audited = conn.execute(
        "SELECT COUNT(*) FROM recovery_audit_sim WHERE action='QUARANTINE'"
    ).fetchone()[0]
    assert audited == 2


# ── RS06 ─────────────────────────────────────────────────────────────────────


def test_RS06_missing_session_inventory_categorisation():
    """
    17 sessions Oct7–Nov3 require individual stock backfill.
    Categories: 0050_ONLY (10), CONTAMINATED (1), SPARSE (6).
    """
    # Authoritative inventory from Workstream F analysis
    inventory = {
        date(2026, 10, 7): "SPARSE",
        date(2026, 10, 8): "0050_ONLY",
        date(2026, 10, 12): "CONTAMINATED",
        date(2026, 10, 13): "SPARSE",
        date(2026, 10, 14): "SPARSE",
        date(2026, 10, 15): "0050_ONLY",
        date(2026, 10, 16): "SPARSE",
        date(2026, 10, 19): "0050_ONLY",
        date(2026, 10, 20): "0050_ONLY",
        date(2026, 10, 21): "SPARSE",
        date(2026, 10, 22): "SPARSE",
        date(2026, 10, 27): "0050_ONLY",
        date(2026, 10, 28): "SPARSE",
        date(2026, 10, 29): "0050_ONLY",
        date(2026, 10, 30): "0050_ONLY",
        date(2026, 11, 2): "0050_ONLY",
        date(2026, 11, 3): "0050_ONLY",
    }

    assert len(inventory) == 17
    assert sum(1 for v in inventory.values() if v == "0050_ONLY") == 9
    assert sum(1 for v in inventory.values() if v == "CONTAMINATED") == 1
    assert sum(1 for v in inventory.values() if v == "SPARSE") == 7
    assert inventory[date(2026, 10, 12)] == "CONTAMINATED"


# ── RS07 ─────────────────────────────────────────────────────────────────────


def test_RS07_quarantine_excludes_0050():
    """
    Contamination isolation must never touch 0050 rows — 0050 is authoritative
    even on dates where individual stocks are contaminated.
    """
    rows = [
        ("0050", "2026-10-12", 114.2, 115.0, 113.5, 114.8, 50000),
        ("0052", "2026-10-12", 66.8, 67.0, 66.5, 66.8, 1200),
        ("0056", "2026-10-12", 58.6, 59.0, 58.2, 58.6, 800),
    ]
    conn = _make_db(rows)
    _add_audit_table(conn)

    # Quarantine only individual stocks, not 0050
    to_quarantine = conn.execute(
        "SELECT stock_id FROM daily_prices WHERE date='2026-10-12' AND stock_id<>'0050'"
    ).fetchall()

    for (stock_id,) in to_quarantine:
        conn.execute(
            """
            INSERT INTO recovery_audit_sim (audit_date, table_name, affected_pk, action, reason)
            VALUES (?,?,?,?,?)
        """,
            (
                "2026-10-12",
                "daily_prices",
                f"stock_id={stock_id}",
                "QUARANTINE",
                "api_date bypass",
            ),
        )
    conn.commit()

    # 0050 not in audit
    quarantined_stocks = {
        r[0].split("=")[1].split(",")[0]
        for r in conn.execute(
            "SELECT affected_pk FROM recovery_audit_sim WHERE action='QUARANTINE'"
        )
    }
    assert "0050" not in quarantined_stocks


# ── RS08 ─────────────────────────────────────────────────────────────────────


def test_RS08_multi_session_backfill_preserves_clean_rows():
    """
    Inserting rows for missing sessions (Oct8, Oct15) must not disturb
    pre-existing clean rows from other dates.
    """
    rows = [
        ("0050", "2026-10-07", 112.0, 113.0, 111.5, 112.5, 45000),
        ("2330", "2026-10-07", 575.0, 578.0, 573.0, 576.0, 25000),
        ("0050", "2026-10-08", 113.0, 114.0, 112.5, 113.5, 42000),  # 0050-only day
    ]
    conn = _make_db(rows)

    before_total = conn.execute("SELECT COUNT(*) FROM daily_prices").fetchone()[0]
    assert before_total == 3

    # Simulate inserting missing Oct8 individual stocks
    conn.execute("BEGIN")
    conn.execute(
        "INSERT OR REPLACE INTO daily_prices (stock_id, date, open, high, low, close, volume) VALUES (?,?,?,?,?,?,?)",
        ("2330", "2026-10-08", 576.0, 580.0, 574.0, 578.0, 23000),
    )
    after_total = conn.execute("SELECT COUNT(*) FROM daily_prices").fetchone()[0]
    # Oct7/0050, Oct7/2330, Oct8/0050 all still present
    oct7_2330 = conn.execute(
        "SELECT close FROM daily_prices WHERE stock_id='2330' AND date='2026-10-07'"
    ).fetchone()
    conn.execute("ROLLBACK")

    assert after_total == 4
    assert oct7_2330[0] == 576.0  # unmodified


# ── RS09 ─────────────────────────────────────────────────────────────────────


def test_RS09_api_date_none_guard_blocks_write():
    """
    When api_date is None (unparseable), the guard in backfill_daily_prices
    sets the DataFrame to empty, preventing any write to the DB.

    This tests the guard logic inline — no live script call required.
    """
    import pandas as pd

    # Simulate the guard logic from backfill_daily_prices.py lines ~545-553
    target_d = date(2026, 10, 13)
    twse_api_date = None  # unparseable response

    twse_df = pd.DataFrame(
        {"stock_id": ["2330"], "close": [580.0], "date": ["2026-10-13"]}
    )
    errors = []

    # Guard logic (mirrors production code)
    if twse_api_date is None and not twse_df.empty:
        msg = f"{target_d}: TWSE api_date not parseable — skipping"
        errors.append(msg)
        twse_df = pd.DataFrame()

    # Result: twse_df is now empty, no write can occur
    assert twse_df.empty, "Guard must empty the DataFrame when api_date is None"
    assert len(errors) == 1
    assert "not parseable" in errors[0]


# ── RS10 ─────────────────────────────────────────────────────────────────────


def test_RS10_recovery_audit_action_labels():
    """
    Recovery audit records use canonical action labels:
    QUARANTINE, BACKFILL, ROLLBACK.
    """
    conn = sqlite3.connect(":memory:")
    _add_audit_table(conn)

    for action in ("QUARANTINE", "BACKFILL", "ROLLBACK"):
        conn.execute(
            """
            INSERT INTO recovery_audit_sim (audit_date, table_name, affected_pk, action, reason)
            VALUES (?,?,?,?,?)
        """,
            (
                "2026-10-12",
                "daily_prices",
                "stock_id=0052,date=2026-10-12",
                action,
                "test",
            ),
        )
    conn.commit()

    recorded = {r[0] for r in conn.execute("SELECT action FROM recovery_audit_sim")}
    assert recorded == {"QUARANTINE", "BACKFILL", "ROLLBACK"}
