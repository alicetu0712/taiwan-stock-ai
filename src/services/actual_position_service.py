"""
actual_position_service.py — ACTUAL 持倉輔助服務（唯讀）

此模組只做計算與查詢，不寫入資料（寫入全透過 trade_service）。
重用 daily_prices 表取得最新可用股價；不建立額外行情抓取流程。
"""

from datetime import date, timedelta
from decimal import Decimal

_STALE_THRESHOLD_DAYS = 5  # 超過此天數視為股價資料過期（含週末）


def get_latest_price(session, stock_id: str):
    """
    從 daily_prices 取得指定股票最新收盤價。
    回傳 (close: float | None, price_date: date | None, age_days: int | None)

    age_days 為 None 表示完全無資料。
    age_days > _STALE_THRESHOLD_DAYS 表示資料可能過期，呼叫方應警示。
    """
    from src.database import DailyPrice

    row = (
        session.query(DailyPrice)
        .filter_by(stock_id=stock_id)
        .order_by(DailyPrice.date.desc())
        .first()
    )
    if row is None:
        return None, None, None
    age = (date.today() - row.date).days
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


def enrich_positions(session, positions) -> list:
    """
    給定 ActualPosition list，加入最新股價、未實現損益與資料新鮮度。
    回傳 list of dict（純 Python 型別，可供 st.cache_data 序列化）。

    price_stale=True：age_days > _STALE_THRESHOLD_DAYS，
      此時 unrealized_pnl 僅供參考，不應視為即時市值。
    price_stale=None：完全無資料。
    """
    result = []
    for pos in positions:
        price, price_date, age_days = get_latest_price(session, pos.stock_id)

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

        # None = no data at all; True/False = data exists, stale or fresh
        if age_days is None:
            price_stale = None
        else:
            price_stale = age_days > _STALE_THRESHOLD_DAYS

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


def enrich_positions_full(session, positions, today: date | None = None) -> list:
    """
    Extended enrichment: adds MA20/MA60, holding TD, today rec status,
    white-label status. Batch queries all data at once.
    """
    import json

    if today is None:
        today = date.today()

    base = enrich_positions(session, positions)
    stock_ids = [e["stock_id"] for e in base]
    if not stock_ids:
        return base

    ma_map = get_batch_ma(session, stock_ids, today)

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
