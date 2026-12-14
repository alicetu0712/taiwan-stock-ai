"""
candidate_strategy_validation.py — 下一代策略驗證頁面

顯示 C1 / C2 / C3 候選策略的前向績效收集狀態與統計。
資料來源：candidate_strategy_signals 表，每日 16:30 收集。

嚴格限制：
  - 不影響 V8.0 訊號或評分
  - 歷史研究結論 ≠ 已驗證優勢（僅供參考）
  - 前向樣本 < 10 時顯示 INSUFFICIENT_DATA，不填 0%
  - forward 樣本採 "登記日（2026-12-14）後首次出現" 為基準
"""

from __future__ import annotations

import logging
from datetime import date

import streamlit as st

logger = logging.getLogger(__name__)

REGISTRATION_DATE = date(2026, 12, 14)

STRATEGY_META = {
    "C2": {
        "label": "C2 — 高 RS60 突破型",
        "desc": "V8.0 strong_buy 且 RS60 ≤ Q1 分位（市場相對強度前段）的突破訊號。",
        "lock_date": REGISTRATION_DATE,
        "historical_note": (
            "歷史回測（S73A.2）：樣本群聚後統計不顯著；"
            "此前向窗口為首次完整獨立驗證，結論待定。"
        ),
    },
    "C3": {
        "label": "C3 — V8.0 high_quality 子集",
        "desc": "V8.0 strong_buy 且 total_score ≥ 70 分。",
        "lock_date": REGISTRATION_DATE,
        "historical_note": (
            "歷史研究（S44）顯示高分組 alpha 略正，但樣本重疊 V8 訓練集，"
            "不可視為 OOS 驗證。"
        ),
    },
    "C1": {
        "label": "C1 — 純 V8.0 strong_buy",
        "desc": "V8.0 strong_buy 訊號全集（無額外過濾條件），作為基線對照。",
        "lock_date": REGISTRATION_DATE,
        "historical_note": (
            "V8.0 OOS 實證：-0.56% net return（S41），"
            "策略有效性仍 SIGNIFICANCE_INCONCLUSIVE。"
        ),
    },
}


def _fmt_pct(val: float | None, suffix: str = "%") -> str:
    if val is None:
        return "—"
    sign = "+" if val > 0 else ""
    return f"{sign}{val:.2f}{suffix}"


def _fmt_n(n: int) -> str:
    return str(n) if n else "0"


def _status_badge(status: str) -> str:
    colors = {
        "SUFFICIENT": ("#e8f5e9", "#2e7d32"),
        "PRELIMINARY": ("#fff8e1", "#f57f17"),
        "INSUFFICIENT_DATA": ("#f3f4f6", "#9e9e9e"),
    }
    bg, fg = colors.get(status, ("#f3f4f6", "#9e9e9e"))
    return (
        f'<span style="background:{bg};color:{fg};font-size:0.6rem;'
        f'font-weight:700;padding:2px 8px;border-radius:4px">{status}</span>'
    )


def _metric_row(label: str, val: str, is_key: bool = False) -> str:
    weight = "700" if is_key else "400"
    return (
        f'<div style="display:flex;justify-content:space-between;'
        f'padding:3px 0;border-bottom:1px solid #f0f0f0">'
        f'<span style="font-size:0.72rem;color:#555">{label}</span>'
        f'<span style="font-size:0.72rem;font-weight:{weight};color:#333">{val}</span>'
        f"</div>"
    )


def _render_strategy_block(strategy_id: str, metrics, today: date) -> None:
    meta = STRATEGY_META[strategy_id]
    days_since = (today - REGISTRATION_DATE).days

    with st.container():
        # Header
        st.html(
            f'<div style="border:1px solid #e0e0e0;border-radius:8px;padding:12px 14px;margin-bottom:12px">'
            f'<div style="display:flex;align-items:center;gap:8px;margin-bottom:8px">'
            f'<span style="font-size:0.9rem;font-weight:800;color:#1a1a2e">{meta["label"]}</span>'
            f"{_status_badge(metrics.data_status)}"
            f"</div>"
            f'<div style="font-size:0.72rem;color:#666;margin-bottom:8px">{meta["desc"]}</div>'
            f'<div style="font-size:0.65rem;color:#9e9e9e">'
            f"登記日：{REGISTRATION_DATE} · 距今 {days_since} 天 · "
            f"收集筆數：{_fmt_n(metrics.n_total)}"
            f"</div>"
            f"</div>"
        )

        col_20, col_60 = st.columns(2)
        with col_20:
            st.markdown("**20 交易日**")
            if metrics.n_mature_20td > 0:
                rows_html = ""
                rows_html += _metric_row(
                    "成熟樣本", _fmt_n(metrics.n_mature_20td), True
                )
                rows_html += _metric_row(
                    "平均淨報酬", _fmt_pct(metrics.avg_net_return_20td)
                )
                rows_html += _metric_row("平均 Alpha", _fmt_pct(metrics.avg_alpha_20td))
                if metrics.ci_alpha_20td_lo is not None:
                    ci_str = f"[{_fmt_pct(metrics.ci_alpha_20td_lo)}, {_fmt_pct(metrics.ci_alpha_20td_hi)}]"
                    rows_html += _metric_row("Alpha 95% CI", ci_str)
                rows_html += _metric_row("勝率", _fmt_pct(metrics.win_rate_20td))
                rows_html += _metric_row("期望值", _fmt_pct(metrics.expectancy_20td))
                rows_html += _metric_row(
                    "盈虧比",
                    (
                        f"{metrics.profit_factor_20td:.2f}"
                        if metrics.profit_factor_20td
                        else "—"
                    ),
                )
                rows_html += _metric_row(
                    "最大回撤", _fmt_pct(metrics.max_drawdown_20td)
                )
                st.html(
                    f'<div style="background:#fafafa;border-radius:6px;padding:8px">{rows_html}</div>'
                )
            else:
                st.caption("樣本未達成熟（INSUFFICIENT_DATA）")

        with col_60:
            st.markdown("**60 交易日**")
            if metrics.n_mature_60td > 0:
                rows_html = ""
                rows_html += _metric_row(
                    "成熟樣本", _fmt_n(metrics.n_mature_60td), True
                )
                rows_html += _metric_row(
                    "平均淨報酬", _fmt_pct(metrics.avg_net_return_60td)
                )
                rows_html += _metric_row("平均 Alpha", _fmt_pct(metrics.avg_alpha_60td))
                rows_html += _metric_row("勝率", _fmt_pct(metrics.win_rate_60td))
                rows_html += _metric_row("期望值", _fmt_pct(metrics.expectancy_60td))
                rows_html += _metric_row(
                    "盈虧比",
                    (
                        f"{metrics.profit_factor_60td:.2f}"
                        if metrics.profit_factor_60td
                        else "—"
                    ),
                )
                rows_html += _metric_row(
                    "最大回撤", _fmt_pct(metrics.max_drawdown_60td)
                )
                st.html(
                    f'<div style="background:#fafafa;border-radius:6px;padding:8px">{rows_html}</div>'
                )
            else:
                st.caption("樣本未達成熟（INSUFFICIENT_DATA）")

        with st.expander("📜 歷史研究背景（供參考，非 OOS 驗證）", expanded=False):
            st.caption(meta["historical_note"])
            st.caption(
                "⚠️ 歷史研究使用訓練集內資料，不構成已驗證優勢。"
                "唯前向樣本（登記日後）可用於估計真實策略績效。"
            )


def page_candidate_strategy_validation() -> None:
    st.markdown(
        '<div class="section-title">🔬 下一代策略驗證</div>',
        unsafe_allow_html=True,
    )

    st.html(
        '<div style="background:#fff3e0;border-left:3px solid #ef6c00;'
        'padding:8px 12px;border-radius:0 6px 6px 0;margin-bottom:16px">'
        '<span style="font-size:0.68rem;color:#bf360c;font-weight:600">'
        "實驗性追蹤｜前向窗口開放中 · 未達驗證結論前不可視為有效優勢"
        "</span></div>"
    )

    today = date.today()

    # Load metrics
    try:
        from src.database import get_session
        from src.research.candidate_outcome_calculator import get_all_strategy_metrics

        with get_session() as session:
            all_metrics = get_all_strategy_metrics(session)
            last_collection = session.execute(
                __import__("sqlalchemy").text(
                    "SELECT MAX(registered_at) FROM candidate_strategy_signals"
                )
            ).scalar()

    except Exception as e:
        logger.error("Failed to load candidate strategy metrics: %s", e)
        st.error(f"無法載入資料：{e}")
        return

    # Collection summary
    total_signals = sum(m.n_total for m in all_metrics.values())

    col_a, col_b, col_c = st.columns(3)
    with col_a:
        st.metric("追蹤策略數", "3（C1 / C2 / C3）")
    with col_b:
        st.metric("總收集訊號", _fmt_n(total_signals))
    with col_c:
        if last_collection:
            lc_str = str(last_collection)[:16] if last_collection else "—"
            st.metric("最後收集", lc_str)
        else:
            st.metric("最後收集", "尚未執行")

    if total_signals == 0:
        st.info(
            f"尚無前向訊號（登記日 {REGISTRATION_DATE}）。"
            "每日 16:30 自動收集盤後資料。"
        )
        _render_empty_strategies()
        return

    st.divider()

    # Render C2 → C3 → C1
    for sid in ["C2", "C3", "C1"]:
        m = all_metrics.get(sid)
        if m is None:
            from src.research.candidate_outcome_calculator import StrategyMetrics

            m = StrategyMetrics(strategy_id=sid)
        _render_strategy_block(sid, m, today)

    # M0/M1/M2/M3 comparison framework
    _render_m_comparison(all_metrics)

    # Opportunity set comparison section
    st.divider()
    with st.expander("📊 機會母體（Opportunity Universe）", expanded=False):
        st.markdown(
            "機會母體記錄 **所有** V8.0 strong_buy 訊號（strategy_id=OPP），"
            "作為各策略的分母比較基準。配對比較（Paired Comparison）需等候更多成熟樣本。"
        )
        try:
            from sqlalchemy import text

            from src.database import get_session

            with get_session() as session:
                opp_row = session.execute(text("""
                    SELECT COUNT(*) FROM candidate_strategy_signals
                    WHERE strategy_id = 'OPP'
                """)).scalar() or 0
            st.metric("機會母體訊號數", _fmt_n(opp_row))
        except Exception:
            st.caption("機會母體資料尚未建立。")


def _render_empty_strategies() -> None:
    """Show strategy descriptions when no data yet."""
    for sid in ["C2", "C3", "C1"]:
        meta = STRATEGY_META[sid]
        days_since = (date.today() - REGISTRATION_DATE).days

        st.html(
            f'<div style="border:1px solid #e0e0e0;border-radius:8px;padding:12px 14px;margin-bottom:12px">'
            f'<div style="display:flex;align-items:center;gap:8px;margin-bottom:8px">'
            f'<span style="font-size:0.9rem;font-weight:800;color:#1a1a2e">{meta["label"]}</span>'
            f'{_status_badge("INSUFFICIENT_DATA")}'
            f"</div>"
            f'<div style="font-size:0.72rem;color:#666;margin-bottom:8px">{meta["desc"]}</div>'
            f'<div style="font-size:0.65rem;color:#9e9e9e">'
            f"登記日：{REGISTRATION_DATE} · 距今 {days_since} 天 · 尚無前向樣本"
            f"</div>"
            f"</div>"
        )


# ── M0/M1/M2/M3 比較框架狀態 ───────────────────────────────────────────────────

_M_STATUS_COLORS = {
    "COLLECTING": ("#e3f2fd", "#1565c0"),
    "RESEARCH_NOT_READY": ("#fff3e0", "#e65100"),
    "RESEARCH_READY": ("#e8f5e9", "#2e7d32"),
    "INSUFFICIENT_DATA": ("#f3f4f6", "#9e9e9e"),
}

_M_MODELS = [
    {
        "id": "M0",
        "name": "機會母體基準",
        "signal_source": "OPP",
        "desc": "所有 V8.0 strong_buy 等權買入，無篩選。作為所有模型的分母比較基準。",
        "factors": [],
        "status": "COLLECTING",
        "blocker": None,
    },
    {
        "id": "M1",
        "name": "V8.0 規則篩選（現行）",
        "signal_source": "C1,C2,C3",
        "desc": "breakout + near_breakout 型態 + score ≥ 65（V8.0 生產訊號）。",
        "factors": ["F09 MA20乖離", "F10 量比", "F11 RSI14"],
        "status": "COLLECTING",
        "blocker": None,
    },
    {
        "id": "M2",
        "name": "基本面強化篩選",
        "signal_source": "C1,C2,C3",
        "desc": "M1 + F01 TTM EPS > 0 + F02 ROE > 10% + F03 月營收 YoY > 0。",
        "factors": ["F01 TTM EPS", "F02 ROE", "F03 月營收YoY", "F09", "F10", "F11"],
        "status": "RESEARCH_NOT_READY",
        "blocker": "因子閾值尚未預先登記（pre-registration）。實施前必須先鎖定 F01/F02/F03 門檻，否則存在事後調整偏差。",
    },
    {
        "id": "M3",
        "name": "籌碼強化篩選",
        "signal_source": "C1,C2,C3",
        "desc": "M1 + F06 外資5日買超 > 0 + F08 當日三大法人 > 0。",
        "factors": [
            "F06 外資5日",
            "F07 投信5日",
            "F08 三大法人1日",
            "F09",
            "F10",
            "F11",
        ],
        "status": "RESEARCH_NOT_READY",
        "blocker": "因子閾值尚未預先登記。實施前必須先鎖定 F06/F08 門檻（整數、日期、方向），否則存在事後調整偏差。",
    },
]


def _render_m_comparison(all_metrics: dict) -> None:
    """Render M0/M1/M2/M3 comparison framework status."""
    st.divider()
    with st.expander("🧪 M0/M1/M2/M3 因子比較框架（研究規劃）", expanded=False):
        st.html(
            '<div style="background:#e8eaf6;border-left:3px solid #3949ab;'
            'padding:8px 12px;border-radius:0 6px 6px 0;margin-bottom:12px">'
            '<span style="font-size:0.65rem;color:#283593">'
            "此為研究規劃框架，非生產訊號。M2/M3 標記 RESEARCH_NOT_READY，"
            "因子門檻預先登記完成前不得啟動。"
            "</span></div>"
        )

        # Fetch signal counts from DB
        signal_counts: dict = {}
        try:
            from sqlalchemy import text

            from src.database import get_session

            with get_session() as _s:
                opp_n = (
                    _s.execute(
                        text(
                            "SELECT COUNT(*) FROM candidate_strategy_signals WHERE strategy_id='OPP'"
                        )
                    ).scalar()
                    or 0
                )
                c_n = (
                    _s.execute(
                        text(
                            "SELECT COUNT(*) FROM candidate_strategy_signals WHERE strategy_id!='OPP'"
                        )
                    ).scalar()
                    or 0
                )
            signal_counts = {"OPP": opp_n, "C1,C2,C3": c_n}
        except Exception:
            pass

        for m in _M_MODELS:
            bg, fg = _M_STATUS_COLORS.get(m["status"], ("#f3f4f6", "#9e9e9e"))
            n_raw = signal_counts.get(m["signal_source"], 0)

            # Aggregate C1+C2+C3 counts for M1; use raw signal count for others
            if m["id"] == "M1":
                c1 = all_metrics.get("C1")
                c2 = all_metrics.get("C2")
                c3 = all_metrics.get("C3")
                n_total = sum(x.n_total for x in [c1, c2, c3] if x)
            else:
                n_total = n_raw

            status_badge = (
                f'<span style="background:{bg};color:{fg};font-size:0.6rem;'
                f'font-weight:700;padding:2px 8px;border-radius:4px">'
                f'{m["status"]}</span>'
            )

            st.html(
                f'<div style="border:1px solid #e0e0e0;border-radius:8px;'
                f'padding:10px 14px;margin-bottom:10px">'
                f'<div style="display:flex;align-items:center;gap:8px;margin-bottom:6px">'
                f'<span style="font-size:0.85rem;font-weight:800;color:#1a1a2e">'
                f'{m["id"]} — {m["name"]}</span>'
                f"{status_badge}</div>"
                f'<div style="font-size:0.70rem;color:#555;margin-bottom:4px">'
                f'{m["desc"]}</div>'
                f'<div style="font-size:0.63rem;color:#888;margin-bottom:4px">'
                f'因子：{", ".join(m["factors"]) if m["factors"] else "無（純機會宇宙）"}</div>'
                f'<div style="font-size:0.63rem;color:#888">'
                f'訊號來源：{m["signal_source"]} · 收集筆數：{n_total}</div>'
                + (
                    f'<div style="font-size:0.63rem;color:#e65100;margin-top:4px">'
                    f'⛔ 阻塞原因：{m["blocker"]}</div>'
                    if m["blocker"]
                    else ""
                )
                + "</div>"
            )

        st.caption(
            "解鎖 M2/M3 的步驟：(1) 以書面鎖定每個因子的進入門檻與方向（例如 F01 > 0, F02 > 10%）；"
            "(2) 記錄預先登記日期；(3) 重新執行評估。"
            "預先登記後收集的前向樣本才視為 OOS（Out-of-Sample）。"
        )
