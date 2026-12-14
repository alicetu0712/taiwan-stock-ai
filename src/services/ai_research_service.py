"""
ai_research_service.py — AI 個股研究服務

架構：
  - Provider-agnostic: Mock（預設）或 Claude API（需 ANTHROPIC_API_KEY + 使用者啟用）
  - 24h 快取（SQLite，非 Neon）
  - 成本追蹤（累計 token 及費用）
  - 防 Streamlit rerun 重複呼叫
  - 月預算上限（預設 $10 USD）

嚴格限制：
  - 預設關閉付費 API（is_enabled=False）
  - 使用者主動設定 ANTHROPIC_API_KEY 且點擊才觸發
  - 不做全市場每日掃描
  - API Key 只能從環境變數讀取，不寫入 DB / log / UI
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from src.services.ai_providers.base import AIResearchResult, StockDataContext

logger = logging.getLogger(__name__)

# Cache TTL: 24 hours
CACHE_TTL_HOURS = 24
MONTHLY_BUDGET_USD = float(os.environ.get("AI_RESEARCH_BUDGET_USD", "10.0"))
PROMPT_VERSION = "v1"
_CACHE_DB = Path(__file__).parent.parent.parent / "data" / "ai_research_cache.db"


# ── Cache ─────────────────────────────────────────────────────────────────────


def _get_cache_conn() -> sqlite3.Connection:
    _CACHE_DB.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(_CACHE_DB))
    conn.execute("""
        CREATE TABLE IF NOT EXISTS ai_research_cache (
            cache_key TEXT PRIMARY KEY,
            stock_id TEXT NOT NULL,
            as_of_date TEXT NOT NULL,
            provider TEXT NOT NULL,
            prompt_version TEXT NOT NULL,
            result_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            cost_usd REAL DEFAULT 0
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS ai_research_usage (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            stock_id TEXT NOT NULL,
            provider TEXT NOT NULL,
            input_tokens INTEGER DEFAULT 0,
            output_tokens INTEGER DEFAULT 0,
            cost_usd REAL DEFAULT 0,
            called_at TEXT NOT NULL
        )
    """)
    conn.commit()
    return conn


MODEL_VERSION = "mock-v1"  # bumped when provider logic changes materially


def _make_cache_key(
    stock_id: str,
    as_of_date: str,
    data_hash: str,
    prompt_version: str,
    provider: str = "mock",
) -> str:
    raw = f"{stock_id}:{as_of_date}:{data_hash}:{prompt_version}:{provider}:{MODEL_VERSION}"
    return hashlib.md5(raw.encode()).hexdigest()


def _context_hash(ctx: StockDataContext) -> str:
    """Hash of data context fields that affect analysis."""
    fields = {
        "fin_year": ctx.fin_year,
        "fin_eps": ctx.fin_eps,
        "rev_year": ctx.rev_year,
        "rev_month": ctx.rev_month,
        "rev_amount": ctx.rev_amount,
        "chip_date": ctx.chip_date,
        "chip_foreign_net": ctx.chip_foreign_net,
        "total_score": ctx.total_score,
        "setup_type": ctx.setup_type,
        "events_count": len(ctx.recent_events),
        "events_latest": (
            ctx.recent_events[0].get("published_at") if ctx.recent_events else None
        ),
    }
    return hashlib.md5(
        json.dumps(fields, sort_keys=True, default=str).encode()
    ).hexdigest()[:8]


def get_cached(
    stock_id: str, as_of_date: str, data_hash: str, provider: str = "mock"
) -> Optional[AIResearchResult]:
    """Return cached result if not expired."""
    try:
        conn = _get_cache_conn()
        key = _make_cache_key(stock_id, as_of_date, data_hash, PROMPT_VERSION, provider)
        now = datetime.now(timezone.utc).isoformat()
        row = conn.execute(
            "SELECT result_json FROM ai_research_cache WHERE cache_key=? AND expires_at>?",
            (key, now),
        ).fetchone()
        conn.close()
        if row:
            return AIResearchResult.from_dict(json.loads(row[0]))
    except Exception as e:
        logger.warning("Cache read error: %s", e)
    return None


def set_cache(result: AIResearchResult, data_hash: str) -> None:
    """Store result in cache."""
    try:
        conn = _get_cache_conn()
        now = datetime.now(timezone.utc)
        expires = (now + timedelta(hours=CACHE_TTL_HOURS)).isoformat()
        key = _make_cache_key(
            result.stock_id,
            result.as_of_date,
            data_hash,
            PROMPT_VERSION,
            result.provider,
        )
        conn.execute(
            """INSERT OR REPLACE INTO ai_research_cache
               (cache_key, stock_id, as_of_date, provider, prompt_version,
                result_json, created_at, expires_at, cost_usd)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (
                key,
                result.stock_id,
                result.as_of_date,
                result.provider,
                PROMPT_VERSION,
                json.dumps(result.to_dict()),
                now.isoformat(),
                expires,
                result.cost_usd,
            ),
        )
        if result.input_tokens > 0:
            conn.execute(
                """INSERT INTO ai_research_usage
                   (stock_id, provider, input_tokens, output_tokens, cost_usd, called_at)
                   VALUES (?,?,?,?,?,?)""",
                (
                    result.stock_id,
                    result.provider,
                    result.input_tokens,
                    result.output_tokens,
                    result.cost_usd,
                    now.isoformat(),
                ),
            )
        conn.commit()
        conn.close()
    except Exception as e:
        logger.warning("Cache write error: %s", e)


# ── Cost Tracking ─────────────────────────────────────────────────────────────


def get_monthly_usage() -> dict:
    """Return current month's API usage stats."""
    try:
        conn = _get_cache_conn()
        month_start = (
            datetime.now(timezone.utc)
            .replace(day=1, hour=0, minute=0, second=0, microsecond=0)
            .isoformat()
        )
        row = conn.execute(
            """SELECT COUNT(*), COALESCE(SUM(input_tokens),0),
                      COALESCE(SUM(output_tokens),0), COALESCE(SUM(cost_usd),0)
               FROM ai_research_usage WHERE called_at >= ? AND provider != 'mock'""",
            (month_start,),
        ).fetchone()
        conn.close()
        return {
            "calls": row[0] or 0,
            "input_tokens": row[1] or 0,
            "output_tokens": row[2] or 0,
            "cost_usd": round(row[3] or 0.0, 4),
            "budget_usd": MONTHLY_BUDGET_USD,
            "budget_remaining_usd": round(MONTHLY_BUDGET_USD - (row[3] or 0.0), 4),
        }
    except Exception as e:
        logger.warning("Usage query error: %s", e)
        return {
            "calls": 0,
            "cost_usd": 0.0,
            "budget_usd": MONTHLY_BUDGET_USD,
            "budget_remaining_usd": MONTHLY_BUDGET_USD,
        }


def _budget_exceeded() -> bool:
    usage = get_monthly_usage()
    return usage["cost_usd"] >= MONTHLY_BUDGET_USD


# ── Data Context Builder ───────────────────────────────────────────────────────


def build_context(stock_id: str, as_of: Optional[date] = None) -> StockDataContext:
    """
    Build StockDataContext from local DB (Neon).
    Returns context with available data; missing data flags set to False.
    """
    if as_of is None:
        as_of = date.today()
    as_of_str = str(as_of)

    try:
        from sqlalchemy import text

        from src.database import get_session

        s = get_session()
        try:
            # Stock basic info
            stock_row = s.execute(
                text("SELECT name, market, industry FROM stocks WHERE stock_id = :sid"),
                {"sid": stock_id},
            ).fetchone()
            name = stock_row[0] if stock_row else stock_id
            market = stock_row[1] if stock_row else ""
            industry = stock_row[2] if stock_row else ""

            ctx = StockDataContext(
                stock_id=stock_id,
                stock_name=name,
                market=market,
                industry=industry,
                as_of_date=as_of_str,
            )

            # Technical (latest analysis result)
            ar = s.execute(
                text("""
                    SELECT total_score, setup_type, trade_signal, volume_ratio, ma20_gap
                    FROM analysis_results
                    WHERE stock_id = :sid AND date <= :as_of AND is_valid
                    ORDER BY date DESC LIMIT 1
                """),
                {"sid": stock_id, "as_of": as_of},
            ).fetchone()
            dp = s.execute(
                text("""
                    SELECT close FROM daily_prices
                    WHERE stock_id = :sid AND date <= :as_of
                    ORDER BY date DESC LIMIT 1
                """),
                {"sid": stock_id, "as_of": as_of},
            ).fetchone()
            # MA60 gap from daily_prices
            ma60_row = s.execute(
                text("""
                    SELECT date, close FROM daily_prices
                    WHERE stock_id = :sid AND date <= :as_of
                    ORDER BY date DESC LIMIT 65
                """),
                {"sid": stock_id, "as_of": as_of},
            ).fetchall()
            if ar or dp:
                ctx.has_technical = True
                if ar:
                    ctx.total_score = float(ar[0]) if ar[0] else None
                    ctx.setup_type = ar[1]
                    ctx.trade_signal = ar[2]
                    ctx.volume_ratio = float(ar[3]) if ar[3] else None
                    ctx.ma20_gap_pct = float(ar[4]) if ar[4] else None
                if dp:
                    ctx.latest_close = float(dp[0])
                # MA60
                if len(ma60_row) >= 60:
                    closes = [float(r[1]) for r in ma60_row if r[1] is not None]
                    if len(closes) >= 60:
                        ma60 = sum(closes[:60]) / 60
                        ctx.ma60_gap_pct = (
                            round((closes[0] - ma60) / ma60 * 100, 2)
                            if ma60 > 0
                            else None
                        )

            # Financials: prefer quarterly if available, else annual (Q0)
            fq = s.execute(
                text("""
                    SELECT year, quarter, eps, roe, gross_margin, op_margin, net_margin, debt_ratio
                    FROM financial_quarters
                    WHERE stock_id = :sid
                    ORDER BY year DESC, quarter DESC LIMIT 1
                """),
                {"sid": stock_id},
            ).fetchone()
            if fq and fq[2] is not None:
                ctx.has_financials = True
                ctx.fin_year = fq[0]
                ctx.fin_quarter = int(fq[1]) if fq[1] is not None else 0
                ctx.fin_eps = float(fq[2])
                ctx.fin_roe = float(fq[3]) if fq[3] else None
                ctx.fin_gross_margin = float(fq[4]) if fq[4] else None
                ctx.fin_op_margin = float(fq[5]) if fq[5] else None
                ctx.fin_net_margin = float(fq[6]) if fq[6] else None
                ctx.fin_debt_ratio = float(fq[7]) if fq[7] else None

            # Monthly revenue
            mr = s.execute(
                text("""
                    SELECT year, month, revenue, yoy_growth FROM monthly_revenue
                    WHERE stock_id = :sid
                    ORDER BY year DESC, month DESC LIMIT 2
                """),
                {"sid": stock_id},
            ).fetchall()
            if mr:
                ctx.has_revenue = True
                ctx.rev_year = mr[0][0]
                ctx.rev_month = mr[0][1]
                ctx.rev_amount = float(mr[0][2]) if mr[0][2] else None
                ctx.rev_yoy = float(mr[0][3]) if mr[0][3] else None
                if len(mr) > 1:
                    ctx.rev_prev_month_amount = float(mr[1][2]) if mr[1][2] else None

            # Company events (most recent 5, PIT: published_at <= as_of)
            ev_rows = s.execute(
                text("""
                    SELECT event_type, title, summary, source, source_url,
                           source_quality, published_at
                    FROM company_events
                    WHERE stock_id = :sid AND (published_at IS NULL OR published_at <= :as_of)
                    ORDER BY published_at DESC NULLS LAST LIMIT 5
                """),
                {"sid": stock_id, "as_of": as_of},
            ).fetchall()
            if ev_rows:
                ctx.has_events = True
                ctx.recent_events = [
                    {
                        "event_type": r[0],
                        "title": r[1],
                        "summary": r[2],
                        "source": r[3],
                        "source_url": r[4],
                        "source_quality": r[5],
                        "published_at": str(r[6])[:10] if r[6] else None,
                    }
                    for r in ev_rows
                ]

            # Institutional (latest date)
            chip = s.execute(
                text("""
                    SELECT date, foreign_net, trust_net, dealer_net FROM institutional_data
                    WHERE stock_id = :sid AND date <= :as_of
                    ORDER BY date DESC LIMIT 1
                """),
                {"sid": stock_id, "as_of": as_of},
            ).fetchone()
            if chip:
                ctx.has_chip = True
                ctx.chip_date = str(chip[0])
                ctx.chip_foreign_net = float(chip[1]) if chip[1] is not None else None
                ctx.chip_trust_net = float(chip[2]) if chip[2] is not None else None
                ctx.chip_dealer_net = float(chip[3]) if chip[3] is not None else None
                # 7-day cumulative foreign
                chip7 = s.execute(
                    text("""
                        SELECT COALESCE(SUM(foreign_net), 0) FROM institutional_data
                        WHERE stock_id = :sid AND date <= :as_of AND date > :d7
                    """),
                    {
                        "sid": stock_id,
                        "as_of": as_of,
                        "d7": str(date.fromordinal(as_of.toordinal() - 10)),
                    },
                ).fetchone()
                if chip7 and chip7[0]:
                    ctx.chip_7d_foreign = float(chip7[0])

        finally:
            s.close()

    except Exception as e:
        logger.error("build_context error for %s: %s", stock_id, e)
        # Return minimal context — service will produce DATA_INSUFFICIENT output
        ctx = StockDataContext(
            stock_id=stock_id, stock_name=stock_id, as_of_date=as_of_str
        )

    return ctx


# ── Main Service ──────────────────────────────────────────────────────────────


def analyze(
    stock_id: str,
    as_of: Optional[date] = None,
    force_provider: Optional[str] = None,
    use_cache: bool = True,
) -> AIResearchResult:
    """
    Main entry point. Returns AIResearchResult (never raises).

    provider selection:
      1. force_provider if set ('mock' or 'claude')
      2. 'claude' if ANTHROPIC_API_KEY set AND ai_research_enabled=True in env
      3. 'mock' otherwise
    """
    if as_of is None:
        as_of = date.today()
    as_of_str = str(as_of)

    ctx = build_context(stock_id, as_of)
    data_hash = _context_hash(ctx)

    # Provider selection (before cache check so key is correct)
    provider_name = force_provider or _select_provider()

    # Check cache
    if use_cache:
        cached = get_cached(stock_id, as_of_str, data_hash, provider_name)
        if cached is not None:
            return cached

    if provider_name == "claude":
        if _budget_exceeded():
            logger.warning("Monthly budget exceeded, falling back to mock")
            provider_name = "mock"
        else:
            from src.services.ai_providers.claude_provider import ClaudeProvider

            provider = ClaudeProvider()
            if not provider.is_available():
                provider_name = "mock"

    if provider_name == "mock" or provider_name != "claude":
        from src.services.ai_providers.mock_provider import MockProvider

        provider = MockProvider()

    result = provider.analyze(ctx)
    set_cache(result, data_hash)
    return result


def _select_provider() -> str:
    has_key = bool(os.environ.get("ANTHROPIC_API_KEY"))
    is_enabled = os.environ.get("AI_RESEARCH_ENABLED", "false").lower() == "true"
    if has_key and is_enabled:
        return "claude"
    return "mock"


def invalidate_cache(stock_id: str) -> int:
    """Remove all cached results for a stock. Returns number of removed entries."""
    try:
        conn = _get_cache_conn()
        result = conn.execute(
            "DELETE FROM ai_research_cache WHERE stock_id = ?", (stock_id,)
        )
        conn.commit()
        count = result.rowcount
        conn.close()
        return count
    except Exception as e:
        logger.warning("Cache invalidate error: %s", e)
        return 0
