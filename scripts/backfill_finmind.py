"""
backfill_finmind.py — FinMind initial data backfill

Fetches monthly revenue, quarterly financials, and margin trading
for all active stocks in the pool.

Usage:
    python3 scripts/backfill_finmind.py --dataset monthly_revenue [--limit 50]
    python3 scripts/backfill_finmind.py --dataset quarterly [--limit 50]
    python3 scripts/backfill_finmind.py --dataset margin [--limit 100]
    python3 scripts/backfill_finmind.py --dataset all --limit 20

Options:
    --dataset   monthly_revenue | quarterly | margin | all
    --limit     max number of stocks (default: 50)
    --start     start date override (default: auto-incremental)
    --dry-run   show what would be done, no writes
"""

import argparse
import logging
import sys
import time
from datetime import date

sys.path.insert(0, ".")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
logger = logging.getLogger(__name__)


def get_active_stocks(session, limit: int) -> list:
    from src.database import Stock

    stocks = (
        session.query(Stock.stock_id)
        .filter(
            Stock.is_excluded == False,  # noqa: E712
            Stock.stock_id.op("GLOB")("[0-9][0-9][0-9][0-9]"),
        )
        .order_by(Stock.stock_id)
        .limit(limit)
        .all()
    )
    return [r[0] for r in stocks]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--dataset",
        choices=["monthly_revenue", "quarterly", "margin", "all"],
        required=True,
    )
    parser.add_argument("--limit", type=int, default=50)
    parser.add_argument("--start", default=None)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from config import DB_PATH

    engine = create_engine(
        f"sqlite:///{DB_PATH}", connect_args={"check_same_thread": False}
    )
    Session = sessionmaker(bind=engine)
    session = Session()

    stocks = get_active_stocks(session, args.limit)
    logger.info(f"Active stocks to process: {len(stocks)}")

    if args.dry_run:
        logger.info(f"DRY RUN — would process {len(stocks)} stocks for {args.dataset}")
        logger.info(f"First 10: {stocks[:10]}")
        return

    from src.collectors.finmind_free_collector import (
        batch_upsert_margin,
        batch_upsert_monthly_revenue,
        batch_upsert_quarterly,
    )

    t0 = time.time()
    total = 0
    skip = 0.4  # sleep between requests

    if args.dataset in ("monthly_revenue", "all"):
        logger.info("=== Monthly Revenue ===")
        results = batch_upsert_monthly_revenue(
            session, stocks, start_date=args.start, sleep=skip
        )
        n = sum(results.values())
        total += n
        logger.info(
            f"Monthly revenue: +{n} rows across {len([v for v in results.values() if v > 0])} stocks"
        )

    if args.dataset in ("quarterly", "all"):
        logger.info("=== Quarterly Financials ===")
        results = batch_upsert_quarterly(
            session, stocks, start_date=args.start, sleep=skip
        )
        n = sum(results.values())
        total += n
        logger.info(
            f"Quarterly: +{n} rows across {len([v for v in results.values() if v > 0])} stocks"
        )

    if args.dataset in ("margin", "all"):
        logger.info("=== Margin Trading ===")
        margin_start = args.start or (date.today().isoformat()[:8] + "01").replace(
            "01",
            (date.today() - __import__("datetime").timedelta(days=90)).strftime("%d"),
        )
        margin_start = (
            args.start
            or (date.today() - __import__("datetime").timedelta(days=90)).isoformat()
        )
        results = batch_upsert_margin(
            session, stocks, start_date=margin_start, sleep=skip
        )
        n = sum(results.values())
        total += n
        logger.info(
            f"Margin trading: +{n} rows across {len([v for v in results.values() if v > 0])} stocks"
        )

    elapsed = time.time() - t0
    logger.info(f"=== Done: total +{total} rows in {elapsed:.0f}s ===")
    session.close()


if __name__ == "__main__":
    main()
