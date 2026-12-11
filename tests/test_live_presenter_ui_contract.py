"""
Regression tests for P0-A AttributeErrors that occurred on the production website.

These tests verify the IMPORT PATTERN and FIELD ACCESS used by the actual UI pages,
not just the presenter logic in isolation. They would fail on deployments prior to
commit 3614693 (2026-12-10) when volume_plain_description and rr_plain_block were added.
"""

import dataclasses

from src.presentation.live_presenter import LiveCard, LivePresenter


class TestOverviewImportContract:
    """overview.py imports LivePresenter as a class and calls staticmethods directly."""

    def test_volume_plain_description_accessible_on_class(self):
        """overview.py line 986: _LP.volume_plain_description(assessment.rel_volume)"""
        _LP = LivePresenter  # exactly as overview.py does it
        assert hasattr(
            _LP, "volume_plain_description"
        ), "volume_plain_description missing from LivePresenter class"
        result = _LP.volume_plain_description(1.5)
        assert isinstance(result, str)
        assert len(result) > 0

    def test_rr_plain_description_accessible_on_class(self):
        """overview.py line 962: _LP.rr_plain_description(_rr_val)"""
        _LP = LivePresenter
        assert hasattr(_LP, "rr_plain_description")
        result = _LP.rr_plain_description(2.0)
        assert isinstance(result, str)

    def test_rr_per_100_text_accessible_on_class(self):
        """overview.py line 963: _LP.rr_per_100_text(_rr_val)"""
        _LP = LivePresenter
        assert hasattr(_LP, "rr_per_100_text")
        result = _LP.rr_per_100_text(2.0)
        assert isinstance(result, str)

    def test_staticmethods_callable_without_instance(self):
        """All three methods used in overview.py must be callable on the class."""
        for method_name in (
            "volume_plain_description",
            "rr_plain_description",
            "rr_per_100_text",
        ):
            method = getattr(LivePresenter, method_name, None)
            assert method is not None, f"LivePresenter.{method_name} not found"
            assert callable(method), f"LivePresenter.{method_name} is not callable"


class TestLiveMonitorCardContract:
    """live_monitor.py creates LiveCard via present() and accesses card.rr_plain_block."""

    def test_live_card_has_rr_plain_block_field(self):
        """live_monitor.py line 420: {card.rr_plain_block} — field must exist on dataclass."""
        field_names = {f.name for f in dataclasses.fields(LiveCard)}
        assert (
            "rr_plain_block" in field_names
        ), "rr_plain_block field missing from LiveCard dataclass"

    def test_live_card_rr_plain_block_is_str_type(self):
        """rr_plain_block must be a str field (HTML content)."""
        field = next(
            f for f in dataclasses.fields(LiveCard) if f.name == "rr_plain_block"
        )
        assert field.type in (
            str,
            "str",
        ), f"rr_plain_block expected str, got {field.type}"

    def test_live_card_all_expected_fields_present(self):
        """Verify the full LiveCard contract used by live_monitor.py."""
        field_names = {f.name for f in dataclasses.fields(LiveCard)}
        required = {
            "signal_label",
            "signal_color",
            "border_color",
            "price_display",
            "delta_html",
            "status_badge_html",
            "reason",
            "overnight_l1_html",
            "plan_str",
            "rr_display",
            "rr_plain_block",
            "volume_html",
            "conditions_html",
            "next_watch_html",
            "price_label",
            "buy_note_html",
            "plain_html",
            "drop_html",
            "overnight_full_html",
            "l2_expanded",
        }
        missing = required - field_names
        assert not missing, f"LiveCard missing fields: {missing}"

    def test_rr_plain_block_html_produces_str(self):
        """rr_plain_block_html classmethod must produce a str."""
        from unittest.mock import MagicMock

        ld = MagicMock()
        ld.rr_current = 2.5
        result = LivePresenter.rr_plain_block_html(ld)
        assert isinstance(result, str)

    def test_present_produces_card_with_rr_plain_block(self):
        """Full present() call must produce a LiveCard with rr_plain_block accessible."""
        from datetime import date
        from unittest.mock import MagicMock

        presenter = LivePresenter()
        rec = {
            "sid": "2603",
            "name": "長榮",
            "signal_date": date(2026, 12, 10),
            "entry_low": 160.0,
            "entry_high": 165.0,
            "stop_loss": 155.0,
            "target_1": 180.0,
        }
        ld = MagicMock()
        ld.status = "WATCHING_ENTRY"
        ld.color = "#2ecc71"
        ld.reason = "等待進場"
        ld.plain_text = "目前觀察中"
        ld.rr_current = 2.0
        ld.is_rapid_drop = False
        ld.is_entry_reconfirmed = False
        ld.overnight_risk = None
        ld.current_price = (
            None  # prevents format-string TypeError in price_display_html
        )
        ld.guidance = MagicMock()
        ld.guidance.action = "WAIT"

        quote = None
        date_status = "post_market"
        overnight_ctx = None

        card = presenter.present(rec, ld, quote, date_status, overnight_ctx)
        assert isinstance(card, LiveCard)
        # This is the access that crashed on Railway (line 420 of live_monitor.py)
        assert isinstance(card.rr_plain_block, str)
