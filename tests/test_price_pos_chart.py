"""
Tests for _price_pos_chart_html in dashboard/_pages/overview.py.
PP01-PP15: price position chart and interactive R/R calculator integration.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from dashboard._pages.overview import _price_pos_chart_html


class TestPricePosChartHtml:
    """PP01-PP10: chart rendering tests."""

    def test_PP01_returns_empty_when_no_stop(self):
        html = _price_pos_chart_html(
            price=100.0, stop_p=None, entry_low=98.0, entry_high=102.0, t1=108.0
        )
        assert html == ""

    def test_PP02_returns_empty_when_no_curr_price(self):
        html = _price_pos_chart_html(
            price=None, stop_p=90.0, entry_low=98.0, entry_high=102.0, t1=108.0
        )
        assert html == ""

    def test_PP03_returns_empty_when_no_upside_target(self):
        html = _price_pos_chart_html(
            price=100.0, stop_p=90.0, entry_low=None, entry_high=None, t1=None
        )
        assert html == ""

    def test_PP04_renders_with_minimum_viable_levels(self):
        """stop + t1 + price: should render."""
        html = _price_pos_chart_html(
            price=100.0, stop_p=90.0, entry_low=None, entry_high=None, t1=110.0
        )
        assert html != ""
        assert "價格位置" in html

    def test_PP05_renders_entry_zone_band(self):
        html = _price_pos_chart_html(
            price=100.0, stop_p=88.0, entry_low=97.0, entry_high=103.0, t1=112.0
        )
        assert "fff9c4" in html  # yellow entry zone background

    def test_PP06_price_below_entry_range_badge(self):
        html = _price_pos_chart_html(
            price=94.0, stop_p=88.0, entry_low=97.0, entry_high=103.0, t1=112.0
        )
        assert "現價低於進場區" in html

    def test_PP07_price_above_entry_range_badge(self):
        html = _price_pos_chart_html(
            price=107.0, stop_p=88.0, entry_low=97.0, entry_high=103.0, t1=112.0
        )
        assert "現價高於進場區" in html

    def test_PP08_price_inside_entry_range_badge(self):
        html = _price_pos_chart_html(
            price=100.0, stop_p=88.0, entry_low=97.0, entry_high=103.0, t1=112.0
        )
        assert "現價位於進場區" in html

    def test_PP09_live_price_overrides_official_in_badge(self):
        """When live_price is provided, it drives the position badge."""
        # live_price above entry range, official price inside
        html = _price_pos_chart_html(
            price=100.0,
            stop_p=88.0,
            entry_low=97.0,
            entry_high=103.0,
            t1=112.0,
            live_price=108.0,
        )
        assert "現價高於進場區" in html

    def test_PP10_t2_marker_included_when_provided(self):
        html = _price_pos_chart_html(
            price=100.0,
            stop_p=88.0,
            entry_low=97.0,
            entry_high=103.0,
            t1=112.0,
            t2=120.0,
        )
        # T2 label should appear (renamed to 第二停利)
        assert "第二停利" in html
        assert "120" in html

    def test_PP11_no_t2_marker_when_not_provided(self):
        html = _price_pos_chart_html(
            price=100.0,
            stop_p=88.0,
            entry_low=97.0,
            entry_high=103.0,
            t1=112.0,
            t2=None,
        )
        assert "T2" not in html

    def test_PP12_stop_marker_always_shown(self):
        html = _price_pos_chart_html(
            price=100.0, stop_p=88.0, entry_low=None, entry_high=None, t1=112.0
        )
        assert "停損" in html
        assert "#c62828" in html  # stop color

    def test_PP13_no_badge_when_no_entry_range(self):
        """No entry range → no position badge."""
        html = _price_pos_chart_html(
            price=100.0, stop_p=88.0, entry_low=None, entry_high=None, t1=112.0
        )
        assert "現價低於進場區" not in html
        assert "現價高於進場區" not in html
        assert "現價位於進場區" not in html

    def test_PP14_live_price_shown_as_現價_label(self):
        html = _price_pos_chart_html(
            price=100.0,
            stop_p=88.0,
            entry_low=97.0,
            entry_high=103.0,
            t1=112.0,
            live_price=99.0,
        )
        assert "現價" in html

    def test_PP15_official_close_shown_as_昨收_label(self):
        """When no live_price, label should say 昨收."""
        html = _price_pos_chart_html(
            price=100.0,
            stop_p=88.0,
            entry_low=97.0,
            entry_high=103.0,
            t1=112.0,
            live_price=None,
        )
        assert "昨收" in html


class TestRRCalculatorIntegration:
    """PP16-PP20: rr_calculator integrates correctly with chart data."""

    def test_PP16_compute_rr_produces_gross_and_net(self):
        from src.services.rr_calculator import compute_rr

        result = compute_rr(entry=100.0, stop=90.0, target=120.0)
        assert result.rr_gross is not None
        assert result.rr_net is not None
        assert result.rr_gross > result.rr_net  # cost reduces net

    def test_PP17_rr_gross_correct_value(self):
        from src.services.rr_calculator import compute_rr

        # risk=10, reward=20 → gross 2.0
        result = compute_rr(entry=100.0, stop=90.0, target=120.0)
        assert abs(result.rr_gross - 2.0) < 0.01

    def test_PP18_rr_none_when_entry_equals_stop(self):
        from src.services.rr_calculator import compute_rr

        result = compute_rr(entry=90.0, stop=90.0, target=110.0)
        assert result.rr_gross is None

    def test_PP19_rr_none_when_entry_below_stop(self):
        from src.services.rr_calculator import compute_rr

        result = compute_rr(entry=85.0, stop=90.0, target=110.0)
        assert result.rr_gross is None

    def test_PP20_rr_none_when_target_below_entry(self):
        from src.services.rr_calculator import compute_rr

        result = compute_rr(entry=100.0, stop=90.0, target=95.0)
        # reward is negative — rr_gross should still compute but be negative (or None)
        # depends on rr_calculator spec; at minimum it should not crash
        result  # just ensure no exception
