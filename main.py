"""
main.py — 主要入口

AI Taiwan Equity Research Platform v6.0

執行方式：
  # 正常執行（分析今日，產生報告）
  python main.py

  # 指定日期
  python main.py --date 2026-07-01

  # Dry-run（使用範例資料，不打 API）
  python main.py --dry-run

  # 僅重新產生報告
  python main.py --report-only

  # 啟動排程（每日自動執行）
  python main.py --schedule

  # 啟動 Dashboard
  streamlit run dashboard/app.py
"""

import argparse
import logging
import os
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from config import ANTHROPIC_API_KEY, FINMIND_TOKEN, LOGS_DIR

# ── Logging 初始化 ────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(
            LOGS_DIR / f"run_{date.today().isoformat()}.log",
            mode="a",
            encoding="utf-8",
        ),
    ],
)
logger = logging.getLogger("main")

MARKET_DATA_GUARD_VERSION = "v1.0"


def _persist_chip_data(session, inst_df, trade_date) -> int:
    """持久化當日法人資料至 institutional_data（冪等，不覆蓋既有有效資料）。"""
    from sqlalchemy import text as _text

    from src.database import InstitutionalData

    try:
        existing = session.query(InstitutionalData).filter_by(date=trade_date).count()
        if existing > 50:
            logger.debug(f"[chip_persist] {trade_date}: 已有 {existing} 筆，略過")
            return 0

        from config import DATABASE_URL

        recs = [
            {
                "stock_id": str(row["stock_id"]),
                "date": trade_date,
                "foreign_net": row.get("foreign_net"),
                "trust_net": row.get("trust_net"),
                "dealer_net": row.get("dealer_net"),
            }
            for _, row in inst_df.iterrows()
        ]
        if not recs:
            return 0

        if DATABASE_URL.startswith("sqlite"):
            for rec in recs:
                session.execute(
                    _text(
                        "INSERT OR IGNORE INTO institutional_data"
                        " (stock_id, date, foreign_net, trust_net, dealer_net)"
                        " VALUES (:stock_id, :date, :foreign_net, :trust_net, :dealer_net)"
                    ),
                    rec,
                )
        else:
            from sqlalchemy.dialects.postgresql import insert as _pg_insert

            table = InstitutionalData.__table__
            stmt = (
                _pg_insert(table)
                .values(recs)
                .on_conflict_do_nothing(index_elements=["stock_id", "date"])
            )
            session.execute(stmt)

        session.commit()
        logger.info(f"[chip_persist] {trade_date}: 持久化 {len(recs)} 筆法人資料")
        return len(recs)
    except Exception as exc:
        session.rollback()
        logger.warning(f"[chip_persist] 寫入失敗（pipeline 繼續）：{exc}")
        return 0


def run_pipeline(trade_date: date = None, dry_run: bool = False, force: bool = False):
    """執行完整每日分析流程。"""
    trade_date = trade_date or date.today()
    start_time = datetime.now()

    # Guard: 休市日 / 日曆未涵蓋年份不執行（fail-closed）
    if not dry_run and not force:
        from src.core.trading_calendar import MarketStatus as _MktStatus
        from src.core.trading_calendar import market_status as _mkt_status

        _status = _mkt_status(trade_date)
        if _status in (
            _MktStatus.WEEKEND,
            _MktStatus.HOLIDAY,
            _MktStatus.CALENDAR_UNKNOWN,
        ):
            logger.info(
                f"[Guard] {trade_date} 跳過分析（{_status.value}）。"
                f"如需強制執行，使用 run_pipeline(force=True) 或 --force。"
            )
            return None

    # Guard: 當日執行時，資料必須在收盤後才允許正式寫入
    # 防止盤中直接呼叫 main.py 產生使用未完成收盤資料的正式訊號
    # 此守衛與 hybrid_shadow_cron_integrated.py 共用 15:30 CST 閾值
    _DATA_READY_HOUR, _DATA_READY_MINUTE = 15, 30
    _is_today_run = not dry_run and not force and trade_date == date.today()
    if _is_today_run:
        _now_taiwan = datetime.now(ZoneInfo("Asia/Taipei"))
        _ready = (_now_taiwan.hour, _now_taiwan.minute) >= (
            _DATA_READY_HOUR,
            _DATA_READY_MINUTE,
        )
        if not _ready:
            logger.error(
                f"[Guard/DataReady] INTRADAY_DATA_NOT_READY: 現在 {_now_taiwan.strftime('%H:%M')} CST，"
                f"資料尚未在 {_DATA_READY_HOUR:02d}:{_DATA_READY_MINUTE:02d} CST 收盤後發布。"
                f"正式訊號寫入已阻止。如需盤中監控請使用 --dry-run。"
                f"如需強制執行請使用 --force（僅供授權研究使用）。"
            )
            return None

    logger.info(f"{'='*60}")
    logger.info("AI Taiwan Equity Research Platform v6.0")
    logger.info(f"分析日期：{trade_date} | Dry-run：{dry_run}")
    if not FINMIND_TOKEN:
        logger.warning(
            "⚠️  未設定 FINMIND_TOKEN：基本面分析將跳過，僅執行技術面+籌碼分析。"
        )
    if not ANTHROPIC_API_KEY:
        logger.warning("⚠️  未設定 ANTHROPIC_API_KEY：AI 說明將使用規則式備案。")
    logger.info(f"{'='*60}")

    # ── 導入模組 ─────────────────────────────────────────────
    import pandas as pd

    from src.ai.claude_analyst import ClaudeAnalyst
    from src.analyzers.fundamental import FundamentalAnalyzer
    from src.analyzers.market_behavior import (
        MarketBehaviorAnalyzer,
        analyze_market_sentiment,
    )
    from src.analyzers.price_trend import PriceTrendAnalyzer
    from src.analyzers.risk import RiskAnalyzer
    from src.analyzers.technical import TechnicalAnalyzer
    from src.collectors.chip_collector import (
        fetch_all_institutional,
    )
    from src.collectors.financial_collector import build_financial_summary
    from src.collectors.news_collector import fetch_mops_announcements, fetch_rss_news
    from src.collectors.price_collector import (
        fetch_all_prices,
        fetch_market_summary,
        fetch_stock_info,
    )
    from src.database import connect_db, get_session
    from src.engines.decision import DecisionEngine
    from src.engines.hard_filter import HardFilter
    from src.reporters.report_generator import ReportGenerator
    from src.validators.data_validator import DataValidator

    validator = DataValidator()
    fund_eng = FundamentalAnalyzer()
    tech_eng = TechnicalAnalyzer()
    pt_eng = PriceTrendAnalyzer()
    behav_eng = MarketBehaviorAnalyzer()
    risk_eng = RiskAnalyzer()
    hf = HardFilter()
    decision = DecisionEngine()
    analyst = ClaudeAnalyst()
    reporter = ReportGenerator()

    # ── 初始化資料庫連線（純連線，無 DDL） ──────────────────
    engine = connect_db()
    session = get_session(engine)

    n_analyzed = 0
    n_qualified = 0
    n_universe = 0  # 全市場取得股價數（Step 1 完成後）
    _fs_note: str | None = None  # Step 9c forward signal gate/dedup note
    fail_reasons = []

    try:
        # ── Step 1: 抓取股價資料 ─────────────────────────────
        logger.info("[Step 1] Fetching price data...")
        is_backfill = trade_date < date.today()

        source_price_date = None  # 實際資料日期（供 validity gate 使用）
        if dry_run:
            price_df, market_summary = _sample_price_data(trade_date)
            source_price_date = trade_date  # dry-run 視為一致
        elif is_backfill:
            # 回補歷史日期：從 DailyPrice 表讀取當日實際價格
            logger.info(f"[Step 1] 回補模式：從 DB 讀取 {trade_date} 的歷史股價")
            from src.database import DailyPrice

            rows = session.query(DailyPrice).filter(DailyPrice.date == trade_date).all()
            if not rows:
                logger.error(f"DB 中無 {trade_date} 的股價資料，無法回補")
                return None
            price_df = pd.DataFrame(
                [
                    {
                        "stock_id": r.stock_id,
                        "date": r.date,
                        "close": r.close,
                        "open": r.open,
                        "high": r.high,
                        "low": r.low,
                        "volume": r.volume,
                        "amount": r.amount,
                        "change_pct": r.change_pct,
                    }
                    for r in rows
                ]
            )
            price_df["stock_id"] = price_df["stock_id"].astype(str)
            market_summary = {
                "index_close": None,
                "index_change_pct": None,
                "total_volume": None,
                "up_count": None,
                "down_count": None,
            }
            source_price_date = trade_date  # 回補模式：DB 資料日期即為 trade_date
            logger.info(f"[Step 1] 回補：讀取 {len(price_df)} 筆歷史股價")
        else:
            # Close idle session before external price fetch (~3-5 min normal, up
            # to 3 hours during Yahoo fallback) to prevent Neon idle connection
            # timeout.  Reopen a fresh session after the fetch completes so all
            # subsequent Steps (1b, chip_persist, 9i, 9j) start with a live
            # connection.
            session.close()
            session = None
            price_df, source_price_date = fetch_all_prices(trade_date)
            market_summary_raw = fetch_market_summary()
            market_summary = {**market_summary_raw}
            session = get_session(engine)
            # ── Date/Data Quality Gate ──────────────────────────
            if source_price_date and source_price_date != trade_date:
                logger.error(
                    f"[DQ Gate] PRICE_DATE_MISMATCH: 要求 {trade_date} 的資料，"
                    f"但 API 回傳 {source_price_date} 的收盤價。"
                    f"禁止以舊日期資料產生新 Recommendation / Forward Signal。"
                )
                _save_execution_log(
                    session,
                    trade_date,
                    start_time,
                    "failed",
                    0,
                    0,
                    0,
                    f"PRICE_DATE_MISMATCH: source={source_price_date}, requested={trade_date}",
                )
                session.close()
                return None

        price_valid, price_msg = validator.validate_price_data(price_df, trade_date)
        if not price_valid:
            logger.error(f"股價資料驗證失敗：{price_msg}")
            _save_execution_log(
                session, trade_date, start_time, "failed", 0, 0, 0, price_msg
            )
            return None
        n_universe = len(price_df["stock_id"].unique())

        # ── Step 1b: 把今日股價存入 DailyPrice 表（僅非回補模式）──
        # 官方完整資料的多重驗證（A7 — 單憑 time guard + close 不足以證明官方完整）：
        #   1. Provenance / date：上方 PRICE_DATE_MISMATCH gate 已確保
        #      source_price_date == trade_date，否則整個 pipeline abort。
        #   2. Coverage：validate_price_data() + n_universe 已於上方驗證涵蓋率。
        #   3. Time guard：run_pipeline 入口 DATA_READY guard（15:30 CST）確保非盤中。
        #   4. OHLCV 完整性（本段）：區分「完整列（OHLC 皆非空）」與「僅 close」。
        #   5. 反降級（本段）：禁止以較不完整的 incoming 覆蓋已完整的既有列；
        #      改用欄位級 coalesce 僅填補缺口，不以 None 清空既有良好值。
        if not dry_run and not is_backfill:
            try:
                from src.database import DailyPrice

                new_rows = 0
                updated_rows = 0
                skipped_rows = 0
                downgrade_skipped = 0
                coalesced_rows = 0

                def _ohlc_complete(o, h, lo, c) -> bool:
                    return all(v is not None for v in (o, h, lo, c))

                for _, row in price_df.iterrows():
                    existing = (
                        session.query(DailyPrice)
                        .filter_by(stock_id=row["stock_id"], date=trade_date)
                        .first()
                    )
                    r_open, r_high, r_low = (
                        row.get("open"),
                        row.get("high"),
                        row.get("low"),
                    )
                    r_close, r_vol, r_amt = (
                        row.get("close"),
                        row.get("volume"),
                        row.get("amount"),
                    )
                    r_chg = row.get("change_pct")
                    row_has_close = r_close is not None
                    incoming_complete = _ohlc_complete(r_open, r_high, r_low, r_close)

                    if not existing:
                        session.add(
                            DailyPrice(
                                stock_id=row["stock_id"],
                                date=trade_date,
                                open=r_open,
                                high=r_high,
                                low=r_low,
                                close=r_close,
                                volume=r_vol,
                                amount=r_amt,
                                change_pct=r_chg,
                            )
                        )
                        new_rows += 1
                    elif not row_has_close:
                        # 無 close → 無法視為官方資料，保留既有值
                        skipped_rows += 1
                    elif incoming_complete:
                        # 完整官方列（OHLC 皆具）→ 覆蓋既有任何值（修正盤中/fallback）
                        existing.open = r_open
                        existing.high = r_high
                        existing.low = r_low
                        existing.close = r_close
                        existing.volume = r_vol
                        existing.amount = r_amt
                        existing.change_pct = r_chg
                        updated_rows += 1
                    else:
                        # incoming 有 close 但 OHL 不完整（降級/fallback 回應）
                        existing_complete = _ohlc_complete(
                            existing.open, existing.high, existing.low, existing.close
                        )
                        if existing_complete:
                            # 反降級：不得以較不完整資料覆蓋已完整的官方列
                            downgrade_skipped += 1
                        else:
                            # 既有列也不完整 → 欄位級 coalesce 僅填補缺口，不清空
                            existing.open = (
                                r_open if r_open is not None else existing.open
                            )
                            existing.high = (
                                r_high if r_high is not None else existing.high
                            )
                            existing.low = r_low if r_low is not None else existing.low
                            existing.close = r_close  # 已確認 not None
                            existing.volume = (
                                r_vol if r_vol is not None else existing.volume
                            )
                            existing.amount = (
                                r_amt if r_amt is not None else existing.amount
                            )
                            existing.change_pct = (
                                r_chg if r_chg is not None else existing.change_pct
                            )
                            coalesced_rows += 1
                session.commit()
                logger.info(
                    f"[Step 1b] 今日股價 DB 更新：{new_rows} 新增 / "
                    f"{updated_rows} 完整覆蓋 / {coalesced_rows} 缺口填補 / "
                    f"{downgrade_skipped} 反降級跳過 / {skipped_rows} 無 close 跳過"
                )
            except Exception as e:
                logger.warning(f"今日股價存入 DB 失敗（{e}），繼續執行")
                session.rollback()

        # 只保留本機有歷史資料的股票（加速分析，避免技術指標無意義）
        if not dry_run:
            try:
                from src.database import DailyPrice

                hist_stocks = [
                    r[0]
                    for r in session.query(DailyPrice.stock_id)
                    .filter(DailyPrice.date <= trade_date)
                    .distinct()
                    .all()
                ]
                if hist_stocks:
                    price_df = price_df[price_df["stock_id"].isin(hist_stocks)]
                    logger.info(
                        f"[Step 1] 篩選至有歷史資料的股票：{len(hist_stocks)} 檔"
                    )
            except Exception as e:
                logger.warning(f"歷史股票篩選失敗（{e}），使用全部資料")

        n_analyzed = len(price_df["stock_id"].unique())
        logger.info(f"[Step 1] 完成：{n_analyzed} 檔股票")

        # 股票名稱對照表（從 stocks 表載入，供後續分析報告使用）
        from src.database import Stock as StockModel

        _stock_db_rows = session.query(StockModel).all()
        _stock_name_map: dict = {r.stock_id: r.name for r in _stock_db_rows if r.name}
        _stock_industry_map: dict = {
            r.stock_id: (r.industry or "") for r in _stock_db_rows
        }
        _stock_capital_map: dict = {
            r.stock_id: r.capital for r in _stock_db_rows if r.capital
        }
        _stock_shares_map: dict = {
            r.stock_id: r.outstanding_shares
            for r in _stock_db_rows
            if r.outstanding_shares
        }

        # 每日更新 stocks 表的資本額與發行股數（只在非回補模式執行，避免 API 頻繁呼叫）
        if not dry_run and not is_backfill:
            try:
                info_map = fetch_stock_info()
                updated_info = 0
                for row in _stock_db_rows:
                    si = info_map.get(row.stock_id)
                    if si and (
                        row.capital != si["capital_b"]
                        or row.outstanding_shares != si["outstanding_shares_k"]
                    ):
                        row.capital = si["capital_b"]
                        row.outstanding_shares = si["outstanding_shares_k"]
                        updated_info += 1
                        _stock_capital_map[row.stock_id] = si["capital_b"]
                        _stock_shares_map[row.stock_id] = si["outstanding_shares_k"]
                if updated_info:
                    session.commit()
                    logger.info(
                        f"[Step 1c] 股票基本資料更新：{updated_info} 筆（資本額/股數）"
                    )
            except Exception as e:
                logger.warning(f"[Step 1c] 股票基本資料更新失敗（{e}），略過")

        # Dry-run：注入模擬財務摘要，讓完整流程可以演示
        _dry_run_fin_summaries = _sample_financial_summaries() if dry_run else {}

        # 無財務資料時：從 analysis_results 載入各股票最近有效的 quality_score（基本面每季才變）
        _quality_cache: dict = {}
        if not FINMIND_TOKEN and not dry_run:
            try:
                from sqlalchemy import func

                from src.database import AnalysisResult

                subq = (
                    session.query(
                        AnalysisResult.stock_id,
                        func.max(AnalysisResult.date).label("latest_date"),
                    )
                    .filter(AnalysisResult.quality_score > 0)
                    .filter(AnalysisResult.date < trade_date)
                    .group_by(AnalysisResult.stock_id)
                    .subquery()
                )
                rows = (
                    session.query(AnalysisResult)
                    .join(
                        subq,
                        (AnalysisResult.stock_id == subq.c.stock_id)
                        & (AnalysisResult.date == subq.c.latest_date),
                    )
                    .all()
                )
                _quality_cache = {r.stock_id: r.quality_score for r in rows}
                logger.info(f"[Step 1] 載入品質分快取：{len(_quality_cache)} 支股票")
            except Exception as e:
                logger.warning(f"品質分快取載入失敗（{e}），將使用預設 0 分")

        # ── Step 2: 抓取法人資料 ─────────────────────────────
        logger.info("[Step 2] Fetching institutional (chip) data...")
        if dry_run:
            inst_df = _sample_institutional(trade_date, price_df["stock_id"].unique())
        elif is_backfill:
            # 回補模式：從 DB 讀取該日法人資料
            from src.database import InstitutionalData

            inst_rows = (
                session.query(InstitutionalData)
                .filter(InstitutionalData.date == trade_date)
                .all()
            )
            if inst_rows:
                inst_df = pd.DataFrame(
                    [
                        {
                            "stock_id": r.stock_id,
                            "date": r.date,
                            "foreign_net": r.foreign_net or 0,
                            "trust_net": r.trust_net or 0,
                            "dealer_net": r.dealer_net or 0,
                            "total_net": (r.foreign_net or 0)
                            + (r.trust_net or 0)
                            + (r.dealer_net or 0),
                        }
                        for r in inst_rows
                    ]
                )
                logger.info(f"[Step 2] 回補：讀取 {len(inst_df)} 筆歷史法人資料")
            else:
                logger.warning(f"[Step 2] DB 無 {trade_date} 法人資料，使用空資料")
                inst_df = pd.DataFrame()
        else:
            inst_df, inst_source_date = fetch_all_institutional(trade_date)
            if inst_source_date and trade_date and inst_source_date != trade_date:
                logger.warning(
                    f"[Step 2] CHIP_DATE_MISMATCH: 法人 API 實際日期 {inst_source_date}"
                    f" ≠ 請求日期 {trade_date}，已拒絕，fallback 至 DB 最近資料。"
                )
            # 安全持久化：僅在日期確認匹配時寫入 DB（防止過期資料覆蓋）
            if (
                inst_df is not None
                and not inst_df.empty
                and inst_source_date is not None
                and inst_source_date == trade_date
            ):
                _persist_chip_data(session, inst_df, trade_date)
            # 當日 API 未更新（或日期不符被拒絕）時，fallback 至 DB 最近一日法人資料（T-1）
            if inst_df is None or inst_df.empty:
                from src.database import InstitutionalData

                latest_chip_date = (
                    session.query(InstitutionalData.date)
                    .filter(InstitutionalData.date < trade_date)
                    .order_by(InstitutionalData.date.desc())
                    .first()
                )
                if latest_chip_date:
                    fallback_rows = (
                        session.query(InstitutionalData)
                        .filter(InstitutionalData.date == latest_chip_date[0])
                        .all()
                    )
                    if fallback_rows:
                        inst_df = pd.DataFrame(
                            [
                                {
                                    "stock_id": r.stock_id,
                                    "date": r.date,
                                    "foreign_net": r.foreign_net or 0,
                                    "trust_net": r.trust_net or 0,
                                    "dealer_net": r.dealer_net or 0,
                                    "total_net": (r.foreign_net or 0)
                                    + (r.trust_net or 0)
                                    + (r.dealer_net or 0),
                                }
                                for r in fallback_rows
                            ]
                        )
                        logger.info(
                            f"[Step 2] 當日法人 API 未更新，使用 {latest_chip_date[0]} DB 資料（{len(inst_df)} 筆）"
                        )

        inst_valid, inst_msg = validator.validate_institutional_data(inst_df)
        if not inst_valid:
            logger.warning(
                f"法人資料不完整：{inst_msg}（繼續執行，籌碼分析將使用預設中性分數）"
            )
            inst_df = pd.DataFrame()

        # ── Step 3: 抓取新聞 ────────────────────────────────
        logger.info("[Step 3] Fetching news...")
        if dry_run:
            news_list = []
        else:
            try:
                news_list = fetch_rss_news() + fetch_mops_announcements(trade_date)
            except Exception as e:
                logger.warning(f"新聞資料抓取失敗（{e}），繼續執行。")
                news_list = []
        has_real_news = len(news_list) > 0

        # ── Step 4: 大盤情緒分析 ────────────────────────────
        market_sentiment = analyze_market_sentiment(
            price_df,
            trade_date,
            index_change_pct=market_summary.get("index_change_pct"),
        )
        # Merge: breadth up/down counts may be None when change_pct unavailable;
        # keep existing API-sourced values in that case
        _api_up = market_summary.get("up_count")
        _api_down = market_summary.get("down_count")
        market_summary = {**market_summary, **market_sentiment}
        if market_sentiment.get("up_count") is None and _api_up is not None:
            market_summary["up_count"] = _api_up
        if market_sentiment.get("down_count") is None and _api_down is not None:
            market_summary["down_count"] = _api_down
        market_ai_text = analyst.generate_market_summary(market_summary, trade_date)

        # ── Step 5: 技術分析（全市場）───────────────────────
        logger.info("[Step 5] Running technical analysis on all stocks...")
        tech_results = {}

        # 從 DB 拉出完整歷史（最近 120 天），讓技術指標有足夠資料
        hist_map = {}
        if not dry_run:
            try:

                from src.database import DailyPrice

                cutoff = trade_date - timedelta(days=180)
                rows = (
                    session.query(DailyPrice)
                    .filter(DailyPrice.stock_id.in_(price_df["stock_id"].unique()))
                    .filter(DailyPrice.date >= cutoff)
                    .filter(DailyPrice.date <= trade_date)
                    .order_by(DailyPrice.stock_id, DailyPrice.date)
                    .all()
                )
                for r in rows:
                    hist_map.setdefault(r.stock_id, []).append(
                        {
                            "date": r.date,
                            "open": r.open,
                            "high": r.high,
                            "low": r.low,
                            "close": r.close,
                            "volume": r.volume,
                            "amount": r.amount,
                            "change_pct": r.change_pct,
                        }
                    )
                logger.info(f"[Step 5] 從 DB 載入歷史資料：{len(hist_map)} 檔")
            except Exception as e:
                logger.warning(f"歷史資料載入失敗（{e}），改用當日資料")

        pt_results: dict = {}
        grouped = price_df.groupby("stock_id")
        for sid, today_row in grouped:
            if sid in hist_map:
                hist = pd.DataFrame(hist_map[sid])
            else:
                hist = today_row
            tech_results[sid] = tech_eng.analyze(sid, hist)
            pt_results[sid] = pt_eng.analyze(sid, hist)

        # ── Step 6: Hard Filter ──────────────────────────────
        # 若無 FinMind，則跳過財務 Hard Filter，改用流動性篩選
        logger.info("[Step 6] Running Hard Filter...")
        qualified_stocks = []

        for sid in price_df["stock_id"].unique():
            sid_data = price_df[price_df["stock_id"] == sid]
            avg_amt = (
                float(sid_data["amount"].mean()) if "amount" in sid_data.columns else 0
            )

            # 取得最新股價資訊
            latest = (
                sid_data.sort_values("date").iloc[-1] if len(sid_data) > 0 else None
            )
            close = (
                float(latest["close"])
                if latest is not None and "close" in latest
                else 0
            )

            # 財務資料（優先從本地 DB 讀取，無 DB 資料再嘗試 FinMind）
            fin_sum = _dry_run_fin_summaries.get(sid, {})
            if not dry_run:
                try:
                    fin_sum = build_financial_summary(
                        sid, n_years=5, as_of_date=trade_date
                    )
                except Exception:
                    fin_sum = {}
            # 若 DB 無 P/E，從現價 / EPS_TTM 即時計算
            if fin_sum.get("has_data") and not fin_sum.get("per") and close > 0:
                eps_ttm_val = fin_sum.get("eps_ttm")
                if eps_ttm_val and eps_ttm_val > 0:
                    fin_sum["per"] = round(close / eps_ttm_val, 1)

            # 執行 Hard Filter
            # 若無財務資料，只看流動性（降低門檻）
            if not fin_sum.get("has_data", False):
                # 僅流動性篩選：日均成交金額 >= 1億元
                if avg_amt >= 100:  # 100 百萬 = 1 億
                    qualified_stocks.append((sid, fin_sum, latest))
            else:
                shares_k = _stock_shares_map.get(sid)
                close_price = latest.get("close") or 0
                market_cap_b = (
                    round(shares_k * 1000 * close_price / 1e8, 1)
                    if shares_k and close_price
                    else None
                )
                r = hf.filter_stock(
                    stock_id=sid,
                    name=_stock_name_map.get(sid, ""),
                    industry=_stock_industry_map.get(sid, ""),
                    avg_daily_amt_m=avg_amt,
                    eps_ttm=fin_sum.get("eps_ttm"),
                    roe_avg=fin_sum.get("roe_avg"),
                    roa_avg=fin_sum.get("roa_avg"),
                    debt_ratio=fin_sum.get("debt_ratio"),
                    eps_trend=fin_sum.get("eps_trend", "unknown"),
                    revenue_trend=fin_sum.get("revenue_trend", "unknown"),
                    capital_b=_stock_capital_map.get(sid),
                    market_cap_b=market_cap_b,
                )
                if r.passed:
                    qualified_stocks.append((sid, fin_sum, latest))
                else:
                    fail_reasons.append(r.fail_reason)

        n_qualified = len(qualified_stocks)
        logger.info(f"[Step 6] Hard Filter 完成：{n_qualified}/{n_analyzed} 通過")

        # ── Step 6b: DQ Guard filter (dq_v1.0, effective 2026-12-16) ───────────
        # F1: Only TIER_FULL passes. MA20_ONLY excluded because MA60 is a required
        #     V8 indicator (MA Structure max drops 12→8, MA Slope loses 0-3 pts,
        #     deviation _near_ma60 logic absent). Using degraded defaults violates
        #     the no-missing-indicator-default-for-formal-rec constraint.
        # F2: Fail-closed. Per-stock failure → exclude that stock. Full guard
        #     failure → all stocks blocked from formal recommendations.
        # F3: Batch load — 2 SQL queries total (calendar + bulk price window)
        #     instead of N×5 per-stock calls.
        _dq_guard_ok = False  # True only after successful guard run
        try:
            from sqlalchemy import text as _dq_text

            from src.services.data_quality_guard import DQ_GUARD_VERSION as _DQ_VER
            from src.services.data_quality_guard import EFFECTIVE_DATE as _DQ_EFFECTIVE
            from src.services.data_quality_guard import get_trading_calendar_from_db

            if trade_date >= _DQ_EFFECTIVE:
                # Query 1: trading calendar
                _dq_cal = get_trading_calendar_from_db(session, trade_date)
                # Last 90 trading days (enough for MA60 + gap check)
                _dq_lookback = _dq_cal[-90:] if len(_dq_cal) >= 90 else _dq_cal
                _dq_lookback_start = (
                    str(_dq_lookback[0]) if _dq_lookback else str(trade_date)
                )

                _q_sids = [e[0] for e in qualified_stocks]
                # Query 2: bulk load close prices for all qualified stocks over lookback
                _dq_rows = session.execute(
                    _dq_text(
                        "SELECT stock_id, date FROM daily_prices "
                        "WHERE stock_id = ANY(:ids) "
                        "  AND date >= :since AND date <= :trade_date "
                        "  AND close IS NOT NULL AND close > 0 "
                        "ORDER BY stock_id, date"
                    ),
                    {
                        "ids": _q_sids,
                        "since": _dq_lookback_start,
                        "trade_date": str(trade_date),
                    },
                ).fetchall()

                # Build per-stock date sets from batch result
                _dq_stock_dates: dict = {}
                for _r in _dq_rows:
                    _dq_stock_dates.setdefault(str(_r[0]), set()).add(str(_r[1]))

                _td_str = str(trade_date)
                _cal_set = {str(d) for d in _dq_cal}
                _last20 = (
                    {str(d) for d in _dq_cal[-20:]} if len(_dq_cal) >= 20 else _cal_set
                )
                _last60 = (
                    {str(d) for d in _dq_cal[-60:]} if len(_dq_cal) >= 60 else _cal_set
                )

                _dq_pass, _dq_excluded = [], 0
                for _dq_entry in qualified_stocks:
                    _sid = _dq_entry[0]
                    _dates = _dq_stock_dates.get(_sid, set())
                    try:
                        # STALE: missing today's close
                        if _td_str not in _dates:
                            raise ValueError("STALE")
                        # INELIGIBLE: too few rows
                        if len(_dates) < 60:
                            raise ValueError("INELIGIBLE_LT60")
                        # NO_VALID_MA: gap in last 20 TD (MA20 invalid)
                        if not _last20.issubset(_dates):
                            raise ValueError("NO_VALID_MA")
                        # MA20_ONLY: gap in last 60 TD (MA60 invalid) — excluded per F1
                        if not _last60.issubset(_dates):
                            raise ValueError("MA20_ONLY_NO_MA60")
                        # FULL_INDICATORS: passes
                        _dq_pass.append(_dq_entry)
                    except ValueError as _tier_err:
                        _dq_excluded += 1
                        logger.info(f"[Step 6b] DQ Guard excluded {_sid}: {_tier_err}")

                qualified_stocks = _dq_pass
                n_qualified = len(qualified_stocks)
                _dq_guard_ok = True
                logger.info(
                    f"[Step 6b] DQ Guard {_DQ_VER}: {n_qualified} FULL pass, "
                    f"{_dq_excluded} excluded (2 SQL queries, {len(_dq_rows)} rows loaded)"
                )
            else:
                _dq_guard_ok = True  # before effective date, guard not yet active
        except Exception as _dq_err:
            # F2 fail-closed: guard exception → block ALL unverified stocks
            logger.error(
                f"[Step 6b] DQ Guard FAILED — blocking all {n_qualified} stocks "
                f"from formal recommendations. Error: {_dq_err}"
            )
            qualified_stocks = []
            n_qualified = 0
            _dq_guard_ok = False

        # ── Step 7: 深度分析（通過篩選的股票）──────────────
        logger.info(f"[Step 7] Deep analysis on {n_qualified} qualified stocks...")
        candidates = []

        for idx, (sid, fin_sum, latest_row) in enumerate(qualified_stocks):
            if idx % 50 == 0:
                logger.info(f"  深度分析進度：{idx}/{n_qualified}")

            # 取得個股歷史資料
            hist = price_df[price_df["stock_id"] == sid].sort_values("date")

            # 基本面分析
            qual_r = fund_eng.analyze(sid, fin_sum)
            # 無財務資料時，借用最近一次有效的 quality_score（基本面每季才變）
            if qual_r.quality_score == 0.0 and sid in _quality_cache:
                qual_r.quality_score = _quality_cache[sid]
                qual_r.quality_grade = fund_eng._to_grade(qual_r.quality_score)
                qual_r.summary = f"（使用最近財務資料）{qual_r.summary}"

            # 技術面分析
            tech_r = tech_results.get(sid, tech_eng.analyze(sid, hist))
            pt_r = pt_results.get(sid, pt_eng.analyze(sid, hist))

            # 市場行為分析
            chip_hist = (
                inst_df[inst_df["stock_id"] == sid].copy()
                if not inst_df.empty
                else pd.DataFrame()
            )
            behav_r = behav_eng.analyze(sid, chip_hist)

            # 風險分析
            close = float(latest_row["close"]) if latest_row is not None else None
            volume = (
                float(latest_row["volume"])
                if latest_row is not None and "volume" in latest_row
                else None
            )
            avg_vol = float(hist["volume"].tail(20).mean()) if not hist.empty else None
            name = (
                _stock_name_map.get(sid)
                or (str(latest_row.get("name", "")) if latest_row is not None else "")
                or sid
            )
            market = str(latest_row.get("market", "")) if latest_row is not None else ""

            risk_r = risk_eng.analyze(
                stock_id=sid,
                technical_result=tech_r,
                behavior_result=behav_r,
                fin_summary=fin_sum,
                market_sentiment=market_sentiment,
                close=close,
                volume=volume,
                avg_volume=avg_vol,
                upcoming_events=_get_earnings_risk_events(trade_date),
            )

            # 決策引擎
            rec = decision.evaluate(
                stock_id=sid,
                quality_result=qual_r,
                technical_result=tech_r,
                behavior_result=behav_r,
                risk_result=risk_r,
                price_trend_result=pt_r,
                intelligence_score=60.0,
                has_real_intelligence=has_real_news,
                name=name,
                close=close,
                volume=volume,
                market=market,
                trade_date=trade_date,
            )
            if pt_r is not None:
                rec.ma60_gap = getattr(pt_r, "ma60_gap", None)
            candidates.append(rec)

        # ── Step 7b: 分數動能 + 冷卻期標記 ──────────────────────
        _enrich_score_changes(session, trade_date, candidates)
        _check_cooldown(session, trade_date, candidates)

        # ── Step 8: 大盤方向判斷 + 選出 Top N ──────────────────
        logger.info("[Step 8] Selecting top recommendations...")

        # 大盤方向：三段式市場方向（多頭/謹慎/空頭），依 0050 偏離 MA60 的幅度漸進調整
        # 多頭  (deviation > +3%)：正常推薦（max 3 支，等級 B+，信心 ≥70%）
        # 謹慎  (-3% ~ +3%) ：適度收縮（max 2 支，等級 B+，信心 ≥75%）
        # 空頭  (deviation < -3%)：防禦模式（max 1 支，等級 A/A+ 限定，信心 ≥75%）
        # ※ 此 ±3% 判斷與 dashboard get_current_regime()（斜率+位置雙條件）為兩套獨立邏輯
        # DATA_UNAVAILABLE path — full pipeline chain:
        #   Step 6b DQ Guard  → filters candidates to TIER_FULL stocks only (≥60 TD of price data)
        #   Step 8 MARKET_DATA_GUARD v1.0 → queries 0050 from NEON via get_session()
        #     Checks: (R1a) most-recent close must be on trade_date, (R1b) no gaps in top-60 dates,
        #             (R1c) at least 60 valid unique-date positive closes available
        #   If any check fails → data_unavailable_mode=True, top_recs=[], R4 suppresses all tiers
        #   ExecutionLog.status = 'data_unavailable' → loaders.load_pipeline_status_for_date()
        #   returns 'DATA_UNAVAILABLE' → dashboard shows 🔒 大盤資料不足 badge, 0 recs displayed
        #
        # Persistent DATA_UNAVAILABLE root cause (confirmed 2026-12-17):
        #   Neon daily_prices for 0050 has 4 missing trading days + 1 phantom holiday row:
        #     MISSING: Oct 15, Oct 19, Oct 20, Oct 27 (real trading days, absent from Neon)
        #     PHANTOM: Oct 09 (國慶日補假 = HOLIDAY, Neon has copy of Oct 07 data → R1b gap)
        #   trading_calendar.py is CORRECT (Oct 09/23/24/26 all correctly marked HOLIDAY/WEEKEND).
        #   R1b fails at: prev_trading_day(Oct 28)=Oct 27 ≠ Neon next row Oct 22.
        #   Fix script: scripts/backfill_0050_missing_dates.py (dry-run; --commit to apply)
        #   After fix: R1a/R1b/R1c PASS; mode = 空頭 (0050 ~-15% from MA60), A/A+ tier only.
        #   Secondary data quality (non-blocking): Oct 08/Oct 13 have wrong closes (prev-day copy).
        bear_mode = False
        caution_mode = False
        data_unavailable_mode = False
        try:
            import math as _math

            from src.database import DailyPrice as DP60

            # F8: fetch 90 raw rows to ensure we can find 60 valid unique-date closes
            rows_0050 = (
                session.query(DP60)
                .filter(DP60.stock_id == "0050", DP60.date <= trade_date)
                .order_by(DP60.date.desc())
                .limit(90)
                .all()
            )

            # F8: collect valid, unique-date, positive, finite close prices (desc order)
            _dates_seen: set = set()
            _valid_closes: list = []
            _valid_dates: list = (
                []
            )  # R1: parallel date list for freshness + continuity checks
            for _row in rows_0050:
                if _row.date in _dates_seen:
                    continue  # deduplicate same-date DB entries
                if _row.close is None:
                    continue
                try:
                    _cv = float(_row.close)
                except (TypeError, ValueError):
                    continue
                if _cv <= 0 or _math.isnan(_cv) or _math.isinf(_cv):
                    continue  # reject non-positive / NaN / Infinity
                _dates_seen.add(_row.date)
                _valid_closes.append(_cv)
                _valid_dates.append(_row.date)

            # R1: freshness — most-recent valid close must be on trade_date itself
            if _valid_dates and _valid_dates[0] != trade_date:
                data_unavailable_mode = True
                logger.error(
                    f"[Step 8] MARKET_DATA_GUARD {MARKET_DATA_GUARD_VERSION}: "
                    f"0050 最新有效收盤日={_valid_dates[0]}，交易日={trade_date}"
                    f" → DATA_UNAVAILABLE，正式推薦抑制"
                )
            elif len(_valid_closes) >= 60:
                # R1: continuity — the 60 selected dates must be consecutive trading days
                from src.core.trading_calendar import prev_trading_day as _ptd_ma60

                _top60_dates = _valid_dates[:60]
                _gap_found = False
                for _ci in range(1, 60):
                    if _ptd_ma60(_top60_dates[_ci - 1]) != _top60_dates[_ci]:
                        _gap_found = True
                        logger.error(
                            f"[Step 8] MARKET_DATA_GUARD {MARKET_DATA_GUARD_VERSION}: "
                            f"0050 MA60 交易日缺口：{_top60_dates[_ci - 1]} 前一交易日"
                            f"={_ptd_ma60(_top60_dates[_ci - 1])} ≠ {_top60_dates[_ci]}"
                            f" → DATA_UNAVAILABLE，正式推薦抑制"
                        )
                        break
                if _gap_found:
                    data_unavailable_mode = True
                else:
                    # True MA60: exactly the 60 most-recent valid closes
                    closes_0050 = _valid_closes[:60]
                    ma60 = sum(closes_0050) / 60
                    current_0050 = closes_0050[0]
                    deviation_pct = (current_0050 - ma60) / ma60 * 100
                    if deviation_pct < -3.0:
                        bear_mode = True
                        mode_str = f"空頭（偏離 MA60 {deviation_pct:+.1f}%，限 A/A+）"
                    elif deviation_pct < 3.0:
                        caution_mode = True
                        mode_str = f"謹慎（偏離 MA60 {deviation_pct:+.1f}%，適度收縮）"
                    else:
                        mode_str = f"多頭（偏離 MA60 {deviation_pct:+.1f}%，正常）"
                    logger.info(
                        f"[Step 8] 大盤方向：0050={current_0050:.2f} MA60={ma60:.2f} → {mode_str}"
                        f" (有效唯一交易日: {len(_valid_closes)} 筆)"
                    )
            else:
                data_unavailable_mode = True
                logger.error(
                    f"[Step 8] MARKET_DATA_GUARD {MARKET_DATA_GUARD_VERSION}: "
                    f"0050 有效唯一交易日收盤價不足60筆（有效: {len(_valid_closes)} 筆，"
                    f"原始rows: {len(rows_0050)}）→ DATA_UNAVAILABLE，正式推薦抑制"
                )
        except Exception as e:
            data_unavailable_mode = True
            logger.error(
                f"[Step 8] MARKET_DATA_GUARD {MARKET_DATA_GUARD_VERSION}: "
                f"大盤方向判斷失敗（{e}）→ DATA_UNAVAILABLE，正式推薦抑制"
            )

        if data_unavailable_mode:
            market_regime = "data_unavailable"
            top_recs = []
            no_rec_reason = f"大盤資料不足，無法判斷市場方向（MARKET_DATA_GUARD {MARKET_DATA_GUARD_VERSION}）"
            logger.warning(
                f"[Step 8] MARKET_DATA_GUARD {MARKET_DATA_GUARD_VERSION}: "
                "正式推薦已抑制，候選分析結果保留"
            )
        else:
            market_regime = (
                "bear" if bear_mode else ("neutral" if caution_mode else "bull")
            )
            top_recs, no_rec_reason = decision.select_top_n(
                candidates, bear_mode=bear_mode, caution_mode=caution_mode
            )

        # 標記正式推薦的分級，並計算「觀察名單」（未達正式推薦但當日相對最強者）
        for rec in top_recs:
            rec.tier = "recommend"
        rec_ids = {r.stock_id for r in top_recs}

        # R4: when DATA_UNAVAILABLE, suppress all secondary selections — do not persist
        # opportunity/watchlist/affordable tiers on a day with an unreliable market guard.
        if data_unavailable_mode:
            opp_recs = []
            watch_recs = []
            affordable_recs = []
            logger.warning(
                f"[Step 8] MARKET_DATA_GUARD {MARKET_DATA_GUARD_VERSION}: "
                "secondary selections (opp/watch/affordable) 已抑制"
            )
        else:
            # New Opportunities（分數動能榜）
            opp_recs = decision.select_opportunities(candidates, exclude_ids=rec_ids)
            if opp_recs:
                opp_str = "、".join(
                    f"{r.stock_id} {r.total_score:.1f}分(5D:{r.score_change_5d:+.1f})"
                    for r in opp_recs
                )
                logger.info(f"[Step 8] New Opportunities {len(opp_recs)} 檔：{opp_str}")
            else:
                logger.info(
                    "[Step 8] New Opportunities：無（無符合動能條件的非冷卻標的）"
                )

            watch_recs = decision.select_watchlist(candidates, exclude_ids=rec_ids)
            if watch_recs:
                wl = "、".join(
                    f"{r.stock_id} {r.total_score:.1f}分(強度贏過當日{r.percentile:.0f}%)"
                    for r in watch_recs
                )
                logger.info(f"[Step 8] 觀察名單 {len(watch_recs)} 檔：{wl}")
            else:
                logger.info("[Step 8] 觀察名單：無（今日無達觀察標準的標的）")

            # 可負擔性榜（預算榜）：評分不看股價，僅在評分後另篩資金可負擔的最佳標的
            affordable_recs = decision.select_affordable(candidates)
            if affordable_recs:
                al = "、".join(
                    f"{r.stock_id} {r.close:.0f}元/{r.total_score:.1f}分"
                    for r in affordable_recs
                )
                from config import AFFORDABILITY as _AFF

                logger.info(
                    f"[Step 8] 可負擔性榜（單股≤{_AFF['max_price']:.0f}元）"
                    f"{len(affordable_recs)} 檔：{al}"
                )
            else:
                logger.info("[Step 8] 可負擔性榜：無（預算內無達品質底線的標的）")

        # ── Step 9: Claude AI 報告生成 ───────────────────────
        logger.info("[Step 9] Generating AI explanations...")
        ai_reports = {}
        for rec in top_recs:
            ai_reports[rec.stock_id] = analyst.generate_research_report(rec)

        if not top_recs:
            no_rec_ai = analyst.generate_no_recommendation_report(
                market_summary=market_summary,
                n_analyzed=n_analyzed,
                n_qualified=n_qualified,
                fail_reasons=list(set(fail_reasons))[:5],
                trade_date=trade_date,
            )
            no_rec_reason = no_rec_ai or no_rec_reason

        # ── Stock-level Data Quality Map ──────────────────────────
        from src.validators.stock_data_quality import assess_stock_quality

        _inst_ids = set(inst_df["stock_id"].tolist()) if not inst_df.empty else set()
        _dq_map: dict = {}
        for _rec in top_recs:
            _has_fin = (
                bool(_dry_run_fin_summaries.get(_rec.stock_id, {}).get("has_data"))
                if dry_run
                else (_rec.quality_score > 5)
            )
            _dq_map[_rec.stock_id] = assess_stock_quality(
                stock_id=_rec.stock_id,
                close=_rec.close,
                vol_ratio=_rec.vol_ratio,
                pt_score=_rec.price_trend_score,
                quality_score=_rec.quality_score,
                intelligence_score=_rec.intelligence_score,
                has_inst_data=_rec.stock_id in _inst_ids,
                has_financial_data=_has_fin,
            )

        # ── 持久化推薦與分析結果至資料庫 ─────────────────────────
        _save_recommendations(
            session,
            trade_date,
            top_recs,
            candidates,
            ai_reports,
            market_sentiment,
            opp_recs=opp_recs,
            watch_recs=watch_recs,
            source_price_date=source_price_date,
            data_quality_map=_dq_map,
            market_regime=market_regime,
        )

        # ── Pipeline 漏斗統計 ──────────────────────────────────
        _save_pipeline_funnel(
            session=session,
            trade_date=trade_date,
            universe=n_universe,
            with_price=n_analyzed,
            hf_pass=n_qualified,
            candidates=candidates,
            recommended=len(top_recs),
            fail_reasons=fail_reasons,
        )

        # ── Step 9b: 持倉管理 ────────────────────────────────
        logger.info("[Step 9b] Position management...")
        try:
            from src.core.trading_calendar import next_trading_day as _next_td
            from src.engines import position_manager

            # Step 9b-1: 本日推薦 → 建立 pending_open（無進場價）
            # 進場價將在次日 activate_pending_positions 時從 DailyPrice.open 取得
            for rec in top_recs:
                exec_date = _next_td(trade_date)
                if exec_date is None:
                    logger.warning(
                        f"[Step 9b] {rec.stock_id} 找不到次日交易日，跳過建倉"
                    )
                    continue

                hist_returns = []
                try:
                    from src.database import DailyPrice

                    dp_rows = (
                        session.query(DailyPrice)
                        .filter(DailyPrice.stock_id == rec.stock_id)
                        .order_by(DailyPrice.date.desc())
                        .limit(60)
                        .all()
                    )
                    closes = [
                        r.close for r in reversed(dp_rows) if r.close and r.close > 0
                    ]
                    if len(closes) >= 2:
                        hist_returns = [
                            (closes[i] - closes[i - 1]) / closes[i - 1]
                            for i in range(1, len(closes))
                        ]
                except Exception:
                    pass

                targets = analyst.generate_price_targets(rec, hist_returns)
                created = position_manager.create_pending_position(
                    session=session,
                    stock_id=rec.stock_id,
                    stock_name=rec.name,
                    signal_date=trade_date,
                    expected_execution_date=exec_date,
                    rec_level=rec.rec_level,
                    rec_score=rec.total_score,
                    confidence=rec.confidence,
                    target_price=targets["target_price"],
                    stop_loss_price=targets["stop_loss_price"],
                    target_pct=targets["target_pct"],
                    stop_loss_pct=targets["stop_loss_pct"],
                    ai_rationale=targets["rationale"],
                )
                if created:
                    logger.info(
                        f"   pending_open {rec.name}（{rec.stock_id}）"
                        f" exec_date={exec_date}"
                        f" 目標 {targets['target_price']}（+{targets['target_pct']}%）"
                        f" 停損 {targets['stop_loss_price']}（{targets['stop_loss_pct']}%）"
                    )

            # Step 9b-2: 激活昨日（或更早）pending_open（次日 open 已到位）
            activated = position_manager.activate_pending_positions(session, trade_date)
            if activated:
                logger.info(f"[Step 9b] 激活 {activated} 筆 pending_open → active")

            # 計算持倉所需的 price_map / timing_map / behavior_map（供出場訊號用）
            price_map = {r.stock_id: r.close for r in candidates if r.close}
            timing_map = {r.stock_id: r.timing_score for r in candidates}
            behavior_map = {r.stock_id: r.behavior_score for r in candidates}

            # 檢查現有持倉出場訊號
            signals = position_manager.check_exit_signals(
                session=session,
                trade_date=trade_date,
                price_map=price_map,
                timing_map=timing_map,
                behavior_map=behavior_map,
            )
            for sig in signals:
                logger.warning(
                    f"   ⚠️ 出場訊號 {sig.stock_id}：{sig.reason}｜{sig.detail}"
                )
                # 所有出場訊號均自動關倉
                position_manager.close_position(
                    session=session,
                    stock_id=sig.stock_id,
                    exit_date=trade_date,
                    exit_price=sig.current_price,
                    exit_reason=sig.reason,
                )

            session.commit()
            logger.info(
                f"[Step 9b] 持倉管理完成（新建倉 {sum(1 for r in top_recs if r.close)} 支，出場訊號 {len(signals)} 個）"
            )
        except Exception as e:
            logger.warning(f"[Step 9b] 持倉管理失敗（不影響主流程）：{e}")

        # ── Step 9c: 凍結 Forward Signal（cutoff 當日起，append-only）──
        from src.database import RESEARCH_CUTOFF_DATE

        if trade_date >= RESEARCH_CUTOFF_DATE:
            from src.database import AnalysisResult
            from src.services.research_backtest_service import write_forward_signals

            today_ars = (
                session.query(AnalysisResult)
                .filter(AnalysisResult.date == trade_date)
                .all()
            )
            n_ars = len(today_ars)

            # DB write failures propagate to the outer except → pipeline returns None → exit(1).
            # Gate rejections (L1-L3) already log their own WARNING and return 0 — not an error.
            inserted = write_forward_signals(session, trade_date, today_ars)

            # Read structured diagnosis from write_forward_signals for execution_log + audit.
            from src.services.research_backtest_service import (
                _last_fs_diagnosis as _fsd,
            )

            _fs_note: str | None = None

            if n_ars == 0:
                logger.info("[Step 9c] 無今日 AnalysisResult，Forward Signal 凍結跳過")
            elif _fsd.get("status") == "gate_rejected":
                _fs_note = (
                    f"fs_gate_rejected:{_fsd['gate_rejected_by']} "
                    f"detail:{_fsd.get('gate_detail', '')}"
                )
                logger.info(
                    f"[Step 9c] Forward signal gate 拒絕 — {_fsd['gate_rejected_by']}: "
                    f"{_fsd.get('gate_detail', '')}"
                )
            elif _fsd.get("status") == "all_dedup":
                logger.info(
                    f"[Step 9c] Forward signal 全 dedup：{n_ars} AR 均已存在，0 新增（正常）"
                )
            elif inserted == 0:
                logger.info(
                    f"[Step 9c] Forward signal 0 新增 / {n_ars} AR "
                    f"(l4_skipped={_fsd.get('l4_skipped',0)}, "
                    f"n_existing={_fsd.get('n_existing',0)})"
                )
            else:
                logger.info(
                    f"[Step 9c] Forward signal 凍結完成："
                    f"{inserted} 筆新增，"
                    f"n_existing={_fsd.get('n_existing',0)}，"
                    f"l4_skipped={_fsd.get('l4_skipped',0)}"
                )

            # 填入執行日開盤進場價（NEXT_OPEN）—— 次日回填，可重跑
            try:
                from src.services.research_backtest_service import fill_execution_prices

                exec_filled = fill_execution_prices(session, trade_date)
                if exec_filled:
                    logger.info(f"[Step 9c] 執行價回填：{exec_filled} 筆更新")
            except Exception as fe:
                logger.warning(
                    f"[Step 9c] 執行價回填失敗（recoverable next run）：{fe}"
                )
            # 回填已成熟信號的績效
            try:
                from src.services.research_backtest_service import (
                    compute_signal_outcomes,
                )

                outcomes_updated = compute_signal_outcomes(session, trade_date)
                if outcomes_updated:
                    logger.info(f"[Step 9c] 績效回填：{outcomes_updated} 筆更新")
            except Exception as oe:
                logger.warning(f"[Step 9c] 績效回填失敗（recoverable next run）：{oe}")

        # ── Step 9d: foe_v1 前向執行結果評估 ─────────────────
        # 非致命：失敗時自動補算（compute_foe_outcomes 以 outcomes_computed_at IS NULL 過濾）
        try:
            from src.services.outcome_service import compute_foe_outcomes

            foe_updated = compute_foe_outcomes(session, trade_date)
            if foe_updated:
                logger.info(f"[Step 9d] foe_v1 outcomes: {foe_updated} rows updated")
            else:
                logger.info("[Step 9d] foe_v1 outcomes: 無待計算列")
        except Exception as e:
            logger.error(
                f"[Step 9d] foe_v1 outcomes failed: {e} "
                f"— 下次執行將自動補算（outcomes_computed_at IS NULL filter）"
            )

        # ── Step 9e: 候選追蹤池更新 ──────────────────────────
        try:
            from src.services.candidate_pool_service import update_candidate_pool

            cp_stats = update_candidate_pool(session, trade_date)
            logger.info(
                f"[Step 9e] candidate_pool: "
                f"new={cp_stats['new_entries']} "
                f"buy={cp_stats['triggered_buy']} "
                f"failed={cp_stats['thesis_failed']} "
                f"expired={cp_stats['expired']} "
                f"updated={cp_stats['updated']}"
            )
        except Exception as e:
            logger.error(f"[Step 9e] candidate_pool failed: {e}")
            raise  # 候選池失敗必須顯式拋出，不靜默忽略

        # ── Step 9f: Research collector — C1/C2/C3 candidate strategies ──────
        # Non-blocking: failure must not stop official pipeline.
        # Logs execution even when 0 signals (normal when no strong_buy day).
        try:
            from src.research.candidate_strategies import (
                collect_new_signals,
                ensure_table_exists,
            )

            ensure_table_exists(session)
            css = collect_new_signals(session, as_of=trade_date)
            logger.info(
                f"[Step 9f] candidate_strategy_signals: "
                f"inserted={css['inserted']} "
                f"skipped_existing={css['skipped_existing']} "
                f"skipped_no_rs60={css['skipped_no_rs60']} "
                f"errors={len(css['errors'])}"
            )
            if css["errors"]:
                for _ce in css["errors"][:3]:
                    logger.warning(f"[Step 9f] CSS collection error: {_ce}")
        except Exception as _css_err:
            logger.error(
                f"[Step 9f] candidate_strategy_signals failed (non-blocking): {_css_err}"
            )

        # ── Step 9g: Events collector — TWSE announcements ──────────────────
        # Non-blocking: failure must not stop official pipeline.
        try:
            from src.collectors.events_collector import collect_and_save

            ev = collect_and_save(session)
            logger.info(
                f"[Step 9g] company_events: fetched={ev['fetched']} inserted={ev['inserted']}"
            )
        except Exception as _ev_err:
            logger.error(f"[Step 9g] company_events failed (non-blocking): {_ev_err}")

        # ── Step 9h: TWSE monthly revenue bulk collector ──────────────────────
        # Non-blocking. Publishes on the 10th of next month; runs daily to auto-detect.
        try:
            from src.collectors.twse_revenue_collector import (
                collect_and_save as _rev_collect,
            )

            _rev = _rev_collect(session)
            logger.info(
                f"[Step 9h] twse_revenue: fetched={_rev['fetched']} upserted={_rev['upserted']}"
            )
        except Exception as _rev_err:
            logger.error(f"[Step 9h] twse_revenue failed (non-blocking): {_rev_err}")

        # ── Step 9i: TWSE margin trading bulk collector ────────────────────────
        # Non-blocking. Replaces FinMind per-stock approach (~1,320 stocks).
        try:
            from src.collectors.twse_margin_collector import (
                collect_and_save as _margin_collect,
            )

            _mg = _margin_collect(session)
            logger.info(
                f"[Step 9i] twse_margin: fetched={_mg['fetched']} upserted={_mg['upserted']}"
            )
        except Exception as _mg_err:
            logger.error(f"[Step 9i] twse_margin failed (non-blocking): {_mg_err}")

        # ── Step 9j: 每日持倉快照（ACTUAL open positions）────────────────────
        # 獨立於推薦數量與 MARKET_DATA_GUARD：無論今日是否有推薦，
        # 每日盤後均記錄所有 ACTUAL 開倉的狀態快照。
        #
        # Transaction isolation (C1): Step 9j 使用「獨立 session」，不共用主管線
        # session。理由：snapshot 寫入可能觸發 ProgrammingError（表未 migration）或
        # IntegrityError；若共用主 session，這類例外會使主 session 進入
        # PendingRollback 狀態，污染後續 Step 10/11 的寫入。獨立 session 使 9j 的
        # 任何失敗都被侷限在自己的 transaction 內。
        #
        # 讀取可行性：9j 所需資料在現有 commit 順序下均已提交——
        #   • 當日 daily_prices 於 Step 1 已 commit（本函式稍早）。
        #   • ActualPosition 開倉為使用者既有資料（dashboard 先前已 commit）。
        # 因此獨立 session 能讀到正確的當日資料，毋需新增主管線 commit 或改變
        # 既有 transaction 邊界。
        #
        # Crash-safe: position_daily_snapshots 表不存在時（migration 尚未執行）跳過，
        # 失敗時 rollback 自己的 transaction 並關閉 session，絕不影響 Step 10/11。
        _snap_session = None
        try:
            from src.database import ActualPosition, get_session
            from src.services.actual_position_service import enrich_positions_full
            from src.services.position_snapshot_service import record_daily_snapshots

            _snap_session = get_session()
            _ap_rows = (
                _snap_session.query(ActualPosition)
                .filter(ActualPosition.status == "open")
                .all()
            )
            if _ap_rows:
                _enriched = enrich_positions_full(
                    _snap_session, _ap_rows, today=trade_date
                )
                _snap_result = record_daily_snapshots(
                    _snap_session, _enriched, snapshot_date=trade_date, today=trade_date
                )
                _snap_session.commit()
                logger.info(
                    f"[Step 9j] position_snapshots: total={_snap_result['total']} "
                    f"inserted={_snap_result['inserted']} "
                    f"skipped={_snap_result['skipped']} "
                    f"failed={_snap_result['failed']}"
                )
            else:
                logger.info("[Step 9j] position_snapshots: no open ACTUAL positions")
        except Exception as _sj_err:
            # Roll back the independent session so its failed transaction never
            # leaks into the main pipeline session (which owns Step 10/11).
            if _snap_session is not None:
                try:
                    _snap_session.rollback()
                except Exception as _rb_err:
                    logger.error(f"[Step 9j] snapshot session rollback failed: {_rb_err}")
            logger.error(f"[Step 9j] position_snapshots failed (non-blocking): {_sj_err}")
        finally:
            if _snap_session is not None:
                try:
                    _snap_session.close()
                except Exception as _cl_err:
                    logger.error(f"[Step 9j] snapshot session close failed: {_cl_err}")

        # ── Step 10: 產生報告 ────────────────────────────────
        logger.info("[Step 10] Generating daily report...")
        watch_list_data = [
            {
                "stock_id": r.stock_id,
                "name": r.name,
                "reason": (
                    f"綜合 {r.total_score:.1f} 分 · 強度贏過當日 {r.percentile:.0f}% 個股 · "
                    f"{r.rec_level} 級 · 信心 {r.confidence:.0f}%（未達正式推薦門檻）"
                ),
            }
            for r in watch_recs
        ]
        _lot_shares = 1000
        affordable_list_data = [
            {
                "stock_id": r.stock_id,
                "name": r.name,
                "price": f"{r.close:.1f}",
                "lot_cost": f"{r.close * _lot_shares:,.0f}",
                "total_score": f"{r.total_score:.1f}",
                "rec_level": r.rec_level,
            }
            for r in affordable_recs
        ]
        result = reporter.generate_daily_report(
            trade_date=trade_date,
            recommendations=top_recs,
            no_rec_reason=no_rec_reason,
            market_summary=market_summary,
            ai_reports=ai_reports,
            market_ai_text=market_ai_text,
            n_analyzed=n_analyzed,
            n_qualified=n_qualified,
            watch_list=watch_list_data,
            affordable_list=affordable_list_data,
        )

        # ── 完成 ─────────────────────────────────────────────
        end_time = datetime.now()
        elapsed = (end_time - start_time).total_seconds()
        # T1: encode guard state in ExecutionLog.status so load_recommendations_state()
        # can detect DATA_UNAVAILABLE even when top_recs=[] and no Recommendation rows exist.
        _exec_status = "data_unavailable" if data_unavailable_mode else "success"
        _save_execution_log(
            session,
            trade_date,
            start_time,
            _exec_status,
            n_analyzed,
            n_qualified,
            len(top_recs),
            errors=_fs_note,
        )

        logger.info(f"{'='*60}")
        logger.info(f"✅ 分析完成！耗時 {elapsed:.1f} 秒")
        logger.info(f"   推薦股票：{len(top_recs)} 檔")
        logger.info(f"   報告位置：{result['md_path']}")
        if top_recs:
            for i, r in enumerate(top_recs, 1):
                logger.info(
                    f"   #{i} {r.name}（{r.stock_id}）"
                    f" 評分={r.total_score:.1f} 信心={r.confidence:.0f}%"
                )
        else:
            logger.info("   今日無推薦標的。")
        logger.info(f"{'='*60}")

        session.close()
        return result

    except Exception as e:
        logger.error(f"分析流程發生嚴重錯誤：{e}", exc_info=True)
        _save_execution_log(
            session,
            trade_date,
            start_time,
            "failed",
            n_analyzed,
            n_qualified,
            0,
            str(e),
        )
        if session is not None:
            session.close()
        return None


# ── 樣本資料（Dry-run 用）────────────────────────────────────


def _sample_price_data(trade_date: date):
    """Dry-run 時產生範例股價資料。"""
    import numpy as np
    import pandas as pd

    np.random.seed(42)
    samples = [
        ("2330", "台積電", "TWSE"),
        ("2454", "聯發科", "TWSE"),
        ("2308", "台達電", "TWSE"),
        ("2317", "鴻海", "TWSE"),
        ("2382", "廣達", "TWSE"),
        ("3008", "大立光", "TWSE"),
        ("2412", "中華電", "TWSE"),
        ("2609", "陽明", "TWSE"),
        ("6505", "台塑化", "TWSE"),
        ("2886", "兆豐金", "TWSE"),
    ]
    dates = pd.bdate_range(end=trade_date, periods=120)
    records = []
    for sid, name, mkt in samples:
        price = np.random.uniform(50, 1000)
        for d in dates:
            chg = np.random.normal(0, 0.015) * price
            price = max(price + chg, 10)
            records.append(
                {
                    "stock_id": sid,
                    "name": name,
                    "market": mkt,
                    "date": d.date(),
                    "open": round(price * 0.99, 2),
                    "high": round(price * 1.02, 2),
                    "low": round(price * 0.98, 2),
                    "close": round(price, 2),
                    "volume": float(np.random.randint(5000, 100000)),
                    "amount": float(np.random.randint(500, 50000)),
                    "change_pct": round(chg / (price - chg) * 100, 2),
                }
            )

    df = pd.DataFrame(records)
    mkt_summary = {"index_close": 22500.0, "index_change_pct": 0.35}
    return df, mkt_summary


def _sample_financial_summaries() -> dict:
    """Dry-run 模擬財務摘要（讓基本面分析可演示）。"""
    import random

    random.seed(42)
    stocks_data = {
        "2330": {
            "roe_avg": 27.5,
            "roa_avg": 14.2,
            "gross_margin_avg": 53.0,
            "debt_ratio": 24.0,
            "eps_ttm": 38.5,
            "eps_trend": "up",
            "roe_trend": "up",
            "revenue_trend": "up",
            "free_cash_flow": 500000.0,
            "current_ratio": 2.5,
            "per": 22.0,
            "pbr": 5.5,
            "eps_5y": [22, 24, 28, 32, 38],
            "roe_5y": [23, 24, 25, 26, 28],
            "has_data": True,
        },
        "2454": {
            "roe_avg": 22.1,
            "roa_avg": 12.5,
            "gross_margin_avg": 48.0,
            "debt_ratio": 28.0,
            "eps_ttm": 28.5,
            "eps_trend": "up",
            "roe_trend": "up",
            "revenue_trend": "up",
            "free_cash_flow": 80000.0,
            "current_ratio": 2.8,
            "per": 18.0,
            "pbr": 4.2,
            "eps_5y": [15, 18, 22, 25, 28],
            "roe_5y": [18, 19, 20, 21, 22],
            "has_data": True,
        },
        "2308": {
            "roe_avg": 18.5,
            "roa_avg": 10.2,
            "gross_margin_avg": 35.0,
            "debt_ratio": 35.0,
            "eps_ttm": 12.5,
            "eps_trend": "stable",
            "roe_trend": "stable",
            "revenue_trend": "up",
            "free_cash_flow": 30000.0,
            "current_ratio": 1.8,
            "per": 16.0,
            "pbr": 2.8,
            "eps_5y": [10, 11, 12, 12, 13],
            "roe_5y": [17, 18, 18, 19, 19],
            "has_data": True,
        },
        "2317": {
            "roe_avg": 10.2,
            "roa_avg": 5.5,
            "gross_margin_avg": 6.5,
            "debt_ratio": 55.0,
            "eps_ttm": 8.2,
            "eps_trend": "stable",
            "roe_trend": "down",
            "revenue_trend": "stable",
            "free_cash_flow": 15000.0,
            "current_ratio": 1.2,
            "per": 10.0,
            "pbr": 1.0,
            "eps_5y": [8, 9, 8, 8, 8],
            "roe_5y": [12, 11, 10, 10, 10],
            "has_data": True,
        },
        "2382": {
            "roe_avg": 20.5,
            "roa_avg": 11.0,
            "gross_margin_avg": 12.0,
            "debt_ratio": 42.0,
            "eps_ttm": 15.2,
            "eps_trend": "up",
            "roe_trend": "up",
            "revenue_trend": "up",
            "free_cash_flow": 25000.0,
            "current_ratio": 2.0,
            "per": 14.0,
            "pbr": 2.9,
            "eps_5y": [10, 11, 12, 14, 15],
            "roe_5y": [17, 18, 19, 20, 21],
            "has_data": True,
        },
    }
    return stocks_data


def _sample_institutional(trade_date: date, stock_ids):
    """Dry-run 時產生範例法人資料。"""
    import numpy as np
    import pandas as pd

    records = []
    dates = pd.bdate_range(end=trade_date, periods=20)
    for sid in stock_ids:
        for d in dates:
            records.append(
                {
                    "stock_id": sid,
                    "date": d.date(),
                    "foreign_net": int(np.random.normal(500, 1000)),
                    "trust_net": int(np.random.normal(100, 300)),
                    "dealer_net": int(np.random.normal(0, 200)),
                    "total_net": 0,
                }
            )
    df = pd.DataFrame(records)
    df["total_net"] = df["foreign_net"] + df["trust_net"] + df["dealer_net"]
    return df


from src.engines.decision import DECISION_CENTER_VERSION as _DC_VER  # noqa: E402


def _dc_code(rec) -> str | None:
    """Return the final Decision Center code for a rec (may differ from trade_signal)."""
    try:
        from src.engines.decision import decision_label as _dl

        return _dl(
            {
                "trade_signal": rec.trade_signal,
                "setup_type": rec.setup_type,
                "ma20_gap": rec.ma20_gap or 0.0,
            }
        ).get("code")
    except Exception:
        return rec.trade_signal


def _compute_rr(close, stop_price, target1) -> float | None:
    """Gross R/R = (target1 - close) / (close - stop_price).

    Delegates to the shared src.services.rr_calculator.compute_rr so Decision
    Center, Live Entry, and Backtest all use one definition (B M1-M10).
    """
    from src.services.rr_calculator import compute_rr_gross

    return compute_rr_gross(close, stop_price, target1)


def _dq_json(dq_map, stock_id) -> str | None:
    """Serialize StockDataQuality to JSON string for DB storage."""
    import json as _json

    dq = (dq_map or {}).get(stock_id)
    return _json.dumps(dq.to_dict()) if dq is not None else None


def _save_recommendations(
    session,
    trade_date,
    top_recs,
    all_candidates,
    ai_reports,
    market_sentiment,
    opp_recs=None,
    watch_recs=None,
    source_price_date=None,
    data_quality_map=None,
    market_regime=None,
):
    """將推薦、分析結果、Decision Journal 持久化至資料庫。"""
    import json

    try:
        from src.database import (
            MODEL_VERSION,
            AnalysisResult,
            DecisionJournal,
            Recommendation,
            ResearchStatus,
        )

        # ── 儲存所有股票的分析結果 ─────────────────────────────
        for rec in all_candidates:
            # 更新或新增 AnalysisResult
            existing = (
                session.query(AnalysisResult)
                .filter_by(stock_id=rec.stock_id, date=trade_date)
                .first()
            )
            if not existing:
                ar = AnalysisResult(
                    stock_id=rec.stock_id,
                    date=trade_date,
                    quality_score=rec.quality_score,
                    quality_grade=rec.quality_grade,
                    timing_score=rec.timing_score,
                    behavior_score=rec.behavior_score,
                    intelligence_score=rec.intelligence_score,
                    risk_score=rec.risk_score,
                    total_score=rec.total_score,
                    confidence=rec.confidence,
                    rec_level=rec.rec_level,
                    score_change_5d=rec.score_change_5d,
                    score_change_10d=rec.score_change_10d,
                    timing_change_5d=rec.timing_change_5d,
                    behavior_change_5d=rec.behavior_change_5d,
                    # V2 新增
                    price_trend_score=rec.price_trend_score,
                    setup_type=rec.setup_type,
                    ma20_gap=rec.ma20_gap,
                    volume_ratio=rec.vol_ratio,
                    trade_signal=rec.trade_signal,
                )
                session.add(ar)
            else:
                existing.quality_score = rec.quality_score
                existing.quality_grade = rec.quality_grade
                existing.timing_score = rec.timing_score
                existing.behavior_score = rec.behavior_score
                existing.intelligence_score = rec.intelligence_score
                existing.risk_score = rec.risk_score
                existing.total_score = rec.total_score
                existing.confidence = rec.confidence
                existing.rec_level = rec.rec_level
                existing.score_change_5d = rec.score_change_5d
                existing.score_change_10d = rec.score_change_10d
                existing.timing_change_5d = rec.timing_change_5d
                existing.behavior_change_5d = rec.behavior_change_5d
                existing.price_trend_score = rec.price_trend_score
                existing.setup_type = rec.setup_type
                existing.ma20_gap = rec.ma20_gap
                existing.volume_ratio = rec.vol_ratio
                existing.trade_signal = rec.trade_signal

        # ── 儲存推薦紀錄（今日 Top N）────────────────────────
        top_ids = {r.stock_id for r in top_recs}

        # 重跑同一天時，先把不在本次 top_recs 的舊 recommend 記錄設為 invalid
        old_recs = (
            session.query(Recommendation)
            .filter_by(date=trade_date, tier="recommend")
            .all()
        )
        for old in old_recs:
            if old.stock_id not in top_ids:
                old.is_valid = False

        for rec in top_recs:
            ai = ai_reports.get(rec.stock_id, {})
            # 避免同一天重複新增；必須限定 tier="recommend"，避免跨 tier 污染
            existing = (
                session.query(Recommendation)
                .filter_by(stock_id=rec.stock_id, date=trade_date, tier="recommend")
                .first()
            )
            if not existing:
                r = Recommendation(
                    date=trade_date,
                    stock_id=rec.stock_id,
                    stock_name=rec.name,
                    rec_level=rec.rec_level,
                    confidence=rec.confidence,
                    summary=ai.get("ai_summary", rec.summary),
                    advantages=json.dumps(rec.advantages, ensure_ascii=False),
                    risks=json.dumps(rec.risks, ensure_ascii=False),
                    watch_points=json.dumps(rec.watch_points, ensure_ascii=False),
                    ai_conclusion=ai.get("conclusion_ai", ""),
                    strategy_version=MODEL_VERSION,
                    total_score=rec.total_score,
                    timing_score=rec.timing_score,
                    behavior_score=rec.behavior_score,
                    score_change_5d=rec.score_change_5d,
                    score_change_10d=rec.score_change_10d,
                    tier="recommend",
                    price_trend_score=rec.price_trend_score,
                    setup_type=rec.setup_type,
                    ma20_gap=rec.ma20_gap,
                    trade_signal=rec.trade_signal,
                    entry_low=rec.entry_low,
                    entry_high=rec.entry_high,
                    stop_price=rec.stop_price,
                    target1=rec.target1,
                    target2=rec.target2,
                    atr=rec.atr,
                    vol_ratio=rec.vol_ratio,
                    ma60_gap=rec.ma60_gap,
                    # Decision Center snapshot (frozen at signal time)
                    decision_code=_dc_code(rec),
                    decision_label_version=_DC_VER,
                    rr_ratio=_compute_rr(rec.close, rec.stop_price, rec.target1),
                    market_regime=market_regime,
                    data_quality_json=_dq_json(data_quality_map, rec.stock_id),
                    is_valid=True,
                    source_price_date=source_price_date,
                    missing_data_factors=rec.missing_data_factors,
                )
                session.add(r)
            else:
                existing.stock_name = rec.name
                existing.rec_level = rec.rec_level
                existing.confidence = rec.confidence
                existing.summary = ai.get("ai_summary", rec.summary)
                existing.advantages = json.dumps(rec.advantages, ensure_ascii=False)
                existing.risks = json.dumps(rec.risks, ensure_ascii=False)
                existing.watch_points = json.dumps(rec.watch_points, ensure_ascii=False)
                existing.ai_conclusion = ai.get("conclusion_ai", "")
                existing.strategy_version = MODEL_VERSION
                existing.total_score = rec.total_score
                existing.timing_score = rec.timing_score
                existing.behavior_score = rec.behavior_score
                existing.score_change_5d = rec.score_change_5d
                existing.score_change_10d = rec.score_change_10d
                existing.tier = "recommend"
                existing.price_trend_score = rec.price_trend_score
                existing.setup_type = rec.setup_type
                existing.ma20_gap = rec.ma20_gap
                existing.trade_signal = rec.trade_signal
                existing.is_valid = True  # 重跑時確保 in-top-recs 的記錄不被留在 False
                existing.entry_low = rec.entry_low
                existing.entry_high = rec.entry_high
                existing.stop_price = rec.stop_price
                existing.target1 = rec.target1
                existing.target2 = rec.target2
                existing.atr = rec.atr
                existing.vol_ratio = rec.vol_ratio
                existing.missing_data_factors = rec.missing_data_factors

        # ── 儲存 Opportunity 追蹤記錄 ────────────────────────
        for rec in opp_recs or []:
            existing = (
                session.query(Recommendation)
                .filter_by(stock_id=rec.stock_id, date=trade_date, tier="opportunity")
                .first()
            )
            if not existing:
                session.add(
                    Recommendation(
                        date=trade_date,
                        stock_id=rec.stock_id,
                        stock_name=rec.name,
                        rec_level=rec.rec_level,
                        confidence=rec.confidence,
                        summary=rec.summary,
                        advantages=json.dumps(rec.advantages, ensure_ascii=False),
                        risks=json.dumps(rec.risks, ensure_ascii=False),
                        watch_points=json.dumps(rec.watch_points, ensure_ascii=False),
                        strategy_version=MODEL_VERSION,
                        total_score=rec.total_score,
                        timing_score=rec.timing_score,
                        behavior_score=rec.behavior_score,
                        score_change_5d=rec.score_change_5d,
                        score_change_10d=rec.score_change_10d,
                        timing_change_5d=rec.timing_change_5d,
                        behavior_change_5d=rec.behavior_change_5d,
                        tier="opportunity",
                        price_trend_score=rec.price_trend_score,
                        setup_type=rec.setup_type,
                        ma20_gap=rec.ma20_gap,
                        trade_signal=rec.trade_signal,
                        entry_low=rec.entry_low,
                        entry_high=rec.entry_high,
                        stop_price=rec.stop_price,
                        target1=rec.target1,
                        target2=rec.target2,
                        atr=rec.atr,
                        vol_ratio=rec.vol_ratio,
                    )
                )

        # ── 儲存 Watch List（當日相對最強的觀察標的）──────────
        for rec in watch_recs or []:
            existing = (
                session.query(Recommendation)
                .filter_by(stock_id=rec.stock_id, date=trade_date, tier="watch")
                .first()
            )
            if not existing:
                session.add(
                    Recommendation(
                        date=trade_date,
                        stock_id=rec.stock_id,
                        stock_name=rec.name,
                        rec_level=rec.rec_level,
                        confidence=rec.confidence,
                        summary=rec.summary,
                        advantages=json.dumps(rec.advantages, ensure_ascii=False),
                        risks=json.dumps(rec.risks, ensure_ascii=False),
                        watch_points=json.dumps(rec.watch_points, ensure_ascii=False),
                        strategy_version=MODEL_VERSION,
                        total_score=rec.total_score,
                        timing_score=rec.timing_score,
                        behavior_score=rec.behavior_score,
                        score_change_5d=rec.score_change_5d,
                        score_change_10d=rec.score_change_10d,
                        tier="watch",
                        price_trend_score=rec.price_trend_score,
                        setup_type=rec.setup_type,
                        ma20_gap=rec.ma20_gap,
                        trade_signal=rec.trade_signal,
                        entry_low=rec.entry_low,
                        entry_high=rec.entry_high,
                        stop_price=rec.stop_price,
                        target1=rec.target1,
                        target2=rec.target2,
                        atr=rec.atr,
                        vol_ratio=rec.vol_ratio,
                    )
                )

        # ── 更新 Decision Journal ─────────────────────────────
        market_env_desc = f"市場情緒：{market_sentiment.get('sentiment', 'Neutral')}"
        for rec in all_candidates:
            action = (
                "Recommended"
                if rec.stock_id in top_ids
                else ("WatchList" if rec.total_score >= 55 else "Rejected")
            )
            dj = DecisionJournal(
                date=trade_date,
                stock_id=rec.stock_id,
                quality_score=rec.quality_score,
                timing_score=rec.timing_score,
                behavior_score=rec.behavior_score,
                intelligence_score=rec.intelligence_score,
                risk_score=rec.risk_score,
                confidence=rec.confidence,
                rec_level=rec.rec_level,
                action=action,
                reason=rec.summary,
                market_env=market_env_desc,
                strategy_version=MODEL_VERSION,
            )
            session.add(dj)

        # ── 更新 ResearchStatus（研究生命週期）────────────────
        for rec in all_candidates:
            status = (
                "Candidate"
                if rec.stock_id in top_ids
                else ("WatchList" if rec.total_score >= 55 else "Universe")
            )
            rs = session.query(ResearchStatus).filter_by(stock_id=rec.stock_id).first()
            if rs:
                rs.status = status
                rs.status_reason = rec.summary
                rs.last_rec_date = (
                    trade_date if rec.stock_id in top_ids else rs.last_rec_date
                )
            else:
                rs = ResearchStatus(
                    stock_id=rec.stock_id,
                    status=status,
                    status_reason=rec.summary,
                    last_rec_date=trade_date if rec.stock_id in top_ids else None,
                )
                session.add(rs)

        session.commit()
        logger.info(
            f"✅ 已儲存至資料庫：{len(all_candidates)} 筆分析結果，{len(top_recs)} 筆推薦"
        )

    except Exception as e:
        logger.warning(f"資料庫儲存失敗（不影響報告生成）：{e}")
        session.rollback()


def _save_execution_log(
    session,
    trade_date,
    start_time,
    status,
    n_analyzed,
    n_qualified,
    n_recs,
    errors: str = None,
):
    """儲存執行記錄。"""
    try:
        from src.database import ExecutionLog

        log = ExecutionLog(
            date=trade_date,
            start_time=start_time,
            end_time=datetime.now(),
            status=status,
            total_stocks=n_analyzed,
            qualified_stocks=n_qualified,
            recommended_stocks=n_recs,
            errors=errors,
        )
        session.add(log)
        session.commit()
    except Exception as e:
        logger.error(f"ExecutionLog save failed (sequence/schema issue?): {e}")


def _enrich_score_changes(session, trade_date: date, candidates: list) -> None:
    """為每個 candidate 填入 5D/10D 分數變化（查歷史 AnalysisResult）。"""
    try:
        from src.database import AnalysisResult

        # 找最近 12 個有分析結果的交易日（排除今天）
        past_dates = [
            r.date
            for r in session.query(AnalysisResult.date)
            .filter(AnalysisResult.date < trade_date)
            .group_by(AnalysisResult.date)
            .order_by(AnalysisResult.date.desc())
            .limit(12)
            .all()
        ]

        date_5d = past_dates[4] if len(past_dates) >= 5 else None
        date_10d = past_dates[9] if len(past_dates) >= 10 else None

        stock_ids = [c.stock_id for c in candidates]

        def _batch_query(target_date):
            if target_date is None:
                return {}
            rows = (
                session.query(AnalysisResult)
                .filter(
                    AnalysisResult.date == target_date,
                    AnalysisResult.stock_id.in_(stock_ids),
                )
                .all()
            )
            return {r.stock_id: r for r in rows}

        hist_5d = _batch_query(date_5d)
        hist_10d = _batch_query(date_10d)

        enriched = 0
        for c in candidates:
            r5 = hist_5d.get(c.stock_id)
            if r5:
                c.score_change_5d = round(c.total_score - (r5.total_score or 0), 1)
                c.timing_change_5d = round(c.timing_score - (r5.timing_score or 0), 1)
                c.behavior_change_5d = round(
                    c.behavior_score - (r5.behavior_score or 0), 1
                )
                enriched += 1
            r10 = hist_10d.get(c.stock_id)
            if r10:
                c.score_change_10d = round(c.total_score - (r10.total_score or 0), 1)

        logger.info(
            f"[ScoreChange] 完成：{enriched}/{len(candidates)} 支有 5D 歷史可比較（5D={date_5d}, 10D={date_10d}）"
        )
    except Exception as e:
        logger.warning(f"_enrich_score_changes 失敗：{e}")


def _check_cooldown(
    session, trade_date: date, candidates: list, cooldown_days: int = 10
) -> None:
    """標記冷卻期（近 10 交易日推薦過的股票），並判斷 breakout exception。"""
    try:
        from datetime import timedelta

        from src.database import Recommendation

        # 近 20 曆日內的 Rising Opportunity 紀錄（cooldown 只限制 Rising，不限制 Core）
        since = trade_date - timedelta(days=20)
        recent_recs = (
            session.query(
                Recommendation.stock_id,
                Recommendation.date,
                Recommendation.total_score,
                Recommendation.timing_score,
                Recommendation.behavior_score,
            )
            .filter(
                Recommendation.date >= since,
                Recommendation.date < trade_date,
                Recommendation.tier == "opportunity",
            )
            .order_by(Recommendation.date.desc())
            .all()
        )

        # 每支股票最近一次推薦
        last_rec: dict = {}
        for r in recent_recs:
            if r.stock_id not in last_rec:
                last_rec[r.stock_id] = r

        # 找到各交易日，計算「幾個交易日前」
        all_rec_dates = sorted(set(r.date for r in recent_recs), reverse=True)

        def _trading_days_ago(d: date) -> int:
            return sum(1 for x in all_rec_dates if x >= d) if d else 999

        for c in candidates:
            lr = last_rec.get(c.stock_id)
            if lr is None:
                c.days_since_rec = None
                c.on_cooldown = False
                continue

            days_ago = _trading_days_ago(lr.date)
            c.days_since_rec = days_ago

            if days_ago > cooldown_days:
                c.on_cooldown = False
                continue

            c.on_cooldown = True

            # Breakout exception（任一條件滿足則解除冷卻）
            score_jump = (c.total_score - (lr.total_score or 0)) >= 5
            tech_jump = (c.timing_score - (lr.timing_score or 0)) >= 10
            chip_jump = (c.behavior_score - (lr.behavior_score or 0)) >= 10
            if score_jump or tech_jump or chip_jump:
                c.cooldown_override = True
                logger.debug(
                    f"[Cooldown] {c.stock_id} breakout exception: "
                    f"score+{c.total_score - lr.total_score:.1f} "
                    f"tech+{c.timing_score - lr.timing_score:.1f} "
                    f"chip+{c.behavior_score - lr.behavior_score:.1f}"
                )

        n_cd = sum(1 for c in candidates if c.on_cooldown and not c.cooldown_override)
        n_ex = sum(1 for c in candidates if c.cooldown_override)
        logger.info(f"[Cooldown] 冷卻中：{n_cd} 支，breakout exception：{n_ex} 支")
    except Exception as e:
        logger.warning(f"_check_cooldown 失敗：{e}")


def _save_pipeline_funnel(
    session,
    trade_date,
    universe: int,
    with_price: int,
    hf_pass: int,
    candidates: list,
    recommended: int,
    fail_reasons: list,
):
    """儲存每日 pipeline 漏斗統計。"""
    try:
        from collections import Counter

        from src.database import PipelineFunnel

        scored_55 = sum(1 for r in candidates if r.total_score >= 55)
        scored_65 = sum(1 for r in candidates if r.total_score >= 65)

        top3 = Counter(fail_reasons).most_common(3)
        reasons = [(r, c) for r, c in top3]
        while len(reasons) < 3:
            reasons.append(("", 0))

        existing = session.query(PipelineFunnel).filter_by(date=trade_date).first()
        if existing:
            session.delete(existing)
            session.flush()

        funnel = PipelineFunnel(
            date=trade_date,
            universe=universe,
            with_price=with_price,
            hard_filter_pass=hf_pass,
            deep_analyzed=len(candidates),
            scored_55plus=scored_55,
            scored_65plus=scored_65,
            recommended=recommended,
            fail_top1_reason=reasons[0][0],
            fail_top1_count=reasons[0][1],
            fail_top2_reason=reasons[1][0],
            fail_top2_count=reasons[1][1],
            fail_top3_reason=reasons[2][0],
            fail_top3_count=reasons[2][1],
        )
        session.add(funnel)
        session.commit()
        logger.info(
            f"[Pipeline] 漏斗：{universe}→{with_price}→{hf_pass}→{scored_55}(≥55)→{scored_65}(≥65)→{recommended}(推薦)"
        )
    except Exception as e:
        logger.debug(f"PipelineFunnel save failed: {e}")


def _get_earnings_risk_events(trade_date: date) -> list:
    """
    判斷當前日期是否接近台灣上市公司財報公告截止日。
    台灣財報公告期限：
      Q1 (1-3月) → 5/15；Q2 (4-6月) → 8/14；Q3 (7-9月) → 11/14；年報 → 3/31
    若距截止日 <= 10 個交易日（約 14 日曆天），發出財報季節風險警示。
    """

    year = trade_date.year
    deadlines = [
        (date(year, 3, 31), "年報公告截止"),
        (date(year, 5, 15), "Q1 財報公告截止"),
        (date(year, 8, 14), "Q2 財報公告截止"),
        (date(year, 11, 14), "Q3 財報公告截止"),
        (date(year + 1, 3, 31), "年報公告截止"),  # 跨年
    ]
    events = []
    for deadline, label in deadlines:
        days_to = (deadline - trade_date).days
        if 0 <= days_to <= 14:
            events.append(
                f"財報季節風險：距 {label}（{deadline}）還有 {days_to} 天，短期波動可能增加"
            )
    return events


# ── CLI ───────────────────────────────────────────────────────


def parse_args():
    parser = argparse.ArgumentParser(
        description="AI Taiwan Equity Research Platform v6.0"
    )
    parser.add_argument(
        "--date", type=str, default=None, help="指定交易日 YYYY-MM-DD（預設：今天）"
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="使用範例資料，不打外部 API"
    )
    parser.add_argument("--schedule", action="store_true", help="啟動每日自動排程")
    parser.add_argument("--force", action="store_true", help="即使非交易日也強制執行")
    parser.add_argument("--init-db", action="store_true", help="初始化資料庫")
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()

    if args.init_db:
        from src.database import init_db

        init_db()
        logger.info("資料庫初始化完成。")
        sys.exit(0)

    if args.schedule:
        from src.scheduler import start_scheduler

        start_scheduler()
        sys.exit(0)

    trade_date = date.today()
    if args.date:
        try:
            trade_date = date.fromisoformat(args.date)
        except ValueError:
            logger.error(f"日期格式錯誤：{args.date}，請使用 YYYY-MM-DD 格式。")
            sys.exit(1)

    from src.core.trading_calendar import MarketStatus as _MktStatus
    from src.core.trading_calendar import is_trading_day as _is_trading_day
    from src.core.trading_calendar import market_status as _mkt_status

    if not args.dry_run and not args.force and not _is_trading_day(trade_date):
        status = _mkt_status(trade_date)
        if status == _MktStatus.HOLIDAY:
            logger.info(f"{trade_date} 為台股國定假日休市。使用 --force 可強制執行。")
        elif status == _MktStatus.WEEKEND:
            logger.info(f"{trade_date} 為週末休市。使用 --force 可強制執行。")
        elif status == _MktStatus.CALENDAR_UNKNOWN:
            logger.warning(
                f"{trade_date} 年份不在交易日曆涵蓋範圍，無法確認是否為交易日（fail-closed）。"
                f"更新 src/core/trading_calendar.py 的 _TWSE_HOLIDAYS 後重試，或使用 --force 強制執行。"
            )
        else:
            logger.info(
                f"{trade_date} 非台股交易日（{status}）。使用 --force 可強制執行。"
            )
        sys.exit(0)

    run_pipeline(trade_date=trade_date, dry_run=args.dry_run)

    # 分析完成後自動同步至 Neon（讓手機版 Dashboard 即時更新）
    # 若 DATABASE_URL 已指向 Neon（config.py 透過 load_dotenv 載入 USE_NEON=true），
    # 則分析資料已在 run_pipeline() 內直接寫入 Neon，Step 11 重複同步為純額外開銷，
    # 且會導致整體 pipeline 超出 cron 600s 限制（Step 11 本身約需 2 分鐘）。
    # 只有在 DATABASE_URL 為 SQLite 時才需要同步。
    if not args.dry_run:
        from config import DATABASE_URL as _db_url

        if _db_url.startswith("postgresql"):
            logger.info(
                "[Step 11] DATABASE_URL 已為 Neon（USE_NEON=true）"
                "— 分析資料已直接寫入 Neon，略過額外同步步驟"
            )
        else:
            neon_url = os.environ.get("NEON_URL", "")
            if not neon_url:
                env_file = Path(__file__).parent / ".env"
                if env_file.exists():
                    for line in env_file.read_text().splitlines():
                        if line.startswith("NEON_URL="):
                            neon_url = line.split("=", 1)[1].strip()
                            break
            if neon_url:
                sync_script = Path(__file__).parent / "scripts" / "sync_to_neon.py"
                try:
                    import subprocess

                    logger.info("[Step 11] 同步至 Neon（SQLite→Neon 模式）...")
                    r = subprocess.run(
                        [
                            sys.executable,
                            str(sync_script),
                            "--db-url",
                            neon_url,
                            "--days",
                            "1",
                            "--skip-prices",
                        ],
                        capture_output=True,
                        text=True,
                        timeout=300,
                        cwd=str(Path(__file__).parent),
                    )
                    if r.returncode == 0:
                        logger.info("[Step 11] Neon 同步完成")
                    else:
                        logger.warning(
                            f"[Step 11] Neon 同步失敗：{(r.stderr or r.stdout)[-200:]}"
                        )
                except Exception as e:
                    logger.warning(f"[Step 11] Neon 同步例外：{e}")
