"""Abstract AI provider interface — provider-agnostic."""

from __future__ import annotations

import hashlib
import json
from abc import ABC, abstractmethod
from dataclasses import dataclass, field  # noqa: F401
from typing import Optional


@dataclass
class FactItem:
    """A single cited fact used in the analysis."""

    text: str
    source: str  # e.g. "financial_quarters", "monthly_revenue", "daily_prices"
    data_period: str  # e.g. "2025 Annual", "2026-10", "2026-12-11"
    confidence: str = "FACT"  # FACT | INFERENCE | DATA_INSUFFICIENT


@dataclass
class AIResearchResult:
    """Structured output from AI research analysis."""

    stock_id: str
    stock_name: str
    as_of_date: str  # ISO date string

    # 9 analysis sections (all may be DATA_INSUFFICIENT)
    summary: str = ""  # 1. 白話摘要
    why_notable: str = ""  # 2. 值得關注的原因
    financials: str = ""  # 3. 公司營運（財務）
    technicals: str = ""  # 4. 技術面及籌碼
    chip_data: str = ""  # (merged into technicals display)
    margin_risk: str = ""  # 5. 融資融券變化及風險
    upside_factors: str = ""  # 6. 可能上漲的因素
    downside_risks: str = ""  # 7. 可能下跌的風險
    events: str = ""  # 8. 近期重大事件
    watch_next: str = ""  # 9. 接下來需要觀察什麼
    data_sources: str = ""  # 資料來源及更新時間

    # Research quality: COMPREHENSIVE / STANDARD / MINIMAL / DATA_POOR
    research_quality: str = "DATA_POOR"

    # Metadata
    provider: str = "unknown"
    model_version: str = "unknown"
    prompt_version: str = "v1"
    analysis_timestamp: str = ""

    # Facts used (for traceability)
    facts: list[FactItem] = field(default_factory=list)

    # Cost tracking
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0

    # Error info
    error: Optional[str] = None
    is_mock: bool = False

    def to_dict(self) -> dict:
        d = {k: v for k, v in self.__dict__.items() if k != "facts"}
        d["facts"] = [f.__dict__ for f in self.facts]
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "AIResearchResult":
        facts = [FactItem(**f) for f in d.pop("facts", [])]
        obj = cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})
        obj.facts = facts
        return obj

    def cache_key_suffix(self) -> str:
        return hashlib.md5(
            json.dumps(
                {"sid": self.stock_id, "as_of": self.as_of_date}, sort_keys=True
            ).encode()
        ).hexdigest()[:8]


@dataclass
class StockDataContext:
    """All data available for a stock at a given as_of date."""

    stock_id: str
    stock_name: str
    market: str = ""
    industry: str = ""
    as_of_date: str = ""

    # Technical
    latest_close: Optional[float] = None
    ma20_gap_pct: Optional[float] = None
    ma60_gap_pct: Optional[float] = None
    volume_ratio: Optional[float] = None
    total_score: Optional[float] = None
    setup_type: Optional[str] = None
    trade_signal: Optional[str] = None

    # Financial
    fin_year: Optional[int] = None
    fin_quarter: Optional[int] = None  # 0=annual, 1-4=quarterly
    fin_eps: Optional[float] = None
    fin_roe: Optional[float] = None
    fin_gross_margin: Optional[float] = None
    fin_op_margin: Optional[float] = None
    fin_net_margin: Optional[float] = None
    fin_debt_ratio: Optional[float] = None

    # Revenue (monthly)
    rev_year: Optional[int] = None
    rev_month: Optional[int] = None
    rev_amount: Optional[float] = None
    rev_yoy: Optional[float] = None
    rev_prev_month_amount: Optional[float] = None

    # Chip (institutional)
    chip_date: Optional[str] = None
    chip_foreign_net: Optional[float] = None
    chip_trust_net: Optional[float] = None
    chip_dealer_net: Optional[float] = None
    chip_7d_foreign: Optional[float] = None  # 7-day cumulative

    # Company events (recent MOPS announcements)
    recent_events: list = field(default_factory=list)  # list of dicts
    has_events: bool = False

    # RS60: 60-day price return vs as_of_date (absolute, not vs benchmark)
    rs60_pct: Optional[float] = None  # (close_today - close_60td_ago) / close_60td_ago × 100

    # Chip staleness: calendar days since chip_date
    chip_days_stale: Optional[int] = None  # None = no chip data

    # Factor snapshot (PIT dict for cache key and display)
    factor_snapshot: dict = field(default_factory=dict)

    # Margin trading (融資融券) — latest date
    margin_date: Optional[str] = None
    margin_balance: Optional[float] = None   # 融資餘額 (張)
    margin_buy: Optional[float] = None       # 融資買進
    margin_sell: Optional[float] = None      # 融資賣出
    margin_balance_prev: Optional[float] = None  # previous day for change %
    short_balance: Optional[float] = None    # 融券餘額 (張)
    short_ratio: Optional[float] = None      # 券資比 = short_balance / margin_balance × 100
    has_margin: bool = False

    # Revenue history — last 3 months [{year, month, revenue_mn, yoy}], newest first
    rev_history: list = field(default_factory=list)

    # Data quality flags
    has_financials: bool = False
    has_revenue: bool = False
    has_chip: bool = False
    has_technical: bool = False


class BaseAIProvider(ABC):
    """Abstract provider. Each adapter must implement analyze()."""

    @property
    @abstractmethod
    def name(self) -> str: ...

    @abstractmethod
    def analyze(self, ctx: StockDataContext) -> AIResearchResult:
        """Synchronous analysis. Must never raise — return error result instead."""
        ...

    def is_available(self) -> bool:
        """Return True if provider can be used (e.g. API key present)."""
        return True
