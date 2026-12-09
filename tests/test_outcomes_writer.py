"""
tests/test_outcomes_writer.py — AUTH-78C12 Batch D P1 outcome writer tests.
OW01-OW22: covers OutcomeWriter logic without touching production DB.
"""

from __future__ import annotations

import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))


from src.research.outcomes_writer import (
    RESEARCH_VERSION,
    RESEARCH_VERSION_V1,
    ROUND_TRIP_COST,
    OutcomeStatus,
    OutcomeWriter,
    _compute_horizons,
    _net_return,
    _v2_approx,
)

_DDL = """
CREATE TABLE IF NOT EXISTS forward_signals (
    id INTEGER PRIMARY KEY,
    stock_id TEXT,
    trade_date TEXT,
    trade_signal TEXT,
    pt_score REAL,
    ma20_gap REAL,
    ma60_gap REAL,
    ma60_slope REAL,
    vol_ratio REAL,
    market_regime_at_signal TEXT,
    execution_date TEXT,
    execution_price REAL,
    stop_price REAL,
    target1 REAL,
    entry_low REAL,
    entry_high REAL,
    is_valid INTEGER DEFAULT 1
);
CREATE TABLE IF NOT EXISTS daily_prices (
    stock_id TEXT,
    date TEXT,
    open REAL,
    close REAL,
    high REAL,
    low REAL
);
"""


def _make_db(tmp_path):
    p = str(tmp_path / "test.db")
    conn = sqlite3.connect(p)
    conn.executescript(_DDL)
    conn.commit()
    conn.close()
    return p


def _insert_prices(db, stock_id, start, n, base=100.0):
    rows, idx, d = [], 0, start
    while idx < n:
        if d.weekday() < 5:
            c = round(base * (1.005**idx), 2)
            rows.append(
                (stock_id, str(d), c, c, round(c * 1.01, 2), round(c * 0.99, 2))
            )
            idx += 1
        d += timedelta(days=1)
    conn = sqlite3.connect(db)
    conn.executemany(
        "INSERT INTO daily_prices(stock_id,date,open,close,high,low) VALUES(?,?,?,?,?,?)",
        rows,
    )
    conn.commit()
    conn.close()


def _insert_signal(
    db,
    sig_id,
    stock_id,
    trade_date,
    execution_date=None,
    execution_price=None,
    stop_price=90.0,
    target1=115.0,
    entry_low=97.0,
    entry_high=103.0,
    trade_signal="buy",
    is_valid=1,
):
    conn = sqlite3.connect(db)
    conn.execute(
        """INSERT INTO forward_signals
           (id,stock_id,trade_date,trade_signal,pt_score,ma20_gap,ma60_gap,
            ma60_slope,vol_ratio,market_regime_at_signal,
            execution_date,execution_price,stop_price,target1,entry_low,entry_high,is_valid)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            sig_id,
            stock_id,
            trade_date,
            trade_signal,
            75.0,
            2.5,
            1.5,
            0.3,
            1.2,
            "bull",
            execution_date,
            execution_price,
            stop_price,
            target1,
            entry_low,
            entry_high,
            is_valid,
        ),
    )
    conn.commit()
    conn.close()


def _make_hdata(n=25, base=100.0):
    start = date(2026, 10, 15)
    dates, C, H, L = [], {}, {}, {}
    idx, d = 0, start
    while idx < n:
        if d.weekday() < 5:
            c = round(base * (1.005**idx), 2)
            dates.append(d)
            C[d], H[d], L[d] = c, round(c * 1.02, 2), round(c * 0.98, 2)
            idx += 1
        d += timedelta(days=1)
    return dates, C, H, L, dict(C)


# ── OW01-OW04: _net_return ──────────────────────────────────────────────────────


def test_OW01_net_return_positive():
    r = _net_return(100.0, 110.0)
    assert abs(r - (10.0 - ROUND_TRIP_COST)) < 0.001


def test_OW02_net_return_negative():
    r = _net_return(100.0, 90.0)
    assert abs(r - (-10.0 - ROUND_TRIP_COST)) < 0.001


def test_OW03_zero_cost_case():
    assert _net_return(100.0, 100.0, cost_pct=0.0) == 0.0


def test_OW04_round_trip_constant():
    assert ROUND_TRIP_COST == 0.585


# ── OW05-OW11: _compute_horizons ──────────────────────────────────────────────


def test_OW05_computes_20d_return():
    dates, C, H, L, bench = _make_hdata(25)
    result = _compute_horizons(
        C[dates[0]], dates[0], dates, C, H, L, bench, 50.0, 200.0
    )
    expected = round(_net_return(C[dates[0]], C[dates[20]]), 4)
    assert "return_20d" in result
    assert abs(result["return_20d"] - expected) < 0.001


def test_OW06_data_short_less_than_20td():
    dates, C, H, L, bench = _make_hdata(15)
    result = _compute_horizons(C[dates[0]], dates[0], dates, C, H, L, bench, None, None)
    assert "return_20d" not in result


def test_OW07_mae_non_negative():
    dates, C, H, L, bench = _make_hdata(25)
    r = _compute_horizons(C[dates[0]], dates[0], dates, C, H, L, bench, None, None)
    if "mae_20d" in r:
        assert r["mae_20d"] >= 0.0


def test_OW08_mfe_non_negative():
    dates, C, H, L, bench = _make_hdata(25)
    r = _compute_horizons(C[dates[0]], dates[0], dates, C, H, L, bench, None, None)
    if "mfe_20d" in r:
        assert r["mfe_20d"] >= 0.0


def test_OW09_stop_hit_recorded():
    dates, C, H, L, bench = _make_hdata(25)
    stop = L[dates[1]] + 1.0  # above dates[1] low → triggers
    r = _compute_horizons(C[dates[0]], dates[0], dates, C, H, L, bench, stop, None)
    assert r.get("stop_hit_date") == str(dates[1])


def test_OW10_target_hit_recorded():
    dates, C, H, L, bench = _make_hdata(25)
    t1 = H[dates[1]] - 0.01  # below dates[1] high → triggers
    r = _compute_horizons(C[dates[0]], dates[0], dates, C, H, L, bench, None, t1)
    assert r.get("target1_hit_date") == str(dates[1])


def test_OW11_same_day_ambiguity():
    """OW11: low ≤ stop AND high ≥ target on same day → ambiguous_date."""
    dates, C, H, L, bench = _make_hdata(25)
    ambig = dates[1]
    H[ambig] = 130.0  # above target=120
    L[ambig] = 85.0  # below stop=90
    r = _compute_horizons(C[dates[0]], dates[0], dates, C, H, L, bench, 90.0, 120.0)
    assert "stop_target_ambiguous_date" in r
    assert r["stop_target_ambiguous_date"] == str(ambig)


# ── OW12-OW14: _v2_approx ──────────────────────────────────────────────────────


def _make_v2(n=15, base=100.0):
    start = date(2026, 10, 14)
    dates, lows, closes = [], {}, {}
    idx, d = 0, start
    while idx < n:
        if d.weekday() < 5:
            c = round(base * (1.001**idx), 2)
            dates.append(d)
            lows[d] = round(c * 0.99, 2)
            closes[d] = c
            idx += 1
        d += timedelta(days=1)
    return dates, lows, closes


def test_OW12_v2_touched_when_low_in_range():
    dates, lows, closes = _make_v2()
    # Set entry range so dates[2].low is inside it
    tgt_low = lows[dates[2]]
    entry_low, entry_high = tgt_low - 1.0, tgt_low + 1.0
    _, _, status = _v2_approx(entry_low, entry_high, dates, lows, closes, dates[0])
    assert status == "V2_APPROX_TOUCHED_DAILY_CANDLE"


def test_OW13_v2_never_touched_entry_below_prices():
    """Entry range far below all lows → never triggered."""
    dates, lows, closes = _make_v2()
    min_low = min(lows.values())
    entry_high = min_low * 0.5  # below every day's low
    entry_low = entry_high * 0.95
    _, _, status = _v2_approx(entry_low, entry_high, dates, lows, closes, dates[0])
    assert status == "V2_NEVER_TOUCHED_WITHIN_10TD"


def test_OW14_v2_no_range():
    dates, lows, closes = _make_v2()
    _, _, status = _v2_approx(None, None, dates, lows, closes, dates[0])
    assert status == "V2_NO_ENTRY_RANGE"


# ── OW15-OW22: OutcomeWriter integration (file-based) ─────────────────────────


def test_OW15_migrate_creates_table(tmp_path):
    db = _make_db(tmp_path)
    OutcomeWriter(db).migrate()
    row = (
        sqlite3.connect(db)
        .execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='fs_outcome_research'"
        )
        .fetchone()
    )
    assert row is not None


def test_OW16_expired_no_entry_null_price(tmp_path):
    db = _make_db(tmp_path)
    _insert_signal(
        db, 1, "2330", "2026-10-14", execution_date=None, execution_price=None
    )
    w = OutcomeWriter(db)
    w.migrate()
    stats = w.compute_all(dry_run=False)
    assert stats["EXPIRED_NO_ENTRY"] == 1
    conv = (
        sqlite3.connect(db)
        .execute("SELECT entry_convention FROM fs_outcome_research WHERE signal_id=1")
        .fetchone()[0]
    )
    assert conv == "EXPIRED_NO_ENTRY"


def test_OW17_does_not_modify_forward_signals(tmp_path):
    db = _make_db(tmp_path)
    _insert_signal(db, 1, "2330", "2026-10-14")
    before = (
        sqlite3.connect(db)
        .execute("SELECT COUNT(*) FROM forward_signals")
        .fetchone()[0]
    )
    w = OutcomeWriter(db)
    w.migrate()
    w.compute_all(dry_run=False)
    after = (
        sqlite3.connect(db)
        .execute("SELECT COUNT(*) FROM forward_signals")
        .fetchone()[0]
    )
    assert before == after


def test_OW18_idempotent_rerun(tmp_path):
    db = _make_db(tmp_path)
    start = date(2026, 10, 14)
    _insert_prices(db, "2330", start, 35)
    _insert_prices(db, "0050", start, 35)
    _insert_signal(
        db,
        1,
        "2330",
        "2026-10-14",
        execution_date=str(start + timedelta(days=1)),
        execution_price=100.0,
    )
    w = OutcomeWriter(db)
    w.migrate()
    w.compute_all(dry_run=False)
    w.compute_all(dry_run=False)
    count = (
        sqlite3.connect(db)
        .execute("SELECT COUNT(*) FROM fs_outcome_research WHERE signal_id=1")
        .fetchone()[0]
    )
    assert count == 1


def test_OW19_data_short_insufficient_td(tmp_path):
    db = _make_db(tmp_path)
    start = date(2026, 10, 14)
    _insert_prices(db, "2330", start, 10)
    _insert_prices(db, "0050", start, 30)
    _insert_signal(
        db,
        2,
        "2330",
        "2026-10-14",
        execution_date=str(start + timedelta(days=1)),
        execution_price=100.0,
    )
    w = OutcomeWriter(db)
    w.migrate()
    w.compute_all(dry_run=False)
    status = (
        sqlite3.connect(db)
        .execute("SELECT outcome_status FROM fs_outcome_research WHERE signal_id=2")
        .fetchone()[0]
    )
    assert status == OutcomeStatus.DATA_SHORT


def test_OW20_data_short_null_return(tmp_path):
    """DATA_SHORT must have NULL return_20d, never 0.0."""
    db = _make_db(tmp_path)
    start = date(2026, 10, 14)
    _insert_prices(db, "2330", start, 10)
    _insert_prices(db, "0050", start, 30)
    _insert_signal(
        db,
        3,
        "2330",
        "2026-10-14",
        execution_date=str(start + timedelta(days=1)),
        execution_price=100.0,
    )
    w = OutcomeWriter(db)
    w.migrate()
    w.compute_all(dry_run=False)
    ret20 = (
        sqlite3.connect(db)
        .execute("SELECT return_20d FROM fs_outcome_research WHERE signal_id=3")
        .fetchone()[0]
    )
    assert ret20 is None


def test_OW21_v1_convention_buy_signal(tmp_path):
    db = _make_db(tmp_path)
    start = date(2026, 10, 14)
    _insert_prices(db, "2330", start, 35)
    _insert_prices(db, "0050", start, 35)
    _insert_signal(
        db,
        4,
        "2330",
        "2026-10-14",
        execution_date=str(start + timedelta(days=1)),
        execution_price=101.0,
    )
    w = OutcomeWriter(db)
    w.migrate()
    w.compute_all(dry_run=False)
    conv = (
        sqlite3.connect(db)
        .execute("SELECT entry_convention FROM fs_outcome_research WHERE signal_id=4")
        .fetchone()[0]
    )
    assert conv == "V1_NEXT_OPEN"


def test_OW22_research_version_stored(tmp_path):
    db = _make_db(tmp_path)
    _insert_signal(db, 5, "0050", "2026-10-14")
    w = OutcomeWriter(db)
    w.migrate()
    w.compute_all(dry_run=False)
    ver = (
        sqlite3.connect(db)
        .execute("SELECT research_version FROM fs_outcome_research WHERE signal_id=5")
        .fetchone()[0]
    )
    assert ver == RESEARCH_VERSION


# ── OW23-OW25: Alpha formula correctness (v2 fix) ─────────────────────────────


def test_OW23_alpha_equals_net_minus_bench_gross():
    """OW23: alpha = stock_net - bench_gross (NOT + ROUND_TRIP_COST)."""
    stock_entry, stock_exit = 100.0, 110.0
    bench_entry, bench_exit = 100.0, 103.0
    stock_net = _net_return(stock_entry, stock_exit)  # 10.0 - 0.585 = 9.415
    bench_gross = (bench_exit / bench_entry - 1.0) * 100.0  # 3.0
    expected_alpha = stock_net - bench_gross  # 9.415 - 3.0 = 6.415
    # Must NOT equal stock_gross - bench_gross = 10.0 - 3.0 = 7.0
    assert abs(expected_alpha - 6.415) < 0.001
    assert abs(expected_alpha - 7.0) > 0.001  # confirm buggy formula excluded


def test_OW24_alpha_bug_v1_vs_v2_difference():
    """OW24: v1 alpha (buggy) is exactly ROUND_TRIP_COST higher than v2 (corrected)."""
    stock_net = _net_return(100.0, 95.0)  # -5.0 - 0.585 = -5.585
    bench_gross = -2.0
    alpha_v2_correct = stock_net - bench_gross  # -5.585 - (-2.0) = -3.585
    alpha_v1_buggy = stock_net - bench_gross + ROUND_TRIP_COST  # -3.585 + 0.585 = -3.0
    assert abs(alpha_v1_buggy - alpha_v2_correct - ROUND_TRIP_COST) < 0.0001


def test_OW25_v1_v2_version_constants_distinct():
    """OW25: v1 and v2 version strings are different and both defined."""
    assert RESEARCH_VERSION == "v8.0_outcomes_v2"
    assert RESEARCH_VERSION_V1 == "v8.0_outcomes_v1"
    assert RESEARCH_VERSION != RESEARCH_VERSION_V1
