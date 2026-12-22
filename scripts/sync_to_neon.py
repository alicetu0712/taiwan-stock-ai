"""
scripts/sync_to_neon.py — 將本機分析結果同步至 Neon PostgreSQL

用途：
  本機跑完 python3 main.py 後，執行此腳本把結果推到雲端，
  手機版 dashboard 就能看到最新資料。

使用方式：
  python3 scripts/sync_to_neon.py --db-url "postgresql://..."

  或先在環境變數設好 NEON_URL：
  export NEON_URL="postgresql://..."
  python3 scripts/sync_to_neon.py

同步的資料表：
  - analysis_results   （每日分析評分）
  - recommendations    （推薦股票）
  - daily_reports      （AI 報告全文）
  - execution_logs     （執行紀錄）

不同步（資料量太大，手機版不需要）：
  - daily_prices
  - institutional_data
"""

import argparse
import logging
import os
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("sync_to_neon")


def get_local_engine():
    from sqlalchemy import create_engine

    from config import DB_PATH

    engine = create_engine(f"sqlite:///{DB_PATH}")
    return engine


def get_neon_engine(neon_url: str):
    from sqlalchemy import create_engine

    url = neon_url.replace("postgres://", "postgresql://", 1)
    engine = create_engine(url, pool_pre_ping=True, connect_args={"sslmode": "require"})
    return engine


def sync_table(local_session, neon_session, Model, key_fields: list, days: int = 90):
    """把本機 Model 的近 N 天資料同步到 Neon（upsert by key fields）。"""
    from sqlalchemy import inspect

    since = date.today() - timedelta(days=days)
    rows = local_session.query(Model).filter(Model.date >= since).all()
    if not rows:
        logger.info(f"  {Model.__tablename__}: 本機無近 {days} 天資料，略過")
        return 0

    mapper = inspect(Model)
    all_cols = [col.key for col in mapper.columns]

    inserted = updated = 0
    for row in rows:
        key = {f: getattr(row, f) for f in key_fields}
        existing = neon_session.query(Model).filter_by(**key).first()
        if existing:
            for col in all_cols:
                if col not in key_fields and col != "id":
                    setattr(existing, col, getattr(row, col))
            updated += 1
        else:
            # Exclude 'id' — let Neon's sequence assign the key.
            # key_fields (stock_id+date etc.) handle dedup on subsequent syncs.
            # _reset_pg_sequences() called after all syncs prevents UniqueViolation.
            kwargs = {col: getattr(row, col) for col in all_cols if col != "id"}
            neon_session.add(Model(**kwargs))
            inserted += 1

    neon_session.commit()
    logger.info(f"  {Model.__tablename__}: 新增 {inserted}，更新 {updated}")
    return inserted + updated


def _reset_pg_sequences(engine) -> None:
    """Advance PG sequences past MAX(id) for all synced tables.

    Prevents UniqueViolation when the next auto-increment INSERT follows
    a sync that inserted rows with explicit IDs.

    Raises RuntimeError if any existing table's sequence cannot be reset —
    leaving a broken sequence is worse than failing loudly.
    Tables that do not yet exist are skipped silently (fresh DB scenario).
    """
    from sqlalchemy import text

    seq_map = [
        ("analysis_results", "analysis_results_id_seq"),
        ("recommendations", "recommendations_id_seq"),
        ("forward_signals", "forward_signals_id_seq"),
        ("position_monitor", "position_monitor_id_seq"),
        ("execution_logs", "execution_logs_id_seq"),
        ("forward_outcome_evaluations", "forward_outcome_evaluations_id_seq"),
        ("user_trades", "user_trades_id_seq"),
        ("daily_reports", "daily_reports_id_seq"),
        ("v2_shadow_signals", "v2_shadow_signals_id_seq"),
        ("institutional_data", "institutional_data_id_seq"),
        ("monthly_revenue", "monthly_revenue_id_seq"),
        ("financial_quarters", "financial_quarters_id_seq"),
        ("margin_trading", "margin_trading_id_seq"),
    ]
    failures: list[str] = []
    with engine.connect() as conn:
        # Collect existing tables in one query rather than per-table try/except.
        existing_tables: set[str] = {
            row[0]
            for row in conn.execute(
                text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
            ).fetchall()
        }
        for table, seq in seq_map:
            if table not in existing_tables:
                logger.debug(f"  sequence reset skipped: {table} not yet created")
                continue
            try:
                max_id = conn.execute(
                    text(f"SELECT COALESCE(MAX(id), 0) FROM {table}")
                ).scalar()
                conn.execute(
                    text("SELECT setval(:seq, GREATEST(:max_id, 1), true)"),
                    {"seq": seq, "max_id": max_id},
                )
                conn.commit()
                logger.debug(f"  sequence {seq}: advanced to {max_id}")
            except Exception as exc:
                failures.append(f"{seq}: {exc}")

    if failures:
        raise RuntimeError(
            "Sequence reset FAILED for the following sequences — "
            "next pipeline INSERT may hit UniqueViolation:\n  " + "\n  ".join(failures)
        )


def _sync_v2_shadow_signals(
    local_s, neon_s, local_engine, neon_engine, days: int
) -> int:
    """Sync v2_shadow_signals from local SQLite to Neon.

    Silently skips if the local table was never created (run migrate_entry_timing_v2.py
    to create it).  Also skips if Neon table is absent.
    Dedup key: (trade_date, stock_id, research_version) — the 3-col unique constraint.
    Returns count of inserted + updated rows.
    """
    from sqlalchemy import inspect as _insp_v2
    from sqlalchemy import text as _text_v2

    from src.research.models import V2ShadowSignal

    if "v2_shadow_signals" not in set(_insp_v2(local_engine).get_table_names()):
        logger.info("  v2_shadow_signals: 本機無此表，略過")
        return 0

    since_v2 = date.today() - timedelta(days=days)
    v2_rows = (
        local_s.query(V2ShadowSignal)
        .filter(V2ShadowSignal.trade_date >= since_v2)
        .all()
    )
    if not v2_rows:
        logger.info(f"  v2_shadow_signals: 本機無近 {days} 天資料，略過")
        return 0

    if "v2_shadow_signals" not in set(_insp_v2(neon_engine).get_table_names()):
        logger.warning(
            "  v2_shadow_signals: Neon 無此表，略過"
            "（需先執行 migrate_entry_timing_v2.py）"
        )
        return 0

    v2_cols = [c.key for c in _insp_v2(V2ShadowSignal).columns]
    # Normalize keys to str: SQLite raw SQL returns date strings; PostgreSQL returns date objects.
    # Using str() makes the dedup comparison dialect-agnostic.
    existing_v2_keys = {
        (str(r[0]), str(r[1]), str(r[2]))
        for r in neon_s.execute(
            _text_v2(
                "SELECT trade_date, stock_id, research_version "
                "FROM v2_shadow_signals WHERE trade_date >= :since"
            ),
            {"since": since_v2},
        ).fetchall()
    }
    v2_ins = v2_upd = 0
    for row in v2_rows:
        key = (str(row.trade_date), str(row.stock_id), str(row.research_version))
        if key in existing_v2_keys:
            update_pairs = ", ".join(
                f"{col} = :{col}"
                for col in v2_cols
                if col not in ("id", "trade_date", "stock_id", "research_version")
            )
            neon_s.execute(
                _text_v2(
                    f"UPDATE v2_shadow_signals SET {update_pairs} "
                    "WHERE trade_date = :trade_date "
                    "AND stock_id = :stock_id "
                    "AND research_version = :research_version"
                ),
                {col: getattr(row, col) for col in v2_cols},
            )
            v2_upd += 1
        else:
            kwargs = {col: getattr(row, col) for col in v2_cols if col != "id"}
            neon_s.add(V2ShadowSignal(**kwargs))
            v2_ins += 1
    neon_s.commit()
    logger.info(f"  v2_shadow_signals: 新增 {v2_ins}，更新 {v2_upd}")
    return v2_ins + v2_upd


def main():
    parser = argparse.ArgumentParser(description="同步本機分析結果到 Neon")
    parser.add_argument(
        "--db-url",
        type=str,
        default=None,
        help="Neon 連線字串（預設讀 NEON_URL 環境變數）",
    )
    parser.add_argument(
        "--days", type=int, default=90, help="同步幾天內的資料（預設 90 天）"
    )
    parser.add_argument(
        "--skip-prices",
        action="store_true",
        help="跳過 daily_prices 同步（每日自動同步用，加快速度）",
    )
    parser.add_argument(
        "--all-prices",
        action="store_true",
        help="同步所有股票的 daily_prices（不限推薦股票；用於補齊歷史 gap）",
    )
    parser.add_argument(
        "--prices-only",
        action="store_true",
        help="僅同步 daily_prices（INSERT-only）；跳過所有其他資料表及 sequence reset",
    )
    args = parser.parse_args()

    neon_url = args.db_url or os.environ.get("NEON_URL", "")
    if not neon_url:
        logger.error(
            "請提供 Neon 連線字串：\n"
            '  python3 scripts/sync_to_neon.py --db-url "postgresql://..."\n'
            "  或設定環境變數 NEON_URL"
        )
        sys.exit(1)

    logger.info("=" * 60)
    logger.info("本機 SQLite → Neon PostgreSQL 同步")
    logger.info(f"同步範圍：近 {args.days} 天")
    logger.info("=" * 60)

    # 建立連線
    try:
        local_engine = get_local_engine()
        logger.info("✓ 本機 SQLite 連線成功")
    except Exception as e:
        logger.error(f"本機 DB 連線失敗：{e}")
        sys.exit(1)

    try:
        neon_engine = get_neon_engine(neon_url)
        with neon_engine.connect() as conn:
            conn.execute(__import__("sqlalchemy").text("SELECT 1"))
        logger.info("✓ Neon 連線成功")
    except Exception as e:
        logger.error(f"Neon 連線失敗：{e}")
        logger.error("請確認連線字串正確，且 Neon 專案仍在運作")
        sys.exit(1)

    # 在 Neon 建立所有資料表並執行 migration（若尚未建立或欠缺欄位）
    # allow_ddl=True: sync_to_neon 是有意為之的 DDL 工具，允許建立全部資料表。
    # --prices-only 模式：跳過 DDL，daily_prices 表已存在，無需建立。
    if not args.prices_only:
        from src.database import init_db

        init_db(neon_engine, allow_ddl=True)
        logger.info("✓ Neon 資料表及 schema migration 確認完成")

    from sqlalchemy.orm import sessionmaker

    LocalSession = sessionmaker(bind=local_engine)
    NeonSession = sessionmaker(bind=neon_engine)
    local_s = LocalSession()
    neon_s = NeonSession()

    from src.database import (
        AnalysisResult,
        DailyPrice,
        DailyReport,
        ExecutionLog,
        ForwardSignal,
        InstitutionalData,
        PositionMonitor,
        Recommendation,
        ResearchStatus,
        Stock,
        UserTrade,
    )

    total = 0
    logger.info("\n同步中...")

    try:
        # stocks 表（不限日期）
        if not args.prices_only:
            # 用 raw SQL 查現有 stock_id 集合，避免 Neon stocks 表有本機 ORM 未定義的欄位
            # (已知 Neon 有 ks_updated_at 欄位，本機 ORM 無此欄 → ORM query 會觸發 NoSuchColumnError)
            from sqlalchemy import text as _text

            existing_sids = {
                row[0]
                for row in neon_s.execute(_text("SELECT stock_id FROM stocks")).fetchall()
            }
            stocks = local_s.query(Stock).all()
            s_ins = 0
            for row in stocks:
                if row.stock_id not in existing_sids:
                    neon_s.add(
                        Stock(
                            stock_id=row.stock_id,
                            name=row.name,
                            market=row.market,
                            industry=row.industry,
                        )
                    )
                    s_ins += 1
            neon_s.commit()
            logger.info(f"  stocks: 新增 {s_ins}")

        # 有日期的資料表
        if not args.prices_only:
            total += sync_table(
                local_s,
                neon_s,
                AnalysisResult,
                key_fields=["stock_id", "date"],
                days=args.days,
            )
            total += sync_table(
                local_s,
                neon_s,
                Recommendation,
                key_fields=["stock_id", "date"],
                days=args.days,
            )
            total += sync_table(
                local_s, neon_s, DailyReport, key_fields=["date"], days=args.days
            )
            total += sync_table(
                local_s, neon_s, ExecutionLog, key_fields=["date"], days=args.days
            )
            total += sync_table(
                local_s,
                neon_s,
                InstitutionalData,
                key_fields=["stock_id", "date"],
                days=args.days,
            )

        # position_monitor（全量同步：持倉狀態隨時更新，不限日期）
        if not args.prices_only:
            # 用 raw SQL 取得 Neon 現有 id set，避免 ORM SELECT 觸發 schema 欄位不符
            from sqlalchemy import inspect as _inspect
            from sqlalchemy import text as _text_pm

            existing_pm_ids = {
                row[0]
                for row in neon_s.execute(
                    _text_pm("SELECT id FROM position_monitor")
                ).fetchall()
            }
            pm_rows = local_s.query(PositionMonitor).all()
            pm_ins = pm_upd = 0
            pm_cols = [c.key for c in _inspect(PositionMonitor).columns]
            for row in pm_rows:
                if row.id in existing_pm_ids:
                    # UPDATE: 用 raw SQL 避開 Neon schema 欄位不符的 ORM SELECT
                    update_pairs = ", ".join(
                        f"{col} = :{col}" for col in pm_cols if col != "id"
                    )
                    neon_s.execute(
                        _text_pm(
                            f"UPDATE position_monitor SET {update_pairs} WHERE id = :id"
                        ),
                        {col: getattr(row, col) for col in pm_cols},
                    )
                    pm_upd += 1
                else:
                    # Keep explicit id: dedup uses 'row.id in existing_pm_ids' as match key.
                    # _reset_pg_sequences() fixes sequence drift after sync completes.
                    kwargs = {col: getattr(row, col) for col in pm_cols}
                    neon_s.add(PositionMonitor(**kwargs))
                    pm_ins += 1
            neon_s.commit()
            logger.info(f"  position_monitor: 新增 {pm_ins}，更新 {pm_upd}")
            total += pm_ins + pm_upd

        # forward_signals（官方 v8.0 生產信號；使用 trade_date 欄）
        if not args.prices_only:
            # Dedup by (trade_date, stock_id) — the operative unique constraint in SQLite.
            # Outcome fields (fwd_return_*, alpha_*, stop_triggered_day, etc.) are updated
            # on each sync as they mature; feature fields are immutable so updates are no-ops.
            from sqlalchemy import inspect as _insp_fs
            from sqlalchemy import text as _text_fs

            since_fs = date.today() - timedelta(days=args.days)
            fs_rows = (
                local_s.query(ForwardSignal)
                .filter(ForwardSignal.trade_date >= since_fs)
                .all()
            )
            if fs_rows:
                fs_cols = [c.key for c in _insp_fs(ForwardSignal).columns]
                existing_fs_keys = {
                    (r[0], r[1])
                    for r in neon_s.execute(
                        _text_fs(
                            "SELECT trade_date, stock_id FROM forward_signals "
                            "WHERE trade_date >= :since"
                        ),
                        {"since": since_fs},
                    ).fetchall()
                }
                fs_ins = fs_upd = 0
                for row in fs_rows:
                    key = (row.trade_date, row.stock_id)
                    if key in existing_fs_keys:
                        update_pairs = ", ".join(
                            f"{col} = :{col}"
                            for col in fs_cols
                            if col not in ("id", "trade_date", "stock_id")
                        )
                        neon_s.execute(
                            _text_fs(
                                f"UPDATE forward_signals SET {update_pairs} "
                                "WHERE trade_date = :trade_date AND stock_id = :stock_id"
                            ),
                            {col: getattr(row, col) for col in fs_cols},
                        )
                        fs_upd += 1
                    else:
                        kwargs = {col: getattr(row, col) for col in fs_cols if col != "id"}
                        neon_s.add(ForwardSignal(**kwargs))
                        fs_ins += 1
                neon_s.commit()
                logger.info(f"  forward_signals: 新增 {fs_ins}，更新 {fs_upd}")
                total += fs_ins + fs_upd
            else:
                logger.info(f"  forward_signals: 本機無近 {args.days} 天資料，略過")

        # v2_shadow_signals（研究用 Shadow 信號；本機表不存在時自動略過）
        if not args.prices_only:
            total += _sync_v2_shadow_signals(
                local_s, neon_s, local_engine, neon_engine, args.days
            )

        # DailyPrice
        # --skip-prices: 略過（每日 Cron 用）
        # --all-prices:  同步近 N 天所有股票（補齊歷史 gap 用）
        # 預設:          僅同步推薦股票（原有行為）
        if args.skip_prices:
            logger.info("  daily_prices: 已跳過（--skip-prices）")
        else:
            from sqlalchemy import inspect as _inspect2

            dp_cols = [c.key for c in _inspect2(DailyPrice).columns]
            since_dp = date.today() - timedelta(days=args.days)
            if args.all_prices:
                dp_rows = (
                    local_s.query(DailyPrice).filter(DailyPrice.date >= since_dp).all()
                )
                label = "全市場"
            else:
                rec_stock_ids = {
                    r.stock_id for r in local_s.query(Recommendation).all()
                }
                if not rec_stock_ids:
                    logger.info("  daily_prices: 本機無推薦記錄，略過")
                    dp_rows = []
                    label = "推薦股票（無資料）"
                else:
                    dp_rows = (
                        local_s.query(DailyPrice)
                        .filter(DailyPrice.stock_id.in_(rec_stock_ids))
                        .all()
                    )
                    label = "推薦股票"
            if dp_rows:
                # 先取得 Neon 已有的 (stock_id, date) set，避免逐行 SELECT
                from sqlalchemy import text as _text2

                existing_keys = {
                    (r[0], r[1])
                    for r in neon_s.execute(
                        _text2(
                            "SELECT stock_id, date FROM daily_prices "
                            "WHERE date >= :since"
                        ),
                        {"since": since_dp},
                    ).fetchall()
                }
                dp_ins = dp_upd = 0
                for row in dp_rows:
                    key = (row.stock_id, row.date)
                    if key in existing_keys:
                        dp_upd += 1  # skip update for price history (immutable)
                    else:
                        kwargs = {
                            col: getattr(row, col) for col in dp_cols if col != "id"
                        }
                        neon_s.add(DailyPrice(**kwargs))
                        dp_ins += 1
                        if dp_ins % 5000 == 0:
                            neon_s.commit()
                            logger.info(f"  daily_prices: 已寫入 {dp_ins} 筆...")
                neon_s.commit()
                logger.info(
                    f"  daily_prices ({label}): 新增 {dp_ins}，略過已有 {dp_upd}"
                )
                total += dp_ins

        # UserTrade, monthly_revenue, financial_quarters, margin_trading, research_status
        if not args.prices_only:
            from sqlalchemy import inspect as _insp_ut

            ut_cols = [c.key for c in _insp_ut(UserTrade).columns]
            ut_rows = local_s.query(UserTrade).all()
            ut_ins = ut_upd = 0
            for row in ut_rows:
                existing = neon_s.query(UserTrade).filter_by(id=row.id).first()
                if existing:
                    for col in ut_cols:
                        if col != "id":
                            setattr(existing, col, getattr(row, col))
                    ut_upd += 1
                else:
                    neon_s.add(UserTrade(**{col: getattr(row, col) for col in ut_cols}))
                    ut_ins += 1
            neon_s.commit()
            logger.info(f"  user_trades: 新增 {ut_ins}，更新 {ut_upd}")
            total += ut_ins + ut_upd

            from src.database import FinancialQuarter, MarginTrading, MonthlyRevenue

            # monthly_revenue（近 2 年；無 date 欄，用 year 篩選）
            mr_cutoff = date.today().year - 2
            mr_rows = (
                local_s.query(MonthlyRevenue)
                .filter(MonthlyRevenue.year >= mr_cutoff)
                .all()
            )
            mr_ins = mr_upd = 0
            for row in mr_rows:
                existing = (
                    neon_s.query(MonthlyRevenue)
                    .filter_by(stock_id=row.stock_id, year=row.year, month=row.month)
                    .first()
                )
                if existing:
                    existing.revenue = row.revenue
                    existing.yoy_growth = row.yoy_growth
                    mr_upd += 1
                else:
                    neon_s.add(
                        MonthlyRevenue(
                            stock_id=row.stock_id,
                            year=row.year,
                            month=row.month,
                            revenue=row.revenue,
                            yoy_growth=row.yoy_growth,
                        )
                    )
                    mr_ins += 1
            neon_s.commit()
            logger.info(f"  monthly_revenue: 新增 {mr_ins}，更新 {mr_upd}")
            total += mr_ins + mr_upd

            # financial_quarters quarterly（quarter!=0；近 3 年）
            fq_cutoff = date.today().year - 3
            fq_rows = (
                local_s.query(FinancialQuarter)
                .filter(
                    FinancialQuarter.quarter != 0,
                    FinancialQuarter.year >= fq_cutoff,
                )
                .all()
            )
            fq_ins = fq_upd = 0
            for row in fq_rows:
                existing = (
                    neon_s.query(FinancialQuarter)
                    .filter_by(
                        stock_id=row.stock_id, year=row.year, quarter=row.quarter
                    )
                    .first()
                )
                if existing:
                    for attr in ("eps", "gross_margin", "op_margin", "net_margin"):
                        if getattr(row, attr) is not None:
                            setattr(existing, attr, getattr(row, attr))
                    fq_upd += 1
                else:
                    neon_s.add(
                        FinancialQuarter(
                            stock_id=row.stock_id,
                            year=row.year,
                            quarter=row.quarter,
                            eps=row.eps,
                            gross_margin=row.gross_margin,
                            op_margin=row.op_margin,
                            net_margin=row.net_margin,
                        )
                    )
                    fq_ins += 1
            neon_s.commit()
            logger.info(f"  financial_quarters (quarterly): 新增 {fq_ins}，更新 {fq_upd}")
            total += fq_ins + fq_upd

            # margin_trading（近 90 天；有 date 欄）
            total += sync_table(
                local_s,
                neon_s,
                MarginTrading,
                key_fields=["stock_id", "date"],
                days=90,
            )
            # ResearchStatus（無日期欄位，全量同步）
            rs_rows = local_s.query(ResearchStatus).all()
            rs_upd = 0
            for row in rs_rows:
                existing = (
                    neon_s.query(ResearchStatus).filter_by(stock_id=row.stock_id).first()
                )
                if existing:
                    existing.status = row.status
                    existing.status_reason = row.status_reason
                    existing.last_rec_date = row.last_rec_date
                else:
                    neon_s.add(
                        ResearchStatus(
                            stock_id=row.stock_id,
                            status=row.status,
                            status_reason=row.status_reason,
                            last_rec_date=row.last_rec_date,
                        )
                    )
                rs_upd += 1
            neon_s.commit()
            logger.info(f"  research_status: 同步 {rs_upd} 筆")

    except Exception as e:
        logger.error(f"同步失敗：{e}")
        neon_s.rollback()
        sys.exit(1)
    finally:
        local_s.close()
        neon_s.close()

    # Reset PG sequences so the next auto-increment INSERT doesn't conflict
    # with rows that were inserted with explicit IDs during this sync.
    # --prices-only: skip — daily_prices uses Neon-assigned id (no explicit id passed),
    # so no sequence drift is introduced and no reset is needed.
    if not args.prices_only and neon_engine.dialect.name == "postgresql":
        try:
            _reset_pg_sequences(neon_engine)
            logger.info("  sequences: reset complete")
        except RuntimeError as seq_err:
            logger.error(f"SYNC INCOMPLETE — sequence reset failed: {seq_err}")
            sys.exit(1)

    logger.info("=" * 60)
    logger.info(f"✅ 同步完成！共 {total} 筆資料推到 Neon")
    logger.info("重新整理手機版 dashboard 即可看到最新資料")
    logger.info("=" * 60)


if __name__ == "__main__":
    main()
