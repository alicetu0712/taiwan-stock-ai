"""
Claude API provider — calls Anthropic API on demand.
Only activated when ANTHROPIC_API_KEY is set AND ai_research_enabled=True.
Never called without explicit user action.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone

from src.services.ai_providers.base import (
    AIResearchResult,
    BaseAIProvider,
    StockDataContext,
)

logger = logging.getLogger(__name__)

PROMPT_VERSION = "v1"
MODEL_ID = "claude-sonnet-4-6"

# Approximate token costs for claude-sonnet-4-6
INPUT_COST_PER_TOKEN = 3.0 / 1_000_000  # $3/M
OUTPUT_COST_PER_TOKEN = 15.0 / 1_000_000  # $15/M

SYSTEM_PROMPT = """你是一位台灣股市研究助理，專門分析台灣上市櫃公司。

你的任務是根據提供的結構化財務數據，生成白話、易懂的個股研究摘要。

**嚴格規則：**
1. 只能引用 Input Data 中明確提供的數字。
2. 禁止生成任何未在輸入中出現的：財報數字、法說會日期、新聞事件、管理層展望。
3. 若某項資料標記為 DATA_INSUFFICIENT，必須如實標記，不得推測或虛構。
4. 所有分析必須區分：「已知事實（FACT）」和「基於現有資料的推論（INFERENCE）」。
5. 語言：繁體中文，口語化，避免過多術語。
6. 每個段落不超過 3 句話。"""


def _build_prompt(ctx: StockDataContext) -> str:
    data = {
        "股票代號": ctx.stock_id,
        "公司名稱": ctx.stock_name,
        "產業": ctx.industry or "DATA_INSUFFICIENT",
        "分析基準日": ctx.as_of_date,
        "技術面": (
            {
                "收盤價": ctx.latest_close,
                "MA20乖離率": ctx.ma20_gap_pct,
                "MA60乖離率": ctx.ma60_gap_pct,
                "相對量能": ctx.volume_ratio,
                "評分": ctx.total_score,
                "型態": ctx.setup_type,
                "訊號": ctx.trade_signal,
            }
            if ctx.has_technical
            else "DATA_INSUFFICIENT"
        ),
        "年度財務（最新完整年度）": (
            {
                "年度": ctx.fin_year,
                "EPS_元": ctx.fin_eps,
                "ROE_pct": ctx.fin_roe,
                "毛利率_pct": ctx.fin_gross_margin,
                "營業利益率_pct": ctx.fin_op_margin,
                "淨利率_pct": ctx.fin_net_margin,
                "負債比率_pct": ctx.fin_debt_ratio,
            }
            if ctx.has_financials
            else "DATA_INSUFFICIENT"
        ),
        "月營收（最新）": (
            {
                "年月": f"{ctx.rev_year}/{ctx.rev_month:02d}" if ctx.rev_year else None,
                "金額_百萬": ctx.rev_amount,
                "YoY_pct": ctx.rev_yoy,
            }
            if ctx.has_revenue
            else "DATA_INSUFFICIENT"
        ),
        "三大法人（最近交易日）": (
            {
                "日期": ctx.chip_date,
                "外資淨買超_張": ctx.chip_foreign_net,
                "投信淨買超_張": ctx.chip_trust_net,
                "自營商淨買超_張": ctx.chip_dealer_net,
                "外資7日累計_張": ctx.chip_7d_foreign,
            }
            if ctx.has_chip
            else "DATA_INSUFFICIENT"
        ),
        "融資融券（最新）": (
            {
                "日期": ctx.margin_date,
                "融資餘額_張": ctx.margin_balance,
                "融券餘額_張": ctx.short_balance,
                "券資比_pct": ctx.short_ratio,
            }
            if ctx.has_margin
            else "DATA_INSUFFICIENT"
        ),
        "重大訊息": "DATA_INSUFFICIENT（MOPS尚未接通）",
    }

    return f"""以下是 {ctx.stock_name}（{ctx.stock_id}）的資料，請生成研究分析：

Input Data:
{json.dumps(data, ensure_ascii=False, indent=2)}

分析規則：
- 年度財報不得冒充季報；未取得的新聞不得生成為事實
- 資料不足時明確標記 DATA_INSUFFICIENT，不虛構
- 每項 FACT 需說明資料日期；INFERENCE 需說明推論依據

請依照以下格式輸出 JSON（不要輸出其他文字）：

{{
  "summary": "白話摘要：這家公司主要業務與目前狀況（2-3句）",
  "why_notable": "值得關注的原因（1-2句）",
  "financials": "公司財務與營收狀況：EPS、獲利能力、近期月營收趨勢（2-3句，區分FACT/INFERENCE）",
  "technicals": "技術面位置與均線關係（1-2句）",
  "chip_data": "三大法人籌碼狀況（1-2句）",
  "margin_risk": "融資融券餘額與券資比（1-2句，資料不足則標記DATA_INSUFFICIENT）",
  "upside_factors": "可能上漲的因素（2-3點，每點一句）",
  "downside_risks": "可能下跌的風險（2-3點，每點一句）",
  "events": "重大消息（若DATA_INSUFFICIENT則明確標記）",
  "watch_next": "接下來應觀察哪些條件（2-3點，可驗證）",
  "data_sources": "資料來源摘要（標記各類資料日期）"
}}"""


class ClaudeProvider(BaseAIProvider):
    """Claude API provider. Requires ANTHROPIC_API_KEY env var."""

    @property
    def name(self) -> str:
        return "claude"

    def is_available(self) -> bool:
        return bool(os.environ.get("ANTHROPIC_API_KEY"))

    def analyze(self, ctx: StockDataContext) -> AIResearchResult:
        if not self.is_available():
            return AIResearchResult(
                stock_id=ctx.stock_id,
                stock_name=ctx.stock_name,
                as_of_date=ctx.as_of_date,
                error="ANTHROPIC_API_KEY not set",
                provider=self.name,
                prompt_version=PROMPT_VERSION,
            )

        try:
            import anthropic
        except ImportError:
            return AIResearchResult(
                stock_id=ctx.stock_id,
                stock_name=ctx.stock_name,
                as_of_date=ctx.as_of_date,
                error="anthropic package not installed (pip install anthropic)",
                provider=self.name,
                prompt_version=PROMPT_VERSION,
            )

        api_key = os.environ["ANTHROPIC_API_KEY"]
        # Mask key from logs
        masked = api_key[:8] + "..." if len(api_key) > 8 else "***"
        logger.info("Claude API call for %s (key: %s)", ctx.stock_id, masked)

        try:
            client = anthropic.Anthropic(api_key=api_key)
            user_prompt = _build_prompt(ctx)

            response = client.messages.create(
                model=MODEL_ID,
                max_tokens=1500,
                system=SYSTEM_PROMPT,
                messages=[{"role": "user", "content": user_prompt}],
                timeout=30,
            )

            raw = response.content[0].text.strip()
            # Strip markdown code fences if present
            if raw.startswith("```"):
                raw = raw.split("```")[1]
                if raw.startswith("json"):
                    raw = raw[4:]
            parsed = json.loads(raw)

            input_tok = response.usage.input_tokens
            output_tok = response.usage.output_tokens
            cost = input_tok * INPUT_COST_PER_TOKEN + output_tok * OUTPUT_COST_PER_TOKEN

            return AIResearchResult(
                stock_id=ctx.stock_id,
                stock_name=ctx.stock_name,
                as_of_date=ctx.as_of_date,
                summary=parsed.get("summary", ""),
                why_notable=parsed.get("why_notable", ""),
                financials=parsed.get("financials", ""),
                technicals=parsed.get("technicals", ""),
                chip_data=parsed.get("chip_data", ""),
                margin_risk=parsed.get("margin_risk", "DATA_INSUFFICIENT"),
                upside_factors=parsed.get("upside_factors", ""),
                downside_risks=parsed.get("downside_risks", ""),
                events=parsed.get("events", "DATA_INSUFFICIENT"),
                watch_next=parsed.get("watch_next", ""),
                data_sources=parsed.get("data_sources", ""),
                provider=self.name,
                model_version=MODEL_ID,
                prompt_version=PROMPT_VERSION,
                analysis_timestamp=datetime.now(timezone.utc).isoformat(),
                input_tokens=input_tok,
                output_tokens=output_tok,
                cost_usd=round(cost, 6),
            )

        except Exception as e:
            logger.error("Claude API error for %s: %s", ctx.stock_id, e)
            return AIResearchResult(
                stock_id=ctx.stock_id,
                stock_name=ctx.stock_name,
                as_of_date=ctx.as_of_date,
                error=f"API error: {type(e).__name__}: {str(e)[:200]}",
                provider=self.name,
                model_version=MODEL_ID,
                prompt_version=PROMPT_VERSION,
                analysis_timestamp=datetime.now(timezone.utc).isoformat(),
            )
