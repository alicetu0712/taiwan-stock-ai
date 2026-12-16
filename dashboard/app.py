"""
dashboard/app.py — Research Dashboard (6-tab structure)

Tab 1  今日選股  overview.py          — 每日推薦 + 決策卡
Tab 2  盤中觀察  live_monitor.py      — 盤中即時條件評估
Tab 3  我的持股  my_positions.py      — 使用者真實持倉
Tab 4  歷史      reports / scorecard
Tab 5  策略研究  research_backtest / evidence / entry_timing_research（未驗證）
Tab 6  系統設定  guide / data_health / PAPER

資料載入函數位於 dashboard/loaders.py
DB 啟動邏輯位於 dashboard/db.py
"""

import json
import logging
import os
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# ARM64 macOS Python 3.13 workaround: force pandas Timedelta type initialization
# in the main thread before Streamlit spawns any background threads.
# Without this, numpy.timedelta64 type object can be accessed concurrently during
# first initialization, causing a null-pointer SIGSEGV in Timedelta.__new__.
try:
    import pandas as _pd

    _pd.Timedelta(0)
    del _pd
except Exception:
    pass

# 載入 .env（本機開發）；Streamlit Cloud 用 st.secrets
try:
    from dotenv import load_dotenv

    load_dotenv(dotenv_path=Path(__file__).parent.parent / ".env", override=True)
except ImportError:
    pass

# Streamlit secrets → 環境變數（雲端部署）
try:
    import streamlit as _st

    if hasattr(_st, "secrets") and "NEON_URL" in _st.secrets:
        os.environ.setdefault("NEON_URL", _st.secrets["NEON_URL"])
except Exception:
    pass

import streamlit as st  # noqa: E402

# DB bootstrap（必須在所有 page import 之前）
import dashboard.db  # noqa: F401,E402 — registers src.database in sys.modules

logger = logging.getLogger(__name__)

# ── 頁面設定 ──────────────────────────────────────────────────
st.set_page_config(
    page_title="台股 AI 研究平台 v6.8",
    page_icon="📈",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ── 響應式 CSS ────────────────────────────────────────────────
st.markdown(
    """
<style>
* { box-sizing: border-box; }
html, body, [class*="css"] {
    font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
}
#MainMenu, footer { visibility: hidden; }
.setup-banner { color: #000000 !important; }
.setup-banner span { color: #000000 !important; }
.setup-banner span[style*="background"] { color: inherit !important; }

/* ══ 版面 ══ */
/* padding-top 必須 >= headerHeight(3.75rem) 否則 tabs 會被固定 header 蓋住 */
.block-container { padding: 4.5rem 2rem 2rem 2rem !important; max-width: 100% !important; }
.stat-grid { grid-template-columns: repeat(4, 1fr) !important; }
.rec-grid  { display: grid; grid-template-columns: 1fr 1fr; gap: 20px; }

/* ── Tab 文字截斷修正 ──────────────────────────────────────── */
/* 用 div/button 元素限定器（specificity 0,1,1,0）確保蓋過 emotion */
div[data-baseweb="tab-list"] {
    overflow: visible !important;
    margin-bottom: 1.5rem !important;
}
button[data-baseweb="tab"] {
    height: auto !important;
    min-height: 2.5rem !important;
    padding: 8px 16px !important;
    overflow: visible !important;
    line-height: 1.5 !important;
    font-size: 0.85rem !important;
    font-weight: 600 !important;
    white-space: nowrap !important;
}
button[data-baseweb="tab"] p,
button[data-baseweb="tab"] div {
    margin: 0 !important;
    overflow: visible !important;
    line-height: 1.5 !important;
}
button[data-baseweb="tab"][aria-selected="true"] {
    color: #667eea !important;
    border-bottom: 3px solid #667eea !important;
}
.stat-box .stat-val { font-size: 2rem !important; }
.market-card .index-val { font-size: 2.8rem !important; }
section[data-testid="stSidebar"] {
    background: #f5f6fa !important;
    min-width: 210px !important; max-width: 220px !important;
    border-right: 1px solid #e8eaf0 !important;
}
section[data-testid="stSidebar"] p,
section[data-testid="stSidebar"] label,
section[data-testid="stSidebar"] span { color: #444 !important; }

/* ══ 共用元件 ══ */

.market-card {
    background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
    color: white; border-radius: 16px; padding: 22px; margin-bottom: 20px;
}
.market-card .index-val { font-size: 2.4rem; font-weight: 800; line-height: 1; }
.market-card .index-chg { font-size: 1.1rem; opacity: 0.9; margin-top: 4px; }
.market-card .market-meta { font-size: 0.75rem; opacity: 0.65; margin-top: 10px; }

.stat-grid {
    display: grid; grid-template-columns: 1fr 1fr; gap: 12px; margin-bottom: 20px;
}
.stat-box {
    background: white; border-radius: 12px; padding: 18px; text-align: center;
    box-shadow: 0 2px 10px rgba(0,0,0,0.07); border: 1px solid #f0f0f0;
}
.stat-box .stat-val { font-size: 1.8rem; font-weight: 800; color: #1a1a2e; line-height: 1; }
.stat-box .stat-lbl { font-size: 0.72rem; color: #888; margin-top: 5px; }

.rec-card {
    background: #ffffff !important; border-radius: 16px; padding: 18px; margin-bottom: 14px;
    box-shadow: 0 4px 16px rgba(0,0,0,0.12); border: 1px solid #e5e7eb;
    position: relative; overflow: hidden; color: #111827 !important;
}
.rec-card::before {
    content: ''; position: absolute; left: 0; top: 0; bottom: 0;
    width: 5px; border-radius: 16px 0 0 16px;
}
.rec-card.grade-Aplus::before { background: #00c851; }
.rec-card.grade-A::before     { background: #33b5e5; }
.rec-card.grade-B::before     { background: #ffbb33; }
.rec-card.grade-C::before     { background: #ff8800; }

.rec-header { display: flex; justify-content: space-between; align-items: flex-start; margin-bottom: 12px; }
.rec-name   { font-size: 1.25rem; font-weight: 900; color: #111827; letter-spacing: -0.01em; }
.rec-sid    { font-size: 0.82rem; color: #555; margin-top: 3px; font-weight: 600; }
.rec-badge  { display: inline-block; padding: 5px 12px; border-radius: 20px; font-size: 0.8rem; font-weight: 700; color: white; }
.badge-Aplus { background: #00c851; }
.badge-A     { background: #33b5e5; }
.badge-B     { background: #ffbb33; color: #333 !important; }
.badge-C     { background: #ff8800; }

.score-row  { display: flex; align-items: center; gap: 8px; margin: 5px 0; }
.score-lbl  { font-size: 0.72rem; color: #666; width: 52px; flex-shrink: 0; }
.score-bar  { flex: 1; height: 6px; background: #eee; border-radius: 3px; overflow: hidden; }
.score-fill { height: 100%; border-radius: 3px; }
.score-num  { font-size: 0.78rem; font-weight: 700; width: 30px; text-align: right; flex-shrink: 0; }

.tags { display: flex; flex-wrap: wrap; gap: 6px; margin: 10px 0 4px; }
.tag-good  { background: #e8f5e9; color: #2e7d32; border-radius: 20px; padding: 3px 10px; font-size: 0.72rem; font-weight: 500; }
.tag-risk  { background: #fff3e0; color: #e65100; border-radius: 20px; padding: 3px 10px; font-size: 0.72rem; font-weight: 500; }
.tag-watch { background: #e3f2fd; color: #1565c0; border-radius: 20px; padding: 3px 10px; font-size: 0.72rem; font-weight: 500; }

.confidence-row {
    display: flex; align-items: center; justify-content: space-between;
    background: #f8f9fa; border-radius: 8px; padding: 8px 12px; margin-top: 10px;
}
.confidence-lbl { font-size: 0.75rem; color: #666; }
.confidence-val { font-size: 0.9rem; font-weight: 800; }

.history-item {
    display: flex; justify-content: space-between; align-items: center;
    padding: 12px 0; border-bottom: 1px solid #f0f0f0;
}
.history-item:last-child { border-bottom: none; }
.history-date { font-size: 0.75rem; color: #999; }
.history-sid  { font-size: 0.9rem; font-weight: 700; color: #1a1a2e; }

.search-result {
    background: white; border-radius: 12px; padding: 14px; margin: 8px 0;
    box-shadow: 0 2px 8px rgba(0,0,0,0.06); border-left: 4px solid #667eea;
}

.section-title {
    font-size: 1rem; font-weight: 700; color: #1a1a2e;
    margin: 0 0 16px 0; padding-bottom: 8px; border-bottom: 2px solid #f0f0f0;
}

.disclaimer { text-align: center; font-size: 0.65rem; color: #bbb; padding: 8px; margin-top: 16px; }
</style>
""",
    unsafe_allow_html=True,
)


# ── 主程式 ────────────────────────────────────────────────────


def main() -> None:
    from dashboard._pages.data_health import page_data_health
    from dashboard._pages.guide import page_guide, page_settings
    from dashboard._pages.overview import page_today
    from dashboard._pages.reports import page_history, page_search
    from dashboard._pages.research_backtest import page_research_backtest

    if "selected_date" not in st.session_state:
        from dashboard.loaders import (
            load_latest_completed_date,
            load_latest_signal_date,
        )
        from src.core.trading_calendar import effective_trade_date

        try:
            eff = effective_trade_date()
            # Prefer latest_signal_date (valid even for PARTIAL runs like Dec14 timeout)
            # Fall back to latest_completed_date (requires execution_log success)
            latest = load_latest_signal_date() or load_latest_completed_date()
            if latest and latest < eff:
                st.session_state["selected_date"] = latest
            else:
                st.session_state["selected_date"] = eff
        except Exception:
            st.session_state["selected_date"] = date.today()
    sel_date = st.session_state["selected_date"]

    with st.sidebar:
        st.markdown(
            """
        <div style="text-align:center; padding:20px 0 24px 0">
          <div style="font-size:2.5rem">📈</div>
          <div style="font-size:1rem; font-weight:800; color:#1a1a2e; margin-top:6px">台股 AI 研究平台</div>
          <div style="font-size:0.7rem; color:#999; margin-top:3px">v6.8</div>
        </div>
        """,
            unsafe_allow_html=True,
        )
        _new_date = st.date_input(
            "查看日期",
            value=sel_date,
            max_value=date.today(),
            format="YYYY/MM/DD",
            key="sidebar_date_picker",
        )
        if _new_date != sel_date:
            st.session_state["selected_date"] = _new_date
            sel_date = _new_date
            st.rerun()
        # Pipeline status badge for selected date
        try:
            from dashboard.loaders import load_pipeline_status_for_date

            _ps = load_pipeline_status_for_date(sel_date)
            if _ps == "SUCCESS":
                st.caption("✅ 完整執行")
            elif _ps == "PARTIAL_TIMEOUT":
                st.caption("⚠️ 部分完成，觀察用途")
            elif _ps == "PENDING":
                st.caption("⏳ 尚無訊號")
        except Exception:
            pass
        if st.button("🔄 重新整理資料", use_container_width=True):
            st.cache_data.clear()
            st.rerun()
        st.markdown("---")
        try:
            from sqlalchemy import func

            from src.database import MODEL_VERSION as _MV
            from src.database import (
                DailyPrice,
                ForwardSignal,
                Recommendation,
                get_session,
            )

            s = get_session()
            cnt = s.query(func.count(DailyPrice.id)).scalar()
            newest = s.query(func.max(DailyPrice.date)).scalar()
            newest_coverage = (
                s.query(func.count(DailyPrice.stock_id.distinct()))
                .filter(DailyPrice.date == newest)
                .scalar()
                if newest
                else 0
            )
            newest_fs_date = s.query(func.max(ForwardSignal.trade_date)).scalar()
            first_rec = s.query(func.min(Recommendation.date)).scalar()
            # Items 2+3+4: Dynamic coverage check — last 45 days
            # Reference uses last 10 days (excludes today) so warrant expiry
            # (Nov 20) stays outside the window once we're 11+ days past it.
            _forty_five_ago = date.today() - timedelta(days=45)
            _ten_ago = date.today() - timedelta(days=11)
            _cov_rows = (
                s.query(DailyPrice.date, func.count(DailyPrice.stock_id.distinct()))
                .filter(
                    DailyPrice.stock_id != "0050", DailyPrice.date >= _forty_five_ago
                )
                .group_by(DailyPrice.date)
                .order_by(DailyPrice.date)
                .all()
            )
            # Reference count = max over last 10 days only (dynamic, not fixed)
            _ref_rows = [
                (d, c) for d, c in _cov_rows if d >= _ten_ago and d < date.today()
            ]
            s.close()
            _latest_complete = None
            _cov_lag = None
            _missing_sessions: list = []
            if _cov_rows and _ref_rows:
                _ref = max(c for _, c in _ref_rows)
                _threshold_cov = round(_ref * 0.95)
                _pass_dates = sorted(d for d, c in _cov_rows if c >= _threshold_cov)
                if _pass_dates:
                    _latest_complete = _pass_dates[-1]
                    _all_cov = {d: c for d, c in _cov_rows}
                    _dates_after = sorted(d for d in _all_cov if d > _latest_complete)
                    _cov_lag = len(_dates_after)
                    _missing_sessions = [
                        d for d in _dates_after if _all_cov[d] < _threshold_cov
                    ]
            if cnt > 0:
                st.metric("股價資料", f"{cnt:,} 筆")
                if newest:
                    # 以新鮮度色彩標示資料庫最新日期（全域 MAX，非個股日期）
                    from dashboard.components import data_freshness_banner

                    data_freshness_banner(newest, source_label="股價庫", compact=True)
                    if newest_coverage:
                        st.caption(f"覆蓋 {newest_coverage:,} 檔（{newest}）")
                if newest_fs_date:
                    data_freshness_banner(
                        newest_fs_date, source_label="訊號日期", compact=True
                    )
                if first_rec:
                    st.caption(f"研究起始：{first_rec}")
                # Items 2+3+4: Complete market-data date, lag, missing sessions
                if _latest_complete:
                    st.caption(
                        f"完整市場：{_latest_complete}"
                        + (f"（落後 {_cov_lag} 交易日）" if _cov_lag else "")
                    )
                if _missing_sessions:
                    _ms_str = "、".join(str(d) for d in _missing_sessions[:3]) + (
                        " …" if len(_missing_sessions) > 3 else ""
                    )
                    st.caption(f"缺失交易日：{_ms_str}")
                # Item 7: Neon sync status from cron_state.json
                # Shows automated-run result; neon_manual_retry records post-failure
                # manual retries without overwriting original failure record.
                _cron_state_path = Path("data/.cron_state.json")
                if _cron_state_path.exists():
                    try:
                        _cs = json.loads(_cron_state_path.read_text())
                        _cs_status = _cs.get("status", "")
                        _cs_date = _cs.get("scheduled_date", "")
                        _retry = _cs.get("neon_manual_retry")
                        if (
                            "SUCCESS" in _cs_status
                            and "NEON_SYNC_FAILED" not in _cs_status
                        ):
                            st.caption(f"Neon 同步：{_cs_date} ✓")
                        elif (
                            "NEON_SYNC_FAILED" in _cs_status
                            and _retry
                            and _retry.get("success")
                        ):
                            # Automated sync failed but manual retry succeeded
                            st.caption(
                                f"Neon：{_cs_date} 自動✗ → 手動✓"
                                f"（+{_retry.get('total_inserted', 0)} 筆）"
                            )
                        elif "NEON_SYNC_FAILED" in _cs_status:
                            st.caption(f"Neon：{_cs_date} SQLite ✓ Neon ✗")
                        elif _cs_date:
                            st.caption(f"Neon：最後嘗試 {_cs_date}（待執行）")
                    except Exception:
                        pass
            else:
                st.caption("股價資料存於本機\n需在家中執行分析")
            # Production model version
            st.caption(f"正式模型：{_MV}")
            st.caption("研究結果不代表正式交易建議")
        except Exception as e:
            logger.debug(f"guide page stock info query failed: {e}")
        st.markdown("---")
        st.markdown(
            """
        <div style="font-size:0.65rem; color:#aaa; text-align:center; line-height:1.6">
          本工具為 AI 研究輔助<br>所有內容不構成投資建議
        </div>
        """,
            unsafe_allow_html=True,
        )

    # ── Navigation: 6 tabs ──────────────────────────────────────────────────────
    tabs = st.tabs(
        [
            "📊 今日選股",
            "📡 盤中觀察",
            "💼 我的持股",
            "📋 歷史",
            "🔬 策略研究",
            "⚙️ 系統設定",
        ]
    )

    def _render(fn, *args, **kwargs):
        try:
            fn(*args, **kwargs)
        except Exception as e:
            st.error(f"頁面載入失敗：{e}")
            logger.exception(f"tab render error in {fn.__name__}: {e}")

    # ── Tab 0: 今日選股 ──────────────────────────────────────────────────────
    with tabs[0]:
        _render(page_today, sel_date)

    # ── Tab 1: 盤中觀察 ──────────────────────────────────────────────────────
    with tabs[1]:
        from dashboard._pages.live_monitor import page_live_monitor

        _render(page_live_monitor, sel_date)

    # ── Tab 2: 我的持股 ──────────────────────────────────────────────────────
    with tabs[2]:
        from dashboard._pages.my_positions import page_my_positions

        _render(page_my_positions)

    # ── Tab 3: 歷史 ──────────────────────────────────────────────────────────
    with tabs[3]:
        history_page = st.selectbox(
            "歷史模組",
            [
                "📋 近期推薦",
                "🔍 個股查詢",
                "📋 成績單",
            ],
            label_visibility="collapsed",
            key="history_page_selector",
        )
        if history_page == "📋 近期推薦":
            _render(page_history)
        elif history_page == "🔍 個股查詢":
            _render(page_search)
        elif history_page == "📋 成績單":
            from dashboard._pages.scorecard import page_scorecard

            _render(page_scorecard)

    # ── Tab 4: 策略研究 ───────────────────────────────────────────────────────
    with tabs[4]:
        research_page = st.selectbox(
            "研究模組",
            [
                "🧪 研究回測",
                "🔒 前向驗證",
                "🔬 下一代策略驗證",
                "⏱️ V2 進場時機（未驗證）",
            ],
            label_visibility="collapsed",
            key="research_page_selector",
        )
        if research_page == "🧪 研究回測":
            _render(page_research_backtest)
        elif research_page == "🔒 前向驗證":
            from dashboard._pages.evidence import page_evidence

            _render(page_evidence)
        elif research_page == "🔬 下一代策略驗證":
            from dashboard._pages.candidate_strategy_validation import (
                page_candidate_strategy_validation,
            )

            _render(page_candidate_strategy_validation)
        elif research_page == "⏱️ V2 進場時機（未驗證）":
            from dashboard._pages.entry_timing_research import (
                page_entry_timing_research,
            )

            _render(page_entry_timing_research)

    # ── Tab 5: 系統設定 ───────────────────────────────────────────────────────
    with tabs[5]:
        settings_page = st.selectbox(
            "設定模組",
            [
                "🩺 資料健康",
                "📖 說明",
                "⚙️ 設定",
            ],
            label_visibility="collapsed",
            key="settings_page_selector",
        )
        if settings_page == "🩺 資料健康":
            _render(page_data_health)
        elif settings_page == "📖 說明":
            _render(page_guide)
        elif settings_page == "⚙️ 設定":
            _render(page_settings, sel_date)

    st.markdown(
        '<div class="disclaimer">本工具為 AI 研究輔助，所有內容不構成投資建議，投資人應自行評估風險</div>',
        unsafe_allow_html=True,
    )


if __name__ == "__main__":
    main()
