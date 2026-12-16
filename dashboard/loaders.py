"""
loaders.py — Cached data-loading functions shared across all dashboard pages.
All DB queries are wrapped in @st.cache_data to avoid redundant round trips.

A5 — Traffic instrumentation (dev-env only):
  Call loader_stats.snapshot() before/after a function to measure:
  - query_count: DB round-trips via SQLAlchemy event listener
  - estimated_bytes: row_count × avg_col_size heuristic
  - cache_hit: True if the function returned from @st.cache_data without querying
  Production: instrumentation is disabled when LOADER_STATS_ENABLED is not set.
"""

import json
import logging
import os
import re
from datetime import date, timedelta

import pandas as pd
import streamlit as st

from config import REPORTS_DIR

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# A5: lightweight query stats (enabled only in dev via LOADER_STATS_ENABLED=1)
# ---------------------------------------------------------------------------
_STATS_ENABLED = os.environ.get("LOADER_STATS_ENABLED") == "1"


class _LoaderStats:
    """Thread-local query counter attached via SQLAlchemy before_cursor_execute."""

    def __init__(self):
        self._count = 0
        self._rows = 0

    def reset(self):
        self._count = 0
        self._rows = 0

    def record(self, rows: int = 0):
        self._count += 1
        self._rows += rows

    def snapshot(self) -> dict:
        return {"queries": self._count, "rows": self._rows}


_lstats = _LoaderStats()


def enable_loader_stats():
    """Attach SQLAlchemy query event to count DB round-trips (dev use only)."""
    if not _STATS_ENABLED:
        return
    try:
        from sqlalchemy import event

        from src.database import engine as _engine

        @event.listens_for(_engine, "before_cursor_execute")
        def _before(_conn, _cursor, _stmt, _params, _context, _exec_many):
            _lstats._count += 1

        logger.debug("loader_stats: SQLAlchemy event listener attached")
    except Exception as e:
        logger.debug(f"loader_stats: could not attach ({e})")


def _sanitize_trading_plan(d: dict) -> dict:
    """
    Recompute entry/stop/target from current price + stored ATR
    when the stored values are stale (computed from a different price era).
    Stale = stop_price >= price, or entry_low > price * 1.5.
    """
    price = d.get("price")
    atr = d.get("atr")
    stop_p = d.get("stop_price")
    entry_low = d.get("entry_low")
    if not price or price <= 0:
        return d
    stale = (stop_p is not None and stop_p >= price) or (
        entry_low is not None and entry_low > price * 1.5
    )
    if not stale:
        return d
    if atr and atr > 0 and atr < price * 0.5:
        d["entry_low"] = round(price - 0.3 * atr, 2)
        d["entry_high"] = round(price + 0.3 * atr, 2)
        d["stop_price"] = round(price - 2.0 * atr, 2)
        d["target1"] = round(price + 2.5 * atr, 2)
        d["target2"] = round(price + 5.0 * atr, 2)
    else:
        d["entry_low"] = None
        d["entry_high"] = None
        d["stop_price"] = None
        d["target1"] = None
        d["target2"] = None
    return d


@st.cache_data(ttl=1800)
def load_report(report_date: date) -> str:
    try:
        from src.database import DailyReport, get_session

        s = get_session()
        r = s.query(DailyReport).filter_by(date=report_date).first()
        s.close()
        if r and r.content_md:
            return r.content_md
    except Exception as e:
        logger.warning(f"load_report({report_date}) DB failed: {e}")
    path = REPORTS_DIR / "daily" / f"{report_date.isoformat()}_report.md"
    return path.read_text(encoding="utf-8") if path.exists() else ""


@st.cache_data(ttl=1800)
def load_exec_logs(limit: int = 90) -> pd.DataFrame:
    try:
        from sqlalchemy import func, select

        from src.database import ExecutionLog, get_session

        s = get_session()
        subq = (
            select(func.max(ExecutionLog.id).label("max_id"))
            .group_by(ExecutionLog.date)
            .subquery()
        )
        rows = (
            s.execute(
                select(ExecutionLog)
                .where(ExecutionLog.id.in_(select(subq.c.max_id)))
                .order_by(ExecutionLog.date.desc())
                .limit(limit)
            )
            .scalars()
            .all()
        )
        s.close()
        return pd.DataFrame(
            [
                {
                    "date": r.date,
                    "status": r.status,
                    "analyzed": r.total_stocks,
                    "qualified": r.qualified_stocks,
                    "recs": r.recommended_stocks,
                }
                for r in rows
            ]
        )
    except Exception as e:
        logger.warning(f"load_exec_logs failed: {e}")
        return pd.DataFrame()


@st.cache_data(ttl=300)
def load_latest_completed_date() -> "date | None":
    """Most recent date in execution_log with status='success'."""
    try:
        from sqlalchemy import func, select

        from src.database import ExecutionLog, get_session

        s = get_session()
        result = s.execute(
            select(func.max(ExecutionLog.date)).where(ExecutionLog.status == "success")
        ).scalar()
        s.close()
        return result
    except Exception as e:
        logger.warning(f"load_latest_completed_date: {e}")
        return None


@st.cache_data(ttl=300)
def load_latest_signal_date() -> "date | None":
    """Most recent forward_signals trade_date with AR batch consistency.

    Returns the date even for PARTIAL pipeline runs (timeout/partial success).
    Distinct from load_latest_completed_date() which requires execution_log success.
    Validates batch consistency: analysis_results must also have data for the date.
    """
    try:
        from sqlalchemy import func, select

        from src.database import AnalysisResult, ForwardSignal, get_session

        s = get_session()
        fs_date = s.execute(
            select(func.max(ForwardSignal.trade_date))
            .where(ForwardSignal.model_version == "v8.0")
            .where(ForwardSignal.is_valid.is_(True))
        ).scalar()
        if not fs_date:
            s.close()
            return None
        ar_count = s.execute(
            select(func.count())
            .select_from(AnalysisResult)
            .where(AnalysisResult.date == fs_date)
        ).scalar()
        s.close()
        return fs_date if (ar_count and ar_count > 0) else None
    except Exception as e:
        logger.warning(f"load_latest_signal_date: {e}")
        return None


@st.cache_data(ttl=300)
def load_pipeline_status_for_date(d: "date") -> str:
    """Returns pipeline execution status for date d.

    'SUCCESS'          — execution_logs has status='success' for this date
    'DATA_UNAVAILABLE' — execution_logs has status='data_unavailable' (MARKET_DATA_GUARD v1.0:
                         0050 SQLite missing dates or continuity gap in 60-TD window; see
                         main.py Step 8 comment for full chain and Dec 16 2026 incident details)
    'PARTIAL_TIMEOUT'  — forward_signals exist but no terminal execution_log
    'PENDING'          — no forward_signals found
    'UNKNOWN'          — query error
    """
    try:
        from sqlalchemy import func, select

        from src.database import ExecutionLog, ForwardSignal, get_session

        s = get_session()
        exec_row = s.execute(
            select(ExecutionLog.status)
            .where(ExecutionLog.date == d)
            .order_by(ExecutionLog.id.desc())
            .limit(1)
        ).scalar()
        if exec_row == "success":
            s.close()
            return "SUCCESS"
        if exec_row == "data_unavailable":
            s.close()
            return "DATA_UNAVAILABLE"
        fs_count = s.execute(
            select(func.count())
            .select_from(ForwardSignal)
            .where(ForwardSignal.trade_date == d)
            .where(ForwardSignal.model_version == "v8.0")
            .where(ForwardSignal.is_valid.is_(True))
        ).scalar()
        s.close()
        return "PARTIAL_TIMEOUT" if (fs_count and fs_count > 0) else "PENDING"
    except Exception as e:
        logger.warning(f"load_pipeline_status_for_date: {e}")
        return "UNKNOWN"


@st.cache_data(ttl=1800)
def load_recent_recs(days: int = 60) -> pd.DataFrame:
    try:
        from sqlalchemy import select

        from src.database import Recommendation, get_session

        s = get_session()
        since = date.today() - timedelta(days=days)
        rows = (
            s.execute(
                select(Recommendation)
                .where(Recommendation.date >= since)
                .order_by(Recommendation.date.desc())
            )
            .scalars()
            .all()
        )
        s.close()
        return pd.DataFrame(
            [
                {
                    "date": r.date,
                    "stock_id": r.stock_id,
                    "rec_level": r.rec_level,
                    "confidence": r.confidence,
                    "summary": r.summary,
                    "advantages": json.loads(r.advantages) if r.advantages else [],
                    "risks": json.loads(r.risks) if r.risks else [],
                    "watch_points": (
                        json.loads(r.watch_points) if r.watch_points else []
                    ),
                    "ai_conclusion": r.ai_conclusion or "",
                }
                for r in rows
            ]
        )
    except Exception as e:
        logger.warning(f"load_recent_recs failed: {e}")
        return pd.DataFrame()


def _is_etf_or_excluded(sid: str, name: str) -> bool:
    """判斷是否為 ETF/權證/非個股標的，需從清單中排除。"""
    import re

    from config import EXCLUDE_KEYWORDS, EXCLUDE_PATTERNS

    # 代碼以 0 開頭 → ETF（0050, 0056 等）
    if sid.startswith("0"):
        return True
    # 代碼含英文字母 → 權證/DR 等
    if re.search(r"[A-Za-z]", sid):
        return True
    # 名稱含排除關鍵字
    name_upper = name.upper()
    if any(kw.upper() in name_upper for kw in EXCLUDE_KEYWORDS):
        return True
    # 代碼 pattern 比對
    for pat in EXCLUDE_PATTERNS:
        if re.match(pat, sid):
            return True
    return False


@st.cache_data(ttl=86400)
def load_stock_metadata() -> "dict[str, dict]":
    """股票代號 → {name, industry, market} 共用快取（TTL=24h）。

    供多個 loader 共享，避免各自重複 SELECT * FROM stocks。
    只載入 UI 需要的三個欄位，不觸發 ORM 全欄位載入。
    """
    try:
        from sqlalchemy import select

        from src.database import Stock, get_session

        s = get_session()
        rows = s.execute(
            select(Stock.stock_id, Stock.name, Stock.industry, Stock.market)
        ).all()
        s.close()
        return {
            r.stock_id: {
                "name": r.name or "",
                "industry": r.industry or "",
                "market": r.market or "",
            }
            for r in rows
        }
    except Exception as e:
        logger.warning(f"load_stock_metadata failed: {e}")
        return {}


@st.cache_data(ttl=86400)
def load_stock_names() -> dict:
    """股票代號→名稱對照表：優先讀本地 DB，再從 TWSE API 補缺（排除 ETF/非個股）"""
    names = {}
    try:
        from sqlalchemy import select

        from src.database import Stock, get_session

        s = get_session()
        rows = s.execute(select(Stock)).scalars().all()
        s.close()
        names = {r.stock_id: r.name for r in rows if r.name}
    except Exception as e:
        logger.warning(f"load_stock_names DB failed: {e}")
    try:
        import requests

        r = requests.get(
            "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL",
            timeout=8,
            headers={"Accept": "application/json"},
        )
        if r.ok:
            for item in r.json():
                sid = item.get("Code", "").strip()
                name = item.get("Name", "").strip()
                # 已在 DB 中的優先保留 DB 名稱，且排除非個股標的
                if (
                    sid
                    and name
                    and sid not in names
                    and not _is_etf_or_excluded(sid, name)
                ):
                    names[sid] = name
    except Exception as e:
        logger.warning(f"load_stock_names TWSE API failed: {e}")
    # 移除 DB 中本身就是 ETF/非個股的條目
    return {
        sid: name for sid, name in names.items() if not _is_etf_or_excluded(sid, name)
    }


@st.cache_data(ttl=86400)
def load_stock_list() -> list:
    """回傳 [(顯示文字, stock_id), ...] 供 selectbox 搜尋用（已排除 ETF/非個股）。"""
    names = load_stock_names()
    return sorted(
        [(f"{name}（{sid}）", sid) for sid, name in names.items()], key=lambda x: x[1]
    )


@st.cache_data(ttl=1800)
def load_stock_prices() -> dict:
    """讀取 DB 最新一日收盤價。回傳 {stock_id: close_price}

    A4: TTL extended to 1800s — daily close prices are immutable once written.
    Intraday quotes remain separate via load_live_prices() (TTL=30s).
    Cache invalidates naturally when pipeline writes a new date and callers
    verify freshness via load_latest_signal_date().
    """
    prices = {}
    try:
        from sqlalchemy import func

        from src.database import DailyPrice, get_session

        s = get_session()
        latest_date = s.query(func.max(DailyPrice.date)).scalar()
        if latest_date:
            rows = (
                s.query(DailyPrice.stock_id, DailyPrice.close)
                .filter_by(date=latest_date)
                .all()
            )
            prices = {sid: close for sid, close in rows if close}
        s.close()
    except Exception as e:
        logger.warning(f"load_stock_prices failed: {e}")
    return prices


@st.cache_data(ttl=300)
def load_recommendations_state(target_date: date) -> dict:
    """
    T1: Return structured state for the rec section.
    Uses ExecutionLog.status as primary guard source of truth — independent of Recommendation,
    so DATA_UNAVAILABLE is detected even when top_recs=[] and no rows were saved.

    Status taxonomy:
      - "data_unavailable": MARKET_DATA_GUARD fired (ExecutionLog.status="data_unavailable")
      - "has_recs"        : pipeline ran normally, N formal recommendations present
      - "no_recs"         : pipeline ran normally, produced 0 formal recommendations
      - "not_scheduled"   : no PipelineFunnel AND no ExecutionLog for target_date
      - "query_failed"    : DB exception, cannot determine state

    Returns {"status": str, "count": int, "funnel_exists": bool}
    """
    try:
        from sqlalchemy import func as _func
        from sqlalchemy import select

        from src.database import (
            ExecutionLog,
            PipelineFunnel,
            Recommendation,
            get_session,
        )

        s = get_session()

        # T1: ExecutionLog.status is the authoritative guard signal.
        # Pick the most recent log row for target_date (re-runs overwrite with latest).
        exec_status = s.execute(
            select(ExecutionLog.status)
            .where(ExecutionLog.date == target_date)
            .order_by(ExecutionLog.id.desc())
            .limit(1)
        ).scalar_one_or_none()

        funnel_exists = (
            s.execute(
                select(_func.count())
                .select_from(PipelineFunnel)
                .where(PipelineFunnel.date == target_date)
            ).scalar()
            or 0
        ) > 0
        count = (
            s.execute(
                select(_func.count())
                .select_from(Recommendation)
                .where(
                    Recommendation.date == target_date,
                    Recommendation.tier == "recommend",
                )
            ).scalar()
            or 0
        )
        s.close()

        # Priority: guard state > rec count > pipeline existence
        if exec_status == "data_unavailable":
            status = "data_unavailable"
        elif not funnel_exists and exec_status is None:
            status = "not_scheduled"
        elif count > 0:
            status = "has_recs"
        else:
            status = "no_recs"

        return {"status": status, "count": count, "funnel_exists": funnel_exists}
    except Exception as e:
        logger.warning(f"load_recommendations_state: {e}")
        return {"status": "query_failed", "count": 0, "funnel_exists": False}


@st.cache_data(ttl=1800)
def load_db_recommendations(target_date: date) -> list:
    """從 DB recommendations 表讀取當日推薦，組成 render_rec_card 所需格式。"""
    try:
        from sqlalchemy import select

        from src.database import (
            AnalysisResult,
            DailyPrice,
            PositionMonitor,
            Recommendation,
            get_session,
        )

        # A2: shared stock metadata cache (avoids per-call SELECT * FROM stocks)
        stock_meta = load_stock_metadata()
        stock_name_map = {sid: m["name"] for sid, m in stock_meta.items() if m["name"]}
        industry_map = {
            sid: m["industry"] for sid, m in stock_meta.items() if m["industry"]
        }

        s = get_session()
        recs_rows = (
            s.execute(
                select(Recommendation)
                .where(
                    Recommendation.date == target_date,
                    Recommendation.tier == "recommend",
                    Recommendation.is_valid.isnot(False),
                )
                .order_by(Recommendation.confidence.desc())
            )
            .scalars()
            .all()
        )
        ar_map = {
            r.stock_id: r
            for r in s.execute(
                select(AnalysisResult).where(AnalysisResult.date == target_date)
            )
            .scalars()
            .all()
        }
        rec_ids = [r.stock_id for r in recs_rows]
        # A1: only load position monitor rows for rec stocks; only the 3 columns used by UI.
        # Skips mc_result JSONB (~10 KB/row) which is never read by this function.
        # F10: match PositionMonitor by both stock_id AND signal_date = target_date to avoid
        # mixing trading plans from different signal dates for the same stock.
        # If no row matches the exact signal_date, the UI shows missing data (no cross-use).
        pm_map: dict = {}
        if rec_ids:
            pm_rows = s.execute(
                select(
                    PositionMonitor.stock_id,
                    PositionMonitor.target_price,
                    PositionMonitor.stop_loss_price,
                    PositionMonitor.position_pct,
                ).where(
                    PositionMonitor.stock_id.in_(rec_ids),
                    PositionMonitor.signal_date == target_date,
                    PositionMonitor.status.in_(("pending_open", "active")),
                )
            ).all()
            # S1: guard against ambiguous PositionMonitor rows.
            # Two rows for the same (stock_id, signal_date) means the active trading plan
            # is indeterminate — using either row arbitrarily would misrepresent which plan
            # is active and could substitute an adjusted stop/target for the original.
            # When ambiguous, exclude the stock from pm_map; UI shows no PM data for it.
            _pm_seen: set = set()
            _pm_ambiguous: set = set()
            pm_map = {}
            for _pmr in pm_rows:
                if _pmr.stock_id in _pm_seen:
                    _pm_ambiguous.add(_pmr.stock_id)
                else:
                    _pm_seen.add(_pmr.stock_id)
                    pm_map[_pmr.stock_id] = _pmr
            for _sid_dup in _pm_ambiguous:
                logger.warning(
                    f"load_db_recommendations: ambiguous PositionMonitor — multiple rows for "
                    f"stock_id={_sid_dup} signal_date={target_date}; "
                    "excluding all PM data for this stock (original rec plan preserved)"
                )
                pm_map.pop(_sid_dup, None)
        # P0-C: batch latest-price query (replaces N+1 per-stock loop)
        db_price_map: dict = {}
        db_price_date_map: dict = {}
        signal_close_map: dict = {}
        if rec_ids:
            from sqlalchemy import func as _func

            _latest_subq = (
                select(
                    DailyPrice.stock_id,
                    _func.max(DailyPrice.date).label("max_date"),
                )
                .where(DailyPrice.stock_id.in_(rec_ids))
                .group_by(DailyPrice.stock_id)
                .subquery()
            )
            _latest_rows = s.execute(
                select(DailyPrice.stock_id, DailyPrice.close, DailyPrice.date).join(
                    _latest_subq,
                    (DailyPrice.stock_id == _latest_subq.c.stock_id)
                    & (DailyPrice.date == _latest_subq.c.max_date),
                )
            ).all()
            for _lr in _latest_rows:
                db_price_map[_lr.stock_id] = _lr.close
                db_price_date_map[_lr.stock_id] = _lr.date

            # signal-date close (訊號當日收盤，與最新價格分開標示)
            _sig_rows = s.execute(
                select(DailyPrice.stock_id, DailyPrice.close).where(
                    DailyPrice.stock_id.in_(rec_ids),
                    DailyPrice.date == target_date,
                )
            ).all()
            signal_close_map = {_sr.stock_id: _sr.close for _sr in _sig_rows}
        s.close()

        # Consecutive Core Picks days per stock
        consecutive_map: dict = {}
        try:
            from collections import defaultdict

            s2 = get_session()
            if rec_ids:
                past_rows = s2.execute(
                    select(Recommendation.stock_id, Recommendation.date)
                    .where(
                        Recommendation.stock_id.in_(rec_ids),
                        Recommendation.tier == "recommend",
                        Recommendation.date <= target_date,
                        Recommendation.is_valid.isnot(
                            False
                        ),  # R6: exclude invalidated recs
                    )
                    .order_by(Recommendation.stock_id, Recommendation.date.desc())
                ).all()
                s2.close()
                # F13: deduplicate same-date entries before consecutive calculation
                hist: dict = defaultdict(set)
                for sid, d in past_rows:
                    hist[sid].add(d)
                from src.core.trading_calendar import prev_trading_day as _ptd

                for sid, dates in hist.items():
                    dates_sorted = sorted(dates, reverse=True)
                    cnt = 1
                    for i in range(1, len(dates_sorted)):
                        # P1-B: use trading-calendar adjacency instead of ≤5 calendar days
                        if _ptd(dates_sorted[i - 1]) == dates_sorted[i]:
                            cnt += 1
                        else:
                            break
                    consecutive_map[sid] = cnt
        except Exception as _e:
            logger.warning(f"consecutive_map: {_e}")

        result = []
        for r in recs_rows:
            ar = ar_map.get(r.stock_id)
            pm = pm_map.get(r.stock_id)
            result.append(
                {
                    "rec_db_id": r.id,
                    "name": getattr(r, "stock_name", None)
                    or stock_name_map.get(r.stock_id, ""),
                    "sid": r.stock_id,
                    "price": db_price_map.get(r.stock_id),
                    "level": r.rec_level or "B",
                    "scores": {
                        "quality": ar.quality_score if ar else 0,
                        "timing": ar.timing_score if ar else 0,
                        "behavior": ar.behavior_score if ar else 0,
                        "risk": ar.risk_score if ar else 0,
                        "total": ar.total_score if ar else 0,
                    },
                    "confidence": r.confidence or 0,
                    "advantages": json.loads(r.advantages) if r.advantages else [],
                    "risks": json.loads(r.risks) if r.risks else [],
                    "watch": json.loads(r.watch_points) if r.watch_points else [],
                    "conclusion": r.ai_conclusion or "",
                    "summary": r.summary or "",
                    "target_price": pm.target_price if pm else None,
                    "stop_loss_price": pm.stop_loss_price if pm else None,
                    "position_pct": pm.position_pct if pm else None,
                    # V2 Decision Center fields
                    "trade_signal": getattr(r, "trade_signal", None) or "wait",
                    "setup_type": getattr(r, "setup_type", None) or "none",
                    "ma20_gap": getattr(r, "ma20_gap", None),
                    "price_trend_score": getattr(r, "price_trend_score", None),
                    "entry_low": getattr(r, "entry_low", None),
                    "entry_high": getattr(r, "entry_high", None),
                    "stop_price": getattr(r, "stop_price", None),
                    "target1": getattr(r, "target1", None),
                    "target2": getattr(r, "target2", None),
                    "atr": getattr(r, "atr", None),
                    "vol_ratio": getattr(r, "vol_ratio", None),
                    # P3/P4 fields
                    "industry": industry_map.get(r.stock_id, ""),
                    "consecutive_days": consecutive_map.get(r.stock_id, 1),
                    # Stock-level data quality
                    "data_quality": (
                        json.loads(r.data_quality_json)
                        if getattr(r, "data_quality_json", None)
                        else None
                    ),
                    "missing_data_factors": getattr(r, "missing_data_factors", None),
                    # Phase 3: price source date for PREVIOUS_CLOSE labeling
                    "price_date": db_price_date_map.get(r.stock_id),
                    # P0-3: official signal date (Recommendation.date), distinct from price_date
                    "rec_date": r.date,
                    # P0-C: signal-date close (訊號當日收盤，與最新 price_date 分開標示)
                    "signal_close": signal_close_map.get(r.stock_id),
                    # P0-B/C: pipeline regime at signal time (±3% MA60), None = 未記錄
                    "signal_regime": getattr(r, "market_regime", None),
                    # D: traceability — model version for buy-form metadata
                    "model_version": "v8.0",
                }
            )
            _sanitize_trading_plan(result[-1])
        return result
    except Exception as e:
        logger.warning(f"load_db_recommendations failed: {e}")
        return []


@st.cache_data(ttl=1800)
def load_opportunity_recs(target_date: date) -> list:
    """從 DB 讀取當日 tier='opportunity' 的推薦（New Opportunities），供 overview 頁獨立顯示。"""
    try:
        from sqlalchemy import desc as _desc
        from sqlalchemy import select

        from src.database import (
            AnalysisResult,
            DailyPrice,
            Recommendation,
            get_session,
        )

        # A2: shared stock metadata cache
        stock_name_map = {
            sid: m["name"] for sid, m in load_stock_metadata().items() if m["name"]
        }

        s = get_session()
        rows = (
            s.execute(
                select(Recommendation)
                .where(
                    Recommendation.date == target_date,
                    Recommendation.tier == "opportunity",
                    Recommendation.is_valid.isnot(False),
                )
                .order_by(Recommendation.total_score.desc())
            )
            .scalars()
            .all()
        )
        ar_map = {
            r.stock_id: r
            for r in s.execute(
                select(AnalysisResult).where(AnalysisResult.date == target_date)
            )
            .scalars()
            .all()
        }
        db_price_map = {}
        for r in rows:
            dp = s.execute(
                select(DailyPrice)
                .where(DailyPrice.stock_id == r.stock_id)
                .order_by(_desc(DailyPrice.date))
                .limit(1)
            ).scalar_one_or_none()
            if dp:
                db_price_map[r.stock_id] = dp.close
        s.close()
        result = []
        for r in rows:
            ar = ar_map.get(r.stock_id)
            result.append(
                {
                    "name": r.stock_name or stock_name_map.get(r.stock_id, ""),
                    "sid": r.stock_id,
                    "price": db_price_map.get(r.stock_id),
                    "level": r.rec_level or "B",
                    "total_score": r.total_score or 0,
                    "score_change_5d": r.score_change_5d,
                    "score_change_10d": r.score_change_10d,
                    "scores": {
                        "quality": ar.quality_score if ar else 0,
                        "timing": ar.timing_score if ar else 0,
                        "behavior": ar.behavior_score if ar else 0,
                        "risk": ar.risk_score if ar else 0,
                        "total": r.total_score or (ar.total_score if ar else 0),
                    },
                    "confidence": r.confidence or 0,
                    "timing_change_5d": r.timing_change_5d,
                    "behavior_change_5d": r.behavior_change_5d,
                    "advantages": json.loads(r.advantages) if r.advantages else [],
                    "risks": json.loads(r.risks) if r.risks else [],
                    "watch": json.loads(r.watch_points) if r.watch_points else [],
                    "summary": r.summary or "",
                }
            )
        return result
    except Exception as e:
        logger.warning(f"load_opportunity_recs failed: {e}")
        return []


@st.cache_data(ttl=1800)
def load_watch_recs(target_date: date) -> list:
    """從 DB 讀取當日 tier='watch' 的觀察名單（由 DecisionEngine.select_watchlist 產生）。"""
    try:
        from sqlalchemy import select

        from src.database import AnalysisResult, Recommendation, get_session

        # A2: shared stock metadata cache
        stock_name_map = {
            sid: m["name"] for sid, m in load_stock_metadata().items() if m["name"]
        }

        s = get_session()
        rows = (
            s.execute(
                select(Recommendation)
                .where(
                    Recommendation.date == target_date,
                    Recommendation.tier == "watch",
                    Recommendation.is_valid.isnot(False),
                )
                .order_by(Recommendation.total_score.desc())
            )
            .scalars()
            .all()
        )
        ar_map = {
            r.stock_id: r
            for r in s.execute(
                select(AnalysisResult).where(AnalysisResult.date == target_date)
            )
            .scalars()
            .all()
        }
        s.close()
        result = []
        for r in rows:
            ar = ar_map.get(r.stock_id)
            result.append(
                {
                    "name": r.stock_name or stock_name_map.get(r.stock_id, r.stock_id),
                    "sid": r.stock_id,
                    "total_score": r.total_score or 0,
                    "timing_score": r.timing_score or 0,
                    "behavior_score": r.behavior_score or 0,
                    "confidence": r.confidence or 0,
                    "score_change_5d": r.score_change_5d,
                    "quality": ar.quality_score if ar else 0,
                    "risk": ar.risk_score if ar else 0,
                }
            )
        return result
    except Exception as e:
        logger.warning(f"load_watch_recs failed: {e}")
        return []


@st.cache_data(ttl=300)
def load_candidate_pool_data() -> dict:
    """
    載入候選追蹤池完整資料（active 候選、近期退出、統計）。

    Returns dict:
      active:       list of CandidatePool rows (watching/near_entry/wait_pullback/overdue)
      recent_exits: list of CandidatePool rows (exited/triggered_buy last 7 days)
      stats:        dict from get_pool_stats()
      today_history: dict[candidate_id → CandidatePoolHistory] for change display
    """
    try:
        from src.database import CandidatePoolHistory, get_session
        from src.services.candidate_pool_service import (
            get_active_candidates,
            get_pool_stats,
            get_recent_exits,
        )

        s = get_session()
        active = get_active_candidates(s)
        recent_exits = get_recent_exits(s, days=7)
        stats = get_pool_stats(s)

        # 載入今日歷史快照（change_notes 顯示用）
        if active:
            most_recent_check = max(c.last_checked_date for c in active)
            history_rows = (
                s.query(CandidatePoolHistory)
                .filter(
                    CandidatePoolHistory.candidate_id.in_([c.id for c in active]),
                    CandidatePoolHistory.check_date == most_recent_check,
                )
                .all()
            )
            today_history = {h.candidate_id: h for h in history_rows}
        else:
            today_history = {}

        s.close()
        return {
            "active": active,
            "recent_exits": recent_exits,
            "stats": stats,
            "today_history": today_history,
        }
    except Exception as e:
        logger.error(f"load_candidate_pool_data failed: {e}")
        return {
            "error": f"候選資料讀取失敗：{e}",
            "active": [],
            "recent_exits": [],
            "stats": {
                "n_total": 0,
                "n_active": 0,
                "n_buy": 0,
                "n_exited": 0,
                "avg_wait_days": None,
                "conversion_rate": None,
                "sufficient_data": False,
            },
            "today_history": {},
        }


@st.cache_data(ttl=1800)
def load_analysis_results(target_date: date) -> pd.DataFrame:
    try:
        from sqlalchemy import select

        from src.database import AnalysisResult, get_session

        # A2: shared stock metadata cache
        stock_name_map = {
            sid: m["name"] for sid, m in load_stock_metadata().items() if m["name"]
        }

        s = get_session()
        rows = (
            s.execute(
                select(AnalysisResult)
                .where(
                    AnalysisResult.date == target_date,
                    AnalysisResult.is_valid.isnot(False),  # A3: exclude isolated rows
                )
                .order_by(AnalysisResult.total_score.desc())
            )
            .scalars()
            .all()
        )
        s.close()
        return pd.DataFrame(
            [
                {
                    "stock_id": r.stock_id,
                    "name": stock_name_map.get(r.stock_id, r.stock_id),
                    "grade": r.quality_grade,
                    "quality": r.quality_score,
                    "timing": r.timing_score,
                    "behavior": r.behavior_score,
                    "risk": r.risk_score,
                    "total": r.total_score,
                    "confidence": r.confidence,
                    "rec_level": r.rec_level,
                }
                for r in rows
            ]
        )
    except Exception as e:
        logger.warning(f"load_analysis_results failed: {e}")
        return pd.DataFrame()


@st.cache_data(ttl=1800)
def load_stock_history(stock_id: str) -> dict:
    """個股歷史推薦 + 分析結果（最新 30 筆），TTL=30 分鐘。"""
    try:
        from sqlalchemy import select

        from src.database import AnalysisResult, Recommendation, get_session

        s = get_session()
        sid = stock_id.strip()
        recs = (
            s.execute(
                select(Recommendation)
                .where(Recommendation.stock_id == sid)
                .order_by(Recommendation.date.desc())
                .limit(30)
            )
            .scalars()
            .all()
        )
        analyses = (
            s.execute(
                select(AnalysisResult)
                .where(AnalysisResult.stock_id == sid)
                .order_by(AnalysisResult.date.desc())
                .limit(30)
            )
            .scalars()
            .all()
        )
        s.close()
        return {"recs": recs, "analyses": analyses}
    except Exception as e:
        logger.warning(f"load_stock_history({stock_id}) failed: {e}")
        return {"recs": [], "analyses": []}


@st.cache_data(ttl=1800)
def load_db_stats() -> dict:
    """DB 統計數字（股價/法人/推薦筆數 + 日期範圍），TTL=30 分鐘。"""
    try:
        from sqlalchemy import func

        from src.database import (
            DailyPrice,
            InstitutionalData,
            Recommendation,
            get_session,
        )

        s = get_session()
        price_cnt = s.query(func.count(DailyPrice.id)).scalar() or 0
        chip_cnt = s.query(func.count(InstitutionalData.id)).scalar() or 0
        oldest = (
            s.query(func.min(DailyPrice.date))
            .filter(DailyPrice.date >= "2025-01-01")
            .scalar()
        )
        newest = s.query(func.max(DailyPrice.date)).scalar()
        rec_cnt = s.query(func.count(Recommendation.id)).scalar() or 0
        s.close()
        return {
            "price_cnt": price_cnt,
            "chip_cnt": chip_cnt,
            "rec_cnt": rec_cnt,
            "oldest": oldest,
            "newest": newest,
        }
    except Exception as e:
        logger.warning(f"load_db_stats failed: {e}")
        return {}


# ── 報告解析 ──────────────────────────────────────────────────


def parse_market_summary(report: str) -> dict:
    result = {}
    for pattern, key in [
        (r"\| 加權指數 \| ([\d,.]+)", "index"),
        (r"\| 漲跌幅 \| ([+-]?[\d.]+%)", "change"),
        (r"\| 市場情緒 \| .* (Bullish|Neutral|Bearish)", "sentiment"),
        (r"\| 上漲家數 \| (\d+)", "up"),
        (r"\| 下跌家數 \| (\d+)", "down"),
    ]:
        m = re.search(pattern, report)
        if m:
            result[key] = m.group(1)
    return result


@st.cache_data(ttl=300)
def load_market_breadth(target_date) -> dict:
    """
    Advance/decline from daily_prices.change_pct for target_date.
    Falls back to latest available date if target_date has no data.
    sign(change_pct): >0=up, <0=down, =0=flat, NULL=no_comparison.
    Returns {} on error or when no data exists.
    """
    try:
        from sqlalchemy import text

        from src.database import get_session

        s = get_session()
        # F12: fallback is bounded to dates <= target_date to prevent future-data leakage.
        # If no data exists on or before target_date, return {} instead of using global MAX.
        r = s.execute(
            text("""
                WITH chosen AS (
                    SELECT COALESCE(
                        (SELECT date FROM daily_prices WHERE date = :dt LIMIT 1),
                        (SELECT MAX(date) FROM daily_prices WHERE date <= :dt)
                    ) AS d
                )
                SELECT
                    c.d,
                    COUNT(*) FILTER (WHERE dp.change_pct > 0),
                    COUNT(*) FILTER (WHERE dp.change_pct < 0),
                    COUNT(*) FILTER (WHERE dp.change_pct = 0),
                    COUNT(*) FILTER (WHERE dp.change_pct IS NULL),
                    COUNT(*)
                FROM daily_prices dp, chosen c
                WHERE dp.date = c.d AND c.d IS NOT NULL
                GROUP BY c.d
            """),
            {"dt": str(target_date)},
        ).fetchone()
        s.close()
        if not r or r[5] == 0:
            return {}
        up, down, flat = int(r[1]), int(r[2]), int(r[3])
        return {
            "up": up,
            "down": down,
            "flat": flat,
            "no_data": int(r[4]),
            "total": int(r[5]),
            "analyzed": up + down + flat,
            "data_date": str(r[0]),
            "source": "daily_prices",
        }
    except Exception as e:
        logger.warning(f"load_market_breadth failed: {e}")
        return {}


def parse_recs_from_report(report: str) -> list:
    results = []
    sections = re.split(r"(?=### \d+\.)", report)
    for sec in sections:
        if not sec.startswith("###"):
            continue
        m_title = re.search(r"### \d+\. (.+?)（(\d{4})）", sec)
        if not m_title:
            continue
        name, sid = m_title.group(1).strip(), m_title.group(2)
        level_m = re.search(r"—— ([A-Z+]+) 級", sec)
        level = level_m.group(1) if level_m else "B"
        scores = {}
        for label, key in [
            ("公司品質", "quality"),
            ("技術時機", "timing"),
            ("市場行為", "behavior"),
            ("風險評估", "risk"),
            ("綜合評分", "total"),
        ]:
            sm = re.search(rf"\| {label} \| \*\*(\d+)\*\*/100", sec)
            if sm:
                scores[key] = int(sm.group(1))
        conf_m = re.search(r"\| 分析信心 \| (\d+)%", sec)
        conf = int(conf_m.group(1)) if conf_m else 0
        adv = re.findall(r"- ✅ (.+)", sec)
        risks = re.findall(r"• (.+)", sec)
        watch = re.findall(r"- 🔍 (.+)", sec)
        conc_m = re.search(r"\*\*AI 結論\*\*\n\n> (.+)", sec)
        conclusion = conc_m.group(1) if conc_m else ""
        results.append(
            {
                "name": name,
                "sid": sid,
                "level": level,
                "scores": scores,
                "confidence": conf,
                "advantages": adv,
                "risks": risks,
                "watch": watch,
                "conclusion": conclusion,
            }
        )
    return results


@st.cache_data(ttl=600)
def load_price_chart_data(stock_id: str, days: int = 120) -> pd.DataFrame:
    """個股最近 N 日 OHLCV，供 K 線圖使用。TTL=10 分鐘。"""
    try:
        from sqlalchemy import select

        from src.database import DailyPrice, get_session

        s = get_session()
        rows = (
            s.execute(
                select(DailyPrice)
                .where(DailyPrice.stock_id == stock_id.strip())
                .order_by(DailyPrice.date.desc())
                .limit(days)
            )
            .scalars()
            .all()
        )
        s.close()
        if not rows:
            return pd.DataFrame()
        df = pd.DataFrame(
            [
                {
                    "date": r.date,
                    "open": r.open,
                    "high": r.high,
                    "low": r.low,
                    "close": r.close,
                    "volume": r.volume,
                    "change_pct": r.change_pct,
                }
                for r in rows
            ]
        )
        df = df.sort_values("date").reset_index(drop=True)
        # 不轉 datetime：macOS ARM64 + pandas3 + numpy2 + Python3.13 會在 datetime array 操作時 SIGBUS crash
        df["date"] = df["date"].astype(str)
        return df
    except Exception as e:
        logger.warning(f"load_price_chart_data({stock_id}) failed: {e}")
        return pd.DataFrame()


@st.cache_data(ttl=600)
def load_latest_pt_analysis(stock_id: str) -> dict:
    """讀取個股最新一筆有效交易日的 AnalysisResult（V2 欄位），供看盤頁顯示。TTL=10 分鐘。"""
    try:
        from sqlalchemy import select

        from src.core.trading_calendar import TaiwanTradingCalendar
        from src.database import AnalysisResult, get_session

        cal = TaiwanTradingCalendar()
        s = get_session()
        # Fetch recent rows; skip any that fall on a non-trading day
        rows = (
            s.execute(
                select(AnalysisResult)
                .where(AnalysisResult.stock_id == stock_id.strip())
                .order_by(AnalysisResult.date.desc())
                .limit(10)
            )
            .scalars()
            .all()
        )
        s.close()
        row = next((r for r in rows if cal.is_trading_day(r.date)), None)
        if not row:
            return {}
        return {
            "date": row.date,
            "price_trend_score": row.price_trend_score,
            "timing_score": row.timing_score,
            "quality_score": row.quality_score,
            "behavior_score": row.behavior_score,
            "total_score": row.total_score,
            "setup_type": getattr(row, "setup_type", None),
            "ma20_gap": getattr(row, "ma20_gap", None),
            "volume_ratio": getattr(row, "volume_ratio", None),
            "trade_signal": getattr(row, "trade_signal", None),
            "rec_level": row.rec_level,
        }
    except Exception as e:
        logger.warning(f"load_latest_pt_analysis({stock_id}) failed: {e}")
        return {}


@st.cache_data(ttl=600)
def load_watchable_stocks(sel_date: date) -> list[dict]:
    """回傳看盤用股票清單：今日推薦優先，fallback 到 analysis_results top-20。TTL=10 分鐘。"""
    try:
        from sqlalchemy import text

        from src.database import get_session

        s = get_session()

        # 直接用原始 SQL 只取需要的欄位，避免 ORM 讀取不存在的新欄位
        rows = s.execute(
            text("""
                SELECT r.stock_id, COALESCE(r.stock_name, st.name, r.stock_id) AS name,
                       COALESCE(r.tier, 'recommend') AS tier
                FROM recommendations r
                LEFT JOIN stocks st ON st.stock_id = r.stock_id
                WHERE r.date = :d
                ORDER BY r.tier, r.id DESC
            """),
            {"d": sel_date},
        ).fetchall()

        if not rows:
            # fallback：從 analysis_results 取今日 total_score 最高的 20 支
            rows = s.execute(
                text("""
                    SELECT ar.stock_id,
                           COALESCE(st.name, ar.stock_id) AS name,
                           'analysis' AS tier
                    FROM analysis_results ar
                    LEFT JOIN stocks st ON st.stock_id = ar.stock_id
                    WHERE ar.date = :d
                    ORDER BY ar.total_score DESC
                    LIMIT 20
                """),
                {"d": sel_date},
            ).fetchall()

        s.close()
        seen = set()
        result = []
        for r in rows:
            sid = r[0]
            if sid not in seen:
                seen.add(sid)
                result.append(
                    {"sid": sid, "name": r[1] or "", "tier": r[2] or "recommend"}
                )
        return result
    except Exception as e:
        logger.warning(f"load_watchable_stocks failed: {e}")
        return []


@st.cache_data(ttl=3600)
def load_current_regime() -> str:
    """Compute current market regime from 0050 (cached 1h)."""
    try:
        from src.services.evidence_service import get_current_regime

        return get_current_regime()
    except Exception as e:
        logger.warning(f"load_current_regime: {e}")
        return "neutral"


@st.cache_data(ttl=3600)
def load_evidence_stats(setup_type: str, market_regime: str) -> dict:
    """
    Load similar-signal evidence stats for Decision Center (cached 1h per combination).
    Returns {"research": {...}, "forward": {...}, "narrative": str}.
    """
    try:
        from src.services.evidence_service import (
            evidence_narrative,
            forward_evidence,
            research_evidence,
        )

        re_ev = research_evidence(setup_type, market_regime)
        fe_ev = forward_evidence(setup_type, market_regime)
        narrative = evidence_narrative(re_ev, fe_ev)
        return {"research": re_ev, "forward": fe_ev, "narrative": narrative}
    except Exception as e:
        logger.warning(f"load_evidence_stats({setup_type}, {market_regime}): {e}")
        return {"research": {"n": 0}, "forward": {"total_recorded": 0}, "narrative": ""}


@st.cache_data(ttl=300)
def load_pipeline_funnel(target_date: date) -> dict:
    """Load today's pipeline funnel stats from PipelineFunnel table (cached 5 min)."""
    try:
        from sqlalchemy import select

        from src.database import PipelineFunnel, get_session

        s = get_session()
        row = s.execute(
            select(PipelineFunnel).where(PipelineFunnel.date == target_date)
        ).scalar_one_or_none()
        s.close()
        if not row:
            return {}
        return {
            "universe": row.universe or 0,
            "with_price": row.with_price or 0,
            "hard_filter_pass": row.hard_filter_pass or 0,
            "recommended": row.recommended or 0,
        }
    except Exception as e:
        logger.warning(f"load_pipeline_funnel: {e}")
        return {}


@st.cache_data(ttl=300)
def load_market_health(target_date) -> dict:
    """
    Assess today's trading environment for the No-Trade-Today banner.
    Combines: trading calendar + 0050 regime + pipeline pass rate + Core Picks count.

    Returns:
      level         : "green" / "yellow" / "red" / "closed" / "unknown"
      market_status : "TRADING_DAY" / "WEEKEND" / "HOLIDAY" / "CALENDAR_UNKNOWN"
      last_trading_day: date of most recent confirmed trading day
      conditions    : list of warning strings
    """

    from src.core.trading_calendar import MarketStatus as _MS
    from src.core.trading_calendar import market_status as _cal_status
    from src.core.trading_calendar import prev_trading_day as _prev_td

    cal_status = _cal_status(target_date)
    last_td = _prev_td(target_date)

    # ── 確認休市 → 直接回傳，不查 pipeline ────────────────────
    if cal_status in (_MS.WEEKEND, _MS.HOLIDAY):
        label = "週末" if cal_status == _MS.WEEKEND else "國定假日"
        return {
            "level": "closed",
            "market_status": cal_status.value,
            "last_trading_day": last_td,
            "regime": "neutral",
            "universe": 0,
            "pass_rate": 0.0,
            "recs_count": 0,
            "conditions": [f"台股{label}休市"],
        }

    try:
        from sqlalchemy import func as _func
        from sqlalchemy import select

        from src.database import PipelineFunnel, Recommendation, get_session

        s = get_session()
        funnel_row = s.execute(
            select(PipelineFunnel).where(PipelineFunnel.date == target_date)
        ).scalar_one_or_none()
        recs_count = (
            s.execute(
                select(_func.count())
                .select_from(Recommendation)
                .where(
                    Recommendation.date == target_date,
                    Recommendation.tier == "recommend",
                )
            ).scalar()
            or 0
        )

        # T4: two distinct regime systems, stored and surfaced separately.
        # Pipeline regime (±3% MA60 deviation) stored in Recommendation.market_regime.
        # Dashboard regime (MA60 slope+position) from live evidence_service.
        # They answer different questions and must NOT share condition descriptions.
        if target_date < date.today():
            _stored = s.execute(
                select(Recommendation.market_regime)
                .where(
                    Recommendation.date == target_date,
                    Recommendation.tier == "recommend",
                )
                .limit(1)
            ).scalar_one_or_none()
            regime = _stored  # may be None; callers must handle None as "未記錄"
            regime_source = "pipeline"
        else:
            # A3: use cached wrapper (TTL=3600) instead of direct service call
            regime = load_current_regime()
            regime_source = "dashboard"
        s.close()
        universe = funnel_row.universe if funnel_row else 0
        hf_pass = funnel_row.hard_filter_pass if funnel_row else 0
        pass_rate = round((hf_pass / universe * 100), 1) if universe > 0 else 0.0

        conditions = []
        level = "green"

        # T4: bear description depends on regime_source — the two systems are distinct.
        # Pipeline bear = 0050 close > 3% below MA60 (position-based).
        # Dashboard bear = MA60 slope turning down (slope-based).
        # data_unavailable and None must never silently become neutral.
        if regime == "bear":
            if regime_source == "pipeline":
                conditions.append(
                    "大盤 0050 收盤低於 MA60 逾 3%（pipeline 空頭模式）：入選條件嚴格限縮"
                )
            else:
                conditions.append(
                    "大盤技術趨勢偏空（dashboard：MA60 斜率向下）：操作需審慎"
                )
            level = "red"
        elif regime == "data_unavailable":
            conditions.append(
                "大盤方向無法確認（MARKET_DATA_GUARD：0050 資料不足或不連續），正式推薦已抑制"
            )
            level = "red"
        elif regime is None and target_date < date.today():
            conditions.append("大盤方向未記錄（該日無 Recommendation 紀錄）")

        if 0 < universe < 200:
            # Distinguish: CALENDAR_UNKNOWN means we're not sure if it was a trading day
            if cal_status == _MS.CALENDAR_UNKNOWN:
                conditions.append(
                    f"有效股價資料僅 {universe} 檔，且交易日曆無法確認當日是否開市（CALENDAR_UNKNOWN）"
                )
            else:
                conditions.append(
                    f"有效股價資料僅 {universe} 檔（DATA_INCOMPLETE：資料蒐集可能異常）"
                )
            level = "red"

        if universe >= 200 and pass_rate < 3.0 and level == "green":
            conditions.append(f"通過趨勢條件比例偏低（{pass_rate}%），市場整體動能弱")
            level = "yellow"

        if recs_count == 0 and level == "green":
            conditions.append("今日無股票通過完整篩選條件（V2 + DQ Gate）")
            level = "yellow"

        return {
            "level": level,
            "market_status": cal_status.value,
            "last_trading_day": last_td,
            "regime": regime,
            "regime_source": regime_source,  # T4: "pipeline" or "dashboard"
            "universe": universe,
            "pass_rate": pass_rate,
            "recs_count": recs_count,
            "conditions": conditions,
        }
    except Exception as e:
        logger.warning(f"load_market_health: {e}")
        return {
            "level": "unknown",
            "market_status": "CALENDAR_UNKNOWN",
            "last_trading_day": last_td,
            "conditions": [],
            "regime": "neutral",
            "universe": 0,
            "pass_rate": 0,
            "recs_count": 0,
        }


@st.cache_data(ttl=120)
def load_portfolio_exposure() -> dict:
    """Active PositionMonitor → 組合產業集中度分析。"""
    try:
        import json as _json

        from sqlalchemy import select

        from src.database import PositionMonitor, get_session
        from src.services.portfolio_risk_service import compute_portfolio_exposure

        s = get_session()
        rows = (
            s.execute(
                select(PositionMonitor)
                .where(PositionMonitor.status == "active")
                .order_by(PositionMonitor.date_entered.desc())
            )
            .scalars()
            .all()
        )
        s.close()
        if not rows:
            return {}
        positions = [
            {
                "id": r.id,
                "stock_id": r.stock_id,
                "name": r.stock_name or r.stock_id,
                "date_entered": str(r.date_entered),
                "entry_price": r.entry_price,
                "target_price": r.target_price,
                "stop_loss_price": r.stop_loss_price,
                "target_pct": r.target_pct,
                "stop_loss_pct": r.stop_loss_pct,
                "position_pct": r.position_pct,
                "rec_level": r.rec_level,
                "rec_score": r.rec_score,
                "rationale": r.ai_price_rationale or "",
                "status": r.status,
                "exit_date": str(r.exit_date) if r.exit_date else None,
                "exit_price": r.exit_price,
                "exit_reason": r.exit_reason,
                "pnl_pct": r.pnl_pct,
                "mc_result": _json.loads(r.mc_result or "null"),
            }
            for r in rows
        ]
        return compute_portfolio_exposure(positions)
    except Exception as e:
        logger.warning(f"load_portfolio_exposure: {e}")
        return {}


@st.cache_data(ttl=300)
def load_forward_signals_scorecard(limit: int = 200) -> list:
    """
    讀取 ForwardSignal 中有 decision_label 的記錄（Audit Trail）。
    Returns: list of dicts, 依 trade_date DESC 排序。
    """
    try:
        from sqlalchemy import desc

        from src.database import MODEL_VERSION, ForwardSignal, get_session

        s = get_session()
        rows = (
            s.query(ForwardSignal)
            .filter(ForwardSignal.model_version == MODEL_VERSION)
            .filter(ForwardSignal.decision_label.isnot(None))
            .filter(ForwardSignal.is_valid.isnot(False))  # exclude invalid records
            .order_by(desc(ForwardSignal.trade_date), ForwardSignal.candidate_rank)
            .limit(limit)
            .all()
        )
        s.close()
        return [
            {
                "trade_date": str(r.trade_date),
                "stock_id": r.stock_id,
                "stock_name": r.stock_name or r.stock_id,
                "setup_type": r.setup_type,
                "trade_signal": r.trade_signal,
                "decision_label": r.decision_label,
                "industry": r.industry,
                "market_regime": r.market_regime_at_signal,
                "close_at_signal": r.close_at_signal,
                "entry_low": r.entry_low,
                "entry_high": r.entry_high,
                "stop_price": r.stop_price,
                "target1": r.target1,
                "target2": r.target2,
                "fwd_return_20d": r.fwd_return_20d,
                "alpha_20d": r.alpha_20d,
                "fwd_return_60d": r.fwd_return_60d,
                "alpha_60d": r.alpha_60d,
                "stop_triggered_day": r.stop_triggered_day,
                "t1_hit_day": r.t1_hit_day,
                "outcome_note": r.outcome_note,
                "pt_score": r.pt_score,
                "total_score": r.total_score,
                "confidence": r.confidence,
            }
            for r in rows
        ]
    except Exception as e:
        logger.warning(f"load_forward_signals_scorecard: {e}")
        return []


@st.cache_data(ttl=30)
def load_live_prices(stock_ids: tuple) -> dict:
    """
    盤中即時報價（TWSE MIS API, ~5s delay）。
    TTL=30s：比 intraday_collector 內建 8s cache 稍長，避免多卡片重複打 API。

    Returns:
        {stock_id: IntradayQuote}
    """
    if not stock_ids:
        return {}
    try:
        from sqlalchemy import select

        from src.collectors.intraday_collector import fetch_intraday
        from src.database import Stock, get_session

        # 取得 market_map（TWSE/TPEx）以正確組 ex_ch 參數
        s = get_session()
        stock_rows = (
            s.execute(select(Stock).where(Stock.stock_id.in_(list(stock_ids))))
            .scalars()
            .all()
        )
        s.close()
        market_map = {r.stock_id: (r.market or "TWSE") for r in stock_rows}
        return fetch_intraday(list(stock_ids), market_map=market_map)
    except Exception as e:
        logger.warning(f"load_live_prices failed: {e}")
        return {}


@st.cache_data(ttl=1800)
def load_avg_volumes(stock_ids: tuple) -> dict:
    """
    過去 20 交易日日均成交量（千股）。
    TTL=1800s：日線資料每日 16:30 更新一次，30 分快取足夠。

    Returns:
        {stock_id: float}  # 千股
    """
    if not stock_ids:
        return {}
    try:
        from sqlalchemy import select

        from src.database import DailyPrice, get_session

        s = get_session()
        # 取最近 20 筆日線（每支股票）
        result = {}
        for sid in stock_ids:
            rows = (
                s.execute(
                    select(DailyPrice.volume)
                    .where(DailyPrice.stock_id == sid, DailyPrice.volume.isnot(None))
                    .order_by(DailyPrice.date.desc())
                    .limit(20)
                )
                .scalars()
                .all()
            )
            if rows:
                result[sid] = sum(rows) / len(rows)
        s.close()
        return result
    except Exception as e:
        logger.warning(f"load_avg_volumes failed: {e}")
        return {}
