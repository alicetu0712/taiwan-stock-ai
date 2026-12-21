"""
dashboard/components.py — Shared display-only UI components for data freshness labeling.

DESIGN CONSTRAINTS:
- Pure display: no DB queries, no HTTP requests, no session state mutations.
- date.today() is used ONLY to compute staleness gap — never to represent data currency.
- All functions are Unknown-safe: None inputs → "未確認" text, never raises.
- Do not import production modules at module level (lazy imports only where needed).
- Callers supply all data values; this module never fetches them independently.
"""

from __future__ import annotations

from datetime import date as _date, datetime as _datetime
from typing import Literal

import streamlit as st

# ── Snapshot freshness configuration ────────────────────────────────────────
# Configurable schedule window for daily position snapshot cron.
SNAPSHOT_SCHEDULE_START: tuple[int, int] = (16, 30)   # (hour, minute) CST
SNAPSHOT_SCHEDULE_COMPLETE: tuple[int, int] = (17, 30)  # (hour, minute) CST

SnapshotFreshnessState = Literal[
    "not_yet_update_time",
    "scheduler_running",
    "waiting_or_running_unconfirmed",
    "snapshot_updated",
    "snapshot_not_updated",
    "scheduler_failed",
    "holiday",
    "cannot_confirm",
]

# ExecutionLog.status values the pipeline actually writes (plus synthetic "running").
# "running" is only produced if a caller explicitly records an in-progress state;
# the pipeline writes status at completion, so in practice it is None/success/
# failed/data_unavailable.
ExecLogStatus = Literal["running", "success", "failed", "data_unavailable"]

_FRESHNESS_ICON: dict[str, str] = {
    "not_yet_update_time": "⏳",
    "scheduler_running": "🔄",
    "waiting_or_running_unconfirmed": "⏳",
    "snapshot_updated": "✓",
    "snapshot_not_updated": "⚠️",
    "scheduler_failed": "⛔",
    "holiday": "📅",
    "cannot_confirm": "❓",
}


def snapshot_freshness_state(
    latest_snapshot_date: _date | None,
    today: _date,
    now_taiwan: _datetime,
    is_trading_day: bool | None,
    exec_log_status: str | None = None,
    *,
    last_expected_trading_day: _date | None = None,
    schedule_start: tuple[int, int] = SNAPSHOT_SCHEDULE_START,
    schedule_complete: tuple[int, int] = SNAPSHOT_SCHEDULE_COMPLETE,
) -> tuple[SnapshotFreshnessState, str]:
    """Return (state_key, caption) for today's position snapshot status.

    Inputs (all supplied by the caller — this function performs no DB/HTTP access):
      latest_snapshot_date   Most recent PositionDailySnapshot date, or None.
      today                  Caller's notion of "today" (trade date).
      now_taiwan             Current CST datetime (for schedule-window checks).
      is_trading_day         True / False / None (None = calendar unavailable).
      exec_log_status        Today's ExecutionLog.status, or None if no row exists.
                             One of: running / success / failed / data_unavailable.
      last_expected_trading_day
                             On a holiday, the most recent trading day whose snapshot
                             should already exist — used to flag a missing back-snapshot.

    Decision rules (B/C/D C2):
      * "排程執行中" is claimed ONLY when ExecutionLog says so (status="running").
        The 16:30–17:30 clock window alone is NOT sufficient — during the window with
        no confirming ExecutionLog we report "等待排程或執行中（無法確認）".
      * "排程失敗" is driven ONLY by a written ExecutionLog failure status.
      * "排程完成但快照未更新" requires ExecutionLog success/data_unavailable + no snapshot.
      * On a holiday we still check whether the last expected trading day's snapshot is
        missing and surface that, rather than unconditionally saying "非交易日".
    """
    if is_trading_day is None:
        return "cannot_confirm", "❓ 快照狀態無法確認（日曆服務不可用）"

    if not is_trading_day:
        # Non-trading day — but a prior trading day's snapshot may still be missing.
        if (
            last_expected_trading_day is not None
            and (
                latest_snapshot_date is None
                or latest_snapshot_date < last_expected_trading_day
            )
        ):
            exp = last_expected_trading_day.strftime("%Y-%m-%d")
            last_str = (
                latest_snapshot_date.strftime("%Y-%m-%d")
                if latest_snapshot_date
                else "無"
            )
            return (
                "snapshot_not_updated",
                f"⚠️ 非交易日；最近應更新交易日（{exp}）快照仍缺（最後更新：{last_str}）",
            )
        return "holiday", "📅 非交易日，快照更新於下一交易日"

    # ── Trading day ──────────────────────────────────────────────────────────
    if latest_snapshot_date is not None and latest_snapshot_date >= today:
        return "snapshot_updated", "✓ 今日持倉快照已更新"

    now_hm = (now_taiwan.hour, now_taiwan.minute)

    if now_hm < schedule_start:
        h, m = schedule_start
        return "not_yet_update_time", f"⏳ 排程尚未開始（預計 {h:02d}:{m:02d} 後更新）"

    # In or after the schedule window, today's snapshot still absent.
    norm = (exec_log_status or "").strip().lower()

    if norm == "failed":
        return "scheduler_failed", "⛔ 今日排程執行失敗（ExecutionLog 回報 failed）"

    if norm in ("success", "data_unavailable"):
        last_str = (
            latest_snapshot_date.strftime("%Y-%m-%d") if latest_snapshot_date else "無"
        )
        return (
            "snapshot_not_updated",
            f"⚠️ 排程已完成但今日持倉快照未更新（最後更新：{last_str}）",
        )

    if norm == "running":
        return "scheduler_running", "🔄 排程執行中（ExecutionLog 回報 running）"

    # No conclusive ExecutionLog — do NOT infer "running" from the clock alone.
    return (
        "waiting_or_running_unconfirmed",
        "⏳ 等待排程或執行中（無法確認；今日尚無 ExecutionLog 完成紀錄）",
    )

_CSS_INJECTED = False


def _inject_css() -> None:
    global _CSS_INJECTED
    if _CSS_INJECTED:
        return
    st.markdown(
        """<style>
.fr-anchor {
    display: inline-flex;
    gap: 10px;
    align-items: center;
    flex-wrap: wrap;
    font-size: 0.72rem;
    color: #78909c;
    padding: 3px 10px;
    background: rgba(0,0,0,0.03);
    border-radius: 4px;
    margin: 2px 0 6px;
}
.fr-stale { color: #ff7043; font-weight: 600; }
.fr-current { color: #66bb6a; }
.fr-unknown { color: #9e9e9e; font-style: italic; }
.fr-warning-banner {
    background: rgba(255,112,67,0.08);
    border-left: 3px solid #ff7043;
    border-radius: 0 6px 6px 0;
    padding: 7px 12px;
    font-size: 0.8rem;
    color: #bf360c;
    margin: 4px 0 10px;
}
.fr-eod-badge {
    font-size: 0.65rem;
    color: #9e9e9e;
    text-transform: uppercase;
    letter-spacing: 0.04em;
}
.research-banner {
    background: #fef2f2;
    border: 2px solid #dc2626;
    border-radius: 6px;
    padding: 10px 14px;
    margin-bottom: 12px;
}
.research-banner-compact {
    background: #fff3e0;
    border-left: 3px solid #ff9800;
    border-radius: 0 4px 4px 0;
    padding: 5px 12px;
    margin-bottom: 8px;
    font-size: 0.8rem;
    color: #e65100;
}
</style>""",
        unsafe_allow_html=True,
    )
    _CSS_INJECTED = True


def _staleness_days(as_of) -> int:
    """
    Calendar-day gap between as_of and today.
    Returns -1 if as_of is None or cannot be parsed.
    NOTE: Returns calendar days, not trading days. Used for display only.
    """
    if as_of is None:
        return -1
    try:
        if isinstance(as_of, str):
            as_of = _date.fromisoformat(as_of[:10])
        elif hasattr(as_of, "date"):
            as_of = as_of.date()
        today = _date.today()
        if as_of >= today:
            return 0
        return (today - as_of).days
    except Exception:
        return -1


def data_freshness_banner(
    as_of_date,
    staleness_days: int = -1,
    source_label: str = "資料",
    *,
    compact: bool = False,
) -> None:
    """
    Render an inline data freshness indicator.

    Args:
        as_of_date: Latest date for which data is available. Pass None → "未確認".
        staleness_days: Pre-computed calendar-day lag. Pass -1 to auto-compute.
        source_label: Label prefix, e.g. "AI 訊號", "K 線", "股價".
        compact: If True, render as inline span without border/padding.
    """
    _inject_css()
    if staleness_days == -1:
        staleness_days = _staleness_days(as_of_date)

    if as_of_date is None or staleness_days == -1:
        html = (
            f'<span class="fr-anchor">'
            f'<span class="fr-unknown">{source_label}日期：未確認</span>'
            f"</span>"
        )
        st.markdown(html, unsafe_allow_html=True)
        return

    d_str = str(as_of_date)[:10]

    if staleness_days == 0:
        inner = f'<span class="fr-current">✓ {source_label}截至：{d_str}</span>'
        wrapper_class = "fr-anchor"
    elif staleness_days == 1:
        inner = (
            f'<span class="fr-stale">'
            f"⚠ {source_label}截至：{d_str}（前一交易日）"
            f"</span>"
        )
        wrapper_class = "fr-anchor"
    else:
        inner = (
            f'<span class="fr-stale">'
            f"⚠ {source_label}截至：{d_str}（落後 {staleness_days} 天）"
            f"</span>"
        )
        wrapper_class = "fr-warning-banner" if not compact else "fr-anchor"

    if wrapper_class == "fr-warning-banner":
        st.markdown(
            f'<div class="{wrapper_class}">{inner}'
            f' <span style="color:#9e9e9e;font-size:0.7rem">· 每日 16:00 後更新</span>'
            f"</div>",
            unsafe_allow_html=True,
        )
    else:
        st.markdown(
            f'<span class="{wrapper_class}">{inner}</span>',
            unsafe_allow_html=True,
        )


def eod_disclaimer_badge() -> None:
    """
    Render a small 'EOD data — not real-time' badge.
    Use on pages showing historical price charts (T2 看盤, T7 個股).
    """
    _inject_css()
    st.markdown(
        '<span class="fr-eod-badge fr-anchor">'
        "📊 EOD 收盤資料 · 非即時 · 每日 16:00 後更新"
        "</span>",
        unsafe_allow_html=True,
    )


def research_only_banner(
    protocol_version: str = "",
    cutoff_date=None,
    *,
    compact: bool = False,
) -> None:
    """
    Render a prominent 'research only' banner.

    Args:
        protocol_version: e.g. MODEL_VERSION = "v8.0".
        cutoff_date: IS/OOS split date (RESEARCH_CUTOFF_DATE or its string form).
        compact: If True, render as narrow strip (for per-tab use).

    Usage:
        research_only_banner(protocol_version="v8.0", cutoff_date="2026-10-09")
    """
    _inject_css()
    version_str = f"模型版本：{protocol_version}" if protocol_version else ""
    cutoff_str = f"研究截止：{cutoff_date}" if cutoff_date else ""
    meta = "　".join(filter(None, [version_str, cutoff_str]))

    if compact:
        meta_html = (
            f' <span style="color:#9e9e9e;font-size:0.7rem">· {meta}</span>'
            if meta
            else ""
        )
        st.markdown(
            f'<div class="research-banner-compact">'
            f"🔬 <b>研究用途</b>｜非正式交易推薦{meta_html}"
            f"</div>",
            unsafe_allow_html=True,
        )
    else:
        meta_html = (
            f' <span style="color:#9e9e9e;font-size:0.76rem">{meta}</span>'
            if meta
            else ""
        )
        st.markdown(
            f'<div class="research-banner">'
            f'<span style="color:#dc2626;font-weight:700;font-size:0.85rem">'
            f"🔬 研究用途｜非正式交易推薦</span>{meta_html}<br>"
            f'<span style="color:#7f1d1d;font-size:0.78rem">'
            f"此頁面為策略研究記錄，不代表當前 AI 交易建議，不構成買賣指令。"
            f"歷史回測結果不代表實際交易績效。Shadow 模式尚未啟用於正式決策。"
            f"</span></div>",
            unsafe_allow_html=True,
        )


def chart_freshness_header(
    chart_max_date,
    analysis_date=None,
) -> None:
    """
    Render freshness header for K-line charts.

    IMPORTANT:
        chart_max_date MUST come from the actual chart data
        (e.g. price_df["date"].max()), NOT from date.today() or a global DB query.
        This function computes staleness as the gap between chart_max_date and today.

    Args:
        chart_max_date: Latest date in the chart's price DataFrame.
                        May be a date, str, or None.
        analysis_date: Date of the most recent AnalysisResult for this stock.
                       May be a date, str, or None.
    """
    _inject_css()

    if chart_max_date is None:
        st.markdown(
            '<div class="fr-anchor">'
            '<span class="fr-unknown">K 線資料時間未確認</span>'
            ' <span class="fr-eod-badge">· EOD · 非即時</span>'
            "</div>",
            unsafe_allow_html=True,
        )
        return

    d_str = str(chart_max_date)[:10]
    lag = _staleness_days(chart_max_date)

    if lag == 0:
        price_part = (
            f'<span class="fr-current">K 線資料截至：<b>{d_str}</b> 收盤</span>'
        )
        stale_msg = ""
    elif lag == 1:
        price_part = f'<span class="fr-stale">K 線資料截至：<b>{d_str}</b> 收盤</span>'
        stale_msg = ' · <span class="fr-stale">落後 1 天</span>'
    elif lag > 1:
        price_part = f'<span class="fr-stale">K 線資料截至：<b>{d_str}</b> 收盤</span>'
        stale_msg = f' · <span class="fr-stale">⚠ 落後 {lag} 天</span>'
    else:
        price_part = (
            f'<span class="fr-unknown">K 線資料截至：{d_str}（日期格式未確認）</span>'
        )
        stale_msg = ""

    analysis_part = ""
    if analysis_date is not None:
        a_str = str(analysis_date)[:10]
        analysis_part = f' · <span style="color:#78909c">技術分析：{a_str}</span>'

    st.markdown(
        f'<div class="fr-anchor">'
        f"{price_part}"
        f"{analysis_part}"
        f"{stale_msg}"
        f' · <span class="fr-eod-badge">EOD · 非即時</span>'
        f"</div>",
        unsafe_allow_html=True,
    )
