"""
recovery_dec18.py — Dec 18 2026 coverage gap recovery

Inserts missing daily_prices rows for 2026-12-18 using official
TWSE MI_INDEX and TPEx daily close quotes data.

Design constraints:
  - INSERT ... ON CONFLICT DO NOTHING: existing 644 Yahoo rows preserved
  - Neon only (SQLite gap tracked separately; SQLite 877 NULL volume TBD)
  - Units: volume 千股 (raw_shares / 1000), amount 百萬元 (raw_nt / 1_000_000)
  - change_pct: computed from change_value and close (see _parse_change_pct)
  - Dry-run by default; requires --execute flag for DB writes

Rollback (--rollback mode):
  Reads manifest_dec18_recovery.csv (or --manifest <path>) and deletes exactly the
  inserted rows:
  DELETE FROM daily_prices
  WHERE date = '2026-12-18'
    AND stock_id = ANY(:manifest_stock_ids);
  Only manifest-listed stock_ids are deleted; the 644 existing Yahoo rows are preserved.
  id-range deletion is NOT used (precise, stock-level rollback only).

  --manifest <path>  Override manifest file location (default: artifacts/dec18_official/
                     manifest_dec18_recovery.csv).  Use absolute path, e.g.:
                     --manifest /Users/.../artifacts/dec18_official/manifest_dec18_recovery.csv

Sources:
  artifacts/dec18_official/twse_mi_index_20261218.json
    table: tables[8]  (每日收盤行情)
    fetched: 2026-12-29T07:13:43Z
    sha256: 0b80f5759cc7e80d32140e1abf94e4d2fb11fb59b8d8982d40d979ef7bac2e8c

  artifacts/dec18_official/tpex_daily_20261218.json
    table: tables[0]  (上櫃股票行情, common stocks only)
    fetched: 2026-12-30T05:40Z (re-fetched from Dec 29 source)
    sha256: a66e3bd724404a5f87083e41b4e521bbff7ee81f8fdf8b63c3e85b3bc97b928f
    note: original Dec 29 fetch sha256=8c455a32...316e5446
          diff caused by JSON encoding/metadata; 877 data rows identical

Universe filter:
  Only stocks present in Neon daily_prices for 2026-12-17 are inserted.
  Stocks in TWSE/TPEx official data but absent from Dec 17 Neon (ETFs, special securities,
  new listings not yet in pool) are excluded. See excluded_not_in_dec17 in return dict.
"""

from __future__ import annotations

import argparse
import csv
import datetime
import json
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

TARGET_DATE = datetime.date(2026, 12, 18)
_VOLUME_DIVISOR = 1_000
_AMOUNT_DIVISOR = 1_000_000

REPO_ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS_DIR = REPO_ROOT / "artifacts" / "dec18_official"
TWSE_JSON = ARTIFACTS_DIR / "twse_mi_index_20261218.json"
TPEX_JSON = ARTIFACTS_DIR / "tpex_daily_20261218.json"
MANIFEST_OUT = ARTIFACTS_DIR / "manifest_dec18_recovery.csv"


# ── Data model ────────────────────────────────────────────────────────────────


@dataclass
class PriceRow:
    stock_id: str
    date: datetime.date
    open: Optional[float]
    high: Optional[float]
    low: Optional[float]
    close: Optional[float]
    volume: Optional[float]  # 千股
    amount: Optional[float]  # 百萬元
    change_pct: Optional[float]
    source: str  # "TWSE" or "TPEx"


# ── Parsing helpers ────────────────────────────────────────────────────────────


def _to_float(raw: str) -> Optional[float]:
    """Strip commas, handle '--' / empty / None."""
    if raw is None:
        return None
    s = str(raw).strip().replace(",", "")
    if s in ("", "--", "N/A", "X"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _parse_sign(sign_html: str) -> int:
    """Parse TWSE HTML sign cell: red=+1, green=-1, else 0."""
    if "red" in sign_html.lower():
        return 1
    if "green" in sign_html.lower():
        return -1
    return 0


def _parse_change_pct(
    close: Optional[float],
    change_val: float,
    sign: int,
) -> Optional[float]:
    """
    Compute change_pct from close and signed change value.
    change_pct = signed_change / prev_close * 100
    prev_close  = close - signed_change
    """
    if close is None or close == 0:
        return None
    signed = sign * change_val
    prev_close = close - signed
    if prev_close == 0:
        return None
    return round(signed / prev_close * 100, 4)


# ── TWSE parser ────────────────────────────────────────────────────────────────


def _parse_twse(json_path: Path) -> list[PriceRow]:
    """Parse TWSE MI_INDEX tables[8] into PriceRow list."""
    with json_path.open(encoding="utf-8") as f:
        data = json.load(f)

    table = data["tables"][8]
    # Fields: code(0) name(1) vol_shares(2) tx(3) amount_nt(4)
    #         open(5) high(6) low(7) close(8) sign_html(9) change_val(10) ...
    rows: list[PriceRow] = []
    for r in table.get("data", []):
        code = str(r[0]).strip()
        if not re.match(r"^[0-9A-Z]{4,6}$", code):
            continue

        close = _to_float(r[8])
        if close is None:
            continue

        vol_raw = _to_float(r[2])
        amt_raw = _to_float(r[4])
        change_val = _to_float(r[10]) if len(r) > 10 else None
        sign = _parse_sign(str(r[9])) if len(r) > 9 else 0

        change_pct = None
        if change_val is not None:
            change_pct = _parse_change_pct(close, change_val, sign)

        rows.append(
            PriceRow(
                stock_id=code,
                date=TARGET_DATE,
                open=_to_float(r[5]),
                high=_to_float(r[6]),
                low=_to_float(r[7]),
                close=close,
                volume=(
                    round(vol_raw / _VOLUME_DIVISOR, 3) if vol_raw is not None else None
                ),
                amount=(
                    round(amt_raw / _AMOUNT_DIVISOR, 6) if amt_raw is not None else None
                ),
                change_pct=change_pct,
                source="TWSE",
            )
        )
    return rows


# ── TPEx parser ────────────────────────────────────────────────────────────────

_TPEX_COMMON_RE = re.compile(r"^[1-9][0-9]{3}$")


def _parse_tpex(json_path: Path) -> list[PriceRow]:
    """Parse TPEx tables[0] common stocks (4-digit 1-9xxx) into PriceRow list."""
    with json_path.open(encoding="utf-8") as f:
        data = json.load(f)

    table = data["tables"][0]
    # Fields: code(0) name(1) close(2) change(3) open(4) high(5) low(6)
    #         avg(7) vol_shares(8) amount_nt(9) tx(10) ...
    rows: list[PriceRow] = []
    for r in table.get("data", []):
        code = str(r[0]).strip()
        if not _TPEX_COMMON_RE.match(code):
            continue

        close = _to_float(r[2])
        if close is None:
            continue

        # TPEx change already has sign (e.g. "+0.11" or "-0.17 ")
        change_str = str(r[3]).strip().replace(" ", "")
        change_val_signed: Optional[float] = None
        if change_str not in ("", "--"):
            try:
                change_val_signed = float(change_str)
            except ValueError:
                pass

        vol_raw = _to_float(r[8])
        amt_raw = _to_float(r[9])

        change_pct: Optional[float] = None
        if change_val_signed is not None and close is not None:
            prev_close = close - change_val_signed
            if prev_close != 0:
                change_pct = round(change_val_signed / prev_close * 100, 4)

        rows.append(
            PriceRow(
                stock_id=code,
                date=TARGET_DATE,
                open=_to_float(r[4]),
                high=_to_float(r[5]),
                low=_to_float(r[6]),
                close=close,
                volume=(
                    round(vol_raw / _VOLUME_DIVISOR, 3) if vol_raw is not None else None
                ),
                amount=(
                    round(amt_raw / _AMOUNT_DIVISOR, 6) if amt_raw is not None else None
                ),
                change_pct=change_pct,
                source="TPEx",
            )
        )
    return rows


# ── Magnitude validation ───────────────────────────────────────────────────────


def _validate_magnitudes(rows: list[PriceRow], adj_prices: dict) -> list[str]:
    """
    Per AGENTS.md §5: compare recovered values against adjacent trading days
    (Dec 17 and Dec 21). Flag any stock where the ratio is outside [0.1, 10].
    adj_prices: {stock_id: {'vol_17': float, 'vol_21': float, ...}}
    Returns list of warning strings.
    """
    warnings: list[str] = []
    for row in rows:
        adj = adj_prices.get(row.stock_id)
        if not adj:
            continue
        for adj_key, adj_val in adj.items():
            field = "volume" if "vol" in adj_key else "close"
            row_val = getattr(row, field)
            if row_val is None or adj_val is None or adj_val == 0:
                continue
            ratio = row_val / adj_val
            if ratio < 0.1 or ratio > 10:
                warnings.append(
                    f"MAGNITUDE_WARN: {row.stock_id} {field} "
                    f"ratio={ratio:.3f} (dec18={row_val:.2f} vs adj={adj_val:.2f} [{adj_key}])"
                )
    return warnings


# ── Neon query helpers ─────────────────────────────────────────────────────────


def _load_existing_dec18(engine) -> set:
    """Return set of stock_ids already in Neon for Dec 18."""
    from sqlalchemy import text

    with engine.connect() as c:
        rows = c.execute(
            text("SELECT stock_id FROM daily_prices WHERE date = :d"),
            {"d": str(TARGET_DATE)},
        ).fetchall()
    return {r[0] for r in rows}


def _load_dec17_universe(engine) -> set:
    """Return set of stock_ids present in Neon for 2026-12-17."""
    from sqlalchemy import text

    with engine.connect() as c:
        rows = c.execute(
            text(
                "SELECT DISTINCT stock_id FROM daily_prices WHERE date = '2026-12-17'"
            ),
        ).fetchall()
    return {r[0] for r in rows}


def _classify_excluded_stock(sid: str) -> str:
    """Classify a stock_id not found in Dec 17 Neon universe."""
    if sid.startswith("00") and len(sid) >= 5:
        return "ETF"
    if sid and sid[-1].isalpha():
        return "preferred/special"
    if sid.startswith("0") and len(sid) == 6 and sid.isdigit():
        return "warrant"
    return "other"


def _load_adjacent_prices(engine, stock_ids: list[str]) -> dict:
    """Load Dec 17 and Dec 21 volume/close for magnitude validation."""
    from sqlalchemy import text

    if not stock_ids:
        return {}
    with engine.connect() as c:
        rows = c.execute(
            text(
                "SELECT stock_id, date, close, volume FROM daily_prices "
                "WHERE date IN ('2026-12-17', '2026-12-21') "
                "AND stock_id = ANY(:ids)"
            ),
            {"ids": stock_ids},
        ).fetchall()

    result: dict = {}
    for r in rows:
        sid, d, close, vol = r
        if sid not in result:
            result[sid] = {}
        suffix = "17" if str(d) == "2026-12-17" else "21"
        result[sid][f"vol_{suffix}"] = vol
        result[sid][f"close_{suffix}"] = close
    return result


def _get_max_id(engine) -> int:
    from sqlalchemy import text

    with engine.connect() as c:
        return c.execute(text("SELECT MAX(id) FROM daily_prices")).scalar() or 0


# ── Manifest ──────────────────────────────────────────────────────────────────


def _write_manifest(rows: list[PriceRow], max_id_before: int) -> None:
    """Write CSV manifest for rollback reference."""
    MANIFEST_OUT.parent.mkdir(parents=True, exist_ok=True)
    with MANIFEST_OUT.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(
            [
                "stock_id",
                "date",
                "source",
                "open",
                "high",
                "low",
                "close",
                "volume_k",
                "amount_m",
                "change_pct",
                "max_id_before_insert",
            ]
        )
        for r in rows:
            w.writerow(
                [
                    r.stock_id,
                    r.date,
                    r.source,
                    r.open,
                    r.high,
                    r.low,
                    r.close,
                    r.volume,
                    r.amount,
                    r.change_pct,
                    max_id_before,
                ]
            )
    logger.info(f"Manifest written: {MANIFEST_OUT} ({len(rows)} rows)")


# ── Main ──────────────────────────────────────────────────────────────────────


def run(*, execute: bool = False, neon_url: str = "") -> dict:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )

    # 1. Parse official sources
    twse_rows = _parse_twse(TWSE_JSON)
    tpex_rows = _parse_tpex(TPEX_JSON)
    logger.info(f"Parsed TWSE: {len(twse_rows)} rows, TPEx: {len(tpex_rows)} rows")

    all_official: dict[str, PriceRow] = {}
    for r in twse_rows + tpex_rows:
        if r.stock_id not in all_official:
            all_official[r.stock_id] = r

    # 2. Connect to Neon
    if not neon_url:
        neon_url = os.environ.get("NEON_URL", "")
    if not neon_url:
        raise RuntimeError("NEON_URL not set")

    from sqlalchemy import create_engine

    url = neon_url.replace("postgres://", "postgresql://", 1)
    engine = create_engine(url, connect_args={"sslmode": "require"})

    # 3. Find missing stocks
    existing = _load_existing_dec18(engine)
    candidates = {sid: row for sid, row in all_official.items() if sid not in existing}

    # 3b. Universe filter: only insert stocks present in Neon on Dec 17
    dec17_universe = _load_dec17_universe(engine)
    excluded: dict[str, PriceRow] = {
        sid: row for sid, row in candidates.items() if sid not in dec17_universe
    }
    to_insert = {sid: row for sid, row in candidates.items() if sid in dec17_universe}

    excl_by_type: dict[str, int] = {}
    for sid in excluded:
        cat = _classify_excluded_stock(sid)
        excl_by_type[cat] = excl_by_type.get(cat, 0) + 1

    twse_insert = sum(1 for r in to_insert.values() if r.source == "TWSE")
    tpex_insert = sum(1 for r in to_insert.values() if r.source == "TPEx")

    logger.info(
        f"Existing Dec 18 in Neon: {len(existing)}. "
        f"Official total: {len(all_official)}. "
        f"Candidates (not in Dec 18): {len(candidates)}. "
        f"Dec 17 universe: {len(dec17_universe)}. "
        f"Excluded (not in Dec 17): {len(excluded)} {excl_by_type}. "
        f"To INSERT: {len(to_insert)} (TWSE={twse_insert}, TPEx={tpex_insert})."
    )

    # 4. Magnitude validation
    adj = _load_adjacent_prices(engine, list(to_insert.keys()))
    warnings = _validate_magnitudes(list(to_insert.values()), adj)
    for w in warnings[:20]:
        logger.warning(w)
    if len(warnings) > 20:
        logger.warning(f"... and {len(warnings) - 20} more magnitude warnings")

    # 5. Manifest
    max_id_before = _get_max_id(engine)
    _write_manifest(list(to_insert.values()), max_id_before)

    if not execute:
        logger.info("DRY-RUN complete. Use --execute to write to Neon.")
        return {
            "mode": "dry_run",
            "existing_dec18": len(existing),
            "official_parsed": len(all_official),
            "candidates_pre_filter": len(candidates),
            "dec17_universe": len(dec17_universe),
            "excluded_not_in_dec17": len(excluded),
            "excluded_by_type": excl_by_type,
            "to_insert": len(to_insert),
            "to_insert_twse": twse_insert,
            "to_insert_tpex": tpex_insert,
            "magnitude_warnings": len(warnings),
            "max_id_before": max_id_before,
            "manifest": str(MANIFEST_OUT),
        }

    # 6. Execute INSERT ON CONFLICT DO NOTHING
    from sqlalchemy import text

    inserted = 0
    skipped = 0
    errors = 0
    with engine.begin() as c:
        for row in to_insert.values():
            try:
                result = c.execute(
                    text(
                        "INSERT INTO daily_prices "
                        "(stock_id, date, open, high, low, close, volume, amount, change_pct) "
                        "VALUES (:sid, :d, :o, :h, :l, :c, :v, :a, :cp) "
                        "ON CONFLICT (stock_id, date) DO NOTHING"
                    ),
                    {
                        "sid": row.stock_id,
                        "d": str(row.date),
                        "o": row.open,
                        "h": row.high,
                        "l": row.low,
                        "c": row.close,
                        "v": row.volume,
                        "a": row.amount,
                        "cp": row.change_pct,
                    },
                )
                if result.rowcount == 1:
                    inserted += 1
                else:
                    skipped += 1
            except Exception as e:
                logger.error(f"Error inserting {row.stock_id}: {e}")
                errors += 1

    max_id_after = _get_max_id(engine)
    logger.info(
        f"INSERT complete: inserted={inserted}, skipped={skipped}, "
        f"errors={errors}, max_id: {max_id_before} -> {max_id_after}"
    )
    logger.info(f"ROLLBACK: run with --rollback to undo using manifest {MANIFEST_OUT}")

    return {
        "mode": "execute",
        "existing_dec18": len(existing),
        "candidates_pre_filter": len(candidates),
        "dec17_universe": len(dec17_universe),
        "excluded_not_in_dec17": len(excluded),
        "excluded_by_type": excl_by_type,
        "to_insert_twse": twse_insert,
        "to_insert_tpex": tpex_insert,
        "inserted": inserted,
        "skipped": skipped,
        "errors": errors,
        "magnitude_warnings": len(warnings),
        "max_id_before": max_id_before,
        "max_id_after": max_id_after,
        "manifest": str(MANIFEST_OUT),
    }


def rollback(*, neon_url: str = "", manifest_path: Optional[Path] = None) -> dict:
    """
    Precise manifest-based rollback.
    Deletes only rows whose stock_id appears in the manifest CSV for 2026-12-18.
    The 644 existing Yahoo rows (not in manifest) are preserved.

    manifest_path: override default MANIFEST_OUT location (absolute path).
    """
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    resolved_manifest = Path(manifest_path) if manifest_path else MANIFEST_OUT
    if not resolved_manifest.exists():
        raise FileNotFoundError(f"Manifest not found: {resolved_manifest}")

    with resolved_manifest.open(encoding="utf-8") as f:
        manifest_ids = [row["stock_id"] for row in csv.DictReader(f)]

    if not manifest_ids:
        raise ValueError("Manifest is empty — nothing to rollback")

    if not neon_url:
        neon_url = os.environ.get("NEON_URL", "")
    if not neon_url:
        raise RuntimeError("NEON_URL not set")

    from sqlalchemy import create_engine, text

    url = neon_url.replace("postgres://", "postgresql://", 1)
    engine = create_engine(url, connect_args={"sslmode": "require"})

    before = _get_max_id(engine)
    with engine.connect() as c:
        pre_count = c.execute(
            text(
                "SELECT COUNT(*) FROM daily_prices "
                "WHERE date = '2026-12-18' AND stock_id = ANY(:ids)"
            ),
            {"ids": manifest_ids},
        ).scalar()

    logger.info(
        f"Rollback: will DELETE {pre_count} rows from daily_prices "
        f"for date=2026-12-18 matching {len(manifest_ids)} manifest stock_ids"
    )

    with engine.begin() as c:
        result = c.execute(
            text(
                "DELETE FROM daily_prices "
                "WHERE date = '2026-12-18' AND stock_id = ANY(:ids)"
            ),
            {"ids": manifest_ids},
        )
        deleted = result.rowcount

    after_count = _get_max_id(engine)
    logger.info(
        f"Rollback complete: deleted={deleted}, max_id: {before} -> {after_count}"
    )

    return {
        "mode": "rollback",
        "manifest_stock_ids": len(manifest_ids),
        "pre_count": pre_count,
        "deleted": deleted,
        "max_id_after": after_count,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Dec 18 coverage gap recovery")
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Write to Neon (default: dry-run only)",
    )
    parser.add_argument(
        "--rollback",
        action="store_true",
        help="Rollback: delete manifest-listed rows from daily_prices for 2026-12-18",
    )
    parser.add_argument(
        "--manifest",
        default="",
        help=(
            "Absolute path to manifest CSV (default: artifacts/dec18_official/"
            "manifest_dec18_recovery.csv). Only used with --rollback."
        ),
    )
    parser.add_argument("--neon-url", default="", help="Override NEON_URL")
    args = parser.parse_args()

    if args.rollback:
        result = rollback(
            neon_url=args.neon_url,
            manifest_path=Path(args.manifest) if args.manifest else None,
        )
    else:
        result = run(execute=args.execute, neon_url=args.neon_url)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
