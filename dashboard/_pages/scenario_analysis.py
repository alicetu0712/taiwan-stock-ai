"""
dashboard/_pages/scenario_analysis.py — Historical K-line + 3 scenario forward paths.

D1: OHLCV candlestick + MA5/10/20/60 + volume + key levels (entry/stop/T1/T2/signal date)
D2: Three labelled hypothetical scenario paths (A/B/C) toggled by checkboxes
D3: Per-scenario plain-language description cards (Traditional Chinese)
D4: Compact interactive R/R calculator (read-only; full version lives in 部位試算)
D5: Integrated into Decision Center via expander in render_rec_card()

SAFETY CONSTRAINTS
------------------
- Read-only: never writes to any DB table or forward_signals
- No probabilities assigned to scenarios
- All forward paths explicitly labelled as HYPOTHETICAL
- Hypothesis cards are display-only; not persisted anywhere
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Optional

import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots

logger = logging.getLogger(__name__)

_MA_COLORS = {5: "#1565c0", 10: "#7b1fa2", 20: "#e65100", 60: "#00695c"}
_MA_WIDTHS = {5: 1.0, 10: 1.0, 20: 1.5, 60: 1.5}

SCENARIO_PATH_DAYS = 20  # hypothetical forward days


# ── Date helpers ──────────────────────────────────────────────────────────────


def next_biz_days(last_str: str, n: int = SCENARIO_PATH_DAYS) -> list[str]:
    """Return n business-day date strings starting the day after last_str."""
    d = datetime.strptime(last_str, "%Y-%m-%d")
    out: list[str] = []
    while len(out) < n:
        d += timedelta(days=1)
        if d.weekday() < 5:
            out.append(d.strftime("%Y-%m-%d"))
    return out


# ── Scenario path generator ───────────────────────────────────────────────────


def scenario_paths(
    last_close: float,
    stop_p: Optional[float],
    t1: Optional[float],
    t2: Optional[float],
    n: int = SCENARIO_PATH_DAYS,
) -> tuple[list[float], list[float], list[float]]:
    """
    Return three price-path lists (n+1 elements each).
    Index 0 = last_close (shared anchor point), indices 1..n = hypothetical.

    A: gradual upward breakout toward T2 (or T1 × 1.02)
    B: pullback ~55% toward stop, then recovery back to last_close
    C: steady decline toward stop × 0.95 (or last_close × 0.90)
    """
    # Scenario A — breakout
    if t1 and t1 > last_close:
        target_a = t2 if (t2 and t2 > t1) else t1 * 1.02
        a: list[float] = [
            last_close + (target_a - last_close) * i / n for i in range(n + 1)
        ]
    else:
        a = [last_close * (1 + 0.08 * i / n) for i in range(n + 1)]

    # Scenario B — pullback + hold
    if stop_p and t1:
        pb = last_close - (last_close - stop_p) * 0.55
        half = n // 2
        b: list[float] = []
        for i in range(n + 1):
            if i <= half:
                b.append(last_close + (pb - last_close) * i / max(half, 1))
            else:
                b.append(pb + (last_close - pb) * (i - half) / max(n - half, 1))
    else:
        half = n // 2
        b = [
            last_close * (1 - 0.04 * abs(i - half) / max(half, 1)) for i in range(n + 1)
        ]

    # Scenario C — breakdown
    c_target = (stop_p * 0.95) if stop_p else last_close * 0.90
    c: list[float] = [
        last_close + (c_target - last_close) * i / n for i in range(n + 1)
    ]

    return a, b, c


# ── Chart builder (D1 + D2) ──────────────────────────────────────────────────


def build_ohlcv_chart(
    stock_id: str,
    r: dict,
    live_price: Optional[float] = None,
    show_a: bool = True,
    show_b: bool = True,
    show_c: bool = True,
) -> Optional[go.Figure]:
    """
    Build a 2-row plotly figure: candlestick + MA lines (top), volume bars (bottom).
    Overlays entry zone, stop/T1/T2 horizontal levels, signal-date marker.
    When show_a/b/c are True, appends dashed hypothetical forward paths.

    Returns None if no OHLCV data is available for stock_id.
    """
    try:
        import pandas as pd  # noqa: F401

        from dashboard.loaders import load_price_chart_data
    except Exception as exc:
        logger.warning("scenario_analysis: import failed: %s", exc)
        return None

    # Load 150 days for MA60 warm-up; display last 90 days on chart.
    # MA60 requires 60 prior rows — loading only 90 would leave 2/3 of displayed
    # bars with no MA60 value.
    df_full = load_price_chart_data(stock_id, days=150)
    if df_full.empty or len(df_full) < 5:
        return None

    # Moving averages on full 150-row series (warm-up)
    for n in [5, 10, 20, 60]:
        df_full[f"ma{n}"] = df_full["close"].rolling(n).mean()

    # Only display the most recent 90 days (MA60 is now valid for all displayed bars)
    df = df_full.iloc[-90:].reset_index(drop=True)

    fig = make_subplots(
        rows=2,
        cols=1,
        shared_xaxes=True,
        row_heights=[0.72, 0.28],
        vertical_spacing=0.02,
    )

    # Candlesticks
    fig.add_trace(
        go.Candlestick(
            x=df["date"],
            open=df["open"],
            high=df["high"],
            low=df["low"],
            close=df["close"],
            name="K線",
            increasing_line_color="#c62828",
            increasing_fillcolor="#c62828",
            decreasing_line_color="#2e7d32",
            decreasing_fillcolor="#2e7d32",
            line_width=1,
            showlegend=False,
        ),
        row=1,
        col=1,
    )

    # MA lines
    for n, color in _MA_COLORS.items():
        valid_idx = df[f"ma{n}"].dropna().index
        if len(valid_idx) > 0:
            fig.add_trace(
                go.Scatter(
                    x=df["date"].iloc[valid_idx],
                    y=df[f"ma{n}"].iloc[valid_idx],
                    name=f"MA{n}",
                    mode="lines",
                    line=dict(color=color, width=_MA_WIDTHS[n]),
                    showlegend=True,
                ),
                row=1,
                col=1,
            )

    # Volume bars
    vol_colors = [
        "#c62828" if c >= o else "#2e7d32"
        for c, o in zip(df["close"].tolist(), df["open"].tolist())
    ]
    fig.add_trace(
        go.Bar(
            x=df["date"],
            y=df["volume"],
            name="成交量",
            marker_color=vol_colors,
            opacity=0.6,
            showlegend=False,
        ),
        row=2,
        col=1,
    )

    # Key level horizontal lines (via add_hline — no legend entry needed)
    entry_low = r.get("entry_low")
    entry_high = r.get("entry_high")
    stop_p = r.get("stop_price") or r.get("stop_loss_price")
    t1 = r.get("target1")
    t2 = r.get("target2") or r.get("target_price")
    signal_date = r.get("price_date")

    _level_defs = [
        (stop_p, "停損", "#c62828", "dash"),
        (entry_low, "進場下限", "#f57f17", "dot"),
        (entry_high, "進場上限", "#f57f17", "dot"),
        (t1, "T1", "#2e7d32", "dash"),
        (t2, "T2", "#66bb6a", "dashdot"),
    ]
    for val, lbl, col, dash in _level_defs:
        if val is not None:
            fig.add_hline(
                y=val,
                row=1,
                col=1,
                line_color=col,
                line_dash=dash,
                line_width=1,
                annotation_text=f"{lbl} {val:.1f}",
                annotation_font_size=9,
                annotation_font_color=col,
                annotation_position="right",
            )

    # Entry zone shading
    if entry_low is not None and entry_high is not None:
        fig.add_hrect(
            y0=entry_low,
            y1=entry_high,
            fillcolor="rgba(249,168,37,0.08)",
            line_width=0,
            row=1,
            col=1,
        )

    # Signal date vertical marker
    if signal_date is not None and signal_date in df["date"].values:
        fig.add_vline(
            x=signal_date,
            row=1,
            col=1,
            line_color="#f57f17",
            line_dash="dashdot",
            line_width=1.5,
            annotation_text="訊號日",
            annotation_font_size=9,
            annotation_font_color="#f57f17",
        )

    # Latest price annotation
    curr = (
        live_price
        if live_price is not None
        else (df["close"].iloc[-1] if len(df) > 0 else None)
    )
    if curr is not None:
        lbl_txt = f"{'現價' if live_price is not None else '昨收'} {curr:.1f}"
        fig.add_annotation(
            x=df["date"].iloc[-1],
            y=curr,
            text=lbl_txt,
            showarrow=True,
            arrowhead=2,
            arrowcolor="#1565c0",
            font=dict(size=9, color="#1565c0"),
            bgcolor="rgba(255,255,255,0.85)",
            xref="x",
            yref="y",
            row=1,
            col=1,
        )

    # ── D2: Hypothetical scenario paths ──────────────────────────────────────
    # Note: future dates use weekday-only approximation (Taiwan holiday calendar
    # cannot extend beyond last 0050 DailyPrice date, so hypothetical paths
    # unavoidably use this heuristic — paths are explicitly hypothetical).
    last_close = df["close"].iloc[-1]
    last_date_str = df["date"].iloc[-1]
    future = next_biz_days(last_date_str, SCENARIO_PATH_DAYS)
    xs = [last_date_str] + future  # 21 points

    path_a, path_b, path_c = scenario_paths(
        last_close, stop_p, t1, t2, SCENARIO_PATH_DAYS
    )

    # Historical close series used as seed for future MA rolling calculation.
    # We use the last 60 historical closes as the warmup window.
    _hist_closes = df["close"].tolist()
    _ma_seed_window = max(60, len(_hist_closes))
    _hist_seed = _hist_closes[-_ma_seed_window:]

    def _future_mas(
        hyp_prices: list[float],
    ) -> tuple[list[float | None], list[float | None]]:
        """
        Compute MA20/MA60 for the 21 future points (index 0 = last historical).
        Uses historical closes as the rolling-window seed.
        Returns (ma20_vals, ma60_vals) where each is 21 elements, first may be None.
        """
        import statistics

        combined = _hist_seed + hyp_prices[1:]  # seed + 20 future points
        ma20, ma60 = [], []
        for i in range(len(hyp_prices)):  # 21 points
            end_idx = len(_hist_seed) + i
            ma20.append(
                round(statistics.mean(combined[max(0, end_idx - 20) : end_idx + 1]), 2)
                if end_idx >= 19
                else None
            )
            ma60.append(
                round(statistics.mean(combined[max(0, end_idx - 60) : end_idx + 1]), 2)
                if end_idx >= 59
                else None
            )
        return ma20, ma60

    _scenario_traces = [
        (show_a, "A: 突破（假設）", "#2e7d32", path_a),
        (show_b, "B: 回撤（假設）", "#1565c0", path_b),
        (show_c, "C: 跌破（假設）", "#c62828", path_c),
    ]
    for show, name, color, prices in _scenario_traces:
        if show:
            fig.add_trace(
                go.Scatter(
                    x=xs,
                    y=prices,
                    name=name,
                    mode="lines",
                    line=dict(color=color, width=1.5, dash="dash"),
                    opacity=0.8,
                    showlegend=True,
                ),
                row=1,
                col=1,
            )
            # Future MA20 and MA60 per scenario path (hypothetical)
            ma20_fut, ma60_fut = _future_mas(prices)
            sc_prefix = name.split("（")[0]  # "A: 突破" etc.
            for ma_vals, ma_lbl, ma_w in [
                (ma20_fut, "MA20", 1.0),
                (ma60_fut, "MA60", 1.3),
            ]:
                valid_xs = [x for x, v in zip(xs, ma_vals) if v is not None]
                valid_ys = [v for v in ma_vals if v is not None]
                if valid_ys:
                    fig.add_trace(
                        go.Scatter(
                            x=valid_xs,
                            y=valid_ys,
                            name=f"{sc_prefix} {ma_lbl}（假設）",
                            mode="lines",
                            line=dict(color=color, width=ma_w, dash="dot"),
                            opacity=0.4,
                            showlegend=False,
                        ),
                        row=1,
                        col=1,
                    )

    fig.update_layout(
        height=480,
        margin=dict(l=0, r=10, t=10, b=0),
        legend=dict(
            orientation="h",
            y=-0.08,
            font=dict(size=10),
        ),
        plot_bgcolor="white",
        paper_bgcolor="white",
        xaxis_rangeslider_visible=False,
        hovermode="x unified",
        xaxis=dict(showgrid=False),
        yaxis=dict(gridcolor="#f0f0f0", gridwidth=0.5),
        xaxis2=dict(showgrid=False),
        yaxis2=dict(gridcolor="#f0f0f0"),
    )

    return fig


# ── D3: Scenario description cards ───────────────────────────────────────────


def scenario_cards_html(r: dict, live_price: Optional[float] = None) -> str:
    """Return HTML string with three scenario description cards. Empty if data missing."""
    price = r.get("price")
    entry_low = r.get("entry_low")
    entry_high = r.get("entry_high")
    stop_p = r.get("stop_price") or r.get("stop_loss_price")
    t1 = r.get("target1")
    t2 = r.get("target2") or r.get("target_price")
    setup = r.get("setup_type") or "none"
    curr = live_price if live_price is not None else price

    if not (curr and stop_p and t1):
        return ""

    risk_pts = curr - stop_p
    if risk_pts <= 0:
        return ""

    t1_pts = t1 - curr
    stop_pct = round((stop_p - curr) / curr * 100, 1)
    t1_pct = round((t1 - curr) / curr * 100, 1)

    # For breakout setups: Scenario A entry is assumed at the breakout trigger (t1),
    # so R/R should be measured from t1 to t2.  When curr ≈ t1 the pre-breakout
    # upside is near 0, which misleads; use post-breakout R/R if t2 is available.
    is_breakout_setup = "breakout" in setup
    if is_breakout_setup and t2 and (t1 - stop_p) > 0:
        rr = round((t2 - t1) / (t1 - stop_p), 1)
        rr_note = f"進場後（以 {t1:.1f} 為進場基準，目標 {t2:.1f}）"
    else:
        rr = round(t1_pts / risk_pts, 1) if risk_pts > 0 else 0
        rr_note = ""

    e_str = (
        f"{entry_low:.1f}–{entry_high:.1f}"
        if (entry_low and entry_high)
        else f"約 {curr:.1f}"
    )
    t2_str = (
        f"<b>次目標：</b>{t2:.1f}（{round((t2 - curr) / curr * 100, 1):+.1f}%）"
        if t2
        else ""
    )
    rr_col = "#00897b" if rr >= 2.0 else "#ffb300" if rr >= 1.5 else "#e53935"

    if "breakout" in setup:
        setup_note = "突破形態需放量確認（量比建議 ≥1.5×）"
    elif "pullback" in setup:
        setup_note = "回測均線/支撐後反彈，需量縮後K線止跌"
    else:
        setup_note = "觀察成交量配合度"

    b_support = f"{entry_low:.1f}" if entry_low else f"{stop_p:.1f}"
    cs = "border-radius:8px;padding:10px 12px;margin:5px 0"

    return f"""
<div style="margin:8px 0">
  <div style="font-size:0.62rem;font-weight:700;color:#78909c;letter-spacing:.05em;margin-bottom:5px">
    三種假設情境（非預測，僅供情境規劃）
  </div>

  <div style="background:#f1f8e9;border-left:3px solid #2e7d32;{cs}">
    <div style="font-size:0.72rem;font-weight:800;color:#2e7d32;margin-bottom:3px">A — 向上突破</div>
    <div style="font-size:0.71rem;color:#333;line-height:1.65">
      <b>觸發：</b>收盤站上 T1 目標 {t1:.1f}，且成交量明顯放大。<br>
      <b>驗證：</b>{setup_note}。<br>
      <b>停損：</b>{stop_p:.1f}（{stop_pct}%）｜
      <b>T1：</b>{t1:.1f}（{t1_pct:+.1f}%）｜
      <b>R/R：</b><span style="color:{rr_col};font-weight:700">{rr}x</span>{'<span style="font-size:0.65rem;color:#78909c;margin-left:4px">' + rr_note + '</span>' if rr_note else ''}
      {'<br>' + t2_str if t2_str else ''}
    </div>
  </div>

  <div style="background:#e3f2fd;border-left:3px solid #1565c0;{cs}">
    <div style="font-size:0.72rem;font-weight:800;color:#1565c0;margin-bottom:3px">B — 回撤至支撐</div>
    <div style="font-size:0.71rem;color:#333;line-height:1.65">
      <b>觸發：</b>拉回至 {b_support} 附近後量縮守穩，可考慮進場。<br>
      <b>有效性：</b>若收盤跌破停損 {stop_p:.1f} 則此情境失效。<br>
      <b>重新評估：</b>看回到進場區 {e_str} 是否出現量縮支撐K棒。
    </div>
  </div>

  <div style="background:#ffebee;border-left:3px solid #c62828;{cs}">
    <div style="font-size:0.72rem;font-weight:800;color:#c62828;margin-bottom:3px">C — 跌破支撐</div>
    <div style="font-size:0.71rem;color:#333;line-height:1.65">
      <b>觸發：</b>收盤跌破停損 {stop_p:.1f}（{stop_pct}%）。<br>
      <b>建議：</b>若已持有則執行停損；若尚未進場則等待下一機會。<br>
      <b>後續觀察：</b>跌穿後若以量縮K棒回測 {stop_p:.1f} 是否收復（觀察失敗突破形態）。
    </div>
  </div>
</div>"""


# ── D4: Compact R/R calculator ────────────────────────────────────────────────


def _render_rr_calc(stock_id: str, r: dict, live_price: Optional[float]) -> None:
    """Render a compact R/R slider/input inside the scenario section."""
    price = r.get("price")
    stop_p = r.get("stop_price") or r.get("stop_loss_price")
    t1 = r.get("target1")
    if not (price and stop_p and t1):
        return

    default_entry = float(live_price if live_price is not None else price)
    col1, col2 = st.columns(2)
    with col1:
        hyp_entry = st.number_input(
            "假設進場價（NT$）",
            min_value=0.01,
            value=round(default_entry, 1),
            step=0.5,
            format="%.1f",
            key=f"sa_rr_entry_{stock_id}",
        )
    with col2:
        hyp_t1 = st.number_input(
            "T1 目標",
            min_value=0.01,
            value=round(float(t1), 1),
            step=0.5,
            format="%.1f",
            key=f"sa_rr_t1_{stock_id}",
        )

    if hyp_entry > stop_p:
        try:
            from src.services.rr_calculator import compute_rr

            rr_res = compute_rr(hyp_entry, stop_p, hyp_t1)
            rr_gross = rr_res.rr_gross
            rr_net = rr_res.rr_net
        except Exception:
            risk = hyp_entry - stop_p
            upside = hyp_t1 - hyp_entry
            rr_gross = round(upside / risk, 2) if risk > 0 else None
            rr_net = None
        rr_col = (
            "#00897b"
            if (rr_gross or 0) >= 2.0
            else "#ffb300" if (rr_gross or 0) >= 1.5 else "#e53935"
        )
        risk_pct = round((hyp_entry - stop_p) / hyp_entry * 100, 1)
        up_pct = (
            round((hyp_t1 - hyp_entry) / hyp_entry * 100, 1)
            if hyp_t1 > hyp_entry
            else 0
        )
        net_str = f"｜淨 {rr_net}x" if rr_net is not None else ""
        st.html(
            f"<div style='font-size:0.72rem;margin-top:4px'>"
            f"停損 −{risk_pct}% ｜ T1 +{up_pct}% ｜ "
            f"毛 R/R <span style='color:{rr_col};font-weight:800'>{rr_gross}x</span>{net_str}"
            f"<span style='color:#aaa;margin-left:6px;font-size:0.63rem'>"
            f"（僅供參考，不影響正式訊號）</span></div>"
        )
    else:
        st.caption("⚠️ 假設進場價低於停損，R/R 無法計算。")


# ── Main entry point (D5: called from render_rec_card) ───────────────────────


def render_scenario_section(
    stock_id: str,
    r: dict,
    live_price: Optional[float] = None,
) -> None:
    """
    Render the full D1-D4 scenario analysis section inside the Decision Center expander.
    Called from overview.render_rec_card() — no new major tab required.
    """
    st.caption(
        "⚠️ 以下假設情境為情境規劃用途，非價格預測，不代表官方交易建議。"
        "情境走勢由系統依訊號參數自動產生，實際走勢可能完全不同。"
    )

    # D2 toggles
    _c1, _c2, _c3 = st.columns(3)
    with _c1:
        show_a = st.checkbox("A 突破", value=True, key=f"sa_{stock_id}_a")
    with _c2:
        show_b = st.checkbox("B 回撤", value=True, key=f"sa_{stock_id}_b")
    with _c3:
        show_c = st.checkbox("C 跌破", value=True, key=f"sa_{stock_id}_c")

    # D1 + D2: chart
    fig = build_ohlcv_chart(
        stock_id, r, live_price, show_a=show_a, show_b=show_b, show_c=show_c
    )
    if fig is not None:
        st.plotly_chart(fig, use_container_width=True)
    else:
        st.caption(f"⚠️ {stock_id} 的 K 線資料暫時無法載入。")

    # D3: scenario cards
    html = scenario_cards_html(r, live_price)
    if html:
        st.html(html)
    else:
        st.caption("進場區、停損或目標資料不完整，無法產生情境描述。")

    # D4: compact R/R calculator
    st.divider()
    st.caption("**情境試算**（完整版請見「部位試算」）")
    _render_rr_calc(stock_id, r, live_price)
