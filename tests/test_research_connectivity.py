"""
tests/test_research_connectivity.py — Research Dashboard Connectivity Tests

Covers (AUTH-78C11-C-FINAL Research Dashboard Recovery):

  R01  _load_v2_signals → SCHEMA_ERROR on OperationalError("no such table")
  R02  _load_v2_signals → SCHEMA_ERROR on ProgrammingError
  R03  _load_v2_signals → CONNECTION_ERROR on OperationalError("connection refused")
  R04  _load_v2_signals → CONNECTION_ERROR on generic exception
  R05  _reset_pg_sequences seq_map includes v2_shadow_signals_id_seq
  R06  _sync_v2_shadow_signals skips when local SQLite table is absent
  R07  _sync_v2_shadow_signals inserts rows from source to destination
  R08  _sync_v2_shadow_signals skips when Neon table is absent
  R09  _sync_v2_shadow_signals updates existing row (no duplicate)
"""

from __future__ import annotations

from datetime import date
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

# ── Helpers ───────────────────────────────────────────────────────────────────


def _make_v2_sqlite():
    """Return in-memory SQLite engine with ResearchBase tables created."""
    from src.research.models import ResearchBase

    engine = create_engine("sqlite:///:memory:")
    ResearchBase.metadata.create_all(engine)
    return engine


def _make_signal(engine, **kwargs):
    """Insert one V2ShadowSignal row; return the row."""
    from src.research.models import V2ShadowSignal

    Session = sessionmaker(bind=engine)
    s = Session()
    defaults = dict(
        trade_date=date(2026, 11, 1),
        stock_id="2330",
        research_version="v2_research_v2",
        is_legacy=False,
        v1_decision_label="DIRECT_ENTRY",
        entry_label="entry_ready",
        entry_price=580.0,
        stop_price=550.0,
        target_price=630.0,
        rr_ratio=1.8,
        vol_ratio=1.5,
    )
    defaults.update(kwargs)
    row = V2ShadowSignal(**defaults)
    s.add(row)
    s.commit()
    s.close()
    return row


# ── R01-R04: _load_v2_signals exception classification ────────────────────────


class TestLoadV2SignalsErrorClassification:
    """Verify that every exception path returns the correct sentinel."""

    @pytest.fixture(autouse=True)
    def _clear_cache(self):
        from dashboard._pages.entry_timing_research import _load_v2_signals

        _load_v2_signals.clear()
        yield
        _load_v2_signals.clear()

    def _mock_session_raises(self, exc):
        """Return a mock get_session() whose query chain raises exc."""
        s = MagicMock()
        s.query.return_value.filter.return_value.order_by.return_value.limit.return_value.all.side_effect = (
            exc
        )
        s.close = MagicMock()
        return s

    def test_R01_no_such_table_returns_schema_error(self):
        """OperationalError('no such table') → _V2_SIGNALS_SCHEMA_ERROR."""
        from sqlalchemy.exc import OperationalError

        from dashboard._pages.entry_timing_research import (
            _V2_SIGNALS_SCHEMA_ERROR,
            _load_v2_signals,
        )

        exc = OperationalError(
            "SELECT", None, Exception("no such table: v2_shadow_signals")
        )
        with patch(
            "src.database.get_session", return_value=self._mock_session_raises(exc)
        ):
            result = _load_v2_signals("v2_research_v2")

        assert result == [_V2_SIGNALS_SCHEMA_ERROR]

    def test_R02_programming_error_returns_schema_error(self):
        """ProgrammingError → _V2_SIGNALS_SCHEMA_ERROR."""
        from sqlalchemy.exc import ProgrammingError

        from dashboard._pages.entry_timing_research import (
            _V2_SIGNALS_SCHEMA_ERROR,
            _load_v2_signals,
        )

        exc = ProgrammingError("SELECT", None, Exception("relation does not exist"))
        with patch(
            "src.database.get_session", return_value=self._mock_session_raises(exc)
        ):
            result = _load_v2_signals("v2_research_v2")

        assert result == [_V2_SIGNALS_SCHEMA_ERROR]

    def test_R03_connection_refused_returns_connection_error(self):
        """OperationalError('connection refused') → _V2_SIGNALS_CONNECTION_ERROR."""
        from sqlalchemy.exc import OperationalError

        from dashboard._pages.entry_timing_research import (
            _V2_SIGNALS_CONNECTION_ERROR,
            _load_v2_signals,
        )

        exc = OperationalError("SELECT", None, Exception("connection refused"))
        with patch(
            "src.database.get_session", return_value=self._mock_session_raises(exc)
        ):
            result = _load_v2_signals("v2_research_v2")

        assert result == [_V2_SIGNALS_CONNECTION_ERROR]

    def test_R04_generic_exception_returns_connection_error(self):
        """Unexpected exception (not OperationalError/ProgrammingError) → CONNECTION_ERROR."""
        from dashboard._pages.entry_timing_research import (
            _V2_SIGNALS_CONNECTION_ERROR,
            _load_v2_signals,
        )

        exc = RuntimeError("unexpected internal error")
        with patch(
            "src.database.get_session", return_value=self._mock_session_raises(exc)
        ):
            result = _load_v2_signals("v2_research_v2")

        assert result == [_V2_SIGNALS_CONNECTION_ERROR]

    def test_R04b_log_message_includes_exception_type(self, caplog):
        """Warning log includes the exception type name, not just the message."""
        import logging

        from sqlalchemy.exc import OperationalError

        from dashboard._pages.entry_timing_research import _load_v2_signals

        exc = OperationalError("SELECT", None, Exception("connection timed out"))
        with patch(
            "src.database.get_session", return_value=self._mock_session_raises(exc)
        ):
            with caplog.at_level(logging.WARNING):
                _load_v2_signals("v2_research_v3_unique")

        assert any("OperationalError" in r.message for r in caplog.records)


# ── R05: _reset_pg_sequences includes v2_shadow_signals ───────────────────────


class TestSequenceMapCoverage:

    def test_R05_v2_shadow_signals_seq_in_reset_map(self):
        """_reset_pg_sequences seq_map covers v2_shadow_signals_id_seq."""
        import inspect as ins

        from scripts.sync_to_neon import _reset_pg_sequences

        src = ins.getsource(_reset_pg_sequences)
        assert "v2_shadow_signals_id_seq" in src


# ── R06-R09: _sync_v2_shadow_signals behavior ─────────────────────────────────


class TestSyncV2ShadowSignals:

    def test_R06_skips_when_local_table_absent(self, caplog):
        """_sync_v2_shadow_signals skips and logs when local SQLite lacks the table."""
        import logging

        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker

        from scripts.sync_to_neon import _sync_v2_shadow_signals
        from src.database import Base

        # local engine has no v2_shadow_signals (only production Base tables)
        local_engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(local_engine)

        dst_engine = _make_v2_sqlite()

        LocalS = sessionmaker(bind=local_engine)
        DstS = sessionmaker(bind=dst_engine)
        local_s = LocalS()
        dst_s = DstS()

        try:
            with caplog.at_level(logging.INFO):
                result = _sync_v2_shadow_signals(
                    local_s, dst_s, local_engine, dst_engine, days=90
                )
        finally:
            local_s.close()
            dst_s.close()

        assert result == 0
        assert any("本機無此表" in r.message for r in caplog.records)

    def test_R07_inserts_rows_to_destination(self):
        """_sync_v2_shadow_signals inserts new rows from local to Neon-equivalent."""
        from sqlalchemy.orm import sessionmaker

        from scripts.sync_to_neon import _sync_v2_shadow_signals
        from src.research.models import V2ShadowSignal

        local_engine = _make_v2_sqlite()
        dst_engine = _make_v2_sqlite()

        _make_signal(local_engine, trade_date=date(2026, 11, 1), stock_id="2330")
        _make_signal(local_engine, trade_date=date(2026, 11, 2), stock_id="2317")

        LocalS = sessionmaker(bind=local_engine)
        DstS = sessionmaker(bind=dst_engine)
        local_s = LocalS()
        dst_s = DstS()

        try:
            result = _sync_v2_shadow_signals(
                local_s, dst_s, local_engine, dst_engine, days=90
            )
        finally:
            local_s.close()
            dst_s.close()

        assert result == 2

        verify_s = DstS()
        count = verify_s.query(V2ShadowSignal).count()
        verify_s.close()
        assert count == 2

    def test_R08_skips_when_neon_table_absent(self, caplog):
        """_sync_v2_shadow_signals skips when destination lacks v2_shadow_signals."""
        import logging

        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker

        from scripts.sync_to_neon import _sync_v2_shadow_signals
        from src.database import Base

        local_engine = _make_v2_sqlite()
        _make_signal(local_engine, trade_date=date(2026, 11, 1), stock_id="2330")

        # neon engine has only production tables — no v2_shadow_signals
        neon_engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(neon_engine)

        LocalS = sessionmaker(bind=local_engine)
        NeonS = sessionmaker(bind=neon_engine)
        local_s = LocalS()
        neon_s = NeonS()

        try:
            with caplog.at_level(logging.WARNING):
                result = _sync_v2_shadow_signals(
                    local_s, neon_s, local_engine, neon_engine, days=90
                )
        finally:
            local_s.close()
            neon_s.close()

        assert result == 0
        assert any("Neon 無此表" in r.message for r in caplog.records)

    def test_R09_second_sync_does_not_duplicate(self):
        """Running _sync_v2_shadow_signals twice produces exactly 1 row in destination."""
        from sqlalchemy.orm import sessionmaker

        from scripts.sync_to_neon import _sync_v2_shadow_signals
        from src.research.models import V2ShadowSignal

        local_engine = _make_v2_sqlite()
        dst_engine = _make_v2_sqlite()

        _make_signal(local_engine, trade_date=date(2026, 11, 1), stock_id="2330")

        LocalS = sessionmaker(bind=local_engine)
        DstS = sessionmaker(bind=dst_engine)

        for _ in range(2):
            local_s = LocalS()
            dst_s = DstS()
            try:
                _sync_v2_shadow_signals(
                    local_s, dst_s, local_engine, dst_engine, days=90
                )
            finally:
                local_s.close()
                dst_s.close()

        verify_s = DstS()
        count = verify_s.query(V2ShadowSignal).count()
        verify_s.close()
        assert count == 1
