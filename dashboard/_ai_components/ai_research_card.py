"""
ai_research_card.py — 可折疊 AI 個股研究卡片

設計原則：
  - MockProvider = 免費規則摘要（無 LLM，無費用）
  - ClaudeProvider = 付費 Claude API（需主動啟用）
  - 防 Streamlit rerun 重複呼叫（st.session_state 鎖）
  - 正式選股訊號與 AI 研究區隔明確
"""

from __future__ import annotations

import logging
import os
from datetime import date
from typing import Optional

import streamlit as st

logger = logging.getLogger(__name__)

_SK = "ai_research"


def _section_html(title: str, body: str, color: str = "#546e7a") -> str:
    if not body:
        body_html = (
            '<span style="color:#bdbdbd;font-size:0.7rem">DATA_INSUFFICIENT</span>'
        )
    elif body.startswith("DATA_INSUFFICIENT"):
        body_html = f'<span style="color:#bdbdbd;font-size:0.7rem">{body}</span>'
    else:
        body_html = f'<span style="color:#333;font-size:0.76rem">{body}</span>'
    return (
        f'<div style="margin-bottom:8px">'
        f'<div style="font-size:0.65rem;font-weight:700;color:{color};'
        f'letter-spacing:.05em;margin-bottom:3px;text-transform:uppercase">{title}</div>'
        f'<div style="line-height:1.6">{body_html}</div>'
        f"</div>"
    )


def _mock_badge() -> str:
    return (
        '<span style="background:#e8eaf6;color:#3949ab;font-size:0.6rem;'
        'font-weight:700;padding:2px 7px;border-radius:4px;margin-left:6px">'
        "免費規則摘要 · 無 LLM 呼叫</span>"
    )


def _claude_badge() -> str:
    return (
        '<span style="background:#e8f5e9;color:#2e7d32;font-size:0.6rem;'
        'font-weight:700;padding:2px 7px;border-radius:4px;margin-left:6px">'
        "Claude API · 付費</span>"
    )


def _error_badge(msg: str) -> str:
    return (
        f'<span style="background:#ffebee;color:#c62828;font-size:0.6rem;'
        f'font-weight:700;padding:2px 7px;border-radius:4px;margin-left:6px">'
        f"ERROR: {msg[:60]}</span>"
    )


def _claude_enable_instructions() -> None:
    """Show how to enable Claude API for real AI analysis."""
    with st.expander("如何啟用 Claude AI 深度分析（付費）", expanded=False):
        st.markdown("""
**啟用步驟：**

1. 前往 [Anthropic Console](https://console.anthropic.com/) 建立 API Key（`sk-ant-...`）
2. 在終端機或 `.env` 設定以下環境變數：
   ```
   ANTHROPIC_API_KEY=sk-ant-your-key-here
   AI_RESEARCH_ENABLED=true
   AI_RESEARCH_BUDGET_USD=10.0   # 每月上限（選填）
   ```
3. 重新啟動 Streamlit

**成本估算：**
- 每次分析約 $0.03 USD（claude-sonnet-4-6）
- 預設每月 $10 USD 上限，自動切換回免費模式
- 24 小時快取：同一股票同一天只呼叫一次

**安全：**
- API Key 只從環境變數讀取，不寫入資料庫、日誌或 UI
- 未設定時，自動使用免費規則摘要
        """)


def render_ai_research_card(
    stock_id: str,
    stock_name: str,
    as_of: Optional[date] = None,
    expanded: bool = False,
) -> None:
    """
    Render collapsible AI research section.
    Call inside a signal card — after official signal sections.
    """
    if as_of is None:
        as_of = date.today()

    with st.expander("🤖 AI 個股研究分析", expanded=expanded):
        # Disclaimer
        st.html(
            '<div style="background:#f3f4f6;border-left:3px solid #90a4ae;'
            'padding:6px 10px;border-radius:0 6px 6px 0;margin-bottom:10px">'
            '<span style="font-size:0.65rem;color:#78909c">'
            "此為輔助研究資訊，不影響正式 V8.0 訊號或評分。"
            "所有分析限於已有資料，DATA_INSUFFICIENT 表示資料不足。"
            "</span></div>"
        )

        result_key = f"{_SK}:{stock_id}:{as_of}"
        loading_key = f"{_SK}:loading:{stock_id}:{as_of}"

        result = st.session_state.get(result_key)

        col_run, col_refresh, col_cost = st.columns([2, 1, 2])
        with col_run:
            if result is None:
                run_clicked = st.button(
                    "📊 產生分析摘要",
                    key=f"ai_run_{stock_id}_{as_of}",
                    help="使用本地資料產生規則摘要（免費，無 API 費用）",
                )
            else:
                run_clicked = False
                st.caption("✓ 已完成")

        with col_refresh:
            refresh_clicked = st.button(
                "↺",
                key=f"ai_refresh_{stock_id}_{as_of}",
                help="清除快取並重新分析",
            )

        with col_cost:
            try:
                from src.services.ai_research_service import get_monthly_usage

                usage = get_monthly_usage()
                if usage["calls"] > 0:
                    day_str = f"今日 ${usage.get('daily_cost_usd', 0):.3f}/${usage.get('daily_budget_usd', 2):.0f}"
                    month_str = (
                        f"本月 ${usage['cost_usd']:.3f}/${usage['budget_usd']:.0f}"
                    )
                    st.caption(f"API：{day_str} · {month_str} USD")
                else:
                    # Show if Claude is enabled
                    has_key = bool(os.environ.get("ANTHROPIC_API_KEY"))
                    is_enabled = (
                        os.environ.get("AI_RESEARCH_ENABLED", "false").lower() == "true"
                    )
                    if not (has_key and is_enabled):
                        st.caption("免費模式")
            except Exception:
                pass

        if refresh_clicked:
            if result_key in st.session_state:
                del st.session_state[result_key]
            try:
                from src.services.ai_research_service import invalidate_cache

                invalidate_cache(stock_id)
            except Exception:
                pass
            result = None
            st.rerun()

        if run_clicked and not st.session_state.get(loading_key, False):
            st.session_state[loading_key] = True
            with st.spinner("分析中…"):
                try:
                    from src.services.ai_research_service import analyze

                    result = analyze(stock_id, as_of)
                    st.session_state[result_key] = result
                except Exception as e:
                    logger.error("AI research error for %s: %s", stock_id, e)
                    st.error(f"分析失敗：{e}")
            st.session_state[loading_key] = False

        if result is None:
            st.caption("點擊「產生分析摘要」以開始。預設為免費規則摘要，無 API 費用。")
            # Show enable instructions if Claude not configured
            has_key = bool(os.environ.get("ANTHROPIC_API_KEY"))
            is_enabled = (
                os.environ.get("AI_RESEARCH_ENABLED", "false").lower() == "true"
            )
            if not (has_key and is_enabled):
                _claude_enable_instructions()
            return

        # Render result
        if result.error:
            badge = _error_badge(result.error)
        elif result.is_mock:
            badge = _mock_badge()
        else:
            badge = _claude_badge()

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
        provider_line = (
            f'<div style="font-size:0.62rem;color:#9e9e9e;margin-bottom:8px">'
            f"基準日：{result.as_of_date}{badge}{quality_badge}"
            f"</div>"
        )

        sections_html = provider_line
        if result.error:
            sections_html += _section_html("❌ 錯誤", result.error, "#c62828")
        else:
            sections_html += _section_html("💡 白話摘要", result.summary, "#1565c0")
            sections_html += _section_html("🔍 值得關注", result.why_notable, "#2e7d32")
            sections_html += _section_html("📊 公司營運", result.financials)
            # Tech + chip merged in display
            tech_chip = result.technicals
            if result.chip_data and not result.chip_data.startswith(
                "DATA_INSUFFICIENT"
            ):
                tech_chip += " " + result.chip_data
            elif result.chip_data.startswith("DATA_INSUFFICIENT") and result.technicals:
                tech_chip += f" 籌碼：{result.chip_data}"
            sections_html += _section_html("📈 技術面及籌碼", tech_chip)
            if result.margin_risk and not result.margin_risk.startswith(
                "DATA_INSUFFICIENT"
            ):
                sections_html += _section_html(
                    "💳 融資融券", result.margin_risk, "#e65100"
                )
            sections_html += _section_html(
                "⬆️ 上漲因素", result.upside_factors, "#2e7d32"
            )
            sections_html += _section_html(
                "⬇️ 下跌風險", result.downside_risks, "#c62828"
            )
            sections_html += _section_html("📢 重大事件", result.events)
            if result.watch_next:
                sections_html += _section_html(
                    "👁️ 接下來觀察", result.watch_next, "#6a1b9a"
                )
            sections_html += (
                f'<div style="font-size:0.6rem;color:#9e9e9e;border-top:1px solid #eee;'
                f'padding-top:6px;margin-top:4px">{result.data_sources}</div>'
            )

        st.html(
            '<div style="background:#fafafa;border:1px solid #e8ecf0;'
            'border-radius:8px;padding:12px 14px">' + sections_html + "</div>"
        )
