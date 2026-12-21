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
