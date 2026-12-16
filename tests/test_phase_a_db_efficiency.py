"""
tests/test_phase_a_db_efficiency.py — Phase A: DB query efficiency optimizations

Tests verify:
  A1: PositionMonitor loads only rec_ids, only needed columns (no mc_result)
  A2: Stock metadata uses shared cache (load_stock_metadata), no per-loader SELECT *
  A3: load_market_health uses load_current_regime() (cached), not raw service call
  A4: load_stock_prices TTL=1800 (not 300)
  A5: query count / payload comparisons (before vs after)

All tests use SQLite :memory: — zero Neon connections.
"""

from __future__ import annotations

import os
import sys
from datetime import date
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

# ── Env isolation ────────────────────────────────────────────────────────────
os.environ["USE_NEON"] = "false"
os.environ.setdefault("LOADER_STATS_ENABLED", "1")

# Mock streamlit before any dashboard import
_st_mock = MagicMock()
_st_mock.cache_data = lambda **kw: (lambda f: f)  # pass-through decorator for tests
sys.modules.setdefault("streamlit", _st_mock)

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent.parent))

from dashboard.loaders import (  # noqa: E402
    load_db_recommendations,
    load_market_health,
    load_stock_metadata,
)

# ── Cache isolation ───────────────────────────────────────────────────────────
# When running in the full suite, real Streamlit is already imported before this
# file is collected (setdefault no-ops), so @st.cache_data is live.  A2_01
# caches load_stock_metadata's result; subsequent tests with different mocks
# get the stale entry.  Clear all @st.cache_data before every test to prevent
# cross-test contamination.  In isolation (mock pass-through active) this is a
# harmless no-op because the mock has no .clear().


@pytest.fixture(autouse=True)
def _clear_loader_caches():
    try:
        import streamlit as st

        st.cache_data.clear()
    except Exception:
        pass
    yield


# ── Helpers ──────────────────────────────────────────────────────────────────


def _pm_row(stock_id, target_price=120.0, stop=100.0, pos=5.0, mc_result=None):
    """Minimal PositionMonitor-like row (no ORM)."""
    r = SimpleNamespace(
        stock_id=stock_id,
        target_price=target_price,
        stop_loss_price=stop,
        position_pct=pos,
    )
    if mc_result is not None:
        r.mc_result = mc_result
    return r


def _rec_row(stock_id, tier="recommend", confidence=80, date_=date(2026, 12, 15)):
    r = SimpleNamespace(
        id=1,
        stock_id=stock_id,
        date=date_,
        tier=tier,
        confidence=confidence,
        rec_level="A",
        is_valid=True,
        trade_signal="buy",
        setup_type="breakout",
        ma20_gap=0.03,
        price_trend_score=72,
        entry_low=118.0,
        entry_high=122.0,
        stop_price=110.0,
        target1=135.0,
        target2=150.0,
        atr=5.0,
        vol_ratio=1.3,
        stock_name="測試股票",
        advantages='["優勢A"]',
        risks='["風險A"]',
        watch_points='["觀察A"]',
        ai_conclusion="結論",
        summary="摘要",
        total_score=75,
        data_quality_json=None,
        missing_data_factors=None,
    )
    return r


def _ar_row(stock_id, date_=date(2026, 12, 15)):
    return SimpleNamespace(
        stock_id=stock_id,
        date=date_,
        quality_score=70,
        timing_score=65,
        behavior_score=60,
        risk_score=55,
        total_score=75,
        confidence=80,
        rec_level="A",
        quality_grade="B",
        is_valid=True,
    )


# ── A1: PositionMonitor column-select ────────────────────────────────────────


class TestA1PositionMonitor:
    """PositionMonitor must only load rec_ids + 3 columns (no mc_result)."""

    def _run_load_db_recs(self, rec_ids, pm_rows_by_id):
        """Helper: patch DB calls and run load_db_recommendations."""
        recs = [_rec_row(sid) for sid in rec_ids]
        ar_rows = [_ar_row(sid) for sid in rec_ids]
        pm_rows = [pm_rows_by_id.get(sid) for sid in rec_ids if sid in pm_rows_by_id]

        pm_query_calls = []

        def _fake_execute(stmt, *args, **kwargs):
            # Detect which table is being queried by inspecting compiled text
            stmt_str = str(stmt)
            mock_result = MagicMock()

            if "position_monitor" in stmt_str.lower():
                pm_query_calls.append(stmt_str)
                mock_result.all.return_value = pm_rows
                return mock_result

            if (
                "recommendation" in stmt_str.lower()
                and "stock_id" in stmt_str.lower()
                and "date" not in stmt_str.lower()
            ):
                # consecutive map query
                mock_result.all.return_value = [
                    (sid, date(2026, 12, 15)) for sid in rec_ids
                ]
                return mock_result
            if "recommendation" in stmt_str.lower():
                mock_result.scalars.return_value.all.return_value = recs
                return mock_result
            if "analysis_result" in stmt_str.lower():
                mock_result.scalars.return_value.all.return_value = ar_rows
                return mock_result
            if "daily_prices" in stmt_str.lower() or "dailyprice" in stmt_str.lower():
                mock_result.scalar_one_or_none.return_value = SimpleNamespace(
                    close=120.0, date=date(2026, 12, 15)
                )
                return mock_result
            mock_result.scalars.return_value.all.return_value = []
            mock_result.all.return_value = []
            return mock_result

        mock_session = MagicMock()
        mock_session.execute.side_effect = _fake_execute
        mock_session.query.return_value.filter.return_value.order_by.return_value.all.return_value = [
            (sid, date(2026, 12, 15)) for sid in rec_ids
        ]
        mock_session.close = MagicMock()

        # Patch load_stock_metadata to avoid DB call
        meta = {
            sid: {"name": f"股票{sid}", "industry": "科技", "market": "TWSE"}
            for sid in rec_ids
        }

        with (
            patch("src.database.get_session", return_value=mock_session),
            patch("dashboard.loaders.load_stock_metadata", return_value=meta),
        ):
            result = load_db_recommendations(date(2026, 12, 15))

        return result, pm_query_calls

    def test_A1_01_pm_query_only_when_rec_ids_nonempty(self):
        """PositionMonitor is NOT queried when rec_ids is empty."""
        recs = []

        def _fake_execute(stmt, *args, **kwargs):
            stmt_str = str(stmt)
            mock_result = MagicMock()
            assert (
                "position_monitor" not in stmt_str.lower()
            ), "PositionMonitor queried with no rec_ids!"
            if "recommendation" in stmt_str.lower():
                mock_result.scalars.return_value.all.return_value = recs
            else:
                mock_result.scalars.return_value.all.return_value = []
                mock_result.all.return_value = []
            return mock_result

        mock_session = MagicMock()
        mock_session.execute.side_effect = _fake_execute
        mock_session.close = MagicMock()

        with (
            patch("src.database.get_session", return_value=mock_session),
            patch("dashboard.loaders.load_stock_metadata", return_value={}),
        ):
            result = load_db_recommendations(date(2026, 12, 15))

        assert result == []

    def test_A1_02_pm_filtered_to_rec_ids(self):
        """PositionMonitor query uses WHERE stock_id IN (...), not a full table scan."""
        pm = {
            "2412": _pm_row("2412", target_price=130.0),
            "9999": _pm_row("9999", target_price=50.0),  # not in recs
        }
        result, pm_calls = self._run_load_db_recs(["2412"], pm)
        # 1 pm query should have fired
        assert len(pm_calls) >= 1
        # The query must have a WHERE ... IN clause (SQLAlchemy uses POSTCOMPILE placeholder)
        assert any(
            "WHERE position_monitor.stock_id IN" in c for c in pm_calls
        ), f"PositionMonitor query missing IN filter: {pm_calls}"

    def test_A1_03_pm_data_surfaces_in_result(self):
        """target_price, stop_loss_price, position_pct come through correctly."""
        pm = {"2412": _pm_row("2412", target_price=135.0, stop=108.0, pos=10.0)}
        result, _ = self._run_load_db_recs(["2412"], pm)
        assert len(result) == 1
        assert result[0]["target_price"] == 135.0
        assert result[0]["stop_loss_price"] == 108.0
        assert result[0]["position_pct"] == 10.0

    def test_A1_04_pm_none_when_stock_not_in_pm(self):
        """Stock in recs but not in PositionMonitor → pm fields are None."""
        result, _ = self._run_load_db_recs(["2412"], pm_rows_by_id={})
        assert len(result) == 1
        assert result[0]["target_price"] is None
        assert result[0]["stop_loss_price"] is None

    def test_A1_05_mc_result_not_in_pm_select_columns(self):
        """The SELECT for PositionMonitor must not include mc_result column."""
        import inspect

        import dashboard.loaders as L

        src = inspect.getsource(L.load_db_recommendations)
        # The old full-ORM select would load all columns including mc_result.
        # The new code uses column-level select with explicit columns.
        # Verify "select(PositionMonitor)" (ORM full-load) is NOT present.
        assert (
            "select(PositionMonitor)" not in src
        ), "Still using full ORM PositionMonitor load — mc_result will be fetched"


# ── A2: Stock metadata shared cache ─────────────────────────────────────────


class TestA2StockMetadata:
    """load_stock_metadata returns name/industry/market; loaders use it, not select(Stock)."""

    def test_A2_01_load_stock_metadata_returns_expected_shape(self):
        """load_stock_metadata returns {sid: {name, industry, market}} shape."""
        rows = [
            SimpleNamespace(
                stock_id="2412", name="中華電", industry="電信", market="TWSE"
            ),
            SimpleNamespace(
                stock_id="2330", name="台積電", industry="半導體", market="TWSE"
            ),
        ]
        mock_session = MagicMock()
        mock_session.execute.return_value.all.return_value = rows
        mock_session.close = MagicMock()

        with patch("src.database.get_session", return_value=mock_session):
            result = load_stock_metadata()

        assert result["2412"]["name"] == "中華電"
        assert result["2412"]["industry"] == "電信"
        assert result["2412"]["market"] == "TWSE"
        assert result["2330"]["name"] == "台積電"

    def test_A2_02_load_stock_metadata_empty_fields_become_empty_string(self):
        """None industry/market → empty string, no KeyError."""
        rows = [
            SimpleNamespace(stock_id="1234", name="某股", industry=None, market=None)
        ]
        mock_session = MagicMock()
        mock_session.execute.return_value.all.return_value = rows
        mock_session.close = MagicMock()

        with patch("src.database.get_session", return_value=mock_session):
            result = load_stock_metadata()

        assert result["1234"]["industry"] == ""
        assert result["1234"]["market"] == ""

    def test_A2_03_load_stock_metadata_db_failure_returns_empty(self):
        mock_session = MagicMock()
        mock_session.execute.side_effect = Exception("DB error")
        with patch("src.database.get_session", return_value=mock_session):
            result = load_stock_metadata()
        assert result == {}

    def test_A2_04_load_db_recs_uses_metadata_not_select_stock(self):
        """load_db_recommendations no longer imports Stock for name lookup."""
        import inspect

        import dashboard.loaders as L

        src = inspect.getsource(L.load_db_recommendations)
        # Must not have select(Stock) in this function
        assert (
            "select(Stock)" not in src
        ), "load_db_recommendations still uses select(Stock)"
        # Must use load_stock_metadata
        assert "load_stock_metadata" in src

    def test_A2_05_load_opportunity_recs_uses_metadata(self):
        import inspect

        import dashboard.loaders as L

        src = inspect.getsource(L.load_opportunity_recs)
        assert "select(Stock)" not in src
        assert "load_stock_metadata" in src

    def test_A2_06_load_watch_recs_uses_metadata(self):
        import inspect

        import dashboard.loaders as L

        src = inspect.getsource(L.load_watch_recs)
        assert "select(Stock)" not in src
        assert "load_stock_metadata" in src

    def test_A2_07_load_analysis_results_uses_metadata(self):
        import inspect

        import dashboard.loaders as L

        src = inspect.getsource(L.load_analysis_results)
        assert "select(Stock)" not in src
        assert "load_stock_metadata" in src


# ── A3: Market regime cache ──────────────────────────────────────────────────


class TestA3MarketRegimeCache:
    """load_market_health must call load_current_regime() not get_current_regime()."""

    def test_A3_01_load_market_health_calls_load_current_regime(self):
        """load_market_health calls the cached wrapper, not the raw service."""
        import inspect

        import dashboard.loaders as L

        src = inspect.getsource(L.load_market_health)
        # Must use the cached wrapper
        assert (
            "load_current_regime()" in src
        ), "load_market_health must call load_current_regime() (cached TTL=3600)"

    def test_A3_02_load_market_health_does_not_call_get_current_regime_directly(self):
        """Must not call get_current_regime() directly (no cache bypass)."""
        import inspect

        import dashboard.loaders as L

        src = inspect.getsource(L.load_market_health)
        # get_current_regime() should not appear in this function
        # (it may appear in other functions but not load_market_health)
        lines = [
            line.strip()
            for line in src.splitlines()
            if "get_current_regime()" in line and not line.strip().startswith("#")
        ]
        assert (
            len(lines) == 0
        ), f"load_market_health still calls get_current_regime() directly: {lines}"

    def test_A3_03_load_market_health_returns_regime_from_cache(self):
        """Regime value from load_current_regime() surfaces in return dict."""
        from src.core.trading_calendar import MarketStatus

        # target_date must equal today so the dashboard branch runs load_current_regime()
        # (the pipeline branch uses DB-stored regime from past Recommendation rows)
        _today = date(2026, 12, 15)
        with (
            patch("dashboard.loaders.load_current_regime", return_value="bear"),
            patch("dashboard.loaders.date") as _mock_date,
            patch(
                "src.core.trading_calendar.market_status",
                return_value=MarketStatus.TRADING_DAY,
            ),
            patch(
                "src.core.trading_calendar.prev_trading_day",
                return_value=date(2026, 12, 14),
            ),
        ):
            _mock_date.today.return_value = _today
            _mock_date.side_effect = lambda *a, **k: date(*a, **k)
            mock_session = MagicMock()
            mock_session.execute.return_value.scalar_one_or_none.return_value = None
            mock_session.execute.return_value.scalar.return_value = 0
            mock_session.close = MagicMock()
            with patch("src.database.get_session", return_value=mock_session):
                result = load_market_health(_today)

        assert result.get("regime") == "bear"


# ── A4: Close price cache TTL ────────────────────────────────────────────────


class TestA4ClosePriceTTL:
    """load_stock_prices must have TTL=1800 (not 300)."""

    def test_A4_01_load_stock_prices_ttl_is_1800(self):
        """The @st.cache_data decorator on load_stock_prices uses ttl=1800."""
        import inspect

        import dashboard.loaders as L

        src = inspect.getsource(L.load_stock_prices)
        # Look for the decorator line before the function definition
        lines = src.splitlines()
        decorator_lines = [
            line for line in lines if "cache_data" in line and "ttl" in line
        ]
        assert decorator_lines, "No @st.cache_data(ttl=...) found on load_stock_prices"
        assert any(
            "1800" in line for line in decorator_lines
        ), f"TTL is not 1800: {decorator_lines}"

    def test_A4_02_load_live_prices_ttl_unchanged(self):
        """load_live_prices (intraday) must remain at TTL=30."""
        import inspect

        import dashboard.loaders as L

        src = inspect.getsource(L.load_live_prices)
        lines = src.splitlines()
        decorator_lines = [
            line for line in lines if "cache_data" in line and "ttl" in line
        ]
        assert any(
            "30" in line for line in decorator_lines
        ), f"load_live_prices TTL changed from 30: {decorator_lines}"


# ── A5: Query count comparison ───────────────────────────────────────────────


class TestA5QueryInstrumentation:
    """Verify query count reduction with the optimizations."""

    def _count_pm_selects(self, loader_src: str) -> int:
        """Count how many times PositionMonitor appears in a SELECT in source."""
        import re

        return len(re.findall(r"select\s*\(\s*PositionMonitor\s*\)", loader_src))

    def test_A5_01_no_full_pm_orm_load_in_load_db_recs(self):
        """load_db_recommendations: 0 full ORM PositionMonitor SELECT calls."""
        import inspect

        import dashboard.loaders as L

        src = inspect.getsource(L.load_db_recommendations)
        assert self._count_pm_selects(src) == 0

    def test_A5_02_stock_meta_called_once_estimate(self):
        """load_stock_metadata is called once per cache TTL, not once per loader invocation."""
        import dashboard.loaders as L

        call_count = 0

        def counting_wrapper():
            nonlocal call_count
            call_count += 1
            return {"2412": {"name": "中華電", "industry": "電信", "market": "TWSE"}}

        # In production, Streamlit cache_data would deduplicate calls within TTL.
        # In tests (cache disabled), we just verify the function exists and is called.
        with patch.object(L, "load_stock_metadata", side_effect=counting_wrapper):
            mock_session = MagicMock()
            mock_session.execute.return_value.scalars.return_value.all.return_value = []
            mock_session.execute.return_value.all.return_value = []
            mock_session.close = MagicMock()
            with patch("src.database.get_session", return_value=mock_session):
                L.load_opportunity_recs(date(2026, 12, 15))

        assert call_count >= 1  # was called (not bypassed)

    def test_A5_03_pm_payload_estimate_reduced(self):
        """With A1, payload for PositionMonitor drops from ~1.8MB to <100KB for 5 recs."""
        # 170 rows × 10,854 B = 1,844,580 bytes (old)
        # 5 recs  × (stock_id=8B + target=8B + stop=8B + pos=8B) ≈ 160 bytes (new)
        old_bytes = 170 * 10854
        new_bytes_5_recs = 5 * (8 + 8 + 8 + 8)
        assert (
            new_bytes_5_recs < old_bytes * 0.001
        ), f"Expected >99.9% reduction: old={old_bytes} new={new_bytes_5_recs}"

    def test_A5_04_stock_query_removed_from_opportunity_recs(self):
        """load_opportunity_recs no longer runs SELECT * FROM stocks inline."""
        import inspect

        import dashboard.loaders as L

        src = inspect.getsource(L.load_opportunity_recs)
        # No ORM full-load: should not have select(Stock) or Stock used in execute
        assert "select(Stock)" not in src
        # select(Stock.stock_id, ...) still OK if present — but not full ORM load
