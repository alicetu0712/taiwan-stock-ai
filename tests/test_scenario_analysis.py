"""
tests/test_scenario_analysis.py — Scenario Analysis unit tests.
SA01-SA18: covers chart builder, scenario paths, date helpers, and scenario cards.
"""

from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from dashboard._pages.scenario_analysis import (
    SCENARIO_PATH_DAYS,
    build_ohlcv_chart,
    next_biz_days,
    scenario_cards_html,
    scenario_paths,
)

# ── Fixtures ──────────────────────────────────────────────────────────────────


def _make_ohlcv(n: int = 60) -> pd.DataFrame:
    """Return a minimal OHLCV DataFrame with n rows (string dates)."""
    from datetime import timedelta

    rows = []
    d = datetime(2026, 9, 1)
    for i in range(n):
        c = 100.0 + i * 0.3
        rows.append(
            {
                "date": d.strftime("%Y-%m-%d"),
                "open": c - 0.5,
                "high": c + 1.0,
                "low": c - 1.0,
                "close": c,
                "volume": 1000 + i * 10,
                "change_pct": 0.3,
            }
        )
        d += timedelta(days=1)
    return pd.DataFrame(rows)


def _r_full() -> dict:
    return {
        "price": 100.0,
        "entry_low": 98.0,
        "entry_high": 102.0,
        "stop_price": 94.0,
        "target1": 112.0,
        "target2": 120.0,
        "setup_type": "breakout",
        "price_date": "2026-11-01",
        "sid": "2330",
    }


def _r_minimal() -> dict:
    return {
        "price": 100.0,
        "stop_price": 94.0,
        "target1": 112.0,
        "sid": "2330",
    }


# ── SA01-SA05: next_biz_days ──────────────────────────────────────────────────


def test_SA01_next_biz_days_returns_n_dates():
    result = next_biz_days("2026-12-07", 10)  # Monday
    assert len(result) == 10


def test_SA02_next_biz_days_skips_weekends():
    # 2026-12-11 is a Friday; Saturday and Sunday should be skipped
    result = next_biz_days("2026-12-11", 1)
    # Next biz day after Friday 2026-12-11 is Monday 2026-12-14
    assert result[0] == "2026-12-14"


def test_SA03_next_biz_days_all_weekdays():
    result = next_biz_days("2026-12-01", 20)
    for d_str in result:
        d = datetime.strptime(d_str, "%Y-%m-%d")
        assert d.weekday() < 5, f"{d_str} is a weekend"


def test_SA04_next_biz_days_default_length():
    result = next_biz_days("2026-12-01")
    assert len(result) == SCENARIO_PATH_DAYS


def test_SA05_next_biz_days_all_strings():
    result = next_biz_days("2026-12-01", 5)
    for d in result:
        assert isinstance(d, str)
        datetime.strptime(d, "%Y-%m-%d")  # parses without error


# ── SA06-SA10: scenario_paths ─────────────────────────────────────────────────


def test_SA06_scenario_paths_length():
    a, b, c = scenario_paths(100.0, 94.0, 112.0, 120.0, 20)
    assert len(a) == 21
    assert len(b) == 21
    assert len(c) == 21


def test_SA07_scenario_paths_start_at_last_close():
    a, b, c = scenario_paths(100.0, 94.0, 112.0, 120.0, 20)
    assert a[0] == pytest.approx(100.0)
    assert b[0] == pytest.approx(100.0)
    assert c[0] == pytest.approx(100.0)


def test_SA08_scenario_a_ends_above_start():
    a, _, _ = scenario_paths(100.0, 94.0, 112.0, 120.0, 20)
    assert a[-1] > a[0], "Breakout scenario should end above last_close"


def test_SA09_scenario_c_ends_below_stop():
    _, _, c = scenario_paths(100.0, 94.0, 112.0, None, 20)
    # C target = stop_p * 0.95 = 94 * 0.95 = 89.3
    assert c[-1] < 94.0, "Breakdown scenario should end below stop"


def test_SA10_scenario_no_stop_no_t1_does_not_crash():
    a, b, c = scenario_paths(100.0, None, None, None, 20)
    assert len(a) == 21
    assert len(b) == 21
    assert len(c) == 21


# ── SA11-SA14: build_ohlcv_chart ─────────────────────────────────────────────


def test_SA11_chart_returns_none_for_empty_df():
    with patch("dashboard.loaders.load_price_chart_data") as mock_load:
        mock_load.return_value = pd.DataFrame()
        result = build_ohlcv_chart("2330", _r_full())
    assert result is None


def test_SA12_chart_returns_figure_for_valid_data():
    import plotly.graph_objects as go

    df = _make_ohlcv(150)  # 150 days for MA60 warm-up
    with patch("dashboard.loaders.load_price_chart_data") as mock_load:
        mock_load.return_value = df
        result = build_ohlcv_chart("2330", _r_full())
    assert isinstance(result, go.Figure)


def test_SA13_chart_has_candlestick_trace():
    df = _make_ohlcv(150)
    with patch("dashboard.loaders.load_price_chart_data") as mock_load:
        mock_load.return_value = df
        fig = build_ohlcv_chart("2330", _r_full())
    trace_types = [type(t).__name__ for t in fig.data]
    assert "Candlestick" in trace_types


def test_SA14_chart_has_ma_traces():
    df = _make_ohlcv(150)
    with patch("dashboard.loaders.load_price_chart_data") as mock_load:
        mock_load.return_value = df
        fig = build_ohlcv_chart("2330", _r_full())
    scatter_names = [t.name for t in fig.data if hasattr(t, "name")]
    # Both MA5 and MA60 should be present (150 rows > 60)
    assert any("MA5" in str(n) for n in scatter_names)
    assert any("MA60" in str(n) for n in scatter_names)


# ── SA15-SA16: scenario toggles in chart ─────────────────────────────────────


def test_SA15_chart_excludes_scenario_a_when_disabled():
    df = _make_ohlcv(150)
    with patch("dashboard.loaders.load_price_chart_data") as mock_load:
        mock_load.return_value = df
        fig = build_ohlcv_chart(
            "2330", _r_full(), show_a=False, show_b=True, show_c=True
        )
    names = [t.name for t in fig.data if hasattr(t, "name")]
    assert not any("突破" in str(n) for n in names)
    assert any("回撤" in str(n) for n in names)


def test_SA16_chart_excludes_scenario_c_when_disabled():
    df = _make_ohlcv(150)
    with patch("dashboard.loaders.load_price_chart_data") as mock_load:
        mock_load.return_value = df
        fig = build_ohlcv_chart(
            "2330", _r_full(), show_a=True, show_b=True, show_c=False
        )
    names = [t.name for t in fig.data if hasattr(t, "name")]
    assert not any("跌破" in str(n) for n in names)


# ── SA17-SA18: scenario_cards_html ───────────────────────────────────────────


def test_SA17_scenario_cards_html_non_empty_with_full_data():
    html = scenario_cards_html(_r_full())
    assert len(html) > 0
    assert "突破" in html
    assert "回撤" in html
    assert "跌破" in html


def test_SA18_scenario_cards_html_empty_when_missing_stop():
    r = {"price": 100.0, "target1": 112.0}  # no stop_price
    html = scenario_cards_html(r)
    assert html == ""
