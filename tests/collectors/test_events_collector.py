"""Tests for events_collector.py — TWSE announcements collector."""

from datetime import date, datetime, timezone
from unittest.mock import MagicMock, patch

from src.collectors.events_collector import (
    _classify_event_type,
    _parse_twse_datetime,
    fetch_twse_announcements,
    save_events,
)

# ── Event type classification ─────────────────────────────────────────────────


class TestClassifyEventType:
    def test_dividend_keyword(self):
        assert _classify_event_type("發放現金股利公告") == "dividend"

    def test_配息_keyword(self):
        assert _classify_event_type("Q4配息 1.5元") == "dividend"

    def test_buyback_keyword(self):
        assert _classify_event_type("通過庫藏股買回決議") == "buyback"

    def test_merger_keyword(self):
        assert _classify_event_type("重大合併案公告") == "merger"

    def test_financial_report_keyword(self):
        assert _classify_event_type("發布財務報告") == "financial_report"

    def test_shareholder_meeting(self):
        assert _classify_event_type("股東會召集通知") == "shareholder_meeting"

    def test_unknown_falls_back(self):
        assert _classify_event_type("其他重要事項說明") == "announcement"

    def test_empty_string(self):
        assert _classify_event_type("") == "announcement"


# ── Date parsing ──────────────────────────────────────────────────────────────


class TestParseTwseDateTime:
    def test_roc_date_no_time(self):
        dt = _parse_twse_datetime("115/12/14")
        assert dt is not None
        assert dt.year == 2026
        assert dt.month == 12
        assert dt.day == 14

    def test_roc_date_with_time(self):
        dt = _parse_twse_datetime("115/12/14", "09:30:00")
        assert dt.hour == 9
        assert dt.minute == 30

    def test_gregorian_8digit(self):
        dt = _parse_twse_datetime("20261214")
        assert dt is not None
        assert dt.year == 2026

    def test_invalid_returns_none(self):
        assert _parse_twse_datetime("invalid") is None

    def test_empty_returns_none(self):
        assert _parse_twse_datetime("") is None

    def test_timezone_is_utc(self):
        dt = _parse_twse_datetime("115/12/14")
        assert dt.tzinfo == timezone.utc

    def test_roc_compact_7digit(self):
        # API returns '1151213' (7 digits: ROC 115, month 12, day 13)
        dt = _parse_twse_datetime("1151213")
        assert dt is not None
        assert dt.year == 2026
        assert dt.month == 12
        assert dt.day == 13

    def test_hhmmss_compact_time(self):
        # API returns time as '214018' (no colons)
        dt = _parse_twse_datetime("115/12/13", "214018")
        assert dt is not None
        assert dt.hour == 21
        assert dt.minute == 40
        assert dt.second == 18

    def test_roc_compact_with_hhmmss_time(self):
        dt = _parse_twse_datetime("1151213", "214018")
        assert dt is not None
        assert dt.year == 2026
        assert dt.month == 12
        assert dt.day == 13
        assert dt.hour == 21


# ── fetch_twse_announcements ──────────────────────────────────────────────────


class TestFetchTwseAnnouncements:
    def _make_row(
        self, code="2330", subject="發放現金股利", serial="12345", pub_date="115/12/14"
    ):
        return {
            "公司代號": code,
            "主旨": subject,
            "序號": serial,
            "發言日期": pub_date,
            "發言時間": "09:00:00",
        }

    @patch("src.collectors.events_collector.requests.get")
    def test_basic_fetch_returns_records(self, mock_get):
        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: [self._make_row()],
            raise_for_status=lambda: None,
        )
        results = fetch_twse_announcements()
        assert len(results) == 1
        assert results[0]["stock_id"] == "2330"
        assert results[0]["source"] == "TWSE"

    @patch("src.collectors.events_collector.requests.get")
    def test_event_type_classified(self, mock_get):
        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: [self._make_row(subject="發放現金股利")],
            raise_for_status=lambda: None,
        )
        results = fetch_twse_announcements()
        assert results[0]["event_type"] == "dividend"

    @patch("src.collectors.events_collector.requests.get")
    def test_empty_response_returns_empty_list(self, mock_get):
        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: [],
            raise_for_status=lambda: None,
        )
        results = fetch_twse_announcements()
        assert results == []

    @patch("src.collectors.events_collector.requests.get")
    def test_non_list_response_returns_empty(self, mock_get):
        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: {"error": "not a list"},
            raise_for_status=lambda: None,
        )
        results = fetch_twse_announcements()
        assert results == []

    @patch("src.collectors.events_collector.requests.get")
    def test_missing_stock_id_skipped(self, mock_get):
        row = {"主旨": "公告內容", "序號": "999"}
        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: [row],
            raise_for_status=lambda: None,
        )
        results = fetch_twse_announcements()
        assert results == []

    @patch("src.collectors.events_collector.requests.get")
    def test_missing_title_skipped(self, mock_get):
        row = {"公司代號": "2330", "序號": "999"}
        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: [row],
            raise_for_status=lambda: None,
        )
        results = fetch_twse_announcements()
        assert results == []

    @patch("src.collectors.events_collector.requests.get")
    def test_source_quality_is_official(self, mock_get):
        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: [self._make_row()],
            raise_for_status=lambda: None,
        )
        results = fetch_twse_announcements()
        assert results[0]["source_quality"] == "official"

    @patch("src.collectors.events_collector.requests.get")
    def test_event_id_fallback_hash_when_no_serial(self, mock_get):
        row = {"公司代號": "2330", "主旨": "某公告內容"}
        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: [row],
            raise_for_status=lambda: None,
        )
        results = fetch_twse_announcements()
        assert results[0]["event_id"]  # should have some non-empty ID

    @patch("src.collectors.events_collector.requests.get")
    def test_title_field_with_trailing_space(self, mock_get):
        # API actually returns "主旨 " (with trailing space) as the key
        row = {
            "公司代號": "2330",
            "主旨 ": "重大訊息公告",
            "序號": "999",
            "發言日期": "1151213",
            "發言時間": "214018",
        }
        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: [row],
            raise_for_status=lambda: None,
        )
        results = fetch_twse_announcements()
        assert len(results) == 1
        assert results[0]["title"] == "重大訊息公告"

    @patch("src.collectors.events_collector.requests.get")
    def test_compact_roc_date_parsed_in_full_row(self, mock_get):
        row = {
            "公司代號": "2330",
            "主旨 ": "公告",
            "序號": "111",
            "發言日期": "1151213",
            "發言時間": "214018",
        }
        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: [row],
            raise_for_status=lambda: None,
        )
        results = fetch_twse_announcements()
        assert results[0]["published_at"] is not None
        assert results[0]["published_at"].year == 2026


# ── save_events ───────────────────────────────────────────────────────────────


class TestSaveEvents:
    def _make_session_with_stock(self):
        """In-memory session with stocks + company_events tables."""
        from sqlalchemy import create_engine
        from sqlalchemy import text as sa_text
        from sqlalchemy.orm import sessionmaker

        from src.database import Base

        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        with engine.connect() as conn:
            conn.execute(
                sa_text(
                    "INSERT INTO stocks (stock_id, name, market, is_excluded)"
                    " VALUES ('2330', '台積電', 'TWSE', 0)"
                )
            )
            conn.commit()
        Session = sessionmaker(bind=engine)
        return Session()

    def _make_event(self, stock_id="2330", event_id="ev001"):
        return {
            "stock_id": stock_id,
            "event_id": event_id,
            "event_type": "dividend",
            "title": "發放現金股利",
            "source": "TWSE",
            "source_quality": "official",
            "published_at": datetime(2026, 12, 14, 9, 0, 0, tzinfo=timezone.utc),
            "effective_date": date(2026, 12, 14),
            "fetched_at": datetime.now(timezone.utc),
        }

    def test_insert_new_event(self):
        session = self._make_session_with_stock()
        events = [self._make_event()]
        inserted = save_events(events, session)
        assert inserted == 1

    def test_duplicate_not_inserted(self):
        session = self._make_session_with_stock()
        events = [self._make_event()]
        save_events(events, session)
        inserted2 = save_events(events, session)
        assert inserted2 == 0

    def test_different_event_id_inserted(self):
        session = self._make_session_with_stock()
        save_events([self._make_event(event_id="ev001")], session)
        inserted = save_events([self._make_event(event_id="ev002")], session)
        assert inserted == 1

    def test_empty_events_returns_zero(self):
        session = self._make_session_with_stock()
        inserted = save_events([], session)
        assert inserted == 0
