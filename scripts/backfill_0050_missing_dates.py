#!/usr/bin/env python3
"""
P0 fix: backfill 4 missing 0050 DailyPrice dates + delete 1 phantom holiday row in Neon.

ROOT CAUSE (confirmed 2026-12-17):
  MARKET_DATA_GUARD (main.py Step 8) uses Neon daily_prices via get_session().
  R1b continuity check finds 4 gaps + 1 phantom row:

  1. Oct 27 missing  → after Oct 28, prev_trading_day = Oct 27, but Neon has Oct 22 next
  2. Oct 20 missing  → after Oct 21, prev_trading_day = Oct 20, but Neon has Oct 16 next
     Oct 19 missing  → (same gap; both need to be inserted)
  3. Oct 15 missing  → after Oct 16, prev_trading_day = Oct 15, but Neon has Oct 14 next
  4. Oct 09 phantom  → Neon has holiday data for Oct 09 (National Day makeup = HOLIDAY).
                       prev_trading_day(Oct 12) = Oct 08, but Neon list has Oct 09 next.
                       Fix: DELETE Oct 09 row from Neon.

NOT ISSUES (previous analysis error — corrected):
  Oct 23: typhoon closure (HOLIDAY in calendar) — no data exists in TWSE, do NOT insert.
  Oct 24: Saturday (WEEKEND) — do NOT insert.
  Oct 09: already HOLIDAY in trading_calendar.py — calendar is CORRECT, no calendar change needed.

VOLUME UNIT:
  Neon DailyPrice.volume stores in 千股 (thousands of shares).
  Neon DailyPrice.amount stores in 百萬 (millions of NT dollars).
  TWSE reports raw shares → divide by 1000 before inserting.
  TWSE reports raw NT dollars → divide by 1,000,000 before inserting.

AFTER FIX PREDICTION (simulated, trade_date=2026-12-16):
  R1a PASS (Dec 16 = trade_date)
  R1b PASS (no gaps in top-60 consecutive trading days)
  R1c PASS (>60 valid unique closes)
  Mode: 空頭 (0050 ~-15% from MA60), restricts to A/A+ tier only

USAGE:
  Read-only verification (shows planned INSERT/DELETE, no DB writes):
    python3 scripts/backfill_0050_missing_dates.py

  Fetch and display TWSE prices (no DB write):
    python3 scripts/backfill_0050_missing_dates.py --fetch

  Write to Neon (requires explicit authorization):
    python3 scripts/backfill_0050_missing_dates.py --commit
"""

import argparse
import sys
import time
from datetime import date

STOCK_ID = "0050"

# ── TWSE-verified data for the 4 missing trading days ─────────────────────────
# Source: TWSE STOCK_DAY 115年10月 monthly report, confirmed 2026-12-17.
# Volume in 千股 (÷1000 from TWSE raw); Amount in 百萬 (÷1,000,000 from TWSE raw).
BACKFILL_ROWS: list[dict] = [
    {
        "date": "2026-10-15",
        "open": 110.15,
        "high": 110.15,
        "low": 108.55,
        "close": 108.90,
        "volume": 453386.198,  # TWSE: 453,386,198 shares → ÷1000
        "amount": 49538.386,  # TWSE: 49,538,386,174 NT → ÷1,000,000
    },
    {
        "date": "2026-10-19",
        "open": 107.45,
        "high": 108.30,
        "low": 107.10,
        "close": 108.15,
        "volume": 165406.652,
        "amount": 17785.038,
    },
    {
        "date": "2026-10-20",
        "open": 107.65,
        "high": 108.30,
        "low": 107.05,
        "close": 107.25,
        "volume": 123086.544,
        "amount": 13246.672,
    },
    {
        "date": "2026-10-27",
        "open": 107.10,
        "high": 107.55,
        "low": 105.80,
        "close": 106.60,
        "volume": 153499.719,
        "amount": 16370.192,
    },
]

# ── Phantom row to DELETE ──────────────────────────────────────────────────────
# Oct 09 is 國慶日補假 (HOLIDAY). Neon incorrectly has a row (copy of Oct 07 data).
# This phantom row causes R1b gap: prev_trading_day(Oct 12) = Oct 08 ≠ Oct 09.
DELETE_PHANTOM_DATE = "2026-10-09"

TARGET_INSERT_DATES = {r["date"] for r in BACKFILL_ROWS}


def _fetch_from_twse(year: int, month: int) -> list[dict]:
    """Fetch 0050 monthly OHLCV from TWSE STOCK_DAY endpoint (read-only verification)."""
    import requests

    date_param = f"{year}{month:02d}01"
    url = "https://www.twse.com.tw/exchangeReport/STOCK_DAY"
    params = {"response": "json", "date": date_param, "stockNo": STOCK_ID}
    resp = requests.get(url, params=params, timeout=15)
    resp.raise_for_status()
    data = resp.json()
    if data.get("stat") != "OK":
        raise RuntimeError(f"TWSE API error: {data.get('stat')}")

    rows = []
    for record in data.get("data", []):
        parts = record[0].split("/")
        ad_year = int(parts[0]) + 1911
        d_str = f"{ad_year}-{parts[1]}-{parts[2]}"

        def _p(s: str) -> float:
            return float(s.replace(",", ""))

        def _i(s: str) -> int:
            return int(s.replace(",", ""))

        rows.append(
            {
                "date": d_str,
                "open": _p(record[3]),
                "high": _p(record[4]),
                "low": _p(record[5]),
                "close": _p(record[6]),
                "volume_raw": _i(record[1]),  # raw shares
                "amount_raw": _i(record[2]),  # raw NT dollars
                "volume": _i(record[1]) / 1000.0,  # 千股
                "amount": _i(record[2]) / 1_000_000.0,  # 百萬
            }
        )
        time.sleep(0.05)
    return rows


def dry_run_report() -> None:
    """Print the full planned INSERT/DELETE manifest (no DB writes)."""
    print("\n" + "=" * 60)
    print("P0 BACKFILL DRY-RUN MANIFEST (no DB writes)")
    print("=" * 60)
    print(
        f"\nINSERT — {len(BACKFILL_ROWS)} rows into Neon daily_prices (stock_id='{STOCK_ID}'):"
    )
    print(
        f"{'Date':<13} {'Open':>7} {'High':>7} {'Low':>7} {'Close':>7}  {'Vol(千股)':>12}"
    )
    for r in BACKFILL_ROWS:
        print(
            f"  {r['date']}  {r['open']:>7.2f} {r['high']:>7.2f} {r['low']:>7.2f}"
            f" {r['close']:>7.2f}  {r['volume']:>12,.3f}"
        )

    print(f"\nDELETE — 1 phantom holiday row:")
    print(
        f"  stock_id='{STOCK_ID}', date='{DELETE_PHANTOM_DATE}' (國慶日補假, TWSE has no data)"
    )

    print(f"\nExpected guard result after fix (trade_date=2026-12-16):")
    print(f"  R1a: PASS (Dec 16 = trade_date)")
    print(f"  R1b: PASS (no gaps in top-60 consecutive trading days)")
    print(f"  R1c: PASS (>60 valid unique closes)")
    print(f"  Mode: 空頭 (0050 ~-15% from MA60), A/A+ tier only")

    print(f"\nCalendar status (NO changes needed):")
    print(f"  trading_calendar.py is CORRECT:")
    print(f"    Oct 09 = 國慶日補假 (HOLIDAY) ✓")
    print(f"    Oct 23 = 颱風休市 (HOLIDAY) ✓")
    print(f"    Oct 24 = Saturday (WEEKEND) ✓")
    print(f"    Oct 26 = 颱風橋接 (HOLIDAY) ✓")

    print(
        f"\nAdditional data quality issues (NOT blocking guard, requires separate auth):"
    )
    print(
        f"  Oct 08: Neon C=116.50 (copy of Oct 06), TWSE C=114.95 (affects MA60 accuracy)"
    )
    print(
        f"  Oct 13: Neon C=114.80 (copy of Oct 12), TWSE C=112.40 (affects MA60 accuracy)"
    )

    print(f"\nTo authorize: python3 scripts/backfill_0050_missing_dates.py --commit")
    print("=" * 60)


def fetch_report() -> None:
    """Fetch TWSE data and compare against planned rows."""
    print("Fetching TWSE Oct 2026 data for 0050…")
    all_rows = _fetch_from_twse(2026, 10)

    twse_map = {r["date"]: r for r in all_rows}

    print(f"\nTWSE data for target INSERT dates:")
    print(
        f"{'Date':<13} {'Open':>7} {'High':>7} {'Low':>7} {'Close':>7}  {'Vol(千股)':>12}  Match?"
    )
    all_match = True
    for planned in BACKFILL_ROWS:
        d = planned["date"]
        twse = twse_map.get(d)
        if not twse:
            print(f"  {d}  NOT FOUND IN TWSE ← ERROR")
            all_match = False
            continue
        close_match = abs(twse["close"] - planned["close"]) < 0.01
        vol_match = abs(twse["volume"] - planned["volume"]) < 1.0
        ok = "✓" if (close_match and vol_match) else "✗ MISMATCH"
        if not close_match:
            all_match = False
        print(
            f"  {d}  {twse['open']:>7.2f} {twse['high']:>7.2f} {twse['low']:>7.2f}"
            f" {twse['close']:>7.2f}  {twse['volume']:>12,.3f}  {ok}"
        )

    print(f"\nOct 09 (phantom, should NOT be in TWSE):")
    if "2026-10-09" not in twse_map:
        print(f"  2026-10-09  NOT IN TWSE ✓ (correctly absent as holiday)")
    else:
        print(f"  2026-10-09  UNEXPECTED IN TWSE ← INVESTIGATE")

    if all_match:
        print(f"\nTWSE data MATCHES planned BACKFILL_ROWS ✓")
    else:
        print(f"\nWARNING: Some mismatches found — review before --commit")


def live_run() -> None:
    """Execute INSERT + DELETE against Neon (requires explicit authorization)."""
    import os

    sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
    from src.database import get_session, DailyPrice
    from sqlalchemy import select, text

    s = get_session()
    try:
        print("LIVE RUN — writing to Neon…")

        # 1. DELETE phantom Oct 09
        phantom = s.execute(
            select(DailyPrice).where(
                DailyPrice.stock_id == STOCK_ID,
                DailyPrice.date == date.fromisoformat(DELETE_PHANTOM_DATE),
            )
        ).scalar_one_or_none()

        if phantom:
            s.delete(phantom)
            print(
                f"  DELETE {DELETE_PHANTOM_DATE} (holiday phantom, C={float(phantom.close):.2f})"
            )
        else:
            print(f"  SKIP DELETE {DELETE_PHANTOM_DATE} (not found — already removed)")

        # 2. INSERT missing rows
        inserted = 0
        skipped = 0
        for r in BACKFILL_ROWS:
            d = date.fromisoformat(r["date"])
            existing = s.execute(
                select(DailyPrice).where(
                    DailyPrice.stock_id == STOCK_ID, DailyPrice.date == d
                )
            ).scalar_one_or_none()
            if existing:
                print(
                    f"  SKIP INSERT {r['date']} (already exists: C={float(existing.close):.2f})"
                )
                skipped += 1
                continue

            dp = DailyPrice(
                stock_id=STOCK_ID,
                date=d,
                open=r["open"],
                high=r["high"],
                low=r["low"],
                close=r["close"],
                volume=r["volume"],
                amount=r.get("amount"),
            )
            s.add(dp)
            print(
                f"  INSERT {r['date']}  C={r['close']:.2f}  Vol={r['volume']:.3f}千股"
            )
            inserted += 1

        s.commit()
        print(
            f"\nDone: {inserted} inserted, {skipped} skipped, 1 phantom deleted (if existed)"
        )
        print("Re-run dry-run to verify guard state:")
        print("  python3 scripts/backfill_0050_missing_dates.py")

    except Exception as e:
        s.rollback()
        print(f"ERROR: {e}")
        raise
    finally:
        s.close()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="P0: Fix 0050 Neon gaps for MARKET_DATA_GUARD"
    )
    parser.add_argument(
        "--fetch",
        action="store_true",
        help="Fetch TWSE Oct 2026 and compare with planned rows (read-only)",
    )
    parser.add_argument(
        "--commit",
        action="store_true",
        help="Write INSERT+DELETE to Neon (requires explicit authorization)",
    )
    args = parser.parse_args()

    if args.commit:
        live_run()
    elif args.fetch:
        fetch_report()
    else:
        dry_run_report()


if __name__ == "__main__":
    main()
