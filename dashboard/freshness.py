"""
dashboard/freshness.py — shared snapshot-freshness resolver (C2).

Both the position page and the live-monitor page call resolve_snapshot_freshness()
so they display IDENTICAL freshness logic. This module performs the small amount of
DB / calendar access that dashboard/components.py (pure display) must not do, then
delegates the state decision to components.snapshot_freshness_state().

Design:
  - Trading-day status comes from src.core.trading_calendar (the ONE official source),
    using the correct MarketStatus.TRADING_DAY enum member. No second calendar.
  - Today's ExecutionLog status is read read-only; used to distinguish "排程失敗",
    "排程完成但快照未更新", and "等待排程或執行中（無法確認）".
  - All failures are soft: any exception yields is_trading_day=None →
    "cannot_confirm" is only shown when the calendar genuinely cannot be queried,
    never as a silent default for an import typo.
"""

from __future__ import annotations

import logging
from datetime import date as _date
from datetime import datetime as _datetime
from zoneinfo import ZoneInfo as _ZoneInfo

from dashboard.components import snapshot_freshness_state

logger = logging.getLogger(__name__)

_CST = _ZoneInfo("Asia/Taipei")


def _is_trading_day(d: _date) -> bool | None:
    """True / False via the official calendar; None only if it truly cannot answer."""
    try:
        from src.core.trading_calendar import MarketStatus, market_status

        return market_status(d) == MarketStatus.TRADING_DAY
    except Exception as exc:  # pragma: no cover - defensive
        logger.debug("freshness: trading-calendar unavailable for %s: %s", d, exc)
        return None


def _last_expected_trading_day(d: _date) -> _date | None:
    """Most recent trading day strictly before d (for the holiday back-snapshot check)."""
    try:
        from src.core.trading_calendar import prev_trading_day

        return prev_trading_day(d)
    except Exception as exc:  # pragma: no cover - defensive
        logger.debug("freshness: prev_trading_day unavailable for %s: %s", d, exc)
        return None


def _today_exec_log_status(session, d: _date) -> str | None:
    """Return today's ExecutionLog.status (latest for the date), or None if no row."""
    if session is None:
        return None
    try:
        from src.database import ExecutionLog

        row = (
            session.query(ExecutionLog)
            .filter(ExecutionLog.date == d)
            .order_by(ExecutionLog.id.desc())
            .first()
        )
        return row.status if row is not None else None
    except Exception as exc:
        logger.debug("freshness: ExecutionLog read failed for %s: %s", d, exc)
        return None


def _get_expected_snapshot_date(today: _date, now_taiwan: _datetime) -> _date | None:
    """The snapshot date that all open positions should have as their latest.

    Returns today if today is a trading day and the pipeline window has closed
    (i.e., now_taiwan >= SNAPSHOT_SCHEDULE_COMPLETE); otherwise returns the
    most recent completed trading day before today.
    """
    try:
        from dashboard.components import SNAPSHOT_SCHEDULE_COMPLETE

        hh, mm = SNAPSHOT_SCHEDULE_COMPLETE
        after_pipeline = (now_taiwan.hour, now_taiwan.minute) >= (hh, mm)
    except Exception:
        after_pipeline = False
    is_td = _is_trading_day(today)
    if is_td and after_pipeline:
        return today
    return _last_expected_trading_day(today)


def resolve_per_position_freshness(
    positions: list,
    today: _date,
    session,
    now_taiwan: _datetime | None = None,
) -> dict:
    """Per-position snapshot freshness status.

    Shared by the position list page and the live-monitor page.  Unlike
    resolve_snapshot_freshness() (which uses a single max-date), this function
    checks each position independently and counts how many are current.

    Only positions with remaining_shares > 0 (or remaining_shares=None,
    treated as fully open) are counted — partial exits with remaining_shares=0
    are excluded.

    Returns:
        {
            "expected_date": date | None,
            "by_position": {
                position_id: {
                    "snapshot_date": date | None,
                    "is_current": bool,
                    "stock_id": str,
                }
            },
            "updated": int,
            "total": int,
        }
    """
    from src.services.position_snapshot_service import get_latest_snapshot

    if now_taiwan is None:
        now_taiwan = _datetime.now(_CST)

    expected = _get_expected_snapshot_date(today, now_taiwan)

    res: dict = {
        "expected_date": expected,
        "by_position": {},
        "updated": 0,
        "total": 0,
    }

    for pos in positions:
        pid = pos.get("id")
        if pid is None:
            continue
        remaining = pos.get("remaining_shares")
        if remaining is not None and remaining <= 0:
            continue

        res["total"] += 1

        snap_date: _date | None = None
        try:
            snap = get_latest_snapshot(session, pid)
            if snap and snap.get("snapshot_date"):
                snap_date = _date.fromisoformat(str(snap["snapshot_date"])[:10])
        except Exception as exc:
            logger.debug(
                "resolve_per_position_freshness: cannot load snapshot pos_id=%s: %s",
                pid,
                exc,
            )

        is_current = (
            expected is not None
            and snap_date is not None
            and snap_date >= expected
        )
        res["by_position"][pid] = {
            "snapshot_date": snap_date,
            "is_current": is_current,
            "stock_id": pos.get("stock_id", ""),
        }
        if is_current:
            res["updated"] += 1

    return res


def resolve_snapshot_freshness(
    latest_snapshot_date: _date | None,
    today: _date,
    session=None,
    now_taiwan: _datetime | None = None,
) -> tuple[str, str]:
    """Resolve (state_key, caption) for the position-snapshot freshness indicator.

    Shared by the position page and the live-monitor page. Reads the official trading
    calendar and (optionally) today's ExecutionLog, then delegates to the pure
    components.snapshot_freshness_state().
    """
    if now_taiwan is None:
        now_taiwan = _datetime.now(_CST)
    is_td = _is_trading_day(today)
    last_expected = _last_expected_trading_day(today) if is_td is False else None
    exec_status = _today_exec_log_status(session, today)
    return snapshot_freshness_state(
        latest_snapshot_date=latest_snapshot_date,
        today=today,
        now_taiwan=now_taiwan,
        is_trading_day=is_td,
        exec_log_status=exec_status,
        last_expected_trading_day=last_expected,
    )
