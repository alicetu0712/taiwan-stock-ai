"""
actual_position_service.py — ACTUAL 持倉輔助服務（唯讀）

此模組只做計算與查詢，不寫入資料（寫入全透過 trade_service）。
重用 daily_prices 表取得最新可用股價；不建立額外行情抓取流程。

Freshness policy（v2）:
  - 股價：依交易日曆計算「今日應有資料日」，優先使用交易日曆而非固定 N 天。
    盤後 (≥16:30 CST)：today 若為交易日則應有今日收盤；otherwise prev_trading_day。
    盤中 (<16:30)：expected = prev_trading_day(today)。
  - 法人資料：institutional_data 為 T+1 公布，expected = prev_trading_day(today)。
  - 月營收：每月 10 日前公布上月資料，staleness = 若最新已公布月份距 today > 45 天。
  - 財務季報：每季公布，staleness = 若最新已公布期間距 today > 100 天。
  - AnalysisResult：明確標記日期，不再以 "今日分析" 展示。
"""

import logging
from datetime import date, datetime, timedelta
from decimal import Decimal

logger = logging.getLogger(__name__)

# ── Freshness helpers ──────────────────────────────────────────────────────────

_MARKET_CLOSE_HOUR_CST = 16
_MARKET_CLOSE_MINUTE_CST = 30


def _expected_price_date(today: date) -> date:
    """
    Return the date on which daily close data should exist in Neon.
    Before 16:30 CST: previous trading day.
    After 16:30 CST: today if trading day, else previous trading day.
    """
    try:
        import zoneinfo

        from src.core.trading_calendar import TaiwanTradingCalendar, prev_trading_day

        cal = TaiwanTradingCalendar()
        now_cst = datetime.now(zoneinfo.ZoneInfo("Asia/Taipei"))
        post_close = now_cst.hour > _MARKET_CLOSE_HOUR_CST or (
            now_cst.hour == _MARKET_CLOSE_HOUR_CST
            and now_cst.minute >= _MARKET_CLOSE_MINUTE_CST
        )
        if post_close and cal.is_trading_day(today):
            return today
        return prev_trading_day(today)
    except Exception:
        return today - timedelta(days=1)


def _is_price_stale(price_date: date | None, today: date) -> bool | None:
    """
    True = stale, False = fresh, None = no data.
    Uses trading-calendar-aware expected date instead of fixed 5-day window.
    """
    if price_date is None:
        return None
    expected = _expected_price_date(today)
    return price_date < expected


def _chip_expected_date(today: date) -> date:
    """Institutional data (chip) published T+1; expected = prev_trading_day."""
    try:
        from src.core.trading_calendar import prev_trading_day

        return prev_trading_day(today)
    except Exception:
        return today - timedelta(days=1)


def _chip_stale(chip_date: date | None, today: date) -> bool:
    """True if chip data is older than expected T+1 date."""
    if chip_date is None:
        return True
    return chip_date < _chip_expected_date(today)


def _revenue_stale(rev_year: int | None, rev_month: int | None, today: date) -> bool:
    """True if latest revenue report is more than 45 days old."""
    if rev_year is None or rev_month is None:
        return True
    import calendar

    last_day = calendar.monthrange(rev_year, rev_month)[1]
    report_month_end = date(rev_year, rev_month, last_day)
    return (today - report_month_end).days > 45


def _fin_stale(fin_year: int | None, fin_quarter: int | None, today: date) -> bool:
    """True if latest financial report is more than 100 days old."""
    if fin_year is None or fin_quarter is None:
        return True
    quarter_end_month = fin_quarter * 3
    import calendar

    last_day = calendar.monthrange(fin_year, quarter_end_month)[1]
    quarter_end = date(fin_year, quarter_end_month, last_day)
    return (today - quarter_end).days > 100


def get_latest_price(session, stock_id: str, today: date | None = None):
    """
    從 daily_prices 取得指定股票最新收盤價。
    回傳 (close: float | None, price_date: date | None, age_days: int | None)

    age_days 為 None 表示完全無資料。
    Staleness 依交易日曆判定（see _is_price_stale）。
    """
    from src.database import DailyPrice

    if today is None:
        today = date.today()

    row = (
        session.query(DailyPrice)
        .filter_by(stock_id=stock_id)
        .order_by(DailyPrice.date.desc())
        .first()
    )
    if row is None:
        return None, None, None
    age = (today - row.date).days
    return row.close, row.date, age


def calc_unrealized_pnl(
    avg_cost_per_share: Decimal,
    remaining_shares: int,
    current_price: float,
) -> Decimal:
    """
    未實現損益 = (current_price − avg_cost_per_share) × remaining_shares
    """
    if remaining_shares <= 0:
        return Decimal("0")
    cp = Decimal(str(current_price))
    return (cp - avg_cost_per_share) * remaining_shares


def enrich_positions(session, positions, today: date | None = None) -> list:
    """
    給定 ActualPosition list，加入最新股價、未實現損益與資料新鮮度。
    回傳 list of dict（純 Python 型別，可供 st.cache_data 序列化）。

    price_stale=True：依交易日曆判定過期（非固定 5 天）。
    price_stale=None：完全無資料。
    """
    if today is None:
        today = date.today()

    result = []
    for pos in positions:
        price, price_date, age_days = get_latest_price(
            session, pos.stock_id, today=today
        )

        unrealized_pnl = None
        unrealized_pct = None
        if price is not None and pos.remaining_shares > 0:
            raw_pnl = calc_unrealized_pnl(
                pos.avg_cost_per_share, pos.remaining_shares, price
            )
            unrealized_pnl = float(raw_pnl)
            avg = float(pos.avg_cost_per_share)
            if avg > 0:
                unrealized_pct = (price - avg) / avg * 100

        # Calendar-aware stale check
        price_stale = _is_price_stale(price_date, today)

        result.append(
            {
                # identity
                "id": pos.id,
                "stock_id": pos.stock_id,
                "stock_name": pos.stock_name or pos.stock_id,
                "signal_source": pos.signal_source,
                "forward_signal_id": pos.forward_signal_id,
                "original_plan_snapshot": pos.original_plan_snapshot,
                # lifecycle
                "status": pos.status,
                "open_date": str(pos.open_date) if pos.open_date else None,
                "close_date": str(pos.close_date) if pos.close_date else None,
                # cost & shares
                "remaining_shares": pos.remaining_shares,
                "avg_cost": float(pos.avg_cost_per_share),
                "total_cost_basis": float(pos.total_cost_basis),
                "realized_pnl": float(pos.realized_pnl),
                # plan
                "target_price": float(pos.target_price) if pos.target_price else None,
                "stop_price": float(pos.stop_price) if pos.stop_price else None,
                "notes": pos.notes or "",
                # market data
                "current_price": price,
                "price_date": str(price_date) if price_date else None,
                "price_age_days": age_days,
                "price_stale": price_stale,
                # P&L
                "unrealized_pnl": unrealized_pnl,
                "unrealized_pct": unrealized_pct,
            }
        )
    return result


def calc_holding_td(open_date: date, today: date) -> int:
    """
    Count trading days from open_date (exclusive) to today (inclusive).
    Uses TaiwanTradingCalendar — not individual stock DailyPrice count.
    Returns 0 if open_date >= today or calendar lookup fails.
    """
    if open_date >= today:
        return 0
    try:
        from src.core.trading_calendar import TaiwanTradingCalendar

        cal = TaiwanTradingCalendar()
        count = 0
        d = open_date
        while d < today:
            d = d + timedelta(days=1)
            if cal.is_trading_day(d):
                count += 1
        return count
    except Exception:
        return 0


def get_batch_ma(session, stock_ids: list, today: date) -> dict:
    """
    Batch load MA20 / MA60 for all given stock_ids.
    Returns {stock_id: {ma20, ma20_valid, ma60, ma60_valid}}.
    Fewer than 20 valid rows → ma20=None; fewer than 60 → ma60=None.
    """
    if not stock_ids:
        return {}
    from src.database import DailyPrice

    result = {}
    for sid in stock_ids:
        rows = (
            session.query(DailyPrice.close)
            .filter(
                DailyPrice.stock_id == sid,
                DailyPrice.close.isnot(None),
                DailyPrice.close > 0,
                DailyPrice.date <= today,
            )
            .order_by(DailyPrice.date.desc())
            .limit(65)
            .all()
        )
        closes = [float(r.close) for r in rows]
        ma20 = ma60 = None
        ma20_valid = ma60_valid = False
        if len(closes) >= 20:
            ma20 = round(sum(closes[:20]) / 20, 2)
            ma20_valid = True
        if len(closes) >= 60:
            ma60 = round(sum(closes[:60]) / 60, 2)
            ma60_valid = True
        result[sid] = {
            "ma20": ma20,
            "ma20_valid": ma20_valid,
            "ma60": ma60,
            "ma60_valid": ma60_valid,
        }
    return result


def get_position_status(pos_dict: dict, current_price, snapshot: dict | None) -> str:
    """
    Derive white-label holding status from existing data only.
    No invented thresholds. Returns one of:
      ACTIVE_NO_PLAN | ACTIVE | AT_T1 | AT_T2 |
      STOP_TRIGGERED | TREND_WEAK | DATA_INSUFFICIENT | EXITED
    """
    if pos_dict.get("status") == "closed" or (
        pos_dict.get("status") == "partially_closed"
        and pos_dict.get("remaining_shares", 0) == 0
    ):
        return "EXITED"

    if current_price is None or pos_dict.get("price_stale") is True:
        return "DATA_INSUFFICIENT"

    target_p = pos_dict.get("target_price")
    stop_p = pos_dict.get("stop_price")
    t2 = None
    if snapshot:
        if not target_p:
            target_p = snapshot.get("target1")
        t2 = snapshot.get("target2")

    if not target_p and not stop_p:
        return "ACTIVE_NO_PLAN"

    if stop_p and current_price <= float(stop_p):
        return "STOP_TRIGGERED"
    if t2 and current_price >= float(t2):
        return "AT_T2"
    if target_p and current_price >= float(target_p):
        return "AT_T1"

    ma_data = pos_dict.get("_ma", {})
    ma20 = ma_data.get("ma20")
    ma60 = ma_data.get("ma60")
    if ma20 and ma60 and ma20 < ma60:
        return "TREND_WEAK"

    return "ACTIVE"


_STATUS_LABEL: dict = {
    "ACTIVE": ("🟢", "持有觀察", "#2e7d32"),
    "ACTIVE_NO_PLAN": ("🔵", "尚未設定交易計畫", "#1565c0"),
    "AT_T1": ("🎯", "到達第一停利目標", "#2e7d32"),
    "AT_T2": ("🏆", "到達第二停利目標", "#1b5e20"),
    "STOP_TRIGGERED": ("🔴", "停損條件觸發", "#c62828"),
    "TREND_WEAK": ("📉", "趨勢轉弱（技術面描述）", "#f57f17"),
    "DATA_INSUFFICIENT": ("⚠️", "資料不足", "#9e9e9e"),
    "EXITED": ("⚪", "已出場", "#9e9e9e"),
}


def _get_batch_freshness(session, stock_ids: list, today: date) -> dict:
    """
    Batch load chip/revenue/fin latest dates for freshness display.
    Returns {stock_id: {chip_date, chip_stale, rev_year, rev_month, rev_stale,
                        fin_year, fin_quarter, fin_stale}}
    """
    from sqlalchemy import text as _t

    result = {sid: {} for sid in stock_ids}
    if not stock_ids:
        return result

    placeholders = ", ".join(f":sid{i}" for i in range(len(stock_ids)))
    bind = {f"sid{i}": sid for i, sid in enumerate(stock_ids)}

    # Chip: latest date per stock
    try:
        chip_rows = session.execute(
            _t(
                f"SELECT stock_id, MAX(date) AS latest_date "
                f"FROM institutional_data WHERE stock_id IN ({placeholders}) "
                f"GROUP BY stock_id"
            ),
            bind,
        ).fetchall()
        for r in chip_rows:
            sid, d = r[0], r[1]
            if sid in result:
                result[sid]["chip_date"] = d
                result[sid]["chip_stale"] = _chip_stale(d, today)
                result[sid]["chip_latest_date"] = str(d) if d else None
    except Exception as exc:
        logger.debug("batch chip freshness failed: %s", exc)

    # Revenue: latest (year, month) per stock
    try:
        rev_rows = session.execute(
            _t(
                f"SELECT stock_id, year, month FROM monthly_revenue "
                f"WHERE stock_id IN ({placeholders}) "
                f"ORDER BY stock_id, year DESC, month DESC"
            ),
            bind,
        ).fetchall()
        seen = set()
        for r in rev_rows:
            sid, yr, mo = r[0], r[1], r[2]
            if sid not in seen and sid in result:
                seen.add(sid)
                result[sid]["rev_year"] = yr
                result[sid]["rev_month"] = mo
                result[sid]["rev_stale"] = _revenue_stale(yr, mo, today)
                result[sid]["rev_latest_month"] = (
                    f"{yr}-{mo:02d}" if yr and mo else None
                )
    except Exception as exc:
        logger.debug("batch rev freshness failed: %s", exc)

    # Financials: latest (year, quarter) per stock
    try:
        fin_rows = session.execute(
            _t(
                f"SELECT stock_id, year, quarter FROM financial_quarters "
                f"WHERE stock_id IN ({placeholders}) "
                f"ORDER BY stock_id, year DESC, quarter DESC"
            ),
            bind,
        ).fetchall()
        seen_f = set()
        for r in fin_rows:
            sid, yr, q = r[0], r[1], r[2]
            if sid not in seen_f and sid in result:
                seen_f.add(sid)
                result[sid]["fin_year"] = yr
                result[sid]["fin_quarter"] = q
                result[sid]["fin_stale"] = _fin_stale(yr, q, today)
                result[sid]["fin_latest_period"] = f"{yr} Q{q}" if yr and q else None
    except Exception as exc:
        logger.debug("batch fin freshness failed: %s", exc)

    return result


def enrich_positions_full(session, positions, today: date | None = None) -> list:
    """
    Extended enrichment: adds MA20/MA60, holding TD, today rec status,
    white-label status, and data freshness metadata. Batch queries all data.
    """
    import json

    if today is None:
        today = date.today()

    base = enrich_positions(session, positions, today=today)
    stock_ids = [e["stock_id"] for e in base]
    if not stock_ids:
        return base

    ma_map = get_batch_ma(session, stock_ids, today)
    freshness_map = _get_batch_freshness(session, stock_ids, today)

    from src.database import Recommendation

    rec_rows = (
        session.query(Recommendation.stock_id)
        .filter(
            Recommendation.date == today,
            Recommendation.tier == "recommend",
            Recommendation.is_valid.isnot(False),
            Recommendation.stock_id.in_(stock_ids),
        )
        .all()
    )
    today_rec_set = {r.stock_id for r in rec_rows}

    for e in base:
        sid = e["stock_id"]
        open_date_str = e.get("open_date")
        try:
            open_date = date.fromisoformat(open_date_str) if open_date_str else today
        except Exception:
            open_date = today

        holding_td = calc_holding_td(open_date, today)
        ma_data = ma_map.get(sid, {})
        fresh = freshness_map.get(sid, {})
        in_rec = sid in today_rec_set

        snap = None
        if e.get("original_plan_snapshot"):
            try:
                snap = json.loads(e["original_plan_snapshot"])
            except Exception:
                snap = None

        e["holding_td"] = holding_td
        e["_ma"] = ma_data
        e["ma20"] = ma_data.get("ma20")
        e["ma20_valid"] = ma_data.get("ma20_valid", False)
        e["ma60"] = ma_data.get("ma60")
        e["ma60_valid"] = ma_data.get("ma60_valid", False)
        e["is_in_today_rec"] = in_rec
        e["original_plan"] = snap

        # Freshness metadata for UI display
        e["chip_latest_date"] = fresh.get("chip_latest_date")
        e["chip_stale"] = fresh.get("chip_stale", True)
        e["rev_latest_month"] = fresh.get("rev_latest_month")
        e["rev_stale"] = fresh.get("rev_stale", True)
        e["fin_latest_period"] = fresh.get("fin_latest_period")
        e["fin_stale"] = fresh.get("fin_stale", True)
        e["expected_price_date"] = str(_expected_price_date(today))

        t1 = e.get("target_price") or (snap.get("target1") if snap else None)
        t2 = snap.get("target2") if snap else None
        stop = e.get("stop_price") or (snap.get("stop_price") if snap else None)
        e["effective_t1"] = float(t1) if t1 else None
        e["effective_t2"] = float(t2) if t2 else None
        e["effective_stop"] = float(stop) if stop else None

        status = get_position_status(e, e.get("current_price"), snap)
        status_icon, status_label, status_col = _STATUS_LABEL.get(
            status, ("⚪", status, "#888")
        )
        e["status_code"] = status
        e["status_label"] = status_label
        e["status_icon"] = status_icon
        e["status_col"] = status_col

        cp = e.get("current_price")
        e["dist_t1_pct"] = (
            round((e["effective_t1"] - cp) / cp * 100, 1)
            if (cp and e["effective_t1"])
            else None
        )
        e["dist_t2_pct"] = (
            round((e["effective_t2"] - cp) / cp * 100, 1)
            if (cp and e["effective_t2"])
            else None
        )
        e["dist_stop_pct"] = (
            round((e["effective_stop"] - cp) / cp * 100, 1)
            if (cp and e["effective_stop"])
            else None
        )

    return base
