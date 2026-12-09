"""
tests/test_live_entry_service.py — Batch D P0: Live Entry Assessment

Coverage:
  LE01-LE05: LiveEntryState enum & shadow constraint
  LE06-LE10: compute_relative_volume (time-adjusted)
  LE11-LE15: compute_live_entry_assessment — state transitions
  LE16-LE20: Edge cases (stale quote, expired signal, sell signal, no entry range)
  LE21-LE25: Unmet conditions & R/R calculation

Design constraints:
  - No production DB access
  - No live API calls (all inputs supplied directly)
  - Expected values derived by hand from documented formulas
  - Shadow constraint: is_shadow must always be True

Security constraint (from AUTH-78C11-C-FINAL Section 8):
  Live entry signals = shadow/observation only until strategy validation complete.
  禁止覆寫正式歷史訊號或污染正式收盤資料。
"""

from __future__ import annotations

from datetime import date, datetime

import pytest

from src.services.live_entry_service import (
    RELATIVE_VOLUME_CAVEAT,
    RELATIVE_VOLUME_LABEL,
    LiveEntryAssessment,
    LiveEntryState,
    compute_live_entry_assessment,
    compute_relative_volume,
    get_state_color,
    get_state_label,
)

# States that must NEVER present an actionable buy (C2 safety audit).
_NON_ACTIONABLE_STATES = {
    LiveEntryState.SIGNAL_EXPIRED,
    LiveEntryState.FAILED_BREAKOUT,
    LiveEntryState.CONDITIONS_NOT_MET,
    LiveEntryState.OVERBOUGHT_WARNING,
    LiveEntryState.MONITORING,
}


def _mk(**over):
    """Helper: assessment with sensible defaults, overridable per-test."""
    base = dict(
        official_close=100.0,
        official_trade_signal="buy",
        official_setup_type="breakout",
        entry_low=100.0,
        entry_high=102.0,
        stop_price=96.0,
        target1=110.0,
        signal_date=date.today(),
        live_price=101.0,
        live_price_time="10:00:00",
        quote_quality="valid",
        intraday_volume=3000.0,
        avg_20d_volume=3000.0,
    )
    base.update(over)
    return compute_live_entry_assessment(**base)


class TestLE26_RelativeVolumeHonesty:
    """C3: the metric must be labeled as a time-proportional ESTIMATE, not真相."""

    def test_LE26_label_is_estimate(self):
        assert "估算" in RELATIVE_VOLUME_LABEL
        assert RELATIVE_VOLUME_LABEL == "時間比例估算量比"

    def test_LE26b_caveat_disclaims_true_same_period(self):
        # Caveat must make clear it is NOT a true same-period historical relative volume.
        assert "並非" in RELATIVE_VOLUME_CAVEAT or "不是" in RELATIVE_VOLUME_CAVEAT

    def test_LE26c_volume_unmet_uses_estimate_label(self):
        a = _mk(intraday_volume=200.0, avg_20d_volume=4000.0, live_price=99.0)
        vol = [c for c in a.unmet_conditions if c.code == "VOLUME"]
        assert vol and RELATIVE_VOLUME_LABEL in vol[0].description


class TestLE27_SellNeverBecomesBuy:
    """C2: SELL / REDUCE official signal must not become an actionable intraday buy."""

    def test_LE27_sell_not_buy(self):
        for sig in ("sell", "reduce"):
            a = _mk(official_trade_signal=sig, live_price=103.0)  # above entry_high
            assert a.state in _NON_ACTIONABLE_STATES
            assert a.state != LiveEntryState.BREAKOUT_CONFIRMED


class TestLE28_ExpiredNeverActionable:
    """C2: expired signals must not produce an actionable buy prompt."""

    def test_LE28_expired_not_breakout(self):
        a = _mk(signal_date=date(2026, 11, 1), live_price=103.0)
        assert a.state == LiveEntryState.SIGNAL_EXPIRED
        assert a.state in _NON_ACTIONABLE_STATES


class TestLE29_FailedBreakoutNotRecoveredByPriceAlone:
    """C2: once price is below entry_low*0.98 it is FAILED, not silently re-confirmed."""

    def test_LE29_failed_stays_failed(self):
        a = _mk(live_price=97.0)  # < 100*0.98
        assert a.state == LiveEntryState.FAILED_BREAKOUT


class TestLE30_StaleQuoteNeverActionable:
    """C2 / C1: stale (yesterday) quote must degrade to MONITORING, never buy."""

    def test_LE30_stale_monitoring(self):
        a = _mk(quote_quality="stale", live_price=103.0)
        assert a.state == LiveEntryState.MONITORING
        assert a.state in _NON_ACTIONABLE_STATES


# ---------------------------------------------------------------------------
# LE01-LE05: LiveEntryState enum & shadow constraint
# ---------------------------------------------------------------------------


class TestLE01_AllStatesExist:
    """LE01: All 9 required states are defined."""

    _REQUIRED = {
        "waiting_breakout",
        "breakout_confirmed",
        "waiting_pullback",
        "pullback_entry",
        "failed_breakout",
        "overbought_warning",
        "conditions_not_met",
        "signal_expired",
        "monitoring",
    }

    def test_LE01_nine_states_defined(self):
        values = {s.value for s in LiveEntryState}
        assert values == self._REQUIRED, f"Missing: {self._REQUIRED - values}"


class TestLE02_StateLabels:
    """LE02: Each state has a non-empty Chinese label."""

    def test_LE02_all_states_have_labels(self):
        for state in LiveEntryState:
            label = get_state_label(state)
            assert label, f"Empty label for {state}"
            assert len(label) >= 2, f"Label too short for {state}: {label!r}"


class TestLE03_StateColors:
    """LE03: Each state has a valid hex color code."""

    def test_LE03_all_states_have_colors(self):
        for state in LiveEntryState:
            color = get_state_color(state)
            assert color.startswith("#"), f"Invalid color for {state}: {color!r}"
            assert len(color) == 7, f"Non-hex color for {state}: {color!r}"


class TestLE04_ShadowConstraintEnforced:
    """LE04: LiveEntryAssessment.is_shadow cannot be set to False."""

    def test_LE04_is_shadow_true_by_default(self):
        a = compute_live_entry_assessment(
            official_close=100.0,
            official_trade_signal="buy",
            official_setup_type="breakout",
            entry_low=98.0,
            entry_high=102.0,
            stop_price=94.0,
            target1=110.0,
            signal_date=date.today(),
            live_price=99.0,
            live_price_time="10:30:00",
            quote_quality="valid",
            intraday_volume=5000.0,
            avg_20d_volume=4000.0,
        )
        assert a.is_shadow is True

    def test_LE04b_cannot_set_is_shadow_false(self):
        with pytest.raises(ValueError, match="is_shadow"):
            LiveEntryAssessment(
                state=LiveEntryState.MONITORING,
                state_label="觀察中",
                state_color="#90a4ae",
                is_shadow=False,  # must raise
            )


class TestLE05_AssessmentHasRequiredFields:
    """LE05: Assessment result carries all required fields for display."""

    def test_LE05_fields_present(self):
        a = compute_live_entry_assessment(
            official_close=100.0,
            official_trade_signal="buy",
            official_setup_type="breakout",
            entry_low=98.0,
            entry_high=102.0,
            stop_price=94.0,
            target1=110.0,
            signal_date=date.today(),
            live_price=99.5,
            live_price_time="11:00:00",
            quote_quality="valid",
            intraday_volume=5000.0,
            avg_20d_volume=4000.0,
        )
        assert a.state is not None
        assert a.state_label
        assert a.state_color
        assert a.live_price == 99.5
        assert isinstance(a.unmet_conditions, list)
        assert a.computed_at  # non-empty timestamp


# ---------------------------------------------------------------------------
# LE06-LE10: compute_relative_volume
# ---------------------------------------------------------------------------


class TestLE06_RelVolumeBasic:
    """LE06: Basic relative volume calculation."""

    def test_LE06_equal_volumes_give_1x(self):
        ratio = compute_relative_volume(1000.0, 1000.0)
        assert ratio == pytest.approx(1.0, abs=0.01)

    def test_LE07_double_volume_gives_2x(self):
        ratio = compute_relative_volume(2000.0, 1000.0)
        assert ratio == pytest.approx(2.0, abs=0.01)

    def test_LE08_half_volume_gives_0_5x(self):
        ratio = compute_relative_volume(500.0, 1000.0)
        assert ratio == pytest.approx(0.5, abs=0.01)


class TestLE09_RelVolumeEdgeCases:
    """LE09: Edge cases in relative volume."""

    def test_LE09_none_intraday_returns_none(self):
        assert compute_relative_volume(None, 1000.0) is None

    def test_LE09b_none_avg_returns_none(self):
        assert compute_relative_volume(1000.0, None) is None

    def test_LE09c_zero_avg_returns_none(self):
        assert compute_relative_volume(1000.0, 0.0) is None


class TestLE10_RelVolumeTimeAdjusted:
    """LE10: Time-adjusted relative volume."""

    def test_LE10_midday_volume_adjusted(self):
        # At 11:00 (120 min into session), time_factor = 120/270 ≈ 0.444
        # intraday_volume = 444 (time-adjusted expected = 1000 * 0.444 = 444)
        # → ratio ≈ 1.0
        t = datetime(2026, 12, 8, 11, 0, 0)
        ratio = compute_relative_volume(444.0, 1000.0, t)
        expected_factor = 120.0 / 270.0
        expected_ratio = 444.0 / (1000.0 * expected_factor)
        assert ratio == pytest.approx(expected_ratio, rel=0.02)

    def test_LE10b_close_time_uses_full_day(self):
        # At 13:30 → time_factor = 1.0, no adjustment
        t = datetime(2026, 12, 8, 13, 30, 0)
        ratio = compute_relative_volume(1500.0, 1000.0, t)
        assert ratio == pytest.approx(1.5, abs=0.01)


# ---------------------------------------------------------------------------
# LE11-LE15: State transitions
# ---------------------------------------------------------------------------


class TestLE11_BreakoutConfirmed:
    """LE11: Breakout confirmed when price above entry_high with volume."""

    def test_LE11_breakout_confirmed(self):
        a = compute_live_entry_assessment(
            official_close=100.0,
            official_trade_signal="buy",
            official_setup_type="breakout",
            entry_low=100.0,
            entry_high=102.0,
            stop_price=96.0,
            target1=110.0,
            signal_date=date.today(),
            live_price=103.0,  # above entry_high
            live_price_time="10:00:00",
            quote_quality="valid",
            intraday_volume=5000.0,
            avg_20d_volume=3000.0,  # rel_vol ≈ 1.67x (no time adj)
        )
        assert a.state == LiveEntryState.BREAKOUT_CONFIRMED


class TestLE12_WaitingBreakout:
    """LE12: Waiting when price below entry range."""

    def test_LE12_price_below_range(self):
        a = compute_live_entry_assessment(
            official_close=100.0,
            official_trade_signal="buy",
            official_setup_type="breakout",
            entry_low=100.0,
            entry_high=102.0,
            stop_price=96.0,
            target1=110.0,
            signal_date=date.today(),
            live_price=98.0,  # below entry_low (not < entry_low * 0.98)
            live_price_time="10:00:00",
            quote_quality="valid",
            intraday_volume=3000.0,
            avg_20d_volume=3000.0,
        )
        assert a.state == LiveEntryState.WAITING_BREAKOUT


class TestLE13_FailedBreakout:
    """LE13: Failed breakout when price < entry_low * 0.98."""

    def test_LE13_failed_breakout(self):
        a = compute_live_entry_assessment(
            official_close=100.0,
            official_trade_signal="buy",
            official_setup_type="breakout",
            entry_low=100.0,
            entry_high=102.0,
            stop_price=96.0,
            target1=110.0,
            signal_date=date.today(),
            live_price=97.0,  # < 100 * 0.98 = 98 → failed
            live_price_time="10:00:00",
            quote_quality="valid",
            intraday_volume=3000.0,
            avg_20d_volume=3000.0,
        )
        assert a.state == LiveEntryState.FAILED_BREAKOUT


class TestLE14_OverboughtWarning:
    """LE14: Overbought when price > 5% above official close."""

    def test_LE14_overbought(self):
        a = compute_live_entry_assessment(
            official_close=100.0,
            official_trade_signal="buy",
            official_setup_type="breakout",
            entry_low=100.0,
            entry_high=102.0,
            stop_price=96.0,
            target1=115.0,
            signal_date=date.today(),
            live_price=106.0,  # +6% above official close
            live_price_time="10:00:00",
            quote_quality="valid",
            intraday_volume=5000.0,
            avg_20d_volume=3000.0,
        )
        assert a.state == LiveEntryState.OVERBOUGHT_WARNING


class TestLE15_InRangeState:
    """LE15: When price is within entry range."""

    def test_LE15_in_range_gives_waiting_or_pullback(self):
        a = compute_live_entry_assessment(
            official_close=100.0,
            official_trade_signal="buy",
            official_setup_type="breakout",
            entry_low=100.0,
            entry_high=103.0,
            stop_price=96.0,
            target1=110.0,
            signal_date=date.today(),
            live_price=101.5,  # within range
            live_price_time="10:00:00",
            quote_quality="valid",
            intraday_volume=3000.0,
            avg_20d_volume=3000.0,
        )
        assert a.state in (
            LiveEntryState.WAITING_BREAKOUT,
            LiveEntryState.PULLBACK_ENTRY,
        )
        assert a.next_key_price == 103.0


# ---------------------------------------------------------------------------
# LE16-LE20: Edge cases
# ---------------------------------------------------------------------------


class TestLE16_StaleQuote:
    """LE16: Stale quote → MONITORING state."""

    def test_LE16_stale_quote_gives_monitoring(self):
        a = compute_live_entry_assessment(
            official_close=100.0,
            official_trade_signal="buy",
            official_setup_type="breakout",
            entry_low=100.0,
            entry_high=102.0,
            stop_price=96.0,
            target1=110.0,
            signal_date=date.today(),
            live_price=101.0,
            live_price_time="13:30:00",
            quote_quality="stale",  # stale quote
            intraday_volume=3000.0,
            avg_20d_volume=3000.0,
        )
        assert a.state == LiveEntryState.MONITORING

    def test_LE16b_no_live_price_gives_monitoring(self):
        a = compute_live_entry_assessment(
            official_close=100.0,
            official_trade_signal="buy",
            official_setup_type="breakout",
            entry_low=100.0,
            entry_high=102.0,
            stop_price=96.0,
            target1=110.0,
            signal_date=date.today(),
            live_price=None,  # no price
            live_price_time=None,
            quote_quality="unknown",
            intraday_volume=None,
            avg_20d_volume=None,
        )
        assert a.state == LiveEntryState.MONITORING


class TestLE17_SignalExpired:
    """LE17: Signal older than max_signal_days → SIGNAL_EXPIRED."""

    def test_LE17_expired_signal(self):
        old_date = date(2026, 11, 1)  # well past 20TD
        a = compute_live_entry_assessment(
            official_close=100.0,
            official_trade_signal="buy",
            official_setup_type="breakout",
            entry_low=100.0,
            entry_high=102.0,
            stop_price=96.0,
            target1=110.0,
            signal_date=old_date,
            live_price=101.0,
            live_price_time="10:00:00",
            quote_quality="valid",
            intraday_volume=3000.0,
            avg_20d_volume=3000.0,
            max_signal_days=20,
        )
        assert a.state == LiveEntryState.SIGNAL_EXPIRED


class TestLE18_SellSignal:
    """LE18: Sell signal → CONDITIONS_NOT_MET regardless of price."""

    def test_LE18_sell_gives_conditions_not_met(self):
        a = compute_live_entry_assessment(
            official_close=100.0,
            official_trade_signal="sell",
            official_setup_type="breakdown",
            entry_low=98.0,
            entry_high=100.0,
            stop_price=95.0,
            target1=90.0,
            signal_date=date.today(),
            live_price=99.0,
            live_price_time="10:00:00",
            quote_quality="valid",
            intraday_volume=3000.0,
            avg_20d_volume=3000.0,
        )
        assert a.state == LiveEntryState.CONDITIONS_NOT_MET


class TestLE19_NoEntryRange:
    """LE19: Missing entry range → CONDITIONS_NOT_MET."""

    def test_LE19_no_entry_range(self):
        a = compute_live_entry_assessment(
            official_close=100.0,
            official_trade_signal="wait",
            official_setup_type="none",
            entry_low=None,  # no range
            entry_high=None,
            stop_price=None,
            target1=None,
            signal_date=date.today(),
            live_price=100.0,
            live_price_time="10:00:00",
            quote_quality="valid",
            intraday_volume=3000.0,
            avg_20d_volume=3000.0,
        )
        assert a.state == LiveEntryState.CONDITIONS_NOT_MET
        codes = {c.code for c in a.unmet_conditions}
        assert "PRICE_RANGE" in codes


class TestLE20_LowVolumeBreakout:
    """LE20: Breakout price with low volume → WAITING_PULLBACK not BREAKOUT_CONFIRMED."""

    def test_LE20_breakout_low_volume(self):
        a = compute_live_entry_assessment(
            official_close=100.0,
            official_trade_signal="buy",
            official_setup_type="breakout",
            entry_low=100.0,
            entry_high=102.0,
            stop_price=96.0,
            target1=110.0,
            signal_date=date.today(),
            live_price=103.0,  # above entry_high (breakout)
            live_price_time="10:00:00",
            quote_quality="valid",
            intraday_volume=200.0,  # very low
            avg_20d_volume=4000.0,  # rel_vol ≈ 0.05x → VOLUME unmet
        )
        assert a.state == LiveEntryState.WAITING_PULLBACK
        codes = {c.code for c in a.unmet_conditions}
        assert "VOLUME" in codes


# ---------------------------------------------------------------------------
# LE21-LE25: Unmet conditions & R/R
# ---------------------------------------------------------------------------


class TestLE21_UnmetConditionVolume:
    """LE21: Low relative volume produces VOLUME unmet condition."""

    def test_LE21_low_volume_unmet(self):
        a = compute_live_entry_assessment(
            official_close=100.0,
            official_trade_signal="buy",
            official_setup_type="breakout",
            entry_low=100.0,
            entry_high=102.0,
            stop_price=96.0,
            target1=110.0,
            signal_date=date.today(),
            live_price=99.0,
            live_price_time="10:00:00",
            quote_quality="valid",
            intraday_volume=500.0,  # 50% of avg → rel_vol ≈ 0.5 < 0.8
            avg_20d_volume=1000.0,
        )
        codes = {c.code for c in a.unmet_conditions}
        assert "VOLUME" in codes


class TestLE22_LiveRRCalculation:
    """LE22: Live R/R calculated correctly from live price."""

    def test_LE22_rr_at_live_price(self):
        # live_price=103, stop=96, target1=117
        # risk = 103 - 96 = 7
        # reward = 117 - 103 = 14
        # R/R = 14 / 7 = 2.0
        a = compute_live_entry_assessment(
            official_close=100.0,
            official_trade_signal="buy",
            official_setup_type="breakout",
            entry_low=100.0,
            entry_high=102.0,
            stop_price=96.0,
            target1=117.0,
            signal_date=date.today(),
            live_price=103.0,
            live_price_time="10:00:00",
            quote_quality="valid",
            intraday_volume=5000.0,
            avg_20d_volume=3000.0,
        )
        assert a.live_rr == pytest.approx(2.0, abs=0.05)


class TestLE23_PriceVsOfficial:
    """LE23: price_vs_official percentage calculation."""

    def test_LE23_price_vs_official_pct(self):
        # live=103, official=100 → +3.00%
        a = compute_live_entry_assessment(
            official_close=100.0,
            official_trade_signal="buy",
            official_setup_type="breakout",
            entry_low=100.0,
            entry_high=102.0,
            stop_price=96.0,
            target1=117.0,
            signal_date=date.today(),
            live_price=103.0,
            live_price_time="10:00:00",
            quote_quality="valid",
            intraday_volume=5000.0,
            avg_20d_volume=3000.0,
        )
        assert a.price_vs_official == pytest.approx(3.0, abs=0.05)


class TestLE24_ShadowIsAlwaysTrue:
    """LE24: is_shadow must be True in all state outcomes."""

    _TEST_CASES = [
        ("monitoring", None, "unknown"),
        ("expired", 100.0, "valid"),
        ("in_range", 101.5, "valid"),
        ("breakout", 103.0, "valid"),
        ("failed", 97.0, "valid"),
    ]

    def _run(self, live_price, quote_quality):
        return compute_live_entry_assessment(
            official_close=100.0,
            official_trade_signal="buy",
            official_setup_type="breakout",
            entry_low=100.0,
            entry_high=102.0,
            stop_price=96.0,
            target1=110.0,
            signal_date=date.today(),
            live_price=live_price,
            live_price_time="10:00:00",
            quote_quality=quote_quality,
            intraday_volume=3000.0,
            avg_20d_volume=3000.0,
        )

    def test_LE24_monitoring_is_shadow(self):
        a = self._run(None, "unknown")
        assert a.is_shadow is True

    def test_LE24b_breakout_is_shadow(self):
        a = self._run(103.0, "valid")
        assert a.is_shadow is True

    def test_LE24c_failed_is_shadow(self):
        a = self._run(97.0, "valid")
        assert a.is_shadow is True


class TestLE25_ReasonNonEmpty:
    """LE25: reason_vs_official is always non-empty."""

    def test_LE25_monitoring_has_reason(self):
        a = compute_live_entry_assessment(
            official_close=100.0,
            official_trade_signal="buy",
            official_setup_type="breakout",
            entry_low=100.0,
            entry_high=102.0,
            stop_price=96.0,
            target1=110.0,
            signal_date=date.today(),
            live_price=None,
            live_price_time=None,
            quote_quality="unknown",
            intraday_volume=None,
            avg_20d_volume=None,
        )
        assert len(a.reason_vs_official) > 0

    def test_LE25b_all_states_have_reason(self):
        for live_price, quality in [
            (None, "unknown"),
            (101.0, "stale"),
            (97.0, "valid"),
            (103.0, "valid"),
            (99.0, "valid"),
            (106.0, "valid"),
        ]:
            a = compute_live_entry_assessment(
                official_close=100.0,
                official_trade_signal="buy",
                official_setup_type="breakout",
                entry_low=100.0,
                entry_high=102.0,
                stop_price=96.0,
                target1=110.0,
                signal_date=date.today(),
                live_price=live_price,
                live_price_time="10:00:00" if live_price else None,
                quote_quality=quality,
                intraday_volume=3000.0,
                avg_20d_volume=3000.0,
            )
            assert (
                len(a.reason_vs_official) > 0
            ), f"Empty reason for price={live_price}, quality={quality}"
