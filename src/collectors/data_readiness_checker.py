"""
Data Readiness Checker — verify TWSE and TPEx have published today's prices.

Both endpoints ignore the date parameter and always return the most recent
trading day. This module checks whether that date matches the target date,
and optionally waits with retries until it does or a deadline is reached.

The checker is intentionally lightweight: it fetches only the first data row
to extract the api_date, without parsing the full response.

Endpoint notes (verified 2026-12-23):
  - TWSE_CHECK_URL uses www.twse.com.tw (website / "classic" endpoint),
    the same primary source that backfill_daily_prices_guarded.py tries first.
    The TWSE OpenAPI (openapi.twse.com.tw) may lag — observed Dec 23 at ~20:00
    CST still showing Dec 22 while website showed Dec 23. Do NOT use it here.
  - TPEx OpenAPI (tpex.org.tw) is the only public TPEx endpoint.
  - TLS: verified 2026-12-23 that both endpoints accept certifi CA bundle
    (verify=certifi.where() returns HTTP 200). Using proper TLS verification.
    NOTE: backfill_daily_prices_guarded.py and price_collector still use
    verify=False — TLS_VERIFICATION_DISABLED for those modules; tracked as a
    separate follow-up task covering all collector modules.

Retry policy (16:30–18:30 CST window):
  - Initial check immediately
  - Up to READINESS_RETRY_MAX (12) retries, 10 min apart
  - 13 total checks covers 16:30–18:30 (120 min / 10 min = 12 retries)
  - Hard deadline 18:30 CST; each HTTP request (≤ _HTTP_TIMEOUT s) counts
    toward elapsed time; deadline is re-evaluated before every sleep
"""

from __future__ import annotations

import csv
import io
import time as _time_module
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Callable, Optional

import certifi
import requests

# TWSE: website endpoint — same primary source used by backfill_daily_prices_guarded.py.
# Do NOT use openapi.twse.com.tw here; it may lag behind the website endpoint.
TWSE_CHECK_URL = "https://www.twse.com.tw/exchangeReport/STOCK_DAY_ALL?response=json"
TPEX_CHECK_URL = "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes"
_HTTP_TIMEOUT = 20  # seconds per request
_HTTP_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)",
    "Accept": "*/*",
}
# Use certifi CA bundle for TLS verification.
# Verified 2026-12-23: both TWSE and TPEx return HTTP 200 with verify=certifi.where().
_TLS_VERIFY = certifi.where()

# 13 checks × 10 min = 120 min = 16:30–18:30 CST window
READINESS_RETRY_MAX = 12
READINESS_INTERVAL_SECONDS = 10 * 60
READINESS_DEADLINE = time(18, 30)


@dataclass
class EndpointReadiness:
    source: str  # "TWSE" or "TPEX"
    api_date: Optional[date]
    is_ready: bool
    error: Optional[str]
    checked_at: datetime


@dataclass
class DataReadinessResult:
    target_date: date
    twse: EndpointReadiness
    tpex: EndpointReadiness
    both_ready: bool
    checked_at: datetime
    retry_attempt: int = 0
    # Dates where the live endpoint shows a newer date — historical recovery
    # may be possible via TWSE MI_INDEX or other historical APIs.
    historical_gaps_pending_recovery: list[date] = field(default_factory=list)


def _parse_twse_api_date(text: str) -> Optional[date]:
    """Extract api_date from TWSE STOCK_DAY_ALL response (CSV or JSON)."""
    text = text.strip()
    if not text:
        return None
    try:
        # Try JSON first (OpenAPI format)
        import json

        data = json.loads(text)
        if isinstance(data, list) and data:
            roc = str(data[0].get("Date", "")).strip()
        elif isinstance(data, dict):
            rows = data.get("data", [])
            if not rows:
                return None
            roc = str(rows[0][0]).strip() if rows[0] else ""
        else:
            return None
    except (ValueError, KeyError, IndexError):
        # CSV format: "日期","code","name",...\n"RRRMMDD","...
        try:
            reader = csv.reader(io.StringIO(text))
            next(reader)  # skip header
            first_row = next(reader)
            roc = first_row[0].strip().strip('"')
        except StopIteration:
            return None
    if not roc or len(roc) < 7:
        return None
    try:
        year = int(roc[:3]) + 1911
        month = int(roc[3:5])
        day = int(roc[5:7])
        return date(year, month, day)
    except (ValueError, TypeError):
        return None


def _parse_tpex_api_date(text: str) -> Optional[date]:
    """Extract api_date from TPEx tpex_mainboard_daily_close_quotes response."""
    text = text.strip()
    if not text:
        return None
    try:
        import json

        data = json.loads(text)
        if isinstance(data, list) and data:
            roc = str(data[0].get("Date", "")).strip()
        else:
            return None
    except (ValueError, KeyError):
        return None
    if not roc or len(roc) < 7:
        return None
    try:
        # TPEx ROC date: "115/12/23" or "1151223"
        if "/" in roc:
            parts = roc.split("/")
            year = int(parts[0]) + 1911
            month = int(parts[1])
            day = int(parts[2])
        else:
            year = int(roc[:3]) + 1911
            month = int(roc[3:5])
            day = int(roc[5:7])
        return date(year, month, day)
    except (ValueError, TypeError, IndexError):
        return None


def _check_one_endpoint(
    source: str,
    url: str,
    parse_fn: Callable[[str], Optional[date]],
    target_date: date,
) -> EndpointReadiness:
    """Fetch one endpoint and return its readiness status."""
    checked_at = datetime.now()
    try:
        resp = requests.get(
            url,
            headers=_HTTP_HEADERS,
            verify=_TLS_VERIFY,
            timeout=_HTTP_TIMEOUT,
        )
        resp.raise_for_status()
        api_date = parse_fn(resp.text)
        is_ready = api_date is not None and api_date == target_date
        error = None if api_date is not None else "api_date_not_parseable"
        return EndpointReadiness(
            source=source,
            api_date=api_date,
            is_ready=is_ready,
            error=error,
            checked_at=checked_at,
        )
    except requests.exceptions.Timeout:
        return EndpointReadiness(
            source=source,
            api_date=None,
            is_ready=False,
            error="HTTP_TIMEOUT",
            checked_at=checked_at,
        )
    except Exception as exc:
        return EndpointReadiness(
            source=source,
            api_date=None,
            is_ready=False,
            error=str(exc)[:120],
            checked_at=checked_at,
        )


def check_data_readiness(target_date: date) -> DataReadinessResult:
    """
    Single read-only check of TWSE and TPEx for target_date.
    Does not sleep or retry; callers use wait_for_data_readiness() for that.
    """
    twse = _check_one_endpoint(
        "TWSE", TWSE_CHECK_URL, _parse_twse_api_date, target_date
    )
    tpex = _check_one_endpoint(
        "TPEX", TPEX_CHECK_URL, _parse_tpex_api_date, target_date
    )
    return DataReadinessResult(
        target_date=target_date,
        twse=twse,
        tpex=tpex,
        both_ready=twse.is_ready and tpex.is_ready,
        checked_at=datetime.now(),
    )


def wait_for_data_readiness(
    target_date: date,
    max_retries: int = READINESS_RETRY_MAX,
    interval_seconds: int = READINESS_INTERVAL_SECONDS,
    deadline: time = READINESS_DEADLINE,
    _sleep_fn: Callable[[float], None] = _time_module.sleep,
    _now_fn: Callable[[], datetime] = datetime.now,
    _log_fn: Callable[[str], None] = print,
) -> tuple[bool, DataReadinessResult]:
    """
    Poll TWSE and TPEx until both return target_date or deadline is reached.

    Returns (ready: bool, final_result: DataReadinessResult).
    When ready=False, the caller should skip backfill and pipeline for today.

    Retry policy (defaults: 12 retries × 10 min, deadline 18:30 CST):
      - Initial check immediately (attempt 0)
      - Up to max_retries additional checks, spaced interval_seconds apart
      - Two deadline guards run BEFORE each sleep:
        1. current time >= deadline → stop (HTTP latency already consumed time)
        2. current time + interval >= deadline → stop (sleeping would overshoot)
      - Both guards ensure the last check AND the total function end stay within
        the deadline window (verified by DR20).
    """
    result = check_data_readiness(target_date)
    result.retry_attempt = 0

    if result.both_ready:
        _log_fn(
            f"[readiness] READY: TWSE={result.twse.api_date} "
            f"TPEx={result.tpex.api_date} (attempt 0)"
        )
        return True, result

    for attempt in range(1, max_retries + 1):
        now = _now_fn()
        deadline_dt = datetime.combine(now.date(), deadline)

        if now >= deadline_dt:
            _log_fn(
                f"[readiness] DEADLINE {deadline.strftime('%H:%M')} reached at "
                f"{now.strftime('%H:%M:%S')} — giving up after attempt {attempt - 1}"
            )
            result.retry_attempt = attempt - 1
            return False, result

        if now + timedelta(seconds=interval_seconds) >= deadline_dt:
            _log_fn(
                f"[readiness] Sleep of {interval_seconds}s would exceed deadline "
                f"{deadline.strftime('%H:%M')} — stopping at {now.strftime('%H:%M:%S')}"
            )
            result.retry_attempt = attempt - 1
            return False, result

        _log_fn(
            f"[readiness] NOT_READY (TWSE={result.twse.api_date}, "
            f"TPEx={result.tpex.api_date}) — waiting {interval_seconds // 60}m "
            f"(attempt {attempt}/{max_retries})"
        )
        _sleep_fn(interval_seconds)

        result = check_data_readiness(target_date)
        result.retry_attempt = attempt

        if result.both_ready:
            _log_fn(
                f"[readiness] READY: TWSE={result.twse.api_date} "
                f"TPEx={result.tpex.api_date} (attempt {attempt})"
            )
            return True, result

    _log_fn(
        f"[readiness] EXHAUSTED {max_retries} retries — "
        f"TWSE={result.twse.api_date}, TPEx={result.tpex.api_date}"
    )
    result.retry_attempt = max_retries
    return False, result
