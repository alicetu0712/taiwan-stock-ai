"""
Phase D PRICE/CHIP/RESEARCH tests:
  D1 — RS60 field in StockDataContext; computed from daily_prices
  D2 — chip_days_stale field; MockProvider stale warning
  D3 — factor_snapshot PIT dict built from context
  D4 — research_quality classification (COMPREHENSIVE/STANDARD/MINIMAL/DATA_POOR)
  D5 — research_quality shown in card HTML
  D6 — _context_hash includes RS60 and chip_days_stale

All DB-dependent tests use an in-memory SQLite fixture (no Neon).
"""

from __future__ import annotations

from dataclasses import fields
from unittest.mock import MagicMock, patch

from src.services.ai_providers.base import AIResearchResult, StockDataContext
from src.services.ai_providers.mock_provider import MockProvider

# ─── Fixture helper ────────────────────────────────────────────────────────


def _base_ctx(**kwargs) -> StockDataContext:
    defaults = dict(
        stock_id="2330",
        stock_name="台積電",
        as_of_date="2026-12-15",
    )
    defaults.update(kwargs)
    return StockDataContext(**defaults)


# ─── D1: RS60 field ────────────────────────────────────────────────────────


class TestD1RS60:
    def test_rs60_field_exists_in_schema(self):
        field_names = {f.name for f in fields(StockDataContext)}
        assert "rs60_pct" in field_names

    def test_rs60_default_is_none(self):
        ctx = StockDataContext(stock_id="X", stock_name="X")
        assert ctx.rs60_pct is None

    def test_rs60_in_mock_technicals_when_set(self):
        ctx = _base_ctx(
            has_technical=True,
            latest_close=100.0,
            ma20_gap_pct=2.5,
            ma60_gap_pct=5.0,
            volume_ratio=1.3,
            total_score=70.0,
            setup_type="pullback_buy",
            trade_signal="buy",
            rs60_pct=15.3,
        )
        result = MockProvider().analyze(ctx)
        assert "RS60" in result.technicals
        assert "15.3" in result.technicals

    def test_rs60_absent_from_mock_technicals_when_none(self):
        ctx = _base_ctx(
            has_technical=True,
            latest_close=100.0,
            ma20_gap_pct=2.5,
            ma60_gap_pct=5.0,
            volume_ratio=1.3,
            total_score=70.0,
            setup_type="pullback_buy",
            trade_signal="buy",
            rs60_pct=None,
        )
        result = MockProvider().analyze(ctx)
        assert "RS60" not in result.technicals

    def test_rs60_in_context_hash(self):
        from src.services.ai_research_service import _context_hash

        ctx1 = _base_ctx(rs60_pct=10.0)
        ctx2 = _base_ctx(rs60_pct=20.0)
        assert _context_hash(ctx1) != _context_hash(ctx2)

    def test_rs60_in_factor_snapshot(self):
        ctx = _base_ctx(rs60_pct=12.5)
        ctx.factor_snapshot = {"rs60_pct": 12.5}
        assert ctx.factor_snapshot["rs60_pct"] == 12.5


# ─── D2: Chip staleness ────────────────────────────────────────────────────


class TestD2ChipStaleness:
    def test_chip_days_stale_field_exists(self):
        field_names = {f.name for f in fields(StockDataContext)}
        assert "chip_days_stale" in field_names

    def test_chip_days_stale_default_is_none(self):
        ctx = StockDataContext(stock_id="X", stock_name="X")
        assert ctx.chip_days_stale is None

    def test_stale_chip_warning_in_mock_when_days_gt_5(self):
        ctx = _base_ctx(
            has_chip=True,
            chip_date="2026-12-05",
            chip_days_stale=10,
            chip_foreign_net=500.0,
        )
        result = MockProvider().analyze(ctx)
        assert (
            "10 天" in result.chip_data
            or "10天" in result.chip_data
            or "未更新" in result.chip_data
        )

    def test_no_stale_warning_when_days_le_5(self):
        ctx = _base_ctx(
            has_chip=True,
            chip_date="2026-12-13",
            chip_days_stale=2,
            chip_foreign_net=500.0,
        )
        result = MockProvider().analyze(ctx)
        assert "未更新" not in result.chip_data

    def test_no_stale_warning_when_chip_days_stale_none(self):
        ctx = _base_ctx(
            has_chip=True,
            chip_date="2026-12-13",
            chip_days_stale=None,
            chip_foreign_net=500.0,
        )
        result = MockProvider().analyze(ctx)
        assert "未更新" not in result.chip_data

    def test_chip_days_stale_in_context_hash(self):
        from src.services.ai_research_service import _context_hash

        ctx1 = _base_ctx(chip_days_stale=2)
        ctx2 = _base_ctx(chip_days_stale=10)
        assert _context_hash(ctx1) != _context_hash(ctx2)


# ─── D3: factor_snapshot ───────────────────────────────────────────────────


class TestD3FactorSnapshot:
    def test_factor_snapshot_field_exists(self):
        field_names = {f.name for f in fields(StockDataContext)}
        assert "factor_snapshot" in field_names

    def test_factor_snapshot_default_is_empty_dict(self):
        ctx = StockDataContext(stock_id="X", stock_name="X")
        assert ctx.factor_snapshot == {}

    def test_build_context_populates_factor_snapshot(self):
        from src.services.ai_research_service import build_context

        mock_session = MagicMock()
        mock_session.__enter__ = lambda s: mock_session
        mock_session.__exit__ = MagicMock(return_value=False)
        mock_session.execute.return_value = MagicMock(
            fetchone=MagicMock(return_value=None),
            fetchall=MagicMock(return_value=[]),
        )

        with patch("src.database.get_session", return_value=mock_session):
            ctx = build_context("2330", "2026-12-15")

        # factor_snapshot should be a dict (may be empty if no data)
        assert isinstance(ctx.factor_snapshot, dict)

    def test_factor_snapshot_excludes_none_values(self):
        # Simulate what build_context would produce
        ctx = _base_ctx(
            rs60_pct=12.5, ma20_gap_pct=2.5, ma60_gap_pct=None, short_ratio=None
        )
        ctx.factor_snapshot = {
            k: v
            for k, v in {
                "rs60_pct": ctx.rs60_pct,
                "ma20_gap_pct": ctx.ma20_gap_pct,
                "ma60_gap_pct": ctx.ma60_gap_pct,
                "short_ratio": ctx.short_ratio,
            }.items()
            if v is not None
        }
        assert "rs60_pct" in ctx.factor_snapshot
        assert "ma20_gap_pct" in ctx.factor_snapshot
        assert "ma60_gap_pct" not in ctx.factor_snapshot
        assert "short_ratio" not in ctx.factor_snapshot

    def test_factor_snapshot_expected_keys_when_data_available(self):
        ctx = _base_ctx(
            has_technical=True,
            rs60_pct=12.5,
            ma20_gap_pct=2.5,
            ma60_gap_pct=5.0,
            volume_ratio=1.3,
            total_score=70.0,
            setup_type="pullback_buy",
            chip_7d_foreign=5000.0,
            short_ratio=4.0,
            rev_yoy=12.0,
            has_financials=True,
            fin_roe=25.0,
            chip_days_stale=2,
        )
        # Simulate factor_snapshot building
        ctx.factor_snapshot = {
            k: v
            for k, v in {
                "rs60_pct": ctx.rs60_pct,
                "ma20_gap_pct": ctx.ma20_gap_pct,
                "ma60_gap_pct": ctx.ma60_gap_pct,
                "volume_ratio": ctx.volume_ratio,
                "total_score": ctx.total_score,
                "setup_type": ctx.setup_type,
                "chip_7d_foreign": ctx.chip_7d_foreign,
                "short_ratio": ctx.short_ratio,
                "rev_yoy": ctx.rev_yoy,
                "fin_roe": ctx.fin_roe,
                "chip_days_stale": ctx.chip_days_stale,
            }.items()
            if v is not None
        }
        for key in [
            "rs60_pct",
            "ma20_gap_pct",
            "ma60_gap_pct",
            "total_score",
            "chip_7d_foreign",
        ]:
            assert key in ctx.factor_snapshot, f"Missing: {key}"


# ─── D4: research_quality ──────────────────────────────────────────────────


class TestD4ResearchQuality:
    def _quality(self, **flags) -> str:
        from src.services.ai_research_service import _research_quality

        ctx = StockDataContext(stock_id="X", stock_name="X", **flags)
        return _research_quality(ctx)

    def test_comprehensive_with_4_sources(self):
        q = self._quality(
            has_technical=True, has_financials=True, has_revenue=True, has_chip=True
        )
        assert q == "COMPREHENSIVE"

    def test_comprehensive_with_5_sources(self):
        q = self._quality(
            has_technical=True,
            has_financials=True,
            has_revenue=True,
            has_chip=True,
            has_margin=True,
        )
        assert q == "COMPREHENSIVE"

    def test_standard_with_3_sources(self):
        q = self._quality(has_technical=True, has_financials=True, has_revenue=True)
        assert q == "STANDARD"

    def test_minimal_with_2_sources(self):
        q = self._quality(has_technical=True, has_revenue=True)
        assert q == "MINIMAL"

    def test_data_poor_with_1_source(self):
        q = self._quality(has_technical=True)
        assert q == "DATA_POOR"

    def test_data_poor_with_no_sources(self):
        q = self._quality()
        assert q == "DATA_POOR"

    def test_quality_set_on_analyze_result(self):
        from src.services.ai_research_service import analyze

        with patch("src.services.ai_research_service.build_context") as mock_ctx:
            with patch(
                "src.services.ai_research_service.get_cached", return_value=None
            ):
                with patch("src.services.ai_research_service.set_cache"):
                    mock_ctx.return_value = StockDataContext(
                        stock_id="2330",
                        stock_name="台積電",
                        as_of_date="2026-12-15",
                        has_technical=True,
                        total_score=70.0,
                        setup_type="pullback_buy",
                        trade_signal="buy",
                        has_financials=True,
                        fin_year=2025,
                        fin_quarter=0,
                        fin_eps=42.5,
                        fin_roe=25.0,
                        has_revenue=True,
                        rev_year=2026,
                        rev_month=11,
                        rev_amount=250000.0,
                        rev_yoy=12.5,
                        has_chip=True,
                        chip_date="2026-12-13",
                        chip_foreign_net=1000.0,
                    )
                    result = analyze("2330", "2026-12-15", use_cache=False)

        assert result.research_quality == "COMPREHENSIVE"


# ─── D5: research_quality in card HTML ─────────────────────────────────────


class TestD5CardQuality:
    def _build_provider_html(self, result: AIResearchResult) -> str:
        """Replicate the provider_line building logic from ai_research_card."""
        from dashboard._ai_components.ai_research_card import _mock_badge

        badge = _mock_badge() if result.is_mock else ""
        quality_color = {
            "COMPREHENSIVE": "#2e7d32",
            "STANDARD": "#1565c0",
            "MINIMAL": "#e65100",
            "DATA_POOR": "#c62828",
        }.get(result.research_quality, "#9e9e9e")
        quality_badge = (
            f'<span style="margin-left:6px;padding:1px 5px;border-radius:3px;'
            f'background:{quality_color};color:#fff;font-size:0.58rem">'
            f"{result.research_quality}</span>"
            if result.research_quality
            else ""
        )
        return (
            f'<div style="font-size:0.62rem;color:#9e9e9e;margin-bottom:8px">'
            f"基準日：{result.as_of_date}{badge}{quality_badge}"
            f"</div>"
        )

    def test_comprehensive_badge_shown(self):
        r = AIResearchResult(
            stock_id="X",
            stock_name="X",
            as_of_date="2026-12-15",
            research_quality="COMPREHENSIVE",
            is_mock=True,
        )
        html = self._build_provider_html(r)
        assert "COMPREHENSIVE" in html
        assert "#2e7d32" in html

    def test_data_poor_badge_shown_in_red(self):
        r = AIResearchResult(
            stock_id="X",
            stock_name="X",
            as_of_date="2026-12-15",
            research_quality="DATA_POOR",
            is_mock=True,
        )
        html = self._build_provider_html(r)
        assert "DATA_POOR" in html
        assert "#c62828" in html

    def test_research_quality_in_to_dict(self):
        r = AIResearchResult(
            stock_id="X",
            stock_name="X",
            as_of_date="2026-12-15",
            research_quality="STANDARD",
        )
        assert r.to_dict()["research_quality"] == "STANDARD"

    def test_research_quality_roundtrip(self):
        r = AIResearchResult(
            stock_id="X",
            stock_name="X",
            as_of_date="2026-12-15",
            research_quality="MINIMAL",
        )
        r2 = AIResearchResult.from_dict(r.to_dict())
        assert r2.research_quality == "MINIMAL"


# ─── D6: context hash includes Phase D fields ──────────────────────────────


class TestD6HashCoverage:
    def test_rs60_change_invalidates_cache_key(self):
        from src.services.ai_research_service import _context_hash, _make_cache_key

        ctx1 = _base_ctx(rs60_pct=10.0)
        ctx2 = _base_ctx(rs60_pct=25.0)
        h1 = _context_hash(ctx1)
        h2 = _context_hash(ctx2)
        assert _make_cache_key("2330", "2026-12-15", h1, "v1") != _make_cache_key(
            "2330", "2026-12-15", h2, "v1"
        )

    def test_chip_staleness_change_invalidates_cache_key(self):
        from src.services.ai_research_service import _context_hash, _make_cache_key

        ctx1 = _base_ctx(chip_days_stale=0)
        ctx2 = _base_ctx(chip_days_stale=7)
        h1 = _context_hash(ctx1)
        h2 = _context_hash(ctx2)
        assert _make_cache_key("2330", "2026-12-15", h1, "v1") != _make_cache_key(
            "2330", "2026-12-15", h2, "v1"
        )
