"""
data_health.py — 資料品質監控頁面

顯示各資料來源的新鮮度、覆蓋率與狀態，
讓使用者快速掌握「哪個資料抓不到」。
"""

import logging
from datetime import date, datetime, timedelta

import streamlit as st

from dashboard.db import (
    AnalysisResult,
    DailyPrice,
    Recommendation,
    Stock,
    get_session,
)

logger = logging.getLogger(__name__)

# ── 狀態色碼 ─────────────────────────────────────────────────
_GREEN = "#2ecc71"
_YELLOW = "#f39c12"
_RED = "#e74c3c"
_GRAY = "#95a5a6"


def _to_date(val) -> "date | None":
    """Normalize DB-returned value to datetime.date.

    SQLite sometimes returns datetime.datetime for Date columns; PostgreSQL
    returns str in some driver configs.  Centralise the coercion here so all
    callers stay simple.
    """
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    if isinstance(val, str):
        try:
            return date.fromisoformat(val[:10])
        except ValueError:
            return None
    # pandas Timestamp or similar duck-typed object
    try:
        return val.date()
    except AttributeError:
        return None


def _badge(text: str, color: str) -> str:
    return (
        f'<span style="background:{color};color:#fff;'
        f"padding:2px 10px;border-radius:12px;font-size:0.78rem;"
        f'font-weight:600">{text}</span>'
    )


def _staleness(latest_date) -> tuple:
    """回傳 (days_old, color, label)。"""
    latest_date = _to_date(latest_date)
    if latest_date is None:
        return None, _GRAY, "無資料"
    today = date.today()
    delta = (today - latest_date).days
    if delta == 0:
        return delta, _GREEN, "今日"
    elif delta <= 3:
        return delta, _GREEN, f"{delta} 天前"
    elif delta <= 7:
        return delta, _YELLOW, f"{delta} 天前"
    else:
        return delta, _RED, f"{delta} 天前 ⚠️"


def _trading_days_since(d) -> int:
    """台股交易日（週一至週五）自 d 至今的天數，不計週末。不含公假日修正。"""
    d = _to_date(d)
    if d is None:
        return 0
    today = date.today()
    if d >= today:
        return 0
    n = 0
    cur = d + timedelta(days=1)
    while cur <= today:
        if cur.weekday() < 5:  # 0=Mon … 4=Fri
            n += 1
        cur += timedelta(days=1)
    return n


@st.cache_data(ttl=300)
def _load_health_metrics() -> dict:
    """從 DB 蒐集各資料來源的健康指標，TTL=5 分鐘。"""
    metrics = {}
    try:
        from sqlalchemy import func

        from src.database import (
            ExecutionLog,
            FinancialQuarter,
            InstitutionalData,
            MonthlyRevenue,
        )

        s = get_session()

        # ── 股價 ──────────────────────────────────────────────
        price_total = s.query(func.count(DailyPrice.id)).scalar() or 0
        price_latest = s.query(func.max(DailyPrice.date)).scalar()
        price_today_cnt = (
            s.query(func.count(DailyPrice.id))
            .filter(DailyPrice.date == price_latest)
            .scalar()
            or 0
            if price_latest
            else 0
        )
        price_distinct = (
            s.query(func.count(func.distinct(DailyPrice.stock_id))).scalar() or 0
        )
        metrics["price"] = {
            "total": price_total,
            "latest": price_latest,
            "latest_cnt": price_today_cnt,
            "distinct_stocks": price_distinct,
        }

        # ── 正式股票池大小（後續覆蓋率計算共用）────────────────
        _analysis_universe_size = (
            s.query(func.count(Stock.stock_id))
            .filter(Stock.is_excluded.isnot(True))
            .scalar()
        ) or 0

        # ── 三大法人 ──────────────────────────────────────────
        chip_latest = s.query(func.max(InstitutionalData.date)).scalar()
        chip_latest_cnt = (
            s.query(func.count(InstitutionalData.id))
            .filter(InstitutionalData.date == chip_latest)
            .scalar()
            or 0
            if chip_latest
            else 0
        )
        # 正式池交集：排除 is_excluded 標的
        chip_pool_cnt = (
            s.query(func.count(func.distinct(InstitutionalData.stock_id)))
            .join(Stock, InstitutionalData.stock_id == Stock.stock_id)
            .filter(InstitutionalData.date == chip_latest)
            .filter(Stock.is_excluded.isnot(True))
            .scalar()
            if chip_latest
            else 0
        ) or 0
        chip_coverage_pct = (
            round(chip_pool_cnt / _analysis_universe_size * 100, 1)
            if _analysis_universe_size > 0
            else 0.0
        )
        metrics["chip"] = {
            "latest": chip_latest,
            "latest_cnt": chip_latest_cnt,
            "pool_cnt": chip_pool_cnt,
            "coverage_pct": chip_coverage_pct,
        }

        # ── 財務資料（年報）──────────────────────────────────
        # Count only active stocks (is_excluded IS NOT TRUE) with annual data (quarter=0).
        # ETFs (0050 etc.) and DRs (91xx) have no financial reports — expected 12 exclusions.
        fin_stocks = (
            s.query(func.count(func.distinct(FinancialQuarter.stock_id)))
            .join(Stock, FinancialQuarter.stock_id == Stock.stock_id)
            .filter(Stock.is_excluded.isnot(True))
            .filter(FinancialQuarter.quarter == 0)
            .scalar()
            or 0
        )
        fin_latest_year = (
            s.query(func.max(FinancialQuarter.year))
            .filter(FinancialQuarter.quarter == 0)
            .scalar()
        )
        fin_coverage = (
            round(fin_stocks / _analysis_universe_size * 100, 1)
            if _analysis_universe_size > 0
            else 0.0
        )
        metrics["financial"] = {
            "stocks": fin_stocks,
            "latest_year": fin_latest_year,
            "coverage_pct": fin_coverage,
            "universe_size": _analysis_universe_size,
        }

        # ── 季報（FinMind，quarter!=0）──────────────────────────
        fq_stocks = (
            s.query(func.count(func.distinct(FinancialQuarter.stock_id)))
            .filter(FinancialQuarter.quarter != 0)
            .scalar()
            or 0
        )
        fq_latest_year = (
            s.query(func.max(FinancialQuarter.year))
            .filter(FinancialQuarter.quarter != 0)
            .scalar()
        )
        fq_latest_q = (
            s.query(func.max(FinancialQuarter.quarter))
            .filter(
                FinancialQuarter.year == fq_latest_year,
                FinancialQuarter.quarter != 0,
            )
            .scalar()
            if fq_latest_year
            else None
        )
        metrics["quarterly_finmind"] = {
            "stocks": fq_stocks,
            "latest_year": fq_latest_year,
            "latest_q": fq_latest_q,
        }

        # ── 融資融券 ──────────────────────────────────────────
        from src.database import MarginTrading

        mt_latest = s.query(func.max(MarginTrading.date)).scalar()
        mt_total_cnt = (
            s.query(func.count(func.distinct(MarginTrading.stock_id)))
            .filter(MarginTrading.date == mt_latest)
            .scalar()
            if mt_latest
            else 0
        ) or 0
        mt_pool_cnt = (
            s.query(func.count(func.distinct(MarginTrading.stock_id)))
            .join(Stock, MarginTrading.stock_id == Stock.stock_id)
            .filter(MarginTrading.date == mt_latest)
            .filter(Stock.is_excluded.isnot(True))
            .scalar()
            if mt_latest
            else 0
        ) or 0
        mt_coverage_pct = (
            round(mt_pool_cnt / _analysis_universe_size * 100, 1)
            if _analysis_universe_size > 0
            else 0.0
        )
        metrics["margin"] = {
            "latest": mt_latest,
            "latest_cnt": mt_pool_cnt,
            "total_cnt": mt_total_cnt,
            "coverage_pct": mt_coverage_pct,
        }

        # ── 月營收 ────────────────────────────────────────────
        rev_total_stocks = (
            s.query(func.count(func.distinct(MonthlyRevenue.stock_id))).scalar() or 0
        )
        rev_pool_stocks = (
            s.query(func.count(func.distinct(MonthlyRevenue.stock_id)))
            .join(Stock, MonthlyRevenue.stock_id == Stock.stock_id)
            .filter(Stock.is_excluded.isnot(True))
            .scalar()
            or 0
        )
        rev_latest_year = s.query(func.max(MonthlyRevenue.year)).scalar()
        rev_latest_month = (
            s.query(func.max(MonthlyRevenue.month))
            .filter(MonthlyRevenue.year == rev_latest_year)
            .scalar()
            if rev_latest_year
            else None
        )
        rev_coverage = (
            round(rev_pool_stocks / _analysis_universe_size * 100, 1)
            if _analysis_universe_size > 0
            else 0.0
        )
        metrics["revenue"] = {
            "stocks": rev_pool_stocks,
            "total_stocks": rev_total_stocks,
            "latest_year": rev_latest_year,
            "latest_month": rev_latest_month,
            "coverage_pct": rev_coverage,
        }

        # ── 研究推薦 ──────────────────────────────────────────
        rec_latest = s.query(func.max(Recommendation.date)).scalar()
        rec_30d = (
            s.query(func.count(Recommendation.id))
            .filter(Recommendation.date >= date.today() - timedelta(days=30))
            .scalar()
            or 0
        )
        metrics["recommendation"] = {
            "latest": rec_latest,
            "last_30d": rec_30d,
        }

        # ── 分析結果 ──────────────────────────────────────────
        ar_latest = s.query(func.max(AnalysisResult.date)).scalar()
        ar_7d = (
            s.query(func.count(AnalysisResult.id))
            .filter(AnalysisResult.date >= date.today() - timedelta(days=7))
            .scalar()
            or 0
        )
        metrics["analysis"] = {
            "latest": ar_latest,
            "last_7d": ar_7d,
        }

        # ── Forward Signal 完整性 ─────────────────────────────
        from src.database import RESEARCH_CUTOFF_DATE, ForwardSignal

        fs_latest = s.query(func.max(ForwardSignal.trade_date)).scalar()
        fs_total = s.query(func.count(ForwardSignal.id)).scalar() or 0

        # AR 在 cutoff 後有資料的每日筆數（最近 60 天）
        ar_cutoff_rows = (
            s.query(AnalysisResult.date, func.count(AnalysisResult.id).label("ar_cnt"))
            .filter(AnalysisResult.date >= RESEARCH_CUTOFF_DATE)
            .group_by(AnalysisResult.date)
            .order_by(AnalysisResult.date.desc())
            .limit(60)
            .all()
        )
        # cutoff 後已有 forward_signals 的日期集合
        fs_dates_set = {
            d
            for (d,) in s.query(func.distinct(ForwardSignal.trade_date))
            .filter(ForwardSignal.trade_date >= RESEARCH_CUTOFF_DATE)
            .all()
        }
        # 找出 AR 有資料但 FS 缺失的日期
        missing_fs_dates = [
            {"date": d, "ar_cnt": int(cnt)}
            for d, cnt in ar_cutoff_rows
            if d not in fs_dates_set
        ]
        first_fs_date = s.query(func.min(ForwardSignal.trade_date)).scalar()
        metrics["forward_signal"] = {
            "latest": fs_latest,
            "total": fs_total,
            "cutoff": RESEARCH_CUTOFF_DATE,
            "first_date": first_fs_date,
            "missing_dates": missing_fs_dates,
        }

        # ── Pipeline 健康度 ─────────────────────────────────
        from datetime import timedelta as _td

        from src.database import ForwardOutcomeEvaluation

        # 有 execution_date 在昨天或更早但 execution_price 仍 NULL → pipeline 曾跳過該天
        yesterday = date.today() - timedelta(days=1)
        fs_unfilled_past = (
            s.query(func.count(ForwardSignal.id))
            .filter(
                ForwardSignal.execution_price_type == "NEXT_OPEN",
                ForwardSignal.execution_price.is_(None),
                ForwardSignal.execution_date <= yesterday,
            )
            .scalar()
        ) or 0

        # compute_signal_outcomes 待處理：trade_date ≤ 30 天前且 outcomes_computed_at IS NULL
        outcomes_pending_cutoff = date.today() - _td(days=30)
        _fs_base = s.query(ForwardSignal).filter(
            ForwardSignal.trade_date <= outcomes_pending_cutoff,
            ForwardSignal.outcomes_computed_at.is_(None),
            ForwardSignal.decision_label.isnot(None),
            ForwardSignal.is_valid.isnot(False),
        )
        fs_outcomes_pending = (
            _fs_base.with_entities(func.count(ForwardSignal.id)).scalar() or 0
        )
        # 其中已有 20D 資料、等待 60D 成熟的筆數（正常進行中）
        fs_pending_has_20d = (
            _fs_base.filter(ForwardSignal.fwd_return_20d.isnot(None))
            .with_entities(func.count(ForwardSignal.id))
            .scalar()
            or 0
        )
        # 其中 execution_date = NULL（無進場日，特殊情況）
        fs_pending_null_exec = (
            _fs_base.filter(ForwardSignal.execution_date.is_(None))
            .with_entities(func.count(ForwardSignal.id))
            .scalar()
            or 0
        )
        # outcomes 已完成筆數
        fs_outcomes_complete = (
            s.query(func.count(ForwardSignal.id))
            .filter(ForwardSignal.outcomes_computed_at.isnot(None))
            .scalar()
            or 0
        )

        foe_total = s.query(func.count(ForwardOutcomeEvaluation.id)).scalar() or 0
        foe_latest_matured = s.query(
            func.max(ForwardOutcomeEvaluation.horizon_20d_matured_at)
        ).scalar()
        metrics["pipeline_health"] = {
            "fs_unfilled_past": fs_unfilled_past,
            "fs_outcomes_pending": fs_outcomes_pending,
            "fs_pending_has_20d": fs_pending_has_20d,
            "fs_pending_null_exec": fs_pending_null_exec,
            "fs_outcomes_complete": fs_outcomes_complete,
            "foe_total": foe_total,
            "foe_latest_matured": foe_latest_matured,
        }

        # ── 候選策略訊號（研究用途，非 V8）────────────────────
        try:
            from sqlalchemy import text as _sa_text

            _css_latest = s.execute(
                _sa_text("SELECT MAX(registered_at) FROM candidate_strategy_signals")
            ).scalar()
            _css_total = (
                s.execute(
                    _sa_text(
                        "SELECT COUNT(*) FROM candidate_strategy_signals"
                        " WHERE strategy_id != 'OPP'"
                    )
                ).scalar()
                or 0
            )
            _css_opp = (
                s.execute(
                    _sa_text(
                        "SELECT COUNT(*) FROM candidate_strategy_signals"
                        " WHERE strategy_id = 'OPP'"
                    )
                ).scalar()
                or 0
            )
            _css_by_strat = {}
            for _sid_row in s.execute(
                _sa_text(
                    "SELECT strategy_id, COUNT(*) FROM candidate_strategy_signals"
                    " WHERE strategy_id != 'OPP'"
                    " GROUP BY strategy_id"
                )
            ).fetchall():
                _css_by_strat[_sid_row[0]] = _sid_row[1]
            metrics["candidate_strategy"] = {
                "latest": _css_latest,
                "total": _css_total,
                "opp": _css_opp,
                "by_strategy": _css_by_strat,
            }
        except Exception:
            metrics["candidate_strategy"] = {}

        # ── 最近執行記錄（最新 5 筆）────────────────────────
        exec_logs = (
            s.query(ExecutionLog).order_by(ExecutionLog.date.desc()).limit(5).all()
        )
        metrics["exec_logs"] = [
            {
                "date": r.date,
                "status": r.status,
                "total": r.total_stocks,
                "qualified": r.qualified_stocks,
                "recommended": r.recommended_stocks,
                "errors": r.errors,
            }
            for r in exec_logs
        ]

        s.close()

    except Exception as e:
        logger.warning(f"data health metrics load failed: {e}")

    return metrics


def _render_source_row(
    label: str,
    icon: str,
    latest_date,
    detail: str,
    extra: str = "",
    badge_override: tuple | None = None,
) -> None:
    """渲染一行資料來源狀態。badge_override=(color, label) 可覆蓋自動計算的新鮮度標示。"""
    if badge_override:
        color, freshness_label = badge_override
    else:
        _, color, freshness_label = _staleness(latest_date)
    cols = st.columns([2, 2, 2, 3])
    with cols[0]:
        st.markdown(f"**{icon} {label}**")
    with cols[1]:
        if latest_date:
            st.caption(str(latest_date))
        else:
            st.caption("—")
    with cols[2]:
        st.markdown(_badge(freshness_label, color), unsafe_allow_html=True)
    with cols[3]:
        st.caption(detail + (f"  {extra}" if extra else ""))


@st.cache_data(ttl=300)
def _load_coverage_history(n_days: int = 20) -> dict:
    """
    近 n_days 個交易日的市場資料完整度。

    分子：指定日 DailyPrice 中屬於分析宇宙（Stock, is_excluded=False）
          的 DISTINCT stock_id 數量。
    分母：Stock 資料表中 is_excluded != True 的標的總數（固定宇宙）。

    原始資料筆數（raw_count）也一併回傳，供異常診斷：
    若 raw_count >> expected，表示 DailyPrice 包含分析宇宙外的全市場股票。
    覆蓋率計算永遠使用修正後的分子，不得用 min(100%, ratio) 掩蓋問題。
    """
    try:
        from sqlalchemy import func

        s = get_session()
        expected = (
            s.query(func.count(Stock.stock_id))
            .filter(Stock.is_excluded.isnot(True))
            .scalar()
        ) or 0

        # 找近 n_days 個有 DailyPrice 的日期
        recent_dates = (
            s.query(DailyPrice.date)
            .filter(DailyPrice.close.isnot(None))
            .group_by(DailyPrice.date)
            .order_by(DailyPrice.date.desc())
            .limit(n_days)
            .all()
        )
        dates = sorted([r[0] for r in recent_dates])

        rows = []
        for d in dates:
            # Scoped count: only analysis-universe stocks
            cnt = (
                s.query(func.count(func.distinct(DailyPrice.stock_id)))
                .join(Stock, Stock.stock_id == DailyPrice.stock_id)
                .filter(
                    DailyPrice.date == d,
                    DailyPrice.close.isnot(None),
                    Stock.is_excluded.isnot(True),
                )
                .scalar()
            ) or 0
            # Raw total: all rows in DailyPrice for this date (anomaly detection)
            raw_count = (
                s.query(func.count(DailyPrice.stock_id))
                .filter(DailyPrice.date == d, DailyPrice.close.isnot(None))
                .scalar()
            ) or 0
            ratio = cnt / expected if expected > 0 else None
            # Flag if raw count suggests non-universe data (>5% above expected)
            anomaly = raw_count > int(expected * 1.05) if expected > 0 else False
            rows.append(
                {
                    "date": d,
                    "count": cnt,  # analysis-universe scoped
                    "raw_count": raw_count,  # all DailyPrice rows
                    "expected": expected,
                    "ratio": ratio,
                    "anomaly": anomaly,
                }
            )
        s.close()
        return {"expected": expected, "rows": rows}
    except Exception as e:
        logger.warning(f"_load_coverage_history: {e}")
        return {"expected": 0, "rows": []}


@st.cache_data(ttl=300)
def _load_coverage_detail(check_date) -> dict:
    """
    指定交易日的缺漏股票分析：分析宇宙中哪些股票缺少收盤價，原因為何。
    """
    try:
        s = get_session()

        universe_stocks = s.query(Stock).filter(Stock.is_excluded.isnot(True)).all()
        universe_ids = {st.stock_id for st in universe_stocks}

        priced_ids = {
            r[0]
            for r in s.query(DailyPrice.stock_id)
            .filter(DailyPrice.date == check_date, DailyPrice.close.isnot(None))
            .all()
        }
        priced_universe = universe_ids & priced_ids
        missing_ids = universe_ids - priced_ids

        missing_stocks_map = {
            st.stock_id: st for st in universe_stocks if st.stock_id in missing_ids
        }

        delisted, suspended, not_listed, other_missing = [], [], [], []
        for sid, stock_obj in missing_stocks_map.items():
            if (
                stock_obj.delisted_date and stock_obj.delisted_date <= check_date
            ) or stock_obj.security_status == "delisted":
                delisted.append(sid)
            elif stock_obj.security_status == "suspended":
                suspended.append(sid)
            elif stock_obj.listing_date and stock_obj.listing_date > check_date:
                not_listed.append(sid)
            else:
                other_missing.append(sid)

        s.close()
        return {
            "expected": len(universe_ids),
            "actual": len(priced_universe),
            "missing": len(missing_ids),
            "delisted": len(delisted),
            "suspended": len(suspended),
            "not_listed": len(not_listed),
            "other_missing": len(other_missing),
            "other_missing_ids": sorted(other_missing)[:30],
        }
    except Exception as e:
        logger.warning(f"_load_coverage_detail: {e}")
        return {}


def _render_plain_summary(m: dict) -> None:
    """主畫面白話摘要：讓使用者一眼看懂資料狀況是否影響今日選股。"""
    price_m = m.get("price", {})
    chip_m = m.get("chip", {})
    fin_m = m.get("financial", {})
    rev_m = m.get("revenue", {})
    rec_m = m.get("recommendation", {})

    today = date.today()
    issues = []
    ok_items = []

    # 股價
    price_latest = _to_date(price_m.get("latest"))
    price_today_cnt = price_m.get("latest_cnt", 0)
    if price_latest and price_latest >= today:
        ok_items.append(f"今日股價已取得 {price_today_cnt:,} 檔")
    elif price_latest:
        days = (today - price_latest).days
        issues.append(f"股價資料 {days} 天未更新（最後：{price_latest}）")
    else:
        issues.append("股價資料尚未取得")

    # 三大法人
    chip_latest = _to_date(chip_m.get("latest"))
    if chip_latest:
        chip_td = _trading_days_since(chip_latest)
        if chip_td > 1:
            _root_note = (
                " — 根因：TWSE OpenAPI 端點損壞，T86 修復部署中" if chip_td > 10 else ""
            )
            issues.append(
                f"三大法人資料 {chip_td} 交易日未更新（最後：{chip_latest}，籌碼分使用此舊資料{_root_note}）"
            )
        else:
            ok_items.append(f"三大法人資料正常（{chip_latest}）")
    else:
        issues.append("三大法人無資料（籌碼分固定為中性 50 分）")

    # 財務
    fin_cov = fin_m.get("coverage_pct", 0.0)
    if fin_cov >= 70:
        ok_items.append(f"財務資料覆蓋 {fin_cov:.0f}%（年報）")
    else:
        issues.append(f"財務資料覆蓋率偏低 {fin_cov:.0f}%，品質分可能不準確")

    # 月營收
    rev_stocks = rev_m.get("stocks", 0)
    if rev_stocks == 0:
        issues.append("月營收資料從未收集（無法顯示月營收趨勢）")

    # 推薦記錄
    rec_30d = rec_m.get("last_30d", 0)
    if rec_30d > 0:
        ok_items.append(f"近 30 天有 {rec_30d} 筆推薦記錄")

    # 顯示
    if not issues:
        st.success("✅ 所有監控的資料來源均正常")
    else:
        col_ok, col_warn = st.columns([1, 1])
        with col_ok:
            if ok_items:
                st.markdown("**✅ 正常**")
                for item in ok_items:
                    st.caption(f"• {item}")
        with col_warn:
            st.markdown("**⚠️ 注意事項**")
            for issue in issues:
                st.caption(f"• {issue}")


def page_data_health() -> None:
    st.subheader("🩺 資料品質監控")
    st.caption("各資料來源的新鮮度與覆蓋率。每 5 分鐘自動更新。")

    if st.button("🔄 立即刷新", key="health_refresh"):
        st.cache_data.clear()
        st.rerun()

    m = _load_health_metrics()
    if not m:
        st.error("無法連線資料庫，請確認環境設定。")
        return

    # ── 白話摘要（主畫面最優先） ──────────────────────────────
    _render_plain_summary(m)

    st.markdown("---")

    # ── 總覽卡片 ─────────────────────────────────────────────
    price_m = m.get("price", {})
    fin_m = m.get("financial", {})
    chip_m = m.get("chip", {})
    rec_m = m.get("recommendation", {})

    c1, c2, c3, c4 = st.columns(4)
    with c1:
        price_total = price_m.get("total", 0)
        _, color, _ = _staleness(price_m.get("latest"))
        st.markdown(
            f'<div style="text-align:center;padding:12px;border-radius:8px;'
            f'border:2px solid {color}20;background:{color}10">'
            f'<div style="font-size:1.6rem;font-weight:800;color:{color}">'
            f"{price_total:,}</div>"
            f'<div style="font-size:0.75rem;color:#666">💹 股價資料（總筆）</div>'
            f"</div>",
            unsafe_allow_html=True,
        )
    with c2:
        chip_cnt = chip_m.get("latest_cnt", 0)
        _, color, _ = _staleness(chip_m.get("latest"))
        st.markdown(
            f'<div style="text-align:center;padding:12px;border-radius:8px;'
            f'border:2px solid {color}20;background:{color}10">'
            f'<div style="font-size:1.6rem;font-weight:800;color:{color}">'
            f"{chip_cnt:,}</div>"
            f'<div style="font-size:0.75rem;color:#666">📊 法人（最新交易日）</div>'
            f"</div>",
            unsafe_allow_html=True,
        )
    with c3:
        fin_pct = fin_m.get("coverage_pct", 0.0)
        fin_color = _GREEN if fin_pct >= 80 else _YELLOW if fin_pct >= 50 else _RED
        st.markdown(
            f'<div style="text-align:center;padding:12px;border-radius:8px;'
            f'border:2px solid {fin_color}20;background:{fin_color}10">'
            f'<div style="font-size:1.6rem;font-weight:800;color:{fin_color}">'
            f"{fin_pct:.0f}%</div>"
            f'<div style="font-size:0.75rem;color:#666">📈 財務覆蓋率</div>'
            f"</div>",
            unsafe_allow_html=True,
        )
    with c4:
        rec_30d = rec_m.get("last_30d", 0)
        rec_color = _GREEN if rec_30d > 0 else _RED
        st.markdown(
            f'<div style="text-align:center;padding:12px;border-radius:8px;'
            f'border:2px solid {rec_color}20;background:{rec_color}10">'
            f'<div style="font-size:1.6rem;font-weight:800;color:{rec_color}">'
            f"{rec_30d}</div>"
            f'<div style="font-size:0.75rem;color:#666">📋 近 30 天推薦</div>'
            f"</div>",
            unsafe_allow_html=True,
        )

    st.markdown("---")

    # ── 逐來源狀態表 ─────────────────────────────────────────
    st.markdown("#### 各資料來源狀態")

    header_cols = st.columns([2, 2, 2, 3])
    for col, label in zip(header_cols, ["來源", "最新日期", "新鮮度", "詳情"]):
        col.markdown(f"<small><b>{label}</b></small>", unsafe_allow_html=True)
    st.markdown('<hr style="margin:4px 0 8px 0">', unsafe_allow_html=True)

    # 股價
    _render_source_row(
        "股價",
        "💹",
        price_m.get("latest"),
        f"{price_m.get('latest_cnt', 0):,} 檔 (今日) ／ 總計 {price_m.get('total', 0):,} 筆",
    )

    # 三大法人 — 每個交易日都應更新，使用交易日天數（跳過週末）判斷新鮮度
    _chip_latest = chip_m.get("latest")
    if _chip_latest:
        _chip_td = _trading_days_since(_chip_latest)
        if _chip_td == 0:
            _chip_badge = (_GREEN, "今日")
        elif _chip_td == 1:
            _chip_badge = (_GREEN, "1 交易日前")
        elif _chip_td <= 3:
            _chip_badge = (_YELLOW, f"{_chip_td} 交易日前")
        else:
            _chip_badge = (_RED, f"{_chip_td} 交易日前 ⚠️")
    else:
        _chip_badge = (_GRAY, "無資料")
    _render_source_row(
        "三大法人",
        "📊",
        _chip_latest,
        f"{chip_m.get('pool_cnt', 0):,}/{fin_m.get('universe_size', 724):,} 檔 (池覆蓋率 {chip_m.get('coverage_pct', 0.0):.1f}%，全市場 {chip_m.get('latest_cnt', 0):,} 筆)",
        badge_override=_chip_badge,
    )
    if _chip_latest and _chip_td > 10:
        with st.expander(
            f"🔴 三大法人資料缺口說明（已缺 {_chip_td} 交易日）", expanded=False
        ):
            st.markdown(
                "**根因：TWSE OpenAPI 端點回傳 HTML 錯誤頁**\n\n"
                "原先使用的端點（MI_QFIIS / MI_SITC / MI_PROP）"
                "在 2026-10-07 後改回傳 HTML，不再是 JSON。\n\n"
                "**修復方案：** 改用 T86 端點（全市場一次性，每日 ~12,955 筆）。"
                "修復程式已完成，等待部署授權。\n\n"
                "**影響：** 籌碼分（chip_score）使用最後一次有效資料（Oct 07）。"
                "評分不受此影響的程度視個股籌碼穩定性而定。",
            )

    # 財務年報（官方年報，quarter=0）— 以年度顯示，不用每日日期新鮮度
    _fin_year = fin_m.get("latest_year") or 0
    _this_year = date.today().year
    if _fin_year >= _this_year - 1:
        _fin_badge = (_GREEN, f"{_fin_year} 年度")
    elif _fin_year >= _this_year - 2:
        _fin_badge = (_YELLOW, f"{_fin_year} 年度")
    elif _fin_year > 0:
        _fin_badge = (_RED, f"{_fin_year} 年度 ⚠️")
    else:
        _fin_badge = (_GRAY, "無資料")
    fin_latest_str = f"{_fin_year} 年度" if _fin_year else "—"
    _render_source_row(
        "財務年報",
        "📈",
        None,
        f"{fin_m.get('stocks', 0):,} 檔有資料 (覆蓋 {fin_m.get('coverage_pct', 0):.1f}%，分母：{fin_m.get('universe_size', 0):,} 合格股)",
        f"最新：{fin_latest_str}",
        badge_override=_fin_badge,
    )

    # 財務季報（FinMind，額外參考資料）
    fq_m = m.get("quarterly_finmind", {})
    fq_str = (
        f"{fq_m.get('latest_year')}Q{fq_m.get('latest_q')}"
        if fq_m.get("latest_year")
        else "—"
    )
    _fq_year = fq_m.get("latest_year") or 0
    _fq_stocks = fq_m.get("stocks", 0)
    if _fq_stocks == 0 or _fq_year == 0:
        _fq_badge = (_GRAY, "尚未取得")
    elif _fq_year >= _this_year - 1:
        _fq_badge = (_GREEN, fq_str)
    else:
        _fq_badge = (_YELLOW, fq_str)
    _render_source_row(
        "季報（FinMind）",
        "📊",
        None,
        f"{fq_m.get('stocks', 0):,} 檔有資料（額外參考）",
        f"最新：{fq_str}",
        badge_override=_fq_badge,
    )

    # 融資融券（FinMind）— 只有 FinMind 免費版限制的 3 檔，明確標示覆蓋率
    mt_m = m.get("margin", {})
    _mt_cnt = mt_m.get("latest_cnt", 0)  # pool intersection count
    _mt_total = mt_m.get("total_cnt", 0)
    _mt_cov_pct = mt_m.get("coverage_pct", 0.0)
    _analysis_size = fin_m.get("universe_size", 724)
    _mt_badge = None if _mt_cnt >= 100 else (_YELLOW, f"{_mt_cnt} 檔")
    _render_source_row(
        "融資融券",
        "📉",
        mt_m.get("latest"),
        f"{_mt_cnt:,}/{_analysis_size:,} 檔 (池覆蓋率 {_mt_cov_pct:.1f}%，全市場 {_mt_total:,} 筆)",
        badge_override=_mt_badge,
    )

    # 月營收 — 以年/月顯示，月報在次月 10 日前發布
    rev_m = m.get("revenue", {})
    rev_str = (
        f"{rev_m.get('latest_year')}/{rev_m.get('latest_month'):02d}"
        if rev_m.get("latest_year")
        else "—"
    )
    rev_cov = rev_m.get("coverage_pct", 0.0)
    _rev_year = rev_m.get("latest_year") or 0
    _rev_month = rev_m.get("latest_month") or 0
    if _rev_year and _rev_month:
        # 月營收在次月 10 日前發布，計算以發布日為基準的天數
        _pub_month = _rev_month % 12 + 1
        _pub_year = _rev_year if _rev_month < 12 else _rev_year + 1
        try:
            _pub_date = date(_pub_year, _pub_month, 10)
            _rev_days = (date.today() - _pub_date).days
            if _rev_days <= 7:
                _rev_badge = (_GREEN, rev_str)
            elif _rev_days <= 45:
                _rev_badge = (_YELLOW, rev_str)
            else:
                _rev_badge = (_RED, f"{rev_str} ⚠️")
        except Exception:
            _rev_badge = (_GRAY, rev_str)
    else:
        _rev_badge = (_GRAY, "無資料")
    _render_source_row(
        "月營收",
        "📉",
        None,
        f"{rev_m.get('stocks', 0):,}/{_analysis_size:,} 檔 (池覆蓋率 {rev_cov:.1f}%，全市場 {rev_m.get('total_stocks', 0):,} 檔)",
        f"最新：{rev_str}",
        badge_override=_rev_badge,
    )

    # 研究推薦
    _render_source_row(
        "研究推薦",
        "📋",
        rec_m.get("latest"),
        f"近 30 天 {rec_m.get('last_30d', 0)} 筆",
    )

    # 分析結果
    ar_m = m.get("analysis", {})
    _render_source_row(
        "分析結果",
        "🔬",
        ar_m.get("latest"),
        f"近 7 天 {ar_m.get('last_7d', 0)} 筆",
    )

    # Forward Signals
    fs_m = m.get("forward_signal", {})
    fs_missing = fs_m.get("missing_dates", [])
    ph_local = m.get("pipeline_health", {})
    fs_outcomes_pend = ph_local.get("fs_outcomes_pending", 0)
    fs_complete = ph_local.get("fs_outcomes_complete", 0)
    _fs_has_20d = ph_local.get("fs_pending_has_20d", 0)
    _fs_null_exec = ph_local.get("fs_pending_null_exec", 0)
    _fs_no_20d = max(0, fs_outcomes_pend - _fs_has_20d)
    _fs_no_20d_detail = (
        f"{_fs_no_20d:,}（其中 {_fs_null_exec} 筆無進場日）"
        if _fs_null_exec > 0
        else f"{_fs_no_20d:,}"
    )
    fs_detail = (
        f"總計 {fs_m.get('total', 0):,} 筆（已鎖定 {fs_complete:,}，"
        f"20D已計算 {_fs_has_20d:,}，待計算 {_fs_no_20d_detail}）"
    )
    fs_extra = (
        f"🔴 {len(fs_missing)} 個缺失日期"
        if fs_missing
        else (
            "✅ 訊號完整（日期無缺失）" if fs_m.get("total", 0) > 0 else "尚未開始累積"
        )
    )
    _render_source_row(
        "Forward Signals",
        "🔒",
        fs_m.get("latest"),
        fs_detail,
        fs_extra,
    )

    # 候選策略訊號（研究用途，非 V8）
    css_m = m.get("candidate_strategy", {})
    _css_opp = css_m.get("opp", 0)
    _css_latest = css_m.get("latest")
    _css_by_strat = css_m.get("by_strategy", {})
    if _css_latest:
        _css_detail = (
            f"C1={_css_by_strat.get('C1', 0)} / C2={_css_by_strat.get('C2', 0)} / "
            f"C3={_css_by_strat.get('C3', 0)}（OPP={_css_opp}）"
        )
        _css_badge = None
    else:
        _css_detail = "尚未收集（需執行一次 cron 後才會出現資料）"
        _css_badge = (_GRAY, "待首次收集")
    _render_source_row(
        "候選策略訊號",
        "🔬",
        _css_latest,
        _css_detail,
        badge_override=_css_badge,
    )

    st.markdown("---")

    # ── Pipeline 健康度 ─────────────────────────────────────
    st.markdown(
        '<div style="margin-top:8px"></div>',
        unsafe_allow_html=True,
    )
    st.markdown("#### 🔧 Pipeline 健康度")
    st.markdown(
        '<div style="margin-top:16px"></div>',
        unsafe_allow_html=True,
    )

    ph = m.get("pipeline_health", {})
    unfilled = ph.get("fs_unfilled_past", 0)
    outcomes_pend = ph.get("fs_outcomes_pending", 0)
    foe_total = ph.get("foe_total", 0)
    last_mat = ph.get("foe_latest_matured")

    _c_unfilled = _RED if unfilled > 0 else _GREEN
    _c_pend = _YELLOW if outcomes_pend > 0 else _GREEN
    _c_foe = _GREEN if foe_total > 0 else _GRAY
    if last_mat is None:
        _mat_label, _c_mat = "尚無成熟訊號", _GRAY
    else:
        _mat_d = last_mat.date() if hasattr(last_mat, "date") else last_mat
        _mat_label, _c_mat = str(_mat_d), _GREEN

    # 四欄 KPI：中性卡片，僅數值著色；CSS grid 在窄螢幕自動折為兩欄
    _kpi_card = (
        "padding:20px 24px;border-radius:10px;border:1px solid #e8e8e8;"
        "background:#fff;text-align:center;"
        "display:flex;flex-direction:column;align-items:center;justify-content:center;"
        "min-height:88px;"
    )
    st.markdown(
        '<div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(200px,1fr));gap:20px">'
        f'<div style="{_kpi_card}">'
        f'<div style="font-size:1.6rem;font-weight:800;color:{_c_unfilled};line-height:1.2">{unfilled}</div>'
        '<div style="font-size:0.78rem;color:#555;margin-top:6px;line-height:1.6">執行價格缺漏</div>'
        "</div>"
        f'<div style="{_kpi_card}">'
        f'<div style="font-size:1.6rem;font-weight:800;color:{_c_pend};line-height:1.2">{outcomes_pend:,}</div>'
        '<div style="font-size:0.78rem;color:#555;margin-top:6px;line-height:1.6">尚未完成績效統計</div>'
        "</div>"
        f'<div style="{_kpi_card}">'
        f'<div style="font-size:1.6rem;font-weight:800;color:{_c_foe};line-height:1.2">{foe_total:,}</div>'
        '<div style="font-size:0.78rem;color:#555;margin-top:6px;line-height:1.6">前向評估紀錄</div>'
        "</div>"
        f'<div style="{_kpi_card}">'
        f'<div style="font-size:1.1rem;font-weight:800;color:{_c_mat};line-height:1.2">{_mat_label}</div>'
        '<div style="font-size:0.78rem;color:#555;margin-top:6px;line-height:1.6">最新評估成熟日</div>'
        "</div>"
        "</div>",
        unsafe_allow_html=True,
    )

    st.markdown(
        '<div style="margin-top:32px"></div>',
        unsafe_allow_html=True,
    )

    # 執行價格缺漏警示（簡明敘述，不提內部函式名稱）
    if unfilled > 0:
        st.warning(
            f"⚠️ {unfilled} 筆訊號的執行價格缺漏：進場日已過，但執行價格尚未填入。"
            "請確認對應日期的 pipeline 是否正常執行。"
        )

    # 績效計算進度（三組互斥，合計 = outcomes_pend）
    if outcomes_pend > 0:
        _has_20d = ph.get("fs_pending_has_20d", 0)
        _null_exec = ph.get("fs_pending_null_exec", 0)
        # 無 20D 且有進場日 = 其餘（三組互斥）
        _no_20d_exec = max(0, outcomes_pend - _has_20d - _null_exec)
        _prog_pct = _has_20d / outcomes_pend if outcomes_pend > 0 else 0.0

        st.markdown(
            '<div style="font-size:0.9rem;font-weight:600;color:#333;margin-bottom:8px">'
            "績效計算進度"
            "</div>",
            unsafe_allow_html=True,
        )
        st.progress(
            _prog_pct,
            text=f"20D 完成率 {_prog_pct * 100:.0f}%（{_has_20d:,} / {outcomes_pend:,} 筆）",
        )

        _sub_card = (
            "padding:16px 20px;border-radius:8px;border:1px solid #e8e8e8;"
            "background:#fafafa;text-align:center;"
        )
        _c_b = _YELLOW if _no_20d_exec > 0 else _GRAY
        _c_c = _RED if _null_exec > 0 else _GRAY
        st.markdown(
            '<div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(180px,1fr));gap:16px;margin-top:16px">'
            f'<div style="{_sub_card}">'
            f'<div style="font-size:1.3rem;font-weight:700;color:{_GREEN};line-height:1.2">{_has_20d:,}</div>'
            '<div style="font-size:0.78rem;color:#555;margin-top:6px;line-height:1.6">'
            "20D 已完成<br>"
            '<span style="color:#888;font-size:0.72rem">正常等待 60D 成熟</span></div>'
            "</div>"
            f'<div style="{_sub_card}">'
            f'<div style="font-size:1.3rem;font-weight:700;color:{_c_b};line-height:1.2">{_no_20d_exec:,}</div>'
            '<div style="font-size:0.78rem;color:#555;margin-top:6px;line-height:1.6">'
            "20D 尚未完成<br>"
            '<span style="color:#888;font-size:0.72rem">有進場日期，等待計算</span></div>'
            "</div>"
            f'<div style="{_sub_card}">'
            f'<div style="font-size:1.3rem;font-weight:700;color:{_c_c};line-height:1.2">{_null_exec:,}</div>'
            '<div style="font-size:0.78rem;color:#555;margin-top:6px;line-height:1.6">'
            "缺少進場日期<br>"
            '<span style="color:#888;font-size:0.72rem">無法自動計算</span></div>'
            "</div>"
            "</div>",
            unsafe_allow_html=True,
        )

        with st.expander("技術細節"):
            _total_check = _has_20d + _no_20d_exec + _null_exec
            st.caption(
                f"篩選條件：trade_date ≤ 30 天前、outcomes_computed_at IS NULL、"
                f"decision_label IS NOT NULL、is_valid IS NOT FALSE。\n\n"
                f"三組互斥，合計 {_total_check:,} 筆（= 尚未完成 {outcomes_pend:,} 筆）：\n"
                f"- 20D 已完成（fwd_return_20d IS NOT NULL）：{_has_20d:,} 筆\n"
                f"- 20D 未完成且有進場日（execution_date IS NOT NULL）：{_no_20d_exec:,} 筆\n"
                f"- 無進場日（execution_date IS NULL）：{_null_exec:,} 筆"
            )

    st.markdown("---")

    # ── 最近執行記錄 ─────────────────────────────────────────
    st.markdown("#### 最近執行記錄")
    exec_logs = m.get("exec_logs", [])
    if not exec_logs:
        st.caption("尚無執行記錄")
    else:
        for log in exec_logs:
            status = log.get("status", "unknown")
            s_color = (
                _GREEN
                if status == "success"
                else _YELLOW if status == "partial" else _RED
            )
            badge = _badge(status, s_color)
            total = log.get("total") or 0
            qual = log.get("qualified") or 0
            rec = log.get("recommended") or 0
            err = log.get("errors") or ""
            detail = f"分析 {total} → 合格 {qual} → 推薦 {rec}"
            st.markdown(
                f"`{log.get('date')}` &nbsp; {badge} &nbsp; "
                f"<small>{detail}</small>"
                + (
                    f"  <small style='color:{_RED}'>⚠ {err[:60]}</small>" if err else ""
                ),
                unsafe_allow_html=True,
            )

    st.markdown("---")

    # ── 異常警示 ─────────────────────────────────────────────
    warnings = []
    price_latest = _to_date(price_m.get("latest"))
    if price_latest and (date.today() - price_latest).days > 3:
        warnings.append(f"⚠️  股價資料已 {(date.today() - price_latest).days} 天未更新")
    chip_latest = _to_date(chip_m.get("latest"))
    if chip_latest and _trading_days_since(chip_latest) > 1:
        _chip_td_warn = _trading_days_since(chip_latest)
        _chip_root = (
            "；根因：TWSE OpenAPI 端點已損壞，T86 修復等待部署"
            if _chip_td_warn > 10
            else ""
        )
        warnings.append(
            f"⚠️  法人資料已 {_chip_td_warn} 交易日未更新（最後：{chip_latest}{_chip_root}）"
        )
    if fin_m.get("coverage_pct", 100) < 50:
        warnings.append(
            f"⚠️  財務資料覆蓋率僅 {fin_m.get('coverage_pct', 0):.0f}%，考慮執行 import_financials"
        )
    if rec_m.get("last_30d", 0) == 0:
        warnings.append("⚠️  近 30 天無任何推薦記錄，請確認分析流程是否正常運行")

    # Forward Signal 缺失日期 — 區分「部署前歷史缺口」與「部署後 pipeline 錯誤」
    fs_m = m.get("forward_signal", {})
    fs_missing = fs_m.get("missing_dates", [])
    _first_fs = fs_m.get("first_date")
    if fs_missing:
        # 部署前：早於第一筆 FS 的日期，屬正常歷史缺口
        pre_deploy = [r for r in fs_missing if _first_fs and r["date"] < _first_fs]
        # 部署後：FS 功能存在但缺失，屬 pipeline 錯誤
        post_deploy = [r for r in fs_missing if not _first_fs or r["date"] >= _first_fs]

        if post_deploy:
            st.markdown("#### 🔴 Forward Signal 缺失警告")
            st.error(
                f"**偵測到 {len(post_deploy)} 個部署後缺失日期** — "
                "這些天有 `analysis_results` 但 `forward_signals` 未寫入。\n\n"
                "該日的預測記錄**永遠無法補回**（補寫即不再是真正的 append-only OOS）。\n\n"
                "請確認 `main.py` 的 `write_forward_signals()` 是否因例外而靜默失敗。"
            )
            import pandas as _pd

            st.dataframe(
                _pd.DataFrame(
                    [
                        {
                            "日期": str(r["date"]),
                            "analysis_results 筆數": r["ar_cnt"],
                            "forward_signals": "❌ 缺失",
                        }
                        for r in post_deploy
                    ]
                ).set_index("日期"),
                use_container_width=True,
            )
            st.markdown("---")

        if pre_deploy:
            with st.expander(
                f"ℹ️  {len(pre_deploy)} 個日期為 FS 功能部署前（{_first_fs} 前），無 FS 屬正常，非 pipeline 錯誤"
            ):
                import pandas as _pd

                st.dataframe(
                    _pd.DataFrame(
                        [
                            {
                                "日期": str(r["date"]),
                                "analysis_results 筆數": r["ar_cnt"],
                                "說明": "部署前歷史缺口",
                            }
                            for r in pre_deploy
                        ]
                    ).set_index("日期"),
                    use_container_width=True,
                )

    _post_deploy_missing = (
        [r for r in fs_missing if not _first_fs or r["date"] >= _first_fs]
        if fs_missing
        else []
    )

    if warnings:
        st.markdown("#### ⚠️ 異常警示")
        for w in warnings:
            st.warning(w)
    elif not _post_deploy_missing:
        st.success("✅ 所有資料來源狀態正常")

    st.markdown("---")

    # ── 每日市場資料完整度 ────────────────────────────────────────
    st.markdown("#### 📊 每日市場資料完整度（近 20 交易日）")

    import pandas as _pd

    cov = _load_coverage_history(n_days=20)
    cov_rows = cov.get("rows", [])
    expected_uni = cov.get("expected", 0)

    if not cov_rows:
        st.info("尚無市場資料完整度記錄")
    else:
        # ── 最新交易日摘要 ────────────────────────────────────────
        latest_row = cov_rows[-1]
        latest_date = latest_row["date"]
        detail = _load_coverage_detail(latest_date)

        actual = detail.get("actual", latest_row["count"])
        missing = detail.get("missing", max(0, expected_uni - actual))
        ratio_now = latest_row.get("ratio") or 0.0

        # 覆蓋率門檻（僅供 UI 健康度顯示，不影響正式選股及 Safety Guard）
        def _coverage_status(ratio):
            if ratio is None:
                return "資料不足", _GRAY
            if ratio >= 0.95:
                return "股價資料完整度高", _GREEN
            if ratio >= 0.80:
                return "部分缺漏", _YELLOW
            if ratio > 0:
                return "嚴重缺漏", _RED
            return "資料不足", _GRAY

        impact_text, impact_c = _coverage_status(ratio_now if ratio_now > 0 else None)

        st.caption(
            f"追蹤有效分析股票池（{expected_uni:,} 檔）中各交易日具備有效收盤價的比例。"
            "涵蓋率門檻（≥95% 完整度高 / 80–95% 部分缺漏 / <80% 嚴重缺漏）僅用於此健康度顯示，不修改選股門檻。"
        )

        col1, col2, col3, col4 = st.columns(4)
        col1.metric("有效股票池", f"{expected_uni:,} 檔")
        col2.metric("已取得檔數", f"{actual:,} 檔")
        col3.metric("缺少資料", f"{missing:,} 檔")
        with col4:
            st.markdown(
                f'<div style="text-align:center;padding:10px;border-radius:8px;'
                f'border:2px solid {impact_c}20;background:{impact_c}10">'
                f'<div style="font-size:0.85rem;font-weight:700;color:{impact_c}">'
                f"{impact_text}</div>"
                f'<div style="font-size:0.7rem;color:#666">資料完整度狀態</div>'
                f"</div>",
                unsafe_allow_html=True,
            )

        # ── 缺漏原因分解 ─────────────────────────────────────────
        if missing > 0 and detail:
            n_delisted = detail.get("delisted", 0)
            n_suspended = detail.get("suspended", 0)
            n_not_listed = detail.get("not_listed", 0)
            n_other = detail.get("other_missing", 0)
            parts = []
            if n_delisted:
                parts.append(f"已下市 {n_delisted} 檔")
            if n_suspended:
                parts.append(f"停牌 {n_suspended} 檔")
            if n_not_listed:
                parts.append(f"尚未上市 {n_not_listed} 檔")
            if n_other:
                parts.append(f"資料缺漏 {n_other} 檔")
            st.caption(f"**缺少 {missing} 檔原因：** " + "、".join(parts))

            other_ids = detail.get("other_missing_ids", [])
            if other_ids:
                # Classify structural non-tradeable stocks vs genuine API gaps
                dr_ids = [s for s in other_ids if s.startswith("91")]
                etf_ids = [s for s in other_ids if s in ("0060", "0080", "0081")]
                genuine_ids = [
                    s for s in other_ids if s not in dr_ids and s not in etf_ids
                ]
                notes = []
                if dr_ids:
                    notes.append(
                        f"存託憑證 {len(dr_ids)} 檔（DR，無 TWSE 每日股價，屬正常）"
                    )
                if etf_ids:
                    notes.append(f"ETF {len(etf_ids)} 檔（非股票商品，屬正常）")
                if genuine_ids:
                    notes.append(
                        f"其他 {len(genuine_ids)} 檔（股票池名單可能包含已下市或合併股票，建議核查更新）"
                    )
                with st.expander(
                    f"ℹ️ 分析股票池中 {len(other_ids)} 檔今日無收盤價（點擊展開說明）"
                ):
                    for note in notes:
                        st.caption(f"• {note}")
                    st.caption(
                        "股票池名單最後同步時間可能早於部分股票下市或合併日期。"
                        "正式選股不使用無收盤價的股票，選股結果不受影響。"
                    )
                    if genuine_ids:
                        st.caption("待核查：" + "、".join(genuine_ids[:30]))

        # ── 近 20 日明細表（主要欄位）────────────────────────────
        ratios = [r["ratio"] for r in cov_rows if r["ratio"] is not None]
        df_cov = _pd.DataFrame(
            [
                {
                    "日期": str(r["date"]),
                    "已取得檔數": r["count"],
                    "應取得檔數": r["expected"],
                    "覆蓋率": (
                        f"{r['ratio']*100:.1f}%" if r["ratio"] is not None else "—"
                    ),
                    "資料狀態": _coverage_status(r["ratio"])[0],
                }
                for r in reversed(cov_rows)
            ]
        )
        st.dataframe(df_cov.set_index("日期"), use_container_width=True)

        # ── 進階資訊（Gate 設定 + 門檻模擬）────────────────────
        with st.expander("🔧 進階資訊：Forward Gate 設定與門檻模擬"):
            from config import FORWARD_MARKET_COVERAGE

            _min_ratio = FORWARD_MARKET_COVERAGE.get("min_ratio")
            _min_count = FORWARD_MARKET_COVERAGE.get("min_count", 200)

            st.markdown("**目前 Gate 設定**")
            st.caption(
                f"L2a 絕對下限：{_min_count} 檔（分析宇宙中有 ≥ {_min_count} 檔具備收盤價才允許寫入）\n\n"
                f"L2b 比例下限：{'**停用（None）**' if _min_ratio is None else f'**{_min_ratio:.0%}**'}"
            )
            if _min_ratio is None:
                st.info(
                    "**min_ratio=None 實際行為**：只要分析宇宙中有 ≥ 200 檔具備收盤價，"
                    "L2 Gate 就通過，不設比例下限。"
                )

            if ratios:
                st.markdown("**門檻模擬（近 20 交易日）**")
                st.caption(
                    "若啟用各門檻，以下天數的 ForwardSignal 寫入會被阻擋（唯讀模擬）："
                )
                sim_rows = []
                for thr in [0.70, 0.75, 0.80, 0.85, 0.90]:
                    blocked = sum(1 for r in ratios if r < thr)
                    sim_rows.append(
                        {
                            "門檻": f"{thr:.0%}",
                            "阻擋天數": blocked,
                            "通過天數": len(ratios) - blocked,
                            "阻擋率": f"{blocked / len(ratios) * 100:.0f}%",
                            "建議": (
                                "可考慮"
                                if blocked <= 2
                                else "謹慎評估" if blocked <= 5 else "過於嚴格"
                            ),
                        }
                    )
                st.dataframe(
                    _pd.DataFrame(sim_rows).set_index("門檻"), use_container_width=True
                )

            st.markdown("**原始筆數明細（DailyPrice 全市場）**")
            st.caption(
                "DailyPrice 資料庫包含全市場商品（含分析宇宙外的股票/ETF）。"
                "下表顯示每日原始收錄筆數，僅供資料來源確認使用，不影響覆蓋率計算。"
            )
            df_raw = _pd.DataFrame(
                [
                    {
                        "日期": str(r["date"]),
                        "原始筆數（全市場）": r.get("raw_count", r["count"]),
                        "股票池覆蓋數": r["count"],
                        "差異（全市場外）": r.get("raw_count", r["count"]) - r["count"],
                    }
                    for r in reversed(cov_rows)
                ]
            )
            st.dataframe(df_raw.set_index("日期"), use_container_width=True)

            st.markdown("**覆蓋率定義說明**")
            st.caption(
                "分子：指定交易日、分析股票池（Stock.is_excluded=False）內，"
                "具備有效收盤價的 DISTINCT stock_id 數量。\n\n"
                "分母：Stock 資料表中 is_excluded != True 的標的總數（固定宇宙）。\n\n"
                "DailyPrice 含宇宙外資料屬正常設計（全市場資料庫）；"
                "覆蓋率已修正為股票池內實際覆蓋數，不受全市場筆數影響。"
            )

    st.markdown("---")

    # ── 技術指標資料品質漏斗（DQ Guard dq_v1.0）─────────────────────────────
    st.markdown("#### 🔎 技術指標資料品質漏斗")
    st.caption(
        "追蹤各交易日 MA20/MA60 有效性，確認哪些股票在交易日連續性檢查下"
        "可提供完整技術指標。每 5 分鐘更新。"
    )

    @st.cache_data(ttl=300)
    def _load_dq_funnel(trade_date_str: str) -> dict:
        try:
            from src.services.data_quality_guard import DQ_GUARD_VERSION as _DQ_VER
            from src.services.data_quality_guard import (
                get_pool_funnel,
                get_trading_calendar_from_db,
            )

            _s = get_session()
            _cal = get_trading_calendar_from_db(_s, date.fromisoformat(trade_date_str))
            if not _cal:
                _s.close()
                return {}
            _funnel = get_pool_funnel(_s, date.fromisoformat(trade_date_str), _cal)
            _s.close()
            return {
                "version": _DQ_VER,
                "formal_pool": _funnel.formal_pool,
                "has_today_close": _funnel.has_today_close,
                "has_today_close_pct": _funnel.has_today_close_pct,
                "ma20_valid": _funnel.ma20_valid,
                "ma20_contaminated": _funnel.ma20_contaminated,
                "ma60_valid": _funnel.ma60_valid,
                "ma60_contaminated": _funnel.ma60_contaminated,
                "full_indicator_qualified": _funnel.full_indicator_qualified,
                "signals_generated": _funnel.signals_generated,
                "recommendations_generated": _funnel.recommendations_generated,
            }
        except Exception as e:
            logger.warning(f"_load_dq_funnel: {e}")
            return {}

    _latest_price_date = _to_date(price_m.get("latest"))
    _dq_date = _latest_price_date or date.today()
    dq = _load_dq_funnel(str(_dq_date))

    if not dq:
        st.info("DQ Guard 資料尚未載入，請確認 data_quality_guard 模組已部署。")
    else:
        _dq_ver = dq.get("version", "—")
        st.caption(f"DQ_GUARD_VERSION: `{_dq_ver}` ／ 交易日：`{_dq_date}`")

        _fp = dq.get("formal_pool", 0)
        _tc = dq.get("has_today_close", 0)
        _tc_pct = dq.get("has_today_close_pct", 0.0)
        _ma20v = dq.get("ma20_valid", 0)
        _ma20c = dq.get("ma20_contaminated", 0)
        _ma60v = dq.get("ma60_valid", 0)
        _ma60c = dq.get("ma60_contaminated", 0)
        _fiq = dq.get("full_indicator_qualified", 0)
        _sigs = dq.get("signals_generated", 0)
        _recs = dq.get("recommendations_generated", 0)

        _funnel_rows = [
            ("L1 正式股票池", _fp, None, _GREEN),
            (
                "L2 有今日收盤價",
                _tc,
                f"{_tc_pct:.1f}%",
                _GREEN if _tc_pct >= 90 else _YELLOW,
            ),
            (
                "L3 MA20 連續（無缺口）",
                _ma20v,
                f"{_ma20v}/{_tc}",
                _GREEN if _ma20c == 0 else _YELLOW,
            ),
            (
                "L4 MA60 連續（無缺口）",
                _ma60v,
                f"{_ma60v}/{_tc}",
                _GREEN if _ma60c == 0 else _YELLOW,
            ),
            (
                "L5 完整指標合格（≥60筆+MA60）",
                _fiq,
                f"{_fiq}/{_tc}",
                _GREEN if _fiq >= _tc * 0.9 else _YELLOW,
            ),
            (
                "L6 本日訊號 / 推薦",
                f"{_sigs} / {_recs}",
                None,
                _GREEN if _sigs > 0 else _GRAY,
            ),
        ]

        # Render funnel table
        st.markdown(
            '<table style="width:100%;border-collapse:collapse;font-size:0.85rem">'
            '<tr style="border-bottom:1px solid #e0e0e0">'
            '<th style="text-align:left;padding:6px 8px;color:#555">層級</th>'
            '<th style="text-align:right;padding:6px 8px;color:#555">檔數</th>'
            '<th style="text-align:right;padding:6px 8px;color:#555">比例</th>'
            "</tr>"
            + "".join(
                f'<tr style="border-bottom:1px solid #f0f0f0">'
                f'<td style="padding:5px 8px">{label}</td>'
                f'<td style="text-align:right;padding:5px 8px;font-weight:600;color:{color}">{count}</td>'
                f'<td style="text-align:right;padding:5px 8px;color:#777">{pct if pct else "—"}</td>'
                f"</tr>"
                for label, count, pct, color in _funnel_rows
            )
            + "</table>",
            unsafe_allow_html=True,
        )

        st.markdown('<div style="margin-top:12px"></div>', unsafe_allow_html=True)

        # Contamination warnings
        if _ma20c > 0:
            st.warning(
                f"⚠️ **MA20 污染：** {_ma20c} 檔股票的 MA20 窗口存在交易日缺口，"
                "技術指標不可靠。建議確認歷史股價資料完整性。"
            )
        if _ma60c > 0:
            st.warning(
                f"⚠️ **MA60 污染：** {_ma60c} 檔股票的 MA60 窗口存在交易日缺口，"
                "MA60 值不可靠。"
            )
        if _ma20c == 0 and _ma60c == 0 and _fiq > 0:
            st.success(f"✅ MA20/MA60 無缺口污染，{_fiq} 檔完整指標合格。")

        with st.expander("🔧 DQ Guard 說明"):
            st.caption(
                f"**DQ_GUARD_VERSION: {_dq_ver}** — 生效日期 2026-12-16\n\n"
                "dq-R01: 正式池成員（is_excluded = False）\n"
                "dq-R02: latest_date == 最近交易日（使用 0050 代理日曆）\n"
                "dq-R03: MA20 無缺口（最近 20 筆 = 最近 20 交易日）\n"
                "dq-R04: MA60 無缺口（最近 60 筆 = 最近 60 交易日）\n"
                "dq-R05: 窗口內無無效收盤價（close ≤ 0 或 NULL）\n"
                "dq-R06: 窗口內無重複日期\n\n"
                "FULL_INDICATORS: R01–R06 全部通過；"
                "MA20_ONLY: R04 未通過（MA60 有缺口）；"
                "NO_VALID_MA: MA20 也有缺口；"
                "STALE: 無今日收盤價；"
                "INELIGIBLE: 不在池中或資料不足。\n\n"
                "此模組為唯讀，不修改任何 DB 資料或選股邏輯。"
                "未來績效研究可依 DQ_GUARD_VERSION 分組比較。"
            )
