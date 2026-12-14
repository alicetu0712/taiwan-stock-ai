"""
candidate_outcome_calculator.py — 候選策略績效計算器

計算 candidate_strategy_signals 的 20TD/60TD 前向績效。

嚴格限制：
  - 不修改 ForwardSignal / forward_signals 表
  - 不回填正式 V8 pipeline outcome
  - 樣本不足時顯示 INSUFFICIENT_DATA，不填 0%
  - 成熟日期依 TradingCalendar 計算，非硬編碼
  - 交易成本：0.1425% 雙邊手續費 + 0.3% 交易稅（賣出）
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass
from datetime import date
from typing import Optional

TRADING_COST_BUY_PCT = 0.001425  # 買進手續費
TRADING_COST_SELL_PCT = 0.001425 + 0.003  # 賣出手續費 + 交易稅
MIN_SAMPLE_FOR_CI = 5  # 最低樣本數才計算 CI


@dataclass
class SignalOutcome:
    """Single signal's outcome record."""

    signal_id: int
    stock_id: str
    strategy_ids: list[str]  # C1/C2/C3 membership
    signal_date: date
    execution_price: Optional[float]  # NEXT_OPEN entry
    close_20td: Optional[float]  # close price at 20 trading days
    close_60td: Optional[float]  # close price at 60 trading days
    bench_close_20td: Optional[float]  # 0050 close at 20TD
    bench_close_60td: Optional[float]  # 0050 close at 60TD
    bench_entry: Optional[float]  # 0050 entry price (same date as signal)

    @property
    def status_20td(self) -> str:
        if self.execution_price is None:
            return "NO_ENTRY_PRICE"
        if self.close_20td is None:
            return "NOT_MATURE"
        return "MATURE"

    @property
    def status_60td(self) -> str:
        if self.execution_price is None:
            return "NO_ENTRY_PRICE"
        if self.close_60td is None:
            return "NOT_MATURE"
        return "MATURE"

    @property
    def net_return_20td(self) -> Optional[float]:
        if self.status_20td != "MATURE":
            return None
        gross = (self.close_20td - self.execution_price) / self.execution_price
        cost = TRADING_COST_BUY_PCT + TRADING_COST_SELL_PCT
        return (gross - cost) * 100

    @property
    def net_return_60td(self) -> Optional[float]:
        if self.status_60td != "MATURE":
            return None
        gross = (self.close_60td - self.execution_price) / self.execution_price
        cost = TRADING_COST_BUY_PCT + TRADING_COST_SELL_PCT
        return (gross - cost) * 100

    @property
    def alpha_20td(self) -> Optional[float]:
        if self.status_20td != "MATURE":
            return None
        if self.bench_entry is None or self.bench_close_20td is None:
            return None
        bench_ret = (self.bench_close_20td - self.bench_entry) / self.bench_entry * 100
        return self.net_return_20td - bench_ret

    @property
    def alpha_60td(self) -> Optional[float]:
        if self.status_60td != "MATURE":
            return None
        if self.bench_entry is None or self.bench_close_60td is None:
            return None
        bench_ret = (self.bench_close_60td - self.bench_entry) / self.bench_entry * 100
        return self.net_return_60td - bench_ret


@dataclass
class StrategyMetrics:
    """Computed metrics for one strategy."""

    strategy_id: str
    n_total: int = 0  # total signals collected
    n_mature_20td: int = 0
    n_mature_60td: int = 0
    n_no_entry: int = 0  # signals without execution price

    # 20TD
    avg_net_return_20td: Optional[float] = None
    avg_alpha_20td: Optional[float] = None
    win_rate_20td: Optional[float] = None
    avg_win_20td: Optional[float] = None
    avg_loss_20td: Optional[float] = None
    expectancy_20td: Optional[float] = None
    profit_factor_20td: Optional[float] = None
    max_drawdown_20td: Optional[float] = None

    # 60TD
    avg_net_return_60td: Optional[float] = None
    avg_alpha_60td: Optional[float] = None
    win_rate_60td: Optional[float] = None
    avg_win_60td: Optional[float] = None
    avg_loss_60td: Optional[float] = None
    expectancy_60td: Optional[float] = None
    profit_factor_60td: Optional[float] = None
    max_drawdown_60td: Optional[float] = None

    # CI (jackknife by signal date)
    ci_alpha_20td_lo: Optional[float] = None
    ci_alpha_20td_hi: Optional[float] = None

    # Status
    data_status: str = (
        "INSUFFICIENT_DATA"  # INSUFFICIENT_DATA | PRELIMINARY | SUFFICIENT
    )
    last_collection: Optional[str] = None

    def to_dict(self) -> dict:
        return self.__dict__.copy()


def _compute_metrics_for_returns(returns: list[float]) -> dict:
    """Core stats from a list of net returns (%)."""
    if not returns:
        return {}
    n = len(returns)
    wins = [r for r in returns if r > 0]
    losses = [r for r in returns if r <= 0]
    avg = statistics.mean(returns)
    win_rate = len(wins) / n * 100
    avg_win = statistics.mean(wins) if wins else None
    avg_loss = statistics.mean(losses) if losses else None

    expectancy = None
    if avg_win is not None and avg_loss is not None:
        wr = win_rate / 100
        expectancy = wr * avg_win + (1 - wr) * avg_loss

    profit_factor = None
    total_win = sum(wins) if wins else 0
    total_loss = abs(sum(losses)) if losses else 0
    if total_loss > 0:
        profit_factor = total_win / total_loss

    # Max drawdown (peak-to-trough on cumulative equity curve)
    equity = [1.0]
    for r in returns:
        equity.append(equity[-1] * (1 + r / 100))
    peak = equity[0]
    max_dd = 0.0
    for v in equity:
        if v > peak:
            peak = v
        dd = (peak - v) / peak * 100
        if dd > max_dd:
            max_dd = dd

    return {
        "avg": avg,
        "win_rate": win_rate,
        "avg_win": avg_win,
        "avg_loss": avg_loss,
        "expectancy": expectancy,
        "profit_factor": profit_factor,
        "max_drawdown": -max_dd,  # negative pct
    }


def _jackknife_ci(values: list[float], alpha: float = 0.05) -> tuple[float, float]:
    """Leave-one-out jackknife CI for the mean (95% by default)."""
    n = len(values)
    if n < MIN_SAMPLE_FOR_CI:
        return (float("nan"), float("nan"))
    grand_mean = statistics.mean(values)
    pseudo_values = [
        n * grand_mean - (n - 1) * statistics.mean(values[:i] + values[i + 1 :])
        for i in range(n)
    ]
    jack_se = statistics.stdev(pseudo_values) / math.sqrt(n)
    # t-distribution approx for small n
    # Using 2.0 as conservative t-multiplier (actual t_{n-1, 0.025} ≈ 2 for n≥10)
    t_mult = 2.0 if n >= 10 else 2.57  # roughly t_{n-1, 0.025}
    return (grand_mean - t_mult * jack_se, grand_mean + t_mult * jack_se)


def compute_strategy_metrics(
    outcomes: list[SignalOutcome], strategy_id: str
) -> StrategyMetrics:
    """Compute StrategyMetrics from a list of SignalOutcome for one strategy."""
    relevant = [o for o in outcomes if strategy_id in o.strategy_ids]
    m = StrategyMetrics(strategy_id=strategy_id, n_total=len(relevant))

    if not relevant:
        return m

    m.n_no_entry = sum(1 for o in relevant if o.execution_price is None)

    # 20TD
    r20 = [o.net_return_20td for o in relevant if o.net_return_20td is not None]
    a20 = [o.alpha_20td for o in relevant if o.alpha_20td is not None]
    m.n_mature_20td = len(r20)

    if r20:
        s20 = _compute_metrics_for_returns(r20)
        m.avg_net_return_20td = round(s20["avg"], 3)
        m.win_rate_20td = round(s20["win_rate"], 1)
        m.avg_win_20td = (
            round(s20["avg_win"], 3) if s20["avg_win"] is not None else None
        )
        m.avg_loss_20td = (
            round(s20["avg_loss"], 3) if s20["avg_loss"] is not None else None
        )
        m.expectancy_20td = (
            round(s20["expectancy"], 3) if s20["expectancy"] is not None else None
        )
        m.profit_factor_20td = (
            round(s20["profit_factor"], 3) if s20["profit_factor"] is not None else None
        )
        m.max_drawdown_20td = round(s20["max_drawdown"], 2)

    if a20:
        m.avg_alpha_20td = round(statistics.mean(a20), 3)
        lo, hi = _jackknife_ci(a20)
        if not math.isnan(lo):
            m.ci_alpha_20td_lo = round(lo, 3)
            m.ci_alpha_20td_hi = round(hi, 3)

    # 60TD
    r60 = [o.net_return_60td for o in relevant if o.net_return_60td is not None]
    a60 = [o.alpha_60td for o in relevant if o.alpha_60td is not None]
    m.n_mature_60td = len(r60)

    if r60:
        s60 = _compute_metrics_for_returns(r60)
        m.avg_net_return_60td = round(s60["avg"], 3)
        m.win_rate_60td = round(s60["win_rate"], 1)
        m.avg_win_60td = (
            round(s60["avg_win"], 3) if s60["avg_win"] is not None else None
        )
        m.avg_loss_60td = (
            round(s60["avg_loss"], 3) if s60["avg_loss"] is not None else None
        )
        m.expectancy_60td = (
            round(s60["expectancy"], 3) if s60["expectancy"] is not None else None
        )
        m.profit_factor_60td = (
            round(s60["profit_factor"], 3) if s60["profit_factor"] is not None else None
        )
        m.max_drawdown_60td = round(s60["max_drawdown"], 2)

    if a60:
        m.avg_alpha_60td = round(statistics.mean(a60), 3)

    # Data status
    if m.n_mature_20td >= 30:
        m.data_status = "SUFFICIENT"
    elif m.n_mature_20td >= 10:
        m.data_status = "PRELIMINARY"
    else:
        m.data_status = "INSUFFICIENT_DATA"

    return m


def load_outcomes_from_db(session) -> list[SignalOutcome]:
    """
    Load candidate_strategy_signals with price data joined.

    Schema: one row per (strategy_id, stock_id, signal_date).
    - strategy_id IN ('C1','C2','C3') = qualifying candidates
    - strategy_id = 'OPP' = opportunity universe (all strong_buy)
    - is_opportunity = True marks OPP rows

    Groups by (stock_id, signal_date), collects all matching strategy_ids
    for each signal into one SignalOutcome.

    Returns empty list if table doesn't exist or has no data.
    """
    from sqlalchemy import text

    try:
        rows = session.execute(text("""
            SELECT
                css.id,
                css.stock_id,
                css.signal_date,
                css.strategy_id,
                css.maturity_20td,
                css.maturity_60td,
                fs.execution_price,
                dp20.close     AS close_20td,
                dp60.close     AS close_60td,
                b0.close       AS bench_entry,
                b20.close      AS bench_close_20td,
                b60.close      AS bench_close_60td
            FROM candidate_strategy_signals css
            LEFT JOIN forward_signals fs
                ON fs.stock_id      = css.stock_id
               AND fs.trade_date    = css.signal_date
               AND fs.model_version = 'v8.0'
               AND fs.is_valid
            LEFT JOIN daily_prices dp20
                ON dp20.stock_id = css.stock_id
               AND dp20.date     = css.maturity_20td
            LEFT JOIN daily_prices dp60
                ON dp60.stock_id = css.stock_id
               AND dp60.date     = css.maturity_60td
            LEFT JOIN daily_prices b0
                ON b0.stock_id = '0050'
               AND b0.date     = css.signal_date
            LEFT JOIN daily_prices b20
                ON b20.stock_id = '0050'
               AND b20.date    = css.maturity_20td
            LEFT JOIN daily_prices b60
                ON b60.stock_id = '0050'
               AND b60.date    = css.maturity_60td
            WHERE css.strategy_id IN ('C1', 'C2', 'C3', 'OPP')
            ORDER BY css.signal_date, css.stock_id, css.strategy_id
        """)).fetchall()

        # Group rows by (stock_id, signal_date) in Python — DB-agnostic
        grouped: dict[tuple, dict] = {}
        for row in rows:
            rid, stock_id, sig_date, strat_id, entry, c20, c60, b0, b20, b60 = (
                row[0],
                row[1],
                row[2],
                row[3],
                row[6],
                row[7],
                row[8],
                row[9],
                row[10],
                row[11],
            )
            key = (stock_id, str(sig_date))
            if key not in grouped:
                grouped[key] = {
                    "id": rid,
                    "stock_id": stock_id,
                    "sig_date": sig_date,
                    "strategy_ids": [],
                    "entry": entry,
                    "c20": c20,
                    "c60": c60,
                    "b0": b0,
                    "b20": b20,
                    "b60": b60,
                }
            if strat_id != "OPP":
                if strat_id not in grouped[key]["strategy_ids"]:
                    grouped[key]["strategy_ids"].append(strat_id)
            # Prefer non-None price values across rows for the same signal
            g = grouped[key]
            if g["entry"] is None and entry is not None:
                g["entry"] = entry
            if g["c20"] is None and c20 is not None:
                g["c20"] = c20
            if g["c60"] is None and c60 is not None:
                g["c60"] = c60
            if g["b0"] is None and b0 is not None:
                g["b0"] = b0
            if g["b20"] is None and b20 is not None:
                g["b20"] = b20
            if g["b60"] is None and b60 is not None:
                g["b60"] = b60

        outcomes = []
        for g in grouped.values():
            sig_date = g["sig_date"]
            outcomes.append(
                SignalOutcome(
                    signal_id=g["id"],
                    stock_id=g["stock_id"],
                    strategy_ids=g["strategy_ids"],
                    signal_date=(
                        sig_date
                        if isinstance(sig_date, date)
                        else date.fromisoformat(str(sig_date))
                    ),
                    execution_price=(
                        float(g["entry"]) if g["entry"] is not None else None
                    ),
                    close_20td=float(g["c20"]) if g["c20"] is not None else None,
                    close_60td=float(g["c60"]) if g["c60"] is not None else None,
                    bench_entry=float(g["b0"]) if g["b0"] is not None else None,
                    bench_close_20td=float(g["b20"]) if g["b20"] is not None else None,
                    bench_close_60td=float(g["b60"]) if g["b60"] is not None else None,
                )
            )
        return outcomes

    except Exception:
        return []


def get_all_strategy_metrics(session) -> dict[str, StrategyMetrics]:
    """Return metrics for C1, C2, C3 from DB."""
    outcomes = load_outcomes_from_db(session)
    return {sid: compute_strategy_metrics(outcomes, sid) for sid in ["C1", "C2", "C3"]}


def compute_maturity_dates(
    session, signal_date: date, n_td_20: int = 20, n_td_60: int = 60
) -> dict:
    """
    Compute actual maturity dates using TradingCalendar.
    Returns {"maturity_20td": date|None, "maturity_60td": date|None}.
    """
    try:
        from src.core.trading_calendar import _calendar

        dates_20 = _calendar.nth_trading_day_after(signal_date, n_td_20)
        dates_60 = _calendar.nth_trading_day_after(signal_date, n_td_60)
        return {"maturity_20td": dates_20, "maturity_60td": dates_60}
    except Exception:
        return {"maturity_20td": None, "maturity_60td": None}
