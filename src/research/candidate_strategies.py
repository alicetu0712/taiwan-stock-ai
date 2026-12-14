"""
candidate_strategies.py — Track A: Forward collection for C1/C2/C3 candidate strategies.

Pre-registered rules locked before first observation. All rules are read-only
relative to the formal pipeline (forward_signals, recommendations, analysis_results).

REGISTRATION DATE: 2026-12-14
RESEARCH BASIS: 134 canonical FOE signals, Oct30–Nov12 2026, mild_bear regime.
IN-SAMPLE WARNING: RS60 Q1 boundary (5.0%) and Score Q3 range (68–72) are derived
  from the same 134 in-sample signals. These 134 signals CANNOT serve as OOS validation.
  Forward collection begins from the next natural trading day after registration.

V8.0 FROZEN — RC2 UNCHANGED — no changes to formal strategy.
"""

from __future__ import annotations

import bisect
import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Optional

from sqlalchemy import (
    Boolean,
    Column,
    Date,
    DateTime,
    Float,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

# ── Pre-Registration: locked thresholds ──────────────────────────────────────

REGISTRATION_DATE = date(2026, 12, 14)
STRATEGY_VERSION = "v1.0"

# RS60 boundary: bottom 25th percentile derived from 134 in-sample signals.
# In-sample computed boundary was ~4.73%; registered as 5.0% (round, slightly inclusive).
# Definition: RS60 = (stock_60td_return - 0050_60td_return) × 100
# A stock in Q1 has underperformed 0050 by more than 5pp over 60 trading days.
RS60_Q1_THRESHOLD = 5.0  # RS60 <= this value → qualifies as Q1

# Score Q3 boundary: 68–72 from full 142 FS in-sample distribution.
SCORE_Q3_LOW = 68.0
SCORE_Q3_HIGH = 72.0

# Entry/exit rules (same as V8.0 formal strategy)
ENTRY_TYPE = "NEXT_OPEN"  # next trading day open
EXIT_HORIZON_TRADING_DAYS = 20  # 20 trading days from entry
BENCHMARK = "0050"
TRANSACTION_COST = 0.00585  # 0.585% round-trip (same as formal FOE)
REQUIRED_SIGNAL = "strong_buy"  # only STRONG_BUY signals qualify

# Deduplication: one entry per (strategy_id, stock_id, signal_date)
# Missing data: if RS60 cannot be computed (< 60 TD of price history), signal excluded
# Evaluation: same BASELINE_NEXT_OPEN methodology as formal FOE

STRATEGIES = {
    "C2": {
        "description": "STRONG_BUY × RS60 Q1",
        "research_priority": 1,
        "rules": "trade_signal=strong_buy AND rs60 <= RS60_Q1_THRESHOLD",
        "in_sample_n": 14,
        "in_sample_alpha_pct": 11.08,
        "cluster_robust_ci": [3.46, 18.69],
        "warning": "in-sample derived threshold, single mild_bear regime",
    },
    "C3": {
        "description": "STRONG_BUY × Score 68–72",
        "research_priority": 2,
        "rules": "trade_signal=strong_buy AND 68 <= total_score <= 72",
        "in_sample_n": 17,
        "in_sample_alpha_pct": 11.39,
        "cluster_robust_ci": None,
        "warning": "in-sample derived score range, non-monotonic scoring observed",
    },
    "C1": {
        "description": "STRONG_BUY × pullback_buy × RS60 Q1",
        "research_priority": 3,
        "rules": "trade_signal=strong_buy AND setup_type=pullback_buy AND rs60 <= RS60_Q1_THRESHOLD",
        "in_sample_n": 8,
        "in_sample_alpha_pct": 15.28,
        "cluster_robust_ci": [8.16, 22.4],
        "warning": "EXTREME CONCENTRATION: only 4 unique stocks and 4 unique dates in-sample. "
        "CI based on 4 date clusters — unreliable. Treat with extreme caution.",
    },
}


# ── DB Model ─────────────────────────────────────────────────────────────────

try:
    from src.database import Base
except ImportError:
    from sqlalchemy.orm import DeclarativeBase

    class Base(DeclarativeBase):  # type: ignore[no-redef]
        pass


class CandidateStrategySignal(Base):
    """
    Forward collection record for candidate strategies C1/C2/C3.
    Independent of forward_signals/recommendations/analysis_results.
    """

    __tablename__ = "candidate_strategy_signals"
    __table_args__ = (
        UniqueConstraint(
            "strategy_id", "stock_id", "signal_date", name="uq_css_strategy_stock_date"
        ),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    strategy_id = Column(String(10), nullable=False)  # C1/C2/C3
    strategy_version = Column(String(20), nullable=False)  # v1.0
    stock_id = Column(String(10), nullable=False)
    signal_date = Column(Date, nullable=False)

    # Forward signal reference (read-only link)
    forward_signal_id = Column(Integer, nullable=True)

    # Factor values at signal time (point-in-time)
    rs60_value = Column(Float, nullable=True)
    rs60_q1_boundary = Column(Float, nullable=False, default=RS60_Q1_THRESHOLD)
    rs60_in_q1 = Column(Boolean, nullable=True)
    total_score = Column(Float, nullable=True)
    setup_type = Column(String(50), nullable=True)
    trade_signal = Column(String(20), nullable=True)

    # Maturity dates (computed from TradingCalendar at collection time)
    maturity_20td = Column(Date, nullable=True)
    maturity_60td = Column(Date, nullable=True)

    # Opportunity set flag: True = this signal is in the common universe
    # (all strong_buy signals), regardless of strategy membership
    is_opportunity = Column(Boolean, nullable=False, default=False)

    # Outcome fields (NULL until matured)
    entry_date = Column(Date, nullable=True)
    entry_price = Column(Float, nullable=True)
    benchmark_entry_price = Column(Float, nullable=True)
    exit_date = Column(Date, nullable=True)
    exit_price = Column(Float, nullable=True)
    benchmark_exit_price = Column(Float, nullable=True)
    return_20d = Column(Float, nullable=True)
    alpha_20d = Column(Float, nullable=True)
    matured_at = Column(DateTime, nullable=True)

    # Metadata
    registered_at = Column(
        DateTime, nullable=False, default=lambda: datetime.now(timezone.utc)
    )
    as_of_date = Column(Date, nullable=False)
    notes = Column(Text, nullable=True)

    def __repr__(self) -> str:
        return f"<CSS {self.strategy_id} {self.stock_id} {self.signal_date}>"


# ── RS60 Computation ──────────────────────────────────────────────────────────


@dataclass
class PriceHistory:
    """Point-in-time price lookup for RS computation."""

    _sid_dates: dict = field(default_factory=dict)
    _sid_prices: dict = field(default_factory=dict)

    def load(self, session: Session, stock_ids: list[str]) -> None:
        """Load price history for given stock_ids including 0050."""
        all_ids = list(set(stock_ids) | {"0050"})
        rows = session.execute(
            text(
                "SELECT stock_id, date, close FROM daily_prices "
                "WHERE stock_id = ANY(:sids) AND date >= '2024-07-01' "
                "ORDER BY stock_id, date"
            ),
            {"sids": all_ids},
        ).fetchall()
        price_map: dict[str, dict] = {}
        for sid, dt, close in rows:
            if close is not None:
                price_map.setdefault(sid, {})[dt] = float(close)
        for sid, d_map in price_map.items():
            self._sid_dates[sid] = sorted(d_map.keys())
            self._sid_prices[sid] = d_map

    def compute_rs(self, stock_id: str, sig_date: date, n: int = 60) -> Optional[float]:
        """Return RS_N = (stock_N_td_return - 0050_N_td_return) × 100, point-in-time."""
        for sid in [stock_id, "0050"]:
            dates = self._sid_dates.get(sid, [])
            idx = bisect.bisect_right(dates, sig_date) - 1
            if idx < n:
                return None
            if dates[idx] > sig_date:
                return None
        s_dates = self._sid_dates[stock_id]
        b_dates = self._sid_dates["0050"]
        s_idx = bisect.bisect_right(s_dates, sig_date) - 1
        b_idx = bisect.bisect_right(b_dates, sig_date) - 1
        p_now = self._sid_prices[stock_id][s_dates[s_idx]]
        p_then = self._sid_prices[stock_id][s_dates[s_idx - n]]
        b_now = self._sid_prices["0050"][b_dates[b_idx]]
        b_then = self._sid_prices["0050"][b_dates[b_idx - n]]
        if p_then <= 0 or b_then <= 0:
            return None
        return round((p_now / p_then - b_now / b_then) * 100, 3)


# ── Eligibility Check ─────────────────────────────────────────────────────────


def check_eligibility(
    stock_id: str,
    signal_date: date,
    trade_signal: str,
    setup_type: str,
    total_score: Optional[float],
    rs60: Optional[float],
) -> dict[str, bool]:
    """
    Check which strategies a signal qualifies for.
    Returns dict: {strategy_id: True/False}. False includes ineligible AND missing data.
    """
    if trade_signal != REQUIRED_SIGNAL:
        return {"C1": False, "C2": False, "C3": False}

    # C2: SB + RS60 Q1
    c2 = rs60 is not None and rs60 <= RS60_Q1_THRESHOLD

    # C1: SB + pullback_buy + RS60 Q1
    c1 = c2 and setup_type == "pullback_buy"

    # C3: SB + score 68-72
    c3 = total_score is not None and SCORE_Q3_LOW <= total_score <= SCORE_Q3_HIGH

    return {"C1": c1, "C2": c2, "C3": c3}


# ── Collector ─────────────────────────────────────────────────────────────────


def _nth_trading_day_after(session: Session, start: date, n: int) -> Optional[date]:
    """Return the Nth trading day after start using daily_prices of 0050 as proxy."""
    try:
        rows = session.execute(
            text("""
                SELECT date FROM daily_prices
                WHERE stock_id = '0050' AND date > :start
                ORDER BY date LIMIT :n
            """),
            {"start": start, "n": n},
        ).fetchall()
        if len(rows) >= n:
            return rows[-1][0]
    except Exception:
        pass
    return None


def collect_new_signals(session: Session, as_of: Optional[date] = None) -> dict:
    """
    Scan forward_signals for new STRONG_BUY signals after REGISTRATION_DATE.

    Records:
      - ONE row per (strategy_id, stock_id, signal_date) for qualifying signals
      - ONE "OPP" row per (stock_id, signal_date) for the opportunity universe
        (all strong_buy signals, is_opportunity=True)

    Does NOT modify forward_signals, recommendations, or analysis_results.
    Does NOT compute outcomes (separate step).

    Returns: {'inserted': int, 'skipped_existing': int, 'skipped_no_rs60': int, 'errors': list}
    """
    if as_of is None:
        as_of = date.today()

    result = {"inserted": 0, "skipped_existing": 0, "skipped_no_rs60": 0, "errors": []}

    # Fetch all SB signals since registration date (opportunity universe)
    rows = session.execute(
        text("""
            SELECT id, stock_id, trade_date, setup_type, trade_signal, total_score
            FROM forward_signals
            WHERE model_version = 'v8.0'
              AND is_valid
              AND trade_signal = 'strong_buy'
              AND trade_date >= :reg_date
            ORDER BY trade_date, stock_id
        """),
        {"reg_date": REGISTRATION_DATE},
    ).fetchall()

    if not rows:
        return result

    # Load price history for RS60 computation
    stock_ids = list({r[1] for r in rows})
    ph = PriceHistory()
    ph.load(session, stock_ids)

    now_ts = datetime.now(timezone.utc)

    for fs_id, stock_id, signal_date, setup_type, trade_signal, total_score in rows:
        # Compute RS60 point-in-time
        rs60 = ph.compute_rs(stock_id, signal_date, n=60)
        eligibility = check_eligibility(
            stock_id,
            signal_date,
            trade_signal,
            setup_type or "",
            total_score,
            rs60,
        )

        # Compute maturity dates using 0050 trading-day proxy
        mat20 = _nth_trading_day_after(session, signal_date, 20)
        mat60 = _nth_trading_day_after(session, signal_date, 60)

        # Strategy-specific rows (C1/C2/C3)
        for strategy_id, qualifies in eligibility.items():
            if not qualifies:
                if rs60 is None:
                    result["skipped_no_rs60"] += 1
                continue

            existing = session.execute(
                text("""
                    SELECT id FROM candidate_strategy_signals
                    WHERE strategy_id = :sid AND stock_id = :stock AND signal_date = :dt
                """),
                {"sid": strategy_id, "stock": stock_id, "dt": signal_date},
            ).fetchone()

            if existing:
                result["skipped_existing"] += 1
                continue

            try:
                session.execute(
                    text("""
                        INSERT INTO candidate_strategy_signals
                            (strategy_id, strategy_version, stock_id, signal_date,
                             forward_signal_id, rs60_value, rs60_q1_boundary, rs60_in_q1,
                             total_score, setup_type, trade_signal,
                             maturity_20td, maturity_60td, is_opportunity,
                             as_of_date, registered_at)
                        VALUES
                            (:sid, :ver, :stock, :dt,
                             :fs_id, :rs60, :rs60_bnd, :in_q1,
                             :score, :setup, :signal,
                             :mat20, :mat60, FALSE,
                             :as_of, :now)
                    """),
                    {
                        "sid": strategy_id,
                        "ver": STRATEGY_VERSION,
                        "stock": stock_id,
                        "dt": signal_date,
                        "fs_id": fs_id,
                        "rs60": rs60,
                        "rs60_bnd": RS60_Q1_THRESHOLD,
                        "in_q1": rs60 is not None and rs60 <= RS60_Q1_THRESHOLD,
                        "score": total_score,
                        "setup": setup_type,
                        "signal": trade_signal,
                        "mat20": mat20,
                        "mat60": mat60,
                        "as_of": as_of,
                        "now": now_ts,
                    },
                )
                result["inserted"] += 1
            except Exception as e:
                logger.error(
                    "CSS insert failed for %s %s %s: %s",
                    strategy_id,
                    stock_id,
                    signal_date,
                    e,
                )
                result["errors"].append(str(e))
                session.rollback()

        # Opportunity set row ("OPP" — universe of all strong_buy signals)
        opp_existing = session.execute(
            text("""
                SELECT id FROM candidate_strategy_signals
                WHERE strategy_id = 'OPP' AND stock_id = :stock AND signal_date = :dt
            """),
            {"stock": stock_id, "dt": signal_date},
        ).fetchone()

        if not opp_existing:
            try:
                session.execute(
                    text("""
                        INSERT INTO candidate_strategy_signals
                            (strategy_id, strategy_version, stock_id, signal_date,
                             forward_signal_id, rs60_value, rs60_q1_boundary, rs60_in_q1,
                             total_score, setup_type, trade_signal,
                             maturity_20td, maturity_60td, is_opportunity,
                             as_of_date, registered_at)
                        VALUES
                            ('OPP', :ver, :stock, :dt,
                             :fs_id, :rs60, :rs60_bnd, :in_q1,
                             :score, :setup, :signal,
                             :mat20, :mat60, TRUE,
                             :as_of, :now)
                    """),
                    {
                        "ver": STRATEGY_VERSION,
                        "stock": stock_id,
                        "dt": signal_date,
                        "fs_id": fs_id,
                        "rs60": rs60,
                        "rs60_bnd": RS60_Q1_THRESHOLD,
                        "in_q1": rs60 is not None and rs60 <= RS60_Q1_THRESHOLD,
                        "score": total_score,
                        "setup": setup_type,
                        "signal": trade_signal,
                        "mat20": mat20,
                        "mat60": mat60,
                        "as_of": as_of,
                        "now": now_ts,
                    },
                )
                result["inserted"] += 1
            except Exception as e:
                logger.error(
                    "OPP insert failed for %s %s: %s", stock_id, signal_date, e
                )
                result["errors"].append(str(e))
                session.rollback()

    session.commit()
    return result


def ensure_table_exists(session: Session) -> None:
    """
    Create candidate_strategy_signals if it doesn't exist.
    Also adds new columns (maturity_20td, maturity_60td, is_opportunity)
    if the table already exists without them (idempotent).
    """
    try:
        from src.database import Base as AppBase

        AppBase.metadata.create_all(
            session.get_bind(),
            tables=[CandidateStrategySignal.__table__],
            checkfirst=True,
        )
    except Exception as e:
        logger.warning("Could not auto-create candidate_strategy_signals: %s", e)
        return

    # Add columns that may be missing from an older schema
    _new_columns = [
        ("maturity_20td", "DATE"),
        ("maturity_60td", "DATE"),
        ("is_opportunity", "BOOLEAN NOT NULL DEFAULT FALSE"),
    ]
    for col_name, col_def in _new_columns:
        try:
            session.execute(
                text(
                    f"ALTER TABLE candidate_strategy_signals ADD COLUMN IF NOT EXISTS {col_name} {col_def}"
                )
            )
            session.commit()
        except Exception:
            session.rollback()


def get_collection_summary(session: Session) -> dict:
    """Return summary of collected signals per strategy."""
    rows = session.execute(text("""
            SELECT strategy_id,
                   COUNT(*) as n_total,
                   COUNT(return_20d) as n_matured,
                   COUNT(CASE WHEN return_20d IS NOT NULL AND alpha_20d IS NOT NULL THEN 1 END) as n_with_alpha,
                   ROUND(AVG(return_20d)::numeric, 2) as avg_ret,
                   ROUND(AVG(alpha_20d)::numeric, 2) as avg_alpha,
                   MIN(signal_date) as first_date,
                   MAX(signal_date) as last_date
            FROM candidate_strategy_signals
            GROUP BY strategy_id
            ORDER BY strategy_id
        """)).fetchall()
    return {
        r[0]: {
            "strategy_id": r[0],
            "n_total": r[1],
            "n_matured": r[2],
            "n_with_alpha": r[3],
            "avg_ret": float(r[4]) if r[4] else None,
            "avg_alpha": float(r[5]) if r[5] else None,
            "first_date": str(r[6]) if r[6] else None,
            "last_date": str(r[7]) if r[7] else None,
        }
        for r in rows
    }
