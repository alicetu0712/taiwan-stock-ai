"""
tests/test_p0_datetime_crash.py — P0-2 regression: settings tab datetime crash

Root cause: SQLite (and some SQLAlchemy configurations) return datetime.datetime
for Date columns.  dashboard/_pages/data_health.py originally subtracted
datetime.date from datetime.datetime, raising:
  TypeError: unsupported operand type(s) for -: 'datetime.date' and 'datetime.datetime'

These tests confirm that _to_date(), _staleness(), and _trading_days_since()
all handle datetime.datetime, str, None, and datetime.date correctly without
raising exceptions.
"""

from datetime import date, datetime, timedelta

from dashboard._pages.data_health import _staleness, _to_date, _trading_days_since


class TestToDate:
    def test_none_returns_none(self):
        assert _to_date(None) is None

    def test_date_passthrough(self):
        d = date(2026, 11, 14)
        assert _to_date(d) == d

    def test_datetime_extracts_date(self):
        dt = datetime(2026, 11, 14, 10, 30, 0)
        assert _to_date(dt) == date(2026, 11, 14)

    def test_datetime_with_microseconds(self):
        dt = datetime(2026, 12, 15, 0, 0, 0, 123456)
        assert _to_date(dt) == date(2026, 12, 15)

    def test_iso_string(self):
        assert _to_date("2026-11-14") == date(2026, 11, 14)

    def test_iso_string_with_time(self):
        assert _to_date("2026-11-14T10:30:00") == date(2026, 11, 14)

    def test_invalid_string_returns_none(self):
        assert _to_date("not-a-date") is None

    def test_duck_typed_date_method(self):
        class FakeDatetime:
            def date(self):
                return date(2026, 11, 14)

        assert _to_date(FakeDatetime()) == date(2026, 11, 14)


class TestStaleness:
    def test_none_returns_no_data(self):
        days, color, label = _staleness(None)
        assert days is None
        assert label == "無資料"

    def test_date_today(self):
        days, _, label = _staleness(date.today())
        assert days == 0
        assert label == "今日"

    def test_datetime_today_does_not_raise(self):
        # Core regression: datetime should not cause TypeError
        dt = datetime.combine(date.today(), datetime.min.time())
        days, _, label = _staleness(dt)
        assert days == 0
        assert label == "今日"

    def test_datetime_3_days_ago(self):
        three_ago = datetime.combine(
            date.today() - timedelta(days=3), datetime.min.time()
        )
        days, _, _ = _staleness(three_ago)
        assert days == 3

    def test_date_7_days_ago_yellow(self):
        _, color, label = _staleness(date.today() - timedelta(days=7))
        assert "天前" in label
        assert color != "#e74c3c"  # not red at exactly 7

    def test_date_8_days_ago_red(self):
        _, color, label = _staleness(date.today() - timedelta(days=8))
        assert "⚠️" in label
        assert color == "#e74c3c"


class TestTradingDaysSince:
    def test_today_returns_zero(self):
        assert _trading_days_since(date.today()) == 0

    def test_none_returns_zero(self):
        assert _trading_days_since(None) == 0

    def test_datetime_does_not_raise(self):
        dt = datetime.combine(date.today() - timedelta(days=7), datetime.min.time())
        result = _trading_days_since(dt)
        assert isinstance(result, int)
        assert result >= 0

    def test_last_friday(self):
        # Find the most recent Monday for a stable test
        today = date.today()
        days_since_monday = today.weekday()
        last_monday = today - timedelta(days=days_since_monday)
        result = _trading_days_since(last_monday)
        # At minimum 0 trading days (if today is Monday), at most 5
        assert 0 <= result <= 5

    def test_string_date_does_not_raise(self):
        d_str = str(date.today() - timedelta(days=5))
        result = _trading_days_since(d_str)
        assert isinstance(result, int)
