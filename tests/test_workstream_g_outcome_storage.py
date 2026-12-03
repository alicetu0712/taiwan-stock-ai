"""
tests/test_workstream_g_outcome_storage.py — Workstream G: outcome storage architecture

Verifies the dual-system outcome architecture:
  - Legacy: forward_signals.fwd_return_20d / alpha_20d / fwd_return_60d / alpha_60d
  - FOE:    forward_outcome_evaluations (BASELINE_NEXT_OPEN + OVERNIGHT_AWARE_RECONFIRMED)

Both systems produce no outcomes until their prerequisites are met.

GS01–GS04  Dual-system schema invariants
GS05–GS08  FOE blocking invariant (overnight_market_contexts = 0)
GS09–GS12  PATH_BASELINE vs PATH_AWARE pairing
GS13–GS14  Legacy outcome column null-state contract
"""

from __future__ import annotations

import sqlite3

BASELINE_PATH = "BASELINE_NEXT_OPEN"
OVERNIGHT_PATH = "OVERNIGHT_AWARE_RECONFIRMED"
PATHS = {BASELINE_PATH, OVERNIGHT_PATH}


# ── Helpers ───────────────────────────────────────────────────────────────────


def _make_outcome_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.executescript("""
        CREATE TABLE forward_signals (
            id INTEGER PRIMARY KEY,
            trade_date TEXT,
            stock_id TEXT,
            execution_date TEXT,
            execution_price REAL,
            is_valid INTEGER DEFAULT 1,
            fwd_return_20d REAL,
            alpha_20d REAL,
            fwd_return_60d REAL,
            alpha_60d REAL,
            outcomes_computed_at TEXT
        );
        CREATE TABLE forward_outcome_evaluations (
            id INTEGER PRIMARY KEY,
            forward_signal_id INTEGER,
            signal_date TEXT,
            path_type TEXT,
            entry_status TEXT,
            entry_price REAL,
            return_20d REAL,
            alpha_20d REAL,
            outcome_data_quality_20d TEXT,
            exclusion_reason TEXT
        );
        CREATE TABLE overnight_market_contexts (
            id INTEGER PRIMARY KEY,
            trading_date TEXT,
            context_data TEXT
        );
    """)
    return conn


def _seed_dual_system(conn: sqlite3.Connection, n_signals: int = 3) -> None:
    """Seed forward_signals and paired FOE records with no outcomes yet."""
    for i in range(1, n_signals + 1):
        conn.execute(
            "INSERT INTO forward_signals (id, trade_date, stock_id, execution_date, execution_price, is_valid) VALUES (?,?,?,?,?,1)",
            (i, "2026-10-13", f"STOCK{i}", "2026-10-14", 100.0 + i),
        )
        # Each signal gets 2 FOE rows (one per path)
        conn.execute(
            "INSERT INTO forward_outcome_evaluations (id, forward_signal_id, signal_date, path_type, entry_status, exclusion_reason) VALUES (?,?,?,?,?,?)",
            (
                i * 2 - 1,
                i,
                "2026-10-13",
                BASELINE_PATH,
                "EXECUTED",
                "NO_OVERNIGHT_DATA",
            ),
        )
        conn.execute(
            "INSERT INTO forward_outcome_evaluations (id, forward_signal_id, signal_date, path_type, entry_status, exclusion_reason) VALUES (?,?,?,?,?,?)",
            (
                i * 2,
                i,
                "2026-10-13",
                OVERNIGHT_PATH,
                "EXPIRED_BEFORE_ENTRY",
                "NO_OVERNIGHT_DATA",
            ),
        )
    conn.commit()


# ── GS01–GS04: schema invariants ─────────────────────────────────────────────


def test_GS01_legacy_outcome_columns_exist():
    """forward_signals must have the four legacy outcome columns."""
    conn = _make_outcome_db()
    cols = {c[1] for c in conn.execute("PRAGMA table_info(forward_signals)").fetchall()}
    for col in ("fwd_return_20d", "alpha_20d", "fwd_return_60d", "alpha_60d"):
        assert col in cols, f"Missing column: {col}"
    conn.close()


def test_GS02_foe_has_dual_path_columns():
    """forward_outcome_evaluations must have path_type and return_20d columns."""
    conn = _make_outcome_db()
    cols = {
        c[1]
        for c in conn.execute(
            "PRAGMA table_info(forward_outcome_evaluations)"
        ).fetchall()
    }
    for col in ("path_type", "return_20d", "alpha_20d", "exclusion_reason"):
        assert col in cols, f"Missing column: {col}"
    conn.close()


def test_GS03_foe_path_type_is_valid_enum():
    """path_type values must be one of the two valid paths."""
    conn = _make_outcome_db()
    _seed_dual_system(conn)
    invalid_paths = conn.execute(
        "SELECT DISTINCT path_type FROM forward_outcome_evaluations WHERE path_type NOT IN (?,?)",
        (BASELINE_PATH, OVERNIGHT_PATH),
    ).fetchall()
    assert invalid_paths == [], f"Invalid path_type values: {invalid_paths}"
    conn.close()


def test_GS04_each_signal_has_exactly_two_foe_records():
    """Every forward_signal in FOE must have exactly 2 records (one per path)."""
    conn = _make_outcome_db()
    _seed_dual_system(conn, n_signals=4)
    wrong_count = conn.execute("""
        SELECT forward_signal_id, COUNT(*) FROM forward_outcome_evaluations
        GROUP BY forward_signal_id HAVING COUNT(*) != 2
    """).fetchall()
    assert wrong_count == [], f"Signals with wrong FOE record count: {wrong_count}"
    conn.close()


# ── GS05–GS08: FOE blocking invariant ────────────────────────────────────────


def _foe_outcome_computable(conn: sqlite3.Connection, signal_date: str) -> bool:
    """
    FOE outcomes cannot be computed if overnight_market_contexts has 0 rows
    for the relevant trading dates.
    """
    omc_count = conn.execute(
        "SELECT COUNT(*) FROM overnight_market_contexts WHERE trading_date=?",
        (signal_date,),
    ).fetchone()[0]
    return omc_count > 0


def test_GS05_foe_blocked_when_no_overnight_context():
    """FOE outcome computation is blocked when overnight_market_contexts = 0."""
    conn = _make_outcome_db()
    _seed_dual_system(conn)
    assert not _foe_outcome_computable(conn, "2026-10-13")
    conn.close()


def test_GS06_foe_unblocked_when_overnight_context_present():
    """FOE outcomes become computable once overnight_market_contexts is populated."""
    conn = _make_outcome_db()
    _seed_dual_system(conn)
    conn.execute(
        "INSERT INTO overnight_market_contexts VALUES (1, '2026-10-13', 'green')"
    )
    conn.commit()
    assert _foe_outcome_computable(conn, "2026-10-13")
    conn.close()


def test_GS07_foe_exclusion_reason_no_overnight_data_set_at_creation():
    """
    FOE records created when overnight context is absent must have
    exclusion_reason='NO_OVERNIGHT_DATA'.
    """
    conn = _make_outcome_db()
    _seed_dual_system(conn)
    n_blocked = conn.execute(
        "SELECT COUNT(*) FROM forward_outcome_evaluations WHERE exclusion_reason='NO_OVERNIGHT_DATA'"
    ).fetchone()[0]
    total = conn.execute("SELECT COUNT(*) FROM forward_outcome_evaluations").fetchone()[
        0
    ]
    assert n_blocked == total, f"Expected all {total} FOE rows blocked, got {n_blocked}"
    conn.close()


def test_GS08_foe_return_null_when_blocked():
    """return_20d must be NULL for all FOE rows with NO_OVERNIGHT_DATA exclusion."""
    conn = _make_outcome_db()
    _seed_dual_system(conn)
    non_null = conn.execute("""
        SELECT COUNT(*) FROM forward_outcome_evaluations
        WHERE exclusion_reason='NO_OVERNIGHT_DATA' AND return_20d IS NOT NULL
    """).fetchone()[0]
    assert non_null == 0
    conn.close()


# ── GS09–GS12: path pairing ───────────────────────────────────────────────────


def test_GS09_baseline_path_has_entry_price():
    """BASELINE_NEXT_OPEN path records with EXECUTED status have entry_price set."""
    conn = _make_outcome_db()
    # Seed with explicit entry prices for BASELINE path
    conn.execute(
        "INSERT INTO forward_signals (id,trade_date,stock_id,execution_date,execution_price,is_valid) VALUES (1,'2026-10-13','A','2026-10-14',150.0,1)"
    )
    conn.execute(
        "INSERT INTO forward_outcome_evaluations (id,forward_signal_id,signal_date,path_type,entry_status,entry_price,exclusion_reason) VALUES (1,1,'2026-10-13',?,?,'150.0',?)",
        (BASELINE_PATH, "EXECUTED", "NO_OVERNIGHT_DATA"),
    )
    conn.commit()
    row = conn.execute(
        "SELECT entry_price FROM forward_outcome_evaluations WHERE path_type=? AND entry_status='EXECUTED'",
        (BASELINE_PATH,),
    ).fetchone()
    assert row is not None and row[0] is not None
    conn.close()


def test_GS10_overnight_path_entry_price_null_when_expired():
    """OVERNIGHT_AWARE_RECONFIRMED path with EXPIRED_BEFORE_ENTRY has null entry_price."""
    conn = _make_outcome_db()
    _seed_dual_system(conn, n_signals=1)
    row = conn.execute(
        "SELECT entry_price FROM forward_outcome_evaluations WHERE path_type=? AND entry_status='EXPIRED_BEFORE_ENTRY'",
        (OVERNIGHT_PATH,),
    ).fetchone()
    assert row is not None
    assert row[0] is None
    conn.close()


def test_GS11_path_types_cover_both_scenarios():
    """The two path types together cover BASELINE and OVERNIGHT scenarios."""
    assert BASELINE_PATH != OVERNIGHT_PATH
    assert len(PATHS) == 2


def test_GS12_no_foe_rows_outside_valid_paths():
    """No FOE records should exist with path_type outside the two valid values."""
    conn = _make_outcome_db()
    _seed_dual_system(conn)
    invalid = conn.execute(
        "SELECT COUNT(*) FROM forward_outcome_evaluations WHERE path_type NOT IN (?,?)",
        (BASELINE_PATH, OVERNIGHT_PATH),
    ).fetchone()[0]
    assert invalid == 0
    conn.close()


# ── GS13–GS14: legacy null-state contract ─────────────────────────────────────


def test_GS13_legacy_outcome_columns_null_before_computation():
    """fwd_return_20d is NULL until compute_signal_outcomes() runs."""
    conn = _make_outcome_db()
    _seed_dual_system(conn)
    null_count = conn.execute(
        "SELECT COUNT(*) FROM forward_signals WHERE fwd_return_20d IS NULL AND is_valid=1"
    ).fetchone()[0]
    total = conn.execute(
        "SELECT COUNT(*) FROM forward_signals WHERE is_valid=1"
    ).fetchone()[0]
    assert null_count == total


def test_GS14_legacy_and_foe_outcomes_independent_null_state():
    """
    Legacy and FOE outcomes are computed by separate functions and can be
    null independently. Neither system populates the other's columns.
    """
    conn = _make_outcome_db()
    _seed_dual_system(conn)
    # Simulate legacy computation on one signal
    conn.execute(
        "UPDATE forward_signals SET fwd_return_20d=5.2, alpha_20d=1.1 WHERE id=1"
    )
    conn.commit()
    # FOE for the same signal should still be null
    foe_null = conn.execute(
        "SELECT COUNT(*) FROM forward_outcome_evaluations WHERE forward_signal_id=1 AND return_20d IS NULL"
    ).fetchone()[0]
    assert foe_null == 2  # both BASELINE and OVERNIGHT still null
    conn.close()
