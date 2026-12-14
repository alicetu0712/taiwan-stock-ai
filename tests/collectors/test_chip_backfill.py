"""Tests for chip_backfill.py — missing date detection and dry-run."""

from datetime import date
from unittest.mock import MagicMock, patch

# ── _get_missing_dates ────────────────────────────────────────────────────────


class TestGetMissingDates:
    def _make_session(self, existing_dates=None):
        """Mock session that returns existing dates from institutional_data."""
        from unittest.mock import MagicMock

        session = MagicMock()
        rows = [(d.isoformat(),) for d in (existing_dates or [])]
        session.execute.return_value = iter(rows)
        return session

    def test_no_existing_returns_all_weekdays(self):
        from src.collectors.chip_backfill import _get_missing_dates

        session = self._make_session()
        # Mon-Fri of a single week
        start = date(2026, 12, 7)  # Monday
        end = date(2026, 12, 11)  # Friday
        missing = _get_missing_dates(session, start, end)
        assert len(missing) == 5
        for d in missing:
            assert d.weekday() < 5

    def test_weekends_excluded(self):
        from src.collectors.chip_backfill import _get_missing_dates

        session = self._make_session()
        start = date(2026, 12, 12)  # Saturday
        end = date(2026, 12, 13)  # Sunday
        missing = _get_missing_dates(session, start, end)
        assert len(missing) == 0

    def test_existing_dates_excluded(self):
        from src.collectors.chip_backfill import _get_missing_dates

        existing = [date(2026, 12, 8), date(2026, 12, 9)]
        session = self._make_session(existing)
        start = date(2026, 12, 7)
        end = date(2026, 12, 11)
        missing = _get_missing_dates(session, start, end)
        assert date(2026, 12, 8) not in missing
        assert date(2026, 12, 9) not in missing
        assert date(2026, 12, 7) in missing

    def test_all_existing_returns_empty(self):
        from src.collectors.chip_backfill import _get_missing_dates

        existing = [
            date(2026, 12, 7),
            date(2026, 12, 8),
            date(2026, 12, 9),
            date(2026, 12, 10),
            date(2026, 12, 11),
        ]
        session = self._make_session(existing)
        start = date(2026, 12, 7)
        end = date(2026, 12, 11)
        missing = _get_missing_dates(session, start, end)
        assert missing == []


# ── run_backfill dry_run ──────────────────────────────────────────────────────


class TestRunBackfillDryRun:
    def _make_session(self, existing_dates=None):
        from unittest.mock import MagicMock

        session = MagicMock()
        rows = [(d.isoformat(),) for d in (existing_dates or [])]
        session.execute.return_value = iter(rows)
        return session

    def test_dry_run_returns_missing_dates_no_writes(self):
        from src.collectors.chip_backfill import run_backfill

        session = self._make_session()
        result = run_backfill(
            session,
            start=date(2026, 12, 7),
            end=date(2026, 12, 11),
            dry_run=True,
        )
        assert result["dry_run"] is True
        assert result["attempted"] == 0
        assert result["saved"] == 0
        assert len(result["missing_dates"]) == 5

    def test_dry_run_no_session_writes(self):
        from src.collectors.chip_backfill import run_backfill

        session = MagicMock()
        session.execute.return_value = iter([])
        run_backfill(
            session,
            start=date(2026, 12, 7),
            end=date(2026, 12, 7),
            dry_run=True,
        )
        session.add.assert_not_called()
        session.commit.assert_not_called()

    def test_all_existing_dry_run_returns_empty_missing(self):
        from src.collectors.chip_backfill import run_backfill

        existing = [date(2026, 12, 7)]
        session = self._make_session(existing)
        result = run_backfill(
            session,
            start=date(2026, 12, 7),
            end=date(2026, 12, 7),
            dry_run=True,
        )
        assert result["missing_dates"] == []

    def test_dry_run_no_token_still_reports_dates(self):
        from src.collectors.chip_backfill import run_backfill

        session = self._make_session()
        with patch("src.collectors.chip_backfill._fetch_via_finmind") as mock_fetch:
            result = run_backfill(
                session,
                start=date(2026, 12, 7),
                end=date(2026, 12, 7),
                dry_run=True,
            )
        mock_fetch.assert_not_called()
        assert result["dry_run"] is True

    def test_no_finmind_token_skipped(self):
        from src.collectors.chip_backfill import run_backfill

        session = self._make_session()
        with patch("src.collectors.chip_backfill._fetch_via_finmind") as mock_fetch:
            mock_fetch.return_value = (0, "SKIP_NO_TOKEN")
            result = run_backfill(
                session,
                start=date(2026, 12, 7),
                end=date(2026, 12, 7),
                dry_run=False,
            )
        assert result["skipped"] == 1
        assert result["saved"] == 0
