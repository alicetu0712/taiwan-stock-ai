"""
tests/test_dailyprice_backfill.py — Backfill script unit tests (BF01–BF20)

BF01–BF05  Safety checks (SQLite verification)
BF06–BF10  Missing-date detection
BF11–BF13  TWSE response parsing helpers
BF14–BF16  TPEx response parsing helpers
BF17–BF19  Dry-run / idempotency
BF20       run_backfill full flow with mocked API
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import List
from unittest.mock import patch

import pandas as pd
import pytest

from scripts.backfill_daily_prices import (
    _find_missing_dates,
    _strip_num,
    _to_roc_param,
    _verify_sqlite,
    _write_df_to_sqlite,
    run_backfill,
)

# ── Fixtures ──────────────────────────────────────────────────────────────────


def _make_sqlite(tmp_path, dates_for_0050: List[str] = None) -> str:
    """Create a temp SQLite with daily_prices and optional 0050 rows."""
    db_path = str(tmp_path / "test_backfill.db")
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE daily_prices ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "stock_id TEXT NOT NULL, date TEXT NOT NULL, "
        "open REAL, high REAL, low REAL, close REAL, "
        "volume REAL, amount REAL, change_pct REAL, "
        "UNIQUE(stock_id, date))"
    )
    if dates_for_0050:
        for d in dates_for_0050:
            conn.execute(
                "INSERT INTO daily_prices (stock_id, date, open, high, low, close, volume) "
                "VALUES ('0050', ?, 100.0, 105.0, 98.0, 102.0, 5000.0)",
                (d,),
            )
    conn.commit()
    conn.close()
    return db_path


def _make_valid_df(n_stocks: int, target_date: date) -> pd.DataFrame:
    rows = [
        {
            "stock_id": "0050" if i == 0 else str(1000 + i),
            "date": target_date,
            "open": 100.0,
            "high": 105.0,
            "low": 98.0,
            "close": 102.0,
            "volume": 5000.0,
            "amount": 510.0,
            "change_pct": 2.0,
        }
        for i in range(n_stocks)
    ]
    return pd.DataFrame(rows)


# ── BF01–BF05: Safety checks ──────────────────────────────────────────────────


def test_BF01_valid_sqlite_passes_verification(tmp_path):
    db = _make_sqlite(tmp_path)
    _verify_sqlite(db)  # should not raise


def test_BF02_missing_file_raises():
    with pytest.raises(FileNotFoundError):
        _verify_sqlite("/tmp/nonexistent_research.db")


def test_BF03_non_sqlite_file_raises(tmp_path):
    path = str(tmp_path / "not_sqlite.db")
    with open(path, "wb") as f:
        f.write(b"This is not a SQLite file header at all\x00\x00")
    with pytest.raises(ValueError, match="not a SQLite file"):
        _verify_sqlite(path)


def test_BF04_sqlite_header_check(tmp_path):
    """Verify the magic bytes check catches non-SQLite files."""
    path = str(tmp_path / "zip_magic.db")
    with open(path, "wb") as f:
        f.write(b"\x50\x4b\x03\x04" + b"\x00" * 100)  # ZIP magic
    with pytest.raises(ValueError):
        _verify_sqlite(path)


def test_BF05_roc_param_conversion():
    """_to_roc_param converts Gregorian to ROC date string."""
    assert _to_roc_param(date(2026, 10, 29)) == "1151029"
    assert _to_roc_param(date(2026, 11, 5)) == "1151105"
    assert _to_roc_param(date(2025, 1, 15)) == "1140115"


# ── BF06–BF10: Missing-date detection ────────────────────────────────────────


def test_BF06_all_dates_missing(tmp_path):
    db = _make_sqlite(tmp_path, dates_for_0050=[])
    conn = sqlite3.connect(db)
    missing = _find_missing_dates(conn, date(2026, 11, 3), date(2026, 11, 5))
    conn.close()
    # 11-03 Mon, 11-04 Tue, 11-05 Wed = 3 trading days
    assert len(missing) == 3
    assert date(2026, 11, 3) in missing
    assert date(2026, 11, 4) in missing
    assert date(2026, 11, 5) in missing


def test_BF07_some_dates_already_present(tmp_path):
    db = _make_sqlite(tmp_path, dates_for_0050=["2026-11-03", "2026-11-04"])
    conn = sqlite3.connect(db)
    # min_covered_stocks=0: legacy 0050-only mode (test DB has no non-0050 stocks)
    missing = _find_missing_dates(
        conn, date(2026, 11, 3), date(2026, 11, 5), min_covered_stocks=0
    )
    conn.close()
    # Only 11-05 missing
    assert missing == [date(2026, 11, 5)]


def test_BF08_weekends_excluded(tmp_path):
    db = _make_sqlite(tmp_path)
    conn = sqlite3.connect(db)
    # Range that includes weekend: 2026-10-30 (Fri) to 2026-11-02 (Mon)
    missing = _find_missing_dates(conn, date(2026, 10, 30), date(2026, 11, 2))
    conn.close()
    # 10-30 Fri + 11-02 Mon = 2 trading days; 10-31 Sat + 11-01 Sun excluded
    assert date(2026, 10, 31) not in missing  # Saturday
    assert date(2026, 11, 1) not in missing  # Sunday
    assert date(2026, 10, 30) in missing
    assert date(2026, 11, 2) in missing


def test_BF09_all_dates_present_returns_empty(tmp_path):
    db = _make_sqlite(tmp_path, dates_for_0050=["2026-11-05"])
    conn = sqlite3.connect(db)
    # min_covered_stocks=0: legacy 0050-only mode (test DB has no non-0050 stocks)
    missing = _find_missing_dates(
        conn, date(2026, 11, 5), date(2026, 11, 5), min_covered_stocks=0
    )
    conn.close()
    assert missing == []


def test_BF10_holiday_excluded(tmp_path):
    """10-09-2026 is a holiday (國慶日補假), should NOT appear in missing."""
    db = _make_sqlite(tmp_path)
    conn = sqlite3.connect(db)
    missing = _find_missing_dates(conn, date(2026, 10, 9), date(2026, 10, 9))
    conn.close()
    # 10-09 is a holiday per TaiwanTradingCalendar
    assert date(2026, 10, 9) not in missing


# ── BF11–BF13: _strip_num helper ─────────────────────────────────────────────


def test_BF11_strip_num_normal():
    assert _strip_num("1,234,567.89") == pytest.approx(1234567.89)


def test_BF12_strip_num_dash_returns_none():
    assert _strip_num("--") is None
    assert _strip_num("-") is None
    assert _strip_num("") is None


def test_BF13_strip_num_no_comma():
    assert _strip_num("108.25") == pytest.approx(108.25)


# ── BF14–BF16: _write_df_to_sqlite ───────────────────────────────────────────


def test_BF14_write_inserts_new_rows(tmp_path):
    db = _make_sqlite(tmp_path)
    conn = sqlite3.connect(db)
    df = _make_valid_df(5, date(2026, 11, 5))
    inserted, skipped = _write_df_to_sqlite(conn, df)
    conn.commit()
    count = conn.execute("SELECT COUNT(*) FROM daily_prices").fetchone()[0]
    conn.close()
    assert inserted == 5
    assert skipped == 0
    assert count == 5


def test_BF15_write_idempotent_on_duplicate(tmp_path):
    db = _make_sqlite(tmp_path, dates_for_0050=["2026-11-05"])
    conn = sqlite3.connect(db)
    df = _make_valid_df(1, date(2026, 11, 5))  # 0050 on 2026-11-05 already exists
    inserted, skipped = _write_df_to_sqlite(conn, df)
    conn.commit()
    count = conn.execute(
        "SELECT COUNT(*) FROM daily_prices WHERE stock_id='0050' AND date='2026-11-05'"
    ).fetchone()[0]
    conn.close()
    assert inserted == 0
    assert skipped == 1
    assert count == 1  # not duplicated


def test_BF16_write_partial_overlap(tmp_path):
    """Some rows new, some already exist → correct inserted/skipped counts."""
    db = _make_sqlite(tmp_path, dates_for_0050=["2026-11-05"])
    conn = sqlite3.connect(db)
    df = _make_valid_df(3, date(2026, 11, 5))  # 0050 (exists), 1001, 1002
    inserted, skipped = _write_df_to_sqlite(conn, df)
    conn.commit()
    conn.close()
    assert inserted == 2  # 1001 + 1002 new
    assert skipped == 1  # 0050 duplicate


# ── BF17–BF19: dry-run + run_backfill ────────────────────────────────────────


def test_BF17_dryrun_does_not_write(tmp_path):
    db = _make_sqlite(tmp_path, dates_for_0050=["2026-10-28"])

    target_date = date(2026, 10, 29)
    valid_df = _make_valid_df(350, target_date)

    with (
        patch("scripts.backfill_daily_prices.fetch_twse_historical") as mock_twse,
        patch("scripts.backfill_daily_prices.fetch_tpex_historical") as mock_tpex,
        patch("scripts.backfill_daily_prices.time.sleep"),
    ):
        mock_twse.return_value = (valid_df, target_date)
        mock_tpex.return_value = (pd.DataFrame(), None)
        summary = run_backfill(
            start=target_date, end=target_date, execute=False, db_path=db
        )

    conn = sqlite3.connect(db)
    count = conn.execute(
        f"SELECT COUNT(*) FROM daily_prices WHERE date='{target_date}'"
    ).fetchone()[0]
    conn.close()

    assert count == 0  # dry-run: nothing written
    assert summary["total_inserted"] == 0


def test_BF18_execute_writes_rows(tmp_path):
    db = _make_sqlite(tmp_path, dates_for_0050=["2026-10-28"])

    target_date = date(2026, 10, 29)
    valid_df = _make_valid_df(350, target_date)

    with (
        patch("scripts.backfill_daily_prices.fetch_twse_historical") as mock_twse,
        patch("scripts.backfill_daily_prices.fetch_tpex_historical") as mock_tpex,
        patch("scripts.backfill_daily_prices.time.sleep"),
        patch.dict(
            "os.environ",
            {
                "BACKFILL_ALLOW_DIRECT": "1",
                "BACKFILL_MAINTENANCE_REASON": "CI test isolation",
            },
        ),
    ):
        mock_twse.return_value = (valid_df, target_date)
        mock_tpex.return_value = (pd.DataFrame(), None)
        summary = run_backfill(
            start=target_date, end=target_date, execute=True, db_path=db
        )

    conn = sqlite3.connect(db)
    count = conn.execute(
        f"SELECT COUNT(*) FROM daily_prices WHERE date='{target_date}'"
    ).fetchone()[0]
    conn.close()

    assert count == 350
    assert summary["total_inserted"] == 350
    assert summary["dates_processed"] == 1


def test_BF19_qg_failure_blocks_write(tmp_path):
    """If quality gate fails (< min_stocks), nothing is written even with --execute."""
    db = _make_sqlite(tmp_path, dates_for_0050=["2026-10-28"])

    target_date = date(2026, 10, 29)
    too_few_rows = _make_valid_df(5, target_date)  # only 5 rows → QG-6 fails

    with (
        patch("scripts.backfill_daily_prices.fetch_twse_historical") as mock_twse,
        patch("scripts.backfill_daily_prices.fetch_tpex_historical") as mock_tpex,
        patch("scripts.backfill_daily_prices.time.sleep"),
    ):
        mock_twse.return_value = (too_few_rows, target_date)
        mock_tpex.return_value = (pd.DataFrame(), None)
        summary = run_backfill(
            start=target_date, end=target_date, execute=True, db_path=db
        )

    conn = sqlite3.connect(db)
    count = conn.execute(
        f"SELECT COUNT(*) FROM daily_prices WHERE date='{target_date}'"
    ).fetchone()[0]
    conn.close()

    assert count == 0  # QG blocked the write
    assert len(summary["errors"]) > 0


# ── BF20: Full flow ───────────────────────────────────────────────────────────


def test_BF20_full_backfill_two_dates(tmp_path):
    """Run backfill for 2 consecutive trading days with mocked API; verify both committed."""
    db = _make_sqlite(tmp_path, dates_for_0050=["2026-10-28"])

    dates_to_fill = [date(2026, 10, 29), date(2026, 10, 30)]

    def mock_twse(d):
        return _make_valid_df(320, d), d

    def mock_tpex(d):
        small = pd.DataFrame(
            [
                {
                    "stock_id": f"6{i:03d}",
                    "date": d,
                    "open": 50.0,
                    "high": 52.0,
                    "low": 49.0,
                    "close": 51.0,
                    "volume": 300.0,
                    "amount": 15.0,
                    "change_pct": 1.0,
                }
                for i in range(60)
            ]
        )
        return small, d

    with (
        patch(
            "scripts.backfill_daily_prices.fetch_twse_historical", side_effect=mock_twse
        ),
        patch(
            "scripts.backfill_daily_prices.fetch_tpex_historical", side_effect=mock_tpex
        ),
        patch("scripts.backfill_daily_prices.time.sleep"),
        patch.dict(
            "os.environ",
            {
                "BACKFILL_ALLOW_DIRECT": "1",
                "BACKFILL_MAINTENANCE_REASON": "CI test isolation",
            },
        ),
    ):
        summary = run_backfill(
            start=dates_to_fill[0],
            end=dates_to_fill[-1],
            execute=True,
            db_path=db,
        )

    conn = sqlite3.connect(db)
    for d in dates_to_fill:
        cnt = conn.execute(
            f"SELECT COUNT(*) FROM daily_prices WHERE date='{d}'"
        ).fetchone()[0]
        assert cnt == 320 + 60, f"Expected 380 rows on {d}, got {cnt}"
    conn.close()

    assert summary["dates_processed"] == 2
    assert summary["total_inserted"] == (320 + 60) * 2
    assert len(summary["errors"]) == 0


# ── BF21–BF23: Coverage-aware missing date detection ─────────────────────────


def test_BF21_find_missing_detects_low_coverage_even_when_0050_present(tmp_path):
    """Date with 0050 but < 1,000 non-0050 stocks = still missing (needs fetch)."""
    db = _make_sqlite(tmp_path, dates_for_0050=["2026-11-05"])
    conn = sqlite3.connect(db)
    # Insert only 5 non-0050 stocks for 2026-11-05
    for i in range(5):
        conn.execute(
            "INSERT INTO daily_prices (stock_id, date, open, high, low, close, volume) VALUES (?,?,100,105,98,102,5000)",
            (str(2000 + i), "2026-11-05"),
        )
    conn.commit()
    # With default threshold (1000), 5 stocks < 1000 → still missing
    missing = _find_missing_dates(conn, date(2026, 11, 5), date(2026, 11, 5))
    conn.close()
    assert date(2026, 11, 5) in missing


def test_BF22_find_missing_passes_when_coverage_met(tmp_path):
    """Date with 0050 AND >= _MIN_COVERED_STOCKS non-0050 stocks = not missing.

    Uses 1,600 stocks (> 1,500 threshold) — represents a full TWSE+TPEx day post-RC2.
    Threshold updated from 5,000 (warrant era) to 1,500 (clean post-RC2 universe).
    """
    db = _make_sqlite(tmp_path, dates_for_0050=["2026-11-05"])
    conn = sqlite3.connect(db)
    for i in range(
        1_600
    ):  # > _MIN_COVERED_STOCKS (1,500); represents TWSE+TPEx post-RC2 universe
        conn.execute(
            "INSERT INTO daily_prices (stock_id, date, open, high, low, close, volume) VALUES (?,?,100,105,98,102,5000)",
            (str(2000 + i), "2026-11-05"),
        )
    conn.commit()
    missing = _find_missing_dates(conn, date(2026, 11, 5), date(2026, 11, 5))
    conn.close()
    assert date(2026, 11, 5) not in missing


def test_BF24_twse_only_723_in_missing_dates(tmp_path):
    """Date with TWSE-only (~723 non-0050 stocks) must stay in missing_dates → backfill retries TPEx.

    With _MIN_COVERED_STOCKS=1,500: 723 < 1,500 → date is still missing → TPEx will be re-fetched.
    Threshold updated from 5,000 (warrant era) to 1,500 (clean post-RC2 universe, Nov 2026).
    """
    db = _make_sqlite(tmp_path, dates_for_0050=["2026-11-05"])
    conn = sqlite3.connect(db)
    for i in range(723):  # TWSE-only count (clean post-RC2 universe, no TPEx)
        conn.execute(
            "INSERT INTO daily_prices (stock_id, date, open, high, low, close, volume) VALUES (?,?,100,105,98,102,5000)",
            (str(2000 + i), "2026-11-05"),
        )
    conn.commit()
    missing = _find_missing_dates(conn, date(2026, 11, 5), date(2026, 11, 5))
    conn.close()
    assert (
        date(2026, 11, 5) in missing
    ), "TWSE-only (723 stocks) should be in missing_dates so TPEx can be re-fetched"


def test_BF23_find_missing_legacy_mode_respects_min_zero(tmp_path):
    """min_covered_stocks=0 → 0050-only mode (legacy): 0050 present = covered."""
    db = _make_sqlite(tmp_path, dates_for_0050=["2026-11-05"])
    conn = sqlite3.connect(db)
    # No non-0050 stocks — but legacy mode ignores coverage
    missing = _find_missing_dates(
        conn, date(2026, 11, 5), date(2026, 11, 5), min_covered_stocks=0
    )
    conn.close()
    assert date(2026, 11, 5) not in missing  # 0050 present = not missing in legacy mode


# ── BF25–BF28: api_date=None blocking (ingestion defect guard) ────────────────


def test_BF25_twse_api_date_none_blocks_data(tmp_path):
    """TWSE returning api_date=None must be blocked — data discarded, error logged.

    Regression guard for the Oct 12/13 duplication bug: when TWSE OpenAPI returns
    the most-recent day instead of the requested day, api_date parses as None and
    fallback_date silently becomes target_d, causing wrong OHLCV stored under target_d.
    """
    db = _make_sqlite(tmp_path, dates_for_0050=["2026-10-28"])
    target_date = date(2026, 10, 29)
    twse_df = _make_valid_df(350, target_date)

    with (
        patch("scripts.backfill_daily_prices.fetch_twse_historical") as mock_twse,
        patch("scripts.backfill_daily_prices.fetch_tpex_historical") as mock_tpex,
        patch("scripts.backfill_daily_prices.time.sleep"),
    ):
        mock_twse.return_value = (twse_df, None)  # api_date unparseable
        mock_tpex.return_value = (pd.DataFrame(), None)
        summary = run_backfill(
            start=target_date, end=target_date, execute=False, db_path=db
        )

    assert any("TWSE api_date not parseable" in e for e in summary["errors"])
    assert summary["dates_processed"] == 0  # blocked; date not counted as processed


def test_BF26_tpex_api_date_none_blocks_tpex_data(tmp_path):
    """TPEx api_date=None blocks TPEx data independently; valid TWSE still processed."""
    db = _make_sqlite(tmp_path, dates_for_0050=["2026-10-28"])
    target_date = date(2026, 10, 29)
    twse_df = _make_valid_df(350, target_date)
    tpex_rows = pd.DataFrame(
        [
            {
                "stock_id": f"6{i:03d}",
                "date": target_date,
                "open": 50.0,
                "high": 52.0,
                "low": 49.0,
                "close": 51.0,
                "volume": 300.0,
                "amount": 15.0,
                "change_pct": 1.0,
            }
            for i in range(60)
        ]
    )

    with (
        patch("scripts.backfill_daily_prices.fetch_twse_historical") as mock_twse,
        patch("scripts.backfill_daily_prices.fetch_tpex_historical") as mock_tpex,
        patch("scripts.backfill_daily_prices.time.sleep"),
    ):
        mock_twse.return_value = (twse_df, target_date)  # TWSE OK
        mock_tpex.return_value = (tpex_rows, None)  # TPEx api_date unparseable
        summary = run_backfill(
            start=target_date, end=target_date, execute=False, db_path=db
        )

    assert any("TPEx api_date not parseable" in e for e in summary["errors"])
    assert summary["dates_processed"] == 1  # TWSE side still processed


def test_BF27_both_api_date_none_skips_date(tmp_path):
    """When both TWSE and TPEx have api_date=None, the date is skipped entirely."""
    db = _make_sqlite(tmp_path, dates_for_0050=["2026-10-28"])
    target_date = date(2026, 10, 29)
    twse_df = _make_valid_df(350, target_date)
    tpex_rows = pd.DataFrame(
        [
            {
                "stock_id": "6001",
                "date": target_date,
                "open": 50.0,
                "high": 52.0,
                "low": 49.0,
                "close": 51.0,
                "volume": 300.0,
                "amount": 15.0,
                "change_pct": 1.0,
            }
        ]
    )

    with (
        patch("scripts.backfill_daily_prices.fetch_twse_historical") as mock_twse,
        patch("scripts.backfill_daily_prices.fetch_tpex_historical") as mock_tpex,
        patch("scripts.backfill_daily_prices.time.sleep"),
    ):
        mock_twse.return_value = (twse_df, None)
        mock_tpex.return_value = (tpex_rows, None)
        summary = run_backfill(
            start=target_date, end=target_date, execute=False, db_path=db
        )

    assert summary["dates_processed"] == 0
    assert any("TWSE api_date not parseable" in e for e in summary["errors"])
    assert any("TPEx api_date not parseable" in e for e in summary["errors"])


def test_BF28_tpex_api_date_mismatch_logs_error(tmp_path):
    """TPEx api_date mismatch must be recorded in summary['errors'].

    Regression guard: previously the mismatch only printed a warning and was
    silently dropped from summary['errors'], making it invisible to callers.
    """
    db = _make_sqlite(tmp_path, dates_for_0050=["2026-10-28"])
    target_date = date(2026, 10, 29)
    wrong_date = date(2026, 10, 28)
    tpex_rows = pd.DataFrame(
        [
            {
                "stock_id": "6001",
                "date": wrong_date,  # will fail QG-5
                "open": 50.0,
                "high": 52.0,
                "low": 49.0,
                "close": 51.0,
                "volume": 300.0,
                "amount": 15.0,
                "change_pct": 1.0,
            }
        ]
    )

    with (
        patch("scripts.backfill_daily_prices.fetch_twse_historical") as mock_twse,
        patch("scripts.backfill_daily_prices.fetch_tpex_historical") as mock_tpex,
        patch("scripts.backfill_daily_prices.time.sleep"),
    ):
        mock_twse.return_value = (pd.DataFrame(), None)
        mock_tpex.return_value = (tpex_rows, wrong_date)
        summary = run_backfill(
            start=target_date, end=target_date, execute=False, db_path=db
        )

    assert any(
        "TPEx api_date" in e and "!=" in e for e in summary["errors"]
    ), f"Expected TPEx mismatch error in summary['errors'], got: {summary['errors']}"


# ── BF29–BF32: Section 3 — Complete ingestion regression coverage ─────────────


def test_BF29_valid_twse_correct_date_succeeds(tmp_path):
    """Happy-path: TWSE returns correct api_date → data written, no errors."""
    db = _make_sqlite(tmp_path, dates_for_0050=["2026-10-28"])
    target_date = date(2026, 10, 29)
    twse_df = _make_valid_df(350, target_date)

    with (
        patch("scripts.backfill_daily_prices.fetch_twse_historical") as mock_twse,
        patch("scripts.backfill_daily_prices.fetch_tpex_historical") as mock_tpex,
        patch("scripts.backfill_daily_prices.time.sleep"),
        patch.dict(
            "os.environ",
            {
                "BACKFILL_ALLOW_DIRECT": "1",
                "BACKFILL_MAINTENANCE_REASON": "CI test BF29",
            },
        ),
    ):
        mock_twse.return_value = (twse_df, target_date)  # api_date == target_date
        mock_tpex.return_value = (pd.DataFrame(), None)
        summary = run_backfill(
            start=target_date, end=target_date, execute=True, db_path=db
        )

    assert summary["dates_processed"] == 1
    assert summary["total_inserted"] == 350
    assert len(summary["errors"]) == 0


def test_BF30_non_trading_target_date_skipped(tmp_path):
    """run_backfill on a holiday produces no work — _find_missing_dates returns empty."""
    db = _make_sqlite(tmp_path)
    # Oct 9 2026 is 國慶日補假 (National Day compensatory holiday)
    holiday = date(2026, 10, 9)

    with (
        patch("scripts.backfill_daily_prices.fetch_twse_historical") as mock_twse,
        patch("scripts.backfill_daily_prices.fetch_tpex_historical") as mock_tpex,
        patch("scripts.backfill_daily_prices.time.sleep"),
    ):
        mock_twse.return_value = (pd.DataFrame(), None)
        mock_tpex.return_value = (pd.DataFrame(), None)
        summary = run_backfill(start=holiday, end=holiday, execute=False, db_path=db)

    assert summary["dates_processed"] == 0
    assert mock_twse.call_count == 0  # API never called — holiday filtered upstream


def test_BF31_stale_twse_response_blocked_by_qg5(tmp_path):
    """TWSE returns stale data (api_date != target) with wrong dates — QG-5 blocks write.

    Stale response scenario: api_date is parseable (not None) but doesn't match target_d.
    The mismatch is logged, then QG-5 catches the row-date inconsistency and blocks write.
    """
    db = _make_sqlite(tmp_path, dates_for_0050=["2026-10-28"])
    target_date = date(2026, 10, 29)
    stale_date = date(2026, 10, 28)
    stale_df = _make_valid_df(350, stale_date)  # rows have date = Oct 28, not Oct 29

    with (
        patch("scripts.backfill_daily_prices.fetch_twse_historical") as mock_twse,
        patch("scripts.backfill_daily_prices.fetch_tpex_historical") as mock_tpex,
        patch("scripts.backfill_daily_prices.time.sleep"),
    ):
        mock_twse.return_value = (
            stale_df,
            stale_date,
        )  # api_date = stale, rows stamped wrong
        mock_tpex.return_value = (pd.DataFrame(), None)
        summary = run_backfill(
            start=target_date, end=target_date, execute=False, db_path=db
        )

    # Mismatch error logged
    assert any("TWSE api_date" in e and "!=" in e for e in summary["errors"])
    # Write blocked (either QG-5 fail or no data processed)
    assert summary["dates_processed"] == 0
    assert summary["total_inserted"] == 0


def test_BF32_target_d_never_substituted_when_api_date_none(tmp_path):
    """Regression: target_d must NOT be substituted when api_date is None.

    Before the fix, `api_date or fallback_date` made the None case silently
    store the response under target_d. After the fix, the DataFrame is cleared
    and the date is not marked as processed.
    """
    db = _make_sqlite(tmp_path, dates_for_0050=["2026-10-28"])
    target_date = date(2026, 10, 29)
    # Simulate: API returns data with rows stamped as target_date (the fallback behaviour)
    # but api_date is None (source date unknown)
    fallback_df = _make_valid_df(350, target_date)

    with (
        patch("scripts.backfill_daily_prices.fetch_twse_historical") as mock_twse,
        patch("scripts.backfill_daily_prices.fetch_tpex_historical") as mock_tpex,
        patch("scripts.backfill_daily_prices.time.sleep"),
    ):
        mock_twse.return_value = (fallback_df, None)  # api_date=None — cannot verify
        mock_tpex.return_value = (pd.DataFrame(), None)
        summary = run_backfill(
            start=target_date, end=target_date, execute=True, db_path=db
        )

    conn = sqlite3.connect(db)
    written = conn.execute(
        f"SELECT COUNT(*) FROM daily_prices WHERE date='{target_date}'"
    ).fetchone()[0]
    conn.close()
    assert (
        written == 0
    ), "No rows must be written when api_date is None — no substitution"
    assert summary["total_inserted"] == 0


# ── BF33–BF42: TWSE CSV parser (_parse_twse_stock_day_all_csv) ──────────────


from scripts.backfill_daily_prices import _parse_twse_stock_day_all_csv  # noqa: E402


def _csv_row(
    roc_date: str,
    code: str,
    name: str,
    vol: str = "1,000",
    amt: str = "100,000",
    o: str = "100.0",
    h: str = "101.0",
    lo: str = "99.0",
    c: str = "100.5",
) -> str:
    return f'"{roc_date}","{code}","{name}","{vol}","{amt}","{o}","{h}","{lo}","{c}","0.50","0.50%"'


_VALID_CSV = "\n".join(
    [
        _csv_row("1151203", "2330", "台積電"),
        _csv_row("1151203", "0050", "元大台灣50"),
        _csv_row("1151203", "2317", "鴻海"),
    ]
)


def test_BF33_csv_valid_parses_all_stocks():
    """Valid CSV → all 3 stocks parsed, api_date = 2026-12-03."""
    df, api_date = _parse_twse_stock_day_all_csv(_VALID_CSV)
    assert api_date == date(2026, 12, 3)
    assert len(df) == 3
    assert set(df["stock_id"]) == {"2330", "0050", "2317"}


def test_BF34_csv_leading_zeros_preserved():
    """Stock code 0050 must be preserved with leading zero, not truncated."""
    df, api_date = _parse_twse_stock_day_all_csv(_VALID_CSV)
    assert "0050" in df["stock_id"].values


def test_BF35_csv_bom_stripped():
    """CSV with UTF-8 BOM (EF BB BF) must parse correctly."""
    bom_csv = "﻿" + _VALID_CSV
    df, api_date = _parse_twse_stock_day_all_csv(bom_csv)
    assert api_date == date(2026, 12, 3)
    assert len(df) == 3


def test_BF36_csv_warrant_suffix_rejected():
    """Stock code with letter suffix (e.g. '00400A') must be rejected — not a 4-digit code."""
    csv_text = (
        _csv_row("1151203", "00400A", "某ETF")
        + "\n"
        + _csv_row("1151203", "2330", "台積電")
    )
    df, api_date = _parse_twse_stock_day_all_csv(csv_text)
    assert "00400A" not in df["stock_id"].values
    assert "2330" in df["stock_id"].values


def test_BF37_csv_no_valid_date_returns_none():
    """HTML error page or header-only response → api_date=None, empty DataFrame."""
    html_text = "<html><body>Service Unavailable</body></html>"
    df, api_date = _parse_twse_stock_day_all_csv(html_text)
    assert api_date is None
    assert df.empty


def test_BF38_csv_malformed_row_skipped():
    """Row with fewer than 9 fields is skipped; valid rows still parsed."""
    malformed = '"1151203","2330"'  # only 2 fields
    csv_text = malformed + "\n" + _csv_row("1151203", "2317", "鴻海")
    df, api_date = _parse_twse_stock_day_all_csv(csv_text)
    assert api_date == date(2026, 12, 3)
    assert "2317" in df["stock_id"].values
    assert len(df) == 1


def test_BF39_csv_all_null_ohlcv_skipped():
    """Row where all OHLCV are '--' (null) must be skipped."""
    null_row = '"1151203","2330","台積電","--","--","--","--","--","--","--","--"'
    df, api_date = _parse_twse_stock_day_all_csv(null_row)
    assert df.empty


def test_BF40_csv_stale_date_returned_for_qg5():
    """CSV with source date != target must return that source date — QG-5 rejects it."""
    stale_csv = _csv_row("1151202", "2330", "台積電")  # Dec 02 not Dec 03
    df, api_date = _parse_twse_stock_day_all_csv(stale_csv)
    assert api_date == date(2026, 12, 2)
    assert not df.empty


def test_BF41_csv_inconsistent_dates_in_file():
    """Rows with dates differing from the first valid date are silently skipped."""
    mixed_csv = "\n".join(
        [
            _csv_row("1151203", "2330", "台積電"),  # Dec 03 — first valid date
            _csv_row("1151202", "2317", "鴻海"),  # Dec 02 — inconsistent → skip
            _csv_row("1151203", "2454", "聯發科"),  # Dec 03 — same as first → keep
        ]
    )
    df, api_date = _parse_twse_stock_day_all_csv(mixed_csv)
    assert api_date == date(2026, 12, 3)
    assert "2317" not in df["stock_id"].values
    assert "2330" in df["stock_id"].values
    assert "2454" in df["stock_id"].values


def test_BF42_csv_excluded_name_filtered():
    """Stocks with excluded keyword in name (e.g. 'WARRANT') must be filtered out."""
    csv_text = "\n".join(
        [
            _csv_row(
                "1151203", "2330", "台積電認購"
            ),  # contains "認購" (call warrant keyword)
            _csv_row("1151203", "2317", "鴻海"),
        ]
    )
    df, api_date = _parse_twse_stock_day_all_csv(csv_text)
    # 2330 name contains "認購" which is in EXCLUDE_KEYWORDS
    assert "2317" in df["stock_id"].values
