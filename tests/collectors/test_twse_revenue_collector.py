"""Tests for twse_revenue_collector.py — bulk TWSE monthly revenue."""

from unittest.mock import MagicMock, patch

import pytest

from src.collectors.twse_revenue_collector import (
    _parse_roc_yearmonth,
    _safe_float,
    fetch_twse_revenue,
    save_revenue,
)

# ── _parse_roc_yearmonth ──────────────────────────────────────────────────────


class TestParseRocYearmonth:
    def test_5digit_nov2026(self):
        assert _parse_roc_yearmonth("11511") == (2026, 11)

    def test_5digit_jan2026(self):
        assert _parse_roc_yearmonth("11501") == (2026, 1)

    def test_5digit_dec2025(self):
        assert _parse_roc_yearmonth("11412") == (2025, 12)

    def test_invalid_empty(self):
        assert _parse_roc_yearmonth("") is None

    def test_invalid_short(self):
        assert _parse_roc_yearmonth("115") is None

    def test_whitespace_stripped(self):
        assert _parse_roc_yearmonth("  11511  ") == (2026, 11)


# ── _safe_float ───────────────────────────────────────────────────────────────


class TestSafeFloat:
    def test_integer_string(self):
        assert _safe_float("1000", divisor=1000.0) == pytest.approx(1.0)

    def test_comma_formatted(self):
        assert _safe_float("13,955,298", divisor=1000.0) == pytest.approx(13955.298)

    def test_negative(self):
        assert _safe_float("-5.0") == pytest.approx(-5.0)

    def test_empty_returns_none(self):
        assert _safe_float("") is None

    def test_non_numeric_returns_none(self):
        assert _safe_float("N/A") is None

    def test_zero(self):
        assert _safe_float("0", divisor=1000.0) == pytest.approx(0.0)


# ── fetch_twse_revenue ────────────────────────────────────────────────────────


def _mock_twse_row(code="1101", yearmonth="11511", rev="13955298", yoy="6.35"):
    return {
        "公司代號": code,
        "公司名稱": "測試公司",
        "資料年月": yearmonth,
        "營業收入-當月營收": rev,
        "營業收入-去年同月增減(%)": yoy,
        "備註": "-",
    }


class TestFetchTwseRevenue:
    @patch("src.collectors.twse_revenue_collector.requests.get")
    def test_ok_response_returns_records(self, mock_get):
        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: [_mock_twse_row()],
            raise_for_status=lambda: None,
        )
        result = fetch_twse_revenue()
        assert len(result) == 1
        assert result[0]["stock_id"] == "1101"
        assert result[0]["year"] == 2026
        assert result[0]["month"] == 11

    @patch("src.collectors.twse_revenue_collector.requests.get")
    def test_revenue_converted_to_millions(self, mock_get):
        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: [_mock_twse_row(rev="1000000")],
            raise_for_status=lambda: None,
        )
        result = fetch_twse_revenue()
        assert result[0]["revenue"] == pytest.approx(1000.0)

    @patch("src.collectors.twse_revenue_collector.requests.get")
    def test_yoy_parsed_as_pct(self, mock_get):
        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: [_mock_twse_row(yoy="12.5")],
            raise_for_status=lambda: None,
        )
        result = fetch_twse_revenue()
        assert result[0]["yoy_growth"] == pytest.approx(12.5)

    @patch("src.collectors.twse_revenue_collector.requests.get")
    def test_empty_stock_id_skipped(self, mock_get):
        row = _mock_twse_row(code="")
        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: [row],
            raise_for_status=lambda: None,
        )
        result = fetch_twse_revenue()
        assert result == []

    @patch("src.collectors.twse_revenue_collector.requests.get")
    def test_bad_yearmonth_skipped(self, mock_get):
        row = _mock_twse_row(yearmonth="BAD")
        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: [row],
            raise_for_status=lambda: None,
        )
        result = fetch_twse_revenue()
        assert result == []

    @patch("src.collectors.twse_revenue_collector.requests.get")
    def test_non_list_response_returns_empty(self, mock_get):
        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: {"error": "not a list"},
            raise_for_status=lambda: None,
        )
        result = fetch_twse_revenue()
        assert result == []

    @patch("src.collectors.twse_revenue_collector.requests.get")
    def test_missing_yoy_handled(self, mock_get):
        row = {**_mock_twse_row(), "營業收入-去年同月增減(%)": ""}
        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: [row],
            raise_for_status=lambda: None,
        )
        result = fetch_twse_revenue()
        assert len(result) == 1
        assert result[0]["yoy_growth"] is None


# ── save_revenue ──────────────────────────────────────────────────────────────


class TestSaveRevenue:
    def _make_session(self):
        from sqlalchemy import create_engine
        from sqlalchemy import text as sa_text
        from sqlalchemy.orm import sessionmaker

        engine = create_engine("sqlite:///:memory:")
        with engine.connect() as conn:
            conn.execute(sa_text("""
                CREATE TABLE stocks (
                    stock_id TEXT PRIMARY KEY,
                    is_excluded INTEGER
                )
            """))
            conn.execute(sa_text("""
                CREATE TABLE monthly_revenue (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    stock_id TEXT NOT NULL,
                    year INTEGER NOT NULL,
                    month INTEGER NOT NULL,
                    revenue REAL,
                    yoy_growth REAL,
                    UNIQUE(stock_id, year, month)
                )
            """))
            conn.execute(sa_text("INSERT INTO stocks VALUES ('1101', 0)"))
            conn.commit()
        return sessionmaker(bind=engine)()

    def test_new_record_inserted(self):
        session = self._make_session()
        rec = [
            {
                "stock_id": "1101",
                "year": 2026,
                "month": 11,
                "revenue": 13955.3,
                "yoy_growth": 6.35,
            }
        ]
        result = save_revenue(rec, session)
        assert result["upserted"] == 1
        assert result["skipped"] == 0

    def test_duplicate_skipped(self):
        session = self._make_session()
        rec = [
            {
                "stock_id": "1101",
                "year": 2026,
                "month": 11,
                "revenue": 100.0,
                "yoy_growth": 5.0,
            }
        ]
        save_revenue(rec, session)
        result = save_revenue(rec, session)
        assert result["skipped"] == 1
        assert result["upserted"] == 0

    def test_null_revenue_not_overwrite_valid(self):
        session = self._make_session()
        rec_valid = [
            {
                "stock_id": "1101",
                "year": 2026,
                "month": 11,
                "revenue": 100.0,
                "yoy_growth": 5.0,
            }
        ]
        save_revenue(rec_valid, session)
        # Try to overwrite with None revenue
        rec_null = [
            {
                "stock_id": "1101",
                "year": 2026,
                "month": 11,
                "revenue": None,
                "yoy_growth": None,
            }
        ]
        result = save_revenue(rec_null, session)
        assert result["skipped"] == 1  # should skip, not overwrite

    def test_null_existing_updated_when_new_has_value(self):
        session = self._make_session()
        from sqlalchemy import text

        session.execute(
            text(
                "INSERT INTO monthly_revenue (stock_id, year, month, revenue, yoy_growth) VALUES ('1101', 2026, 11, NULL, NULL)"
            )
        )
        session.commit()
        rec = [
            {
                "stock_id": "1101",
                "year": 2026,
                "month": 11,
                "revenue": 150.0,
                "yoy_growth": 8.0,
            }
        ]
        result = save_revenue(rec, session)
        assert result["upserted"] == 1
