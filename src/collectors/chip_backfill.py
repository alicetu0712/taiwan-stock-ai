"""
chip_backfill.py — 籌碼資料補登腳本

用途：補登 institutional_data 資料表中的歷史缺口。
     預設補登範圍：2026-10-08（三大法人 API 損壞後首日）→ 昨日。

使用方式：
    python -m src.collectors.chip_backfill
    python -m src.collectors.chip_backfill --start 2026-10-08 --end 2026-12-13
    python -m src.collectors.chip_backfill --dry-run

注意：
- TWSE T86 endpoint 只提供當日資料（無法查歷史）
- 本腳本使用 FinMind（生產環境需設 FINMIND_TOKEN）或跳過
- 無 FinMind token 時改為逐日呼叫 T86（僅對當日有效）
"""

import argparse
import logging
import time
from datetime import date, timedelta
from typing import List, Optional, Tuple

logger = logging.getLogger(__name__)


def _get_missing_dates(session, start: date, end: date) -> List[date]:
    """Return trading dates in [start, end] that have zero chip rows in DB."""
    from sqlalchemy import text

    result = session.execute(
        text(
            "SELECT DISTINCT date FROM institutional_data "
            "WHERE date >= :start AND date <= :end"
        ),
        {"start": start.isoformat(), "end": end.isoformat()},
    )
    existing = {row[0] for row in result}
    if existing and isinstance(next(iter(existing)), str):
        from datetime import datetime

        existing = {
            datetime.fromisoformat(d).date() if isinstance(d, str) else d
            for d in existing
        }

    all_dates = []
    cur = start
    while cur <= end:
        # Skip weekends (Saturday=5, Sunday=6)
        if cur.weekday() < 5 and cur not in existing:
            all_dates.append(cur)
        cur += timedelta(days=1)
    return all_dates


def _fetch_via_finmind(for_date: date, session) -> Tuple[int, str]:
    """Fetch chip data via FinMind for a specific date. Returns (rows_saved, status)."""
    from config import FINMIND_TOKEN

    if not FINMIND_TOKEN:
        return 0, "SKIP_NO_TOKEN"

    try:
        from FinMind.data import DataLoader

        from src.database import InstitutionalData

        dl = DataLoader()
        dl.login_by_token(api_token=FINMIND_TOKEN)
        date_str = for_date.isoformat()

        df = dl.taiwan_stock_institutional_investors_buy_sell(
            start_date=date_str,
            end_date=date_str,
        )
        if df is None or df.empty:
            return 0, "NO_DATA"

        # Pivot: each stock should have 3 rows (foreign/trust/dealer), aggregate
        import pandas as pd

        df["date"] = pd.to_datetime(df["date"]).dt.date
        df_filtered = df[df["date"] == for_date]
        if df_filtered.empty:
            return 0, "DATE_MISMATCH"

        pivot = df_filtered.pivot_table(
            index=["stock_id", "date"],
            columns="name",
            values="buy_sell",
            aggfunc="sum",
        ).reset_index()
        pivot.columns = [str(c).strip() for c in pivot.columns]

        col_map = {
            "外陸資買賣超股數(不含外資自營商)": "foreign_net",
            "投信買賣超股數": "trust_net",
            "自營商買賣超股數(自營商)": "dealer_net",
            "三大法人買賣超股數": "total_net",
        }
        for orig, mapped in col_map.items():
            if orig in pivot.columns:
                pivot[mapped] = pivot[orig]

        saved = 0
        for _, row in pivot.iterrows():
            stock_id = str(row.get("stock_id", "")).strip()
            if not stock_id:
                continue
            existing = (
                session.query(InstitutionalData)
                .filter_by(stock_id=stock_id, date=for_date)
                .first()
            )
            if existing:
                continue
            session.add(
                InstitutionalData(
                    stock_id=stock_id,
                    date=for_date,
                    foreign_net=row.get("foreign_net", 0) or 0,
                    trust_net=row.get("trust_net", 0) or 0,
                    dealer_net=row.get("dealer_net", 0) or 0,
                    total_net=row.get("total_net", 0) or 0,
                )
            )
            saved += 1
        session.commit()
        return saved, "OK"
    except Exception as e:
        logger.warning(f"FinMind backfill failed for {for_date}: {e}")
        session.rollback()
        return 0, f"ERROR:{e}"


def run_backfill(
    session,
    start: Optional[date] = None,
    end: Optional[date] = None,
    dry_run: bool = False,
    delay_seconds: float = 1.0,
) -> dict:
    """
    Main backfill entry point.

    Args:
        session: SQLAlchemy session
        start: first date to check (default: 2026-10-08, day after old API broke)
        end: last date to check (default: yesterday)
        dry_run: if True, only compute missing dates without writing
        delay_seconds: sleep between API calls to avoid rate-limiting

    Returns:
        dict with keys: missing_dates, attempted, saved, skipped, errors
    """
    if start is None:
        start = date(2026, 10, 8)
    if end is None:
        end = date.today() - timedelta(days=1)

    missing = _get_missing_dates(session, start, end)
    logger.info(
        f"Chip backfill: {len(missing)} missing dates between {start} and {end}"
    )

    if dry_run:
        return {
            "missing_dates": [d.isoformat() for d in missing],
            "attempted": 0,
            "saved": 0,
            "skipped": 0,
            "errors": 0,
            "dry_run": True,
        }

    attempted = saved = skipped = errors = 0
    for d in missing:
        attempted += 1
        rows, status = _fetch_via_finmind(d, session)
        if status == "OK":
            saved += rows
            logger.info(f"  {d}: +{rows} rows via FinMind")
        elif status == "SKIP_NO_TOKEN":
            skipped += 1
            logger.debug(f"  {d}: skipped (no FinMind token)")
        elif status == "NO_DATA" or status == "DATE_MISMATCH":
            skipped += 1
            logger.info(f"  {d}: {status}")
        else:
            errors += 1
            logger.warning(f"  {d}: {status}")
        time.sleep(delay_seconds)

    return {
        "missing_dates": [d.isoformat() for d in missing],
        "attempted": attempted,
        "saved": saved,
        "skipped": skipped,
        "errors": errors,
        "dry_run": False,
    }


if __name__ == "__main__":

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )

    parser = argparse.ArgumentParser(description="Chip data backfill")
    parser.add_argument("--start", type=date.fromisoformat, default=None)
    parser.add_argument("--end", type=date.fromisoformat, default=None)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--delay", type=float, default=1.5)
    args = parser.parse_args()

    from sqlalchemy.orm import sessionmaker

    from src.database import get_engine

    engine = get_engine()
    Session = sessionmaker(bind=engine)
    session = Session()

    try:
        result = run_backfill(
            session,
            start=args.start,
            end=args.end,
            dry_run=args.dry_run,
            delay_seconds=args.delay,
        )
        print("\nBackfill complete:")
        print(f"  Missing dates: {len(result['missing_dates'])}")
        if not args.dry_run:
            print(f"  Attempted: {result['attempted']}")
            print(f"  Saved rows: {result['saved']}")
            print(f"  Skipped: {result['skipped']}")
            print(f"  Errors: {result['errors']}")
        else:
            print(f"  Dates: {result['missing_dates']}")
    finally:
        session.close()
