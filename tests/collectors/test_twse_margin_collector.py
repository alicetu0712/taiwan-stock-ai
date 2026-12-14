"""Tests for twse_margin_collector.py — TWSE bulk margin/short data."""

from datetime import date
from unittest.mock import MagicMock, patch

from src.collectors.twse_margin_collector import (
    _parse_twse_date,
    _safe_int,
    fetch_twse_margin,
    save_margin,
)

# ── _parse_twse_date ──────────────────────────────────────────────────────────


class TestParseTwseDate:
    def test_valid_8digit(self):
        assert _parse_twse_date("20261211") == date(2026, 12, 11)

    def test_invalid_empty(self):
        assert _parse_twse_date("") is None

    def test_invalid_letters(self):
        assert _parse_twse_date("ABCDEFGH") is None


# ── _safe_int ─────────────────────────────────────────────────────────────────


class TestSafeInt:
    def test_comma_formatted(self):
        assert _safe_int("13,570") == 13570.0

    def test_plain_integer(self):
        assert _safe_int("100") == 100.0

    def test_empty_returns_none(self):
        assert _safe_int("") is None

    def test_non_numeric_returns_none(self):
        assert _safe_int("N/A") is None


# ── fetch_twse_margin ─────────────────────────────────────────────────────────


def _make_margin_row(
    code="2330",
    m_buy="1000",
    m_sell="500",
    m_balance="50000",
    s_buy="200",
    s_sell="100",
    s_balance="1000",
):
    row = [""] * 16
    row[0] = code
    row[1] = "台積電"
    row[2] = m_buy  # 融資買進
    row[3] = m_sell  # 融資賣出
    row[4] = "0"  # 現金償還
    row[5] = "49000"  # 前日餘額
    row[6] = m_balance  # 今日餘額
    row[7] = "5000000"  # 次一限額
    row[8] = s_buy  # 融券買進
    row[9] = s_sell  # 融券賣出
    row[10] = "0"  # 現券償還
    row[11] = "900"  # 前日餘額
    row[12] = s_balance  # 今日餘額
    row[13] = "5000000"
    row[14] = "0"
    row[15] = " "
    return row


def _mock_payload(rows=None, stat="OK", date_str="20261211"):
    return {
        "stat": stat,
        "date": date_str,
        "tables": [
            {
                "title": "彙總",
                "fields": ["項目", "買進"],
                "data": [["融資", "100"]],
            },
            {
                "title": "個股",
                "fields": ["代號", "名稱", "買進"],
                "data": rows or [_make_margin_row()],
            },
        ],
    }


class TestFetchTwseMargin:
    @patch("src.collectors.twse_margin_collector.requests.get")
    def test_ok_returns_records(self, mock_get):
        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: _mock_payload(),
            raise_for_status=lambda: None,
        )
        records, api_date = fetch_twse_margin()
        assert len(records) == 1
        assert records[0]["stock_id"] == "2330"
        assert api_date == date(2026, 12, 11)

    @patch("src.collectors.twse_margin_collector.requests.get")
    def test_margin_balance_parsed(self, mock_get):
        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: _mock_payload(rows=[_make_margin_row(m_balance="50,000")]),
            raise_for_status=lambda: None,
        )
        records, _ = fetch_twse_margin()
        assert records[0]["margin_balance"] == 50000.0

    @patch("src.collectors.twse_margin_collector.requests.get")
    def test_short_balance_parsed(self, mock_get):
        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: _mock_payload(rows=[_make_margin_row(s_balance="1,500")]),
            raise_for_status=lambda: None,
        )
        records, _ = fetch_twse_margin()
        assert records[0]["short_balance"] == 1500.0

    @patch("src.collectors.twse_margin_collector.requests.get")
    def test_stat_not_ok_returns_empty(self, mock_get):
        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: {"stat": "FAIL"},
            raise_for_status=lambda: None,
        )
        records, api_date = fetch_twse_margin()
        assert records == []
        assert api_date is None

    @patch("src.collectors.twse_margin_collector.requests.get")
    def test_short_rows_skipped(self, mock_get):
        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: _mock_payload(rows=[["2330", "台積電"]]),
            raise_for_status=lambda: None,
        )
        records, _ = fetch_twse_margin()
        assert records == []

    @patch("src.collectors.twse_margin_collector.requests.get")
    def test_multiple_stocks(self, mock_get):
        rows = [_make_margin_row(code=str(i)) for i in range(5)]
        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: _mock_payload(rows=rows),
            raise_for_status=lambda: None,
        )
        records, _ = fetch_twse_margin()
        assert len(records) == 5


# ── save_margin ───────────────────────────────────────────────────────────────


class TestSaveMargin:
    def _make_session(self):
        from sqlalchemy import create_engine
        from sqlalchemy import text as sa_text
        from sqlalchemy.orm import sessionmaker

        engine = create_engine("sqlite:///:memory:")
        with engine.connect() as conn:
            conn.execute(sa_text("""
                CREATE TABLE margin_trading (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    stock_id TEXT NOT NULL,
                    date TEXT NOT NULL,
                    margin_balance REAL,
                    margin_buy REAL,
                    margin_sell REAL,
                    short_balance REAL,
                    short_sell REAL,
                    short_buy REAL,
                    UNIQUE(stock_id, date)
                )
            """))
            conn.commit()
        return sessionmaker(bind=engine)()

    def _make_rec(self, code="2330", d=date(2026, 12, 11)):
        return {
            "stock_id": code,
            "date": d,
            "margin_buy": 1000.0,
            "margin_sell": 500.0,
            "margin_balance": 50000.0,
            "short_buy": 200.0,
            "short_sell": 100.0,
            "short_balance": 1000.0,
        }

    def test_new_record_inserted(self):
        session = self._make_session()
        result = save_margin([self._make_rec()], session)
        assert result["upserted"] == 1
        assert result["skipped"] == 0

    def test_duplicate_skipped(self):
        session = self._make_session()
        rec = self._make_rec()
        save_margin([rec], session)
        result = save_margin([rec], session)
        assert result["skipped"] == 1

    def test_null_date_skipped(self):
        session = self._make_session()
        rec = {**self._make_rec(), "date": None}
        result = save_margin([rec], session)
        assert result["skipped"] == 1
        assert result["upserted"] == 0

    def test_null_existing_updated(self):
        session = self._make_session()
        from sqlalchemy import text

        session.execute(
            text(
                "INSERT INTO margin_trading (stock_id, date, margin_balance) VALUES ('2330', '2026-12-11', NULL)"
            )
        )
        session.commit()
        result = save_margin([self._make_rec()], session)
        assert result["upserted"] == 1
