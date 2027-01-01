"""
recovery_oct9.py — Oct 9 假日污染修復 + 缺口回補

在同一個 Neon transaction 中執行兩項操作：
  1. INSERT：官方 TWSE MI_INDEX 資料補缺口（23 個交易日 JSON 檔案）
  2. DELETE：Oct 9（國慶日補假）的污染資料（固定 manifest）

Modes:
  --dry-run    讀 Neon 生成 manifests，不寫入 DB（預設）
  --execute    執行 Neon transaction（必須先存在 manifests）
  --rollback   根據 execution_log.csv 還原（DELETE 已插入 / INSERT 已刪除）

Sources:
  artifacts/oct9_recovery/*.json
    TWSE MI_INDEX tables[8] 官方原始資料
    SHA256 見 artifacts/oct9_recovery/source_manifest.json

DELETE target:
  date = 2026-10-09（唯一允許刪除的日期）
  刪除範圍 = 固定 delete_manifest.csv 中的 id 清單
  禁止以動態 stocks 集合批次 DELETE

Rollback:
  根據 execution_log.csv 的 PK 清單精確還原
  INSERT 段：DELETE by id
  DELETE 段：INSERT 原始欄位值（來自 delete_manifest.csv）
"""

from __future__ import annotations

import argparse
import csv
import datetime
import hashlib
import json
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

# ── 常數 ─────────────────────────────────────────────────────────

TARGET_DELETE_DATE = datetime.date(2026, 10, 9)
_VOLUME_DIVISOR = 1_000
_AMOUNT_DIVISOR = 1_000_000

REPO_ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS_DIR = REPO_ROOT / "artifacts" / "oct9_recovery"
# Manifests write to permanent location outside production
MANIFEST_DIR = Path("/Users/alicetu/Desktop/Antigravity/artifacts/oct9_recovery")
DELETE_MANIFEST = MANIFEST_DIR / "delete_manifest.csv"
INSERT_MANIFEST = MANIFEST_DIR / "insert_manifest.csv"
EXECUTION_LOG = MANIFEST_DIR / "execution_log.csv"
SOURCE_MANIFEST = ARTIFACTS_DIR / "source_manifest.json"

# 只補 60D 窗口內的缺口日期（Oct 5–Dec 24）
# Dec 22 已多數存在，INSERT OR IGNORE 自動跳過
INSERT_DATE_FILES: list[str] = [
    "20261005",
    "20261006",
    "20261007",
    "20261015",
    "20261019",
    "20261020",
    "20261027",
    "20261029",
    "20261030",
    "20261103",
    "20261106",
    "20261110",
    "20261111",
    "20261112",
    "20261113",
    "20261116",
    "20261117",
    "20261118",
    "20261119",
    "20261120",
    "20261222",
    "20261223",
    "20261224",
]


# ── 資料模型 ──────────────────────────────────────────────────────


@dataclass
class InsertRow:
    stock_id: str
    date: datetime.date
    open: Optional[float]
    high: Optional[float]
    low: Optional[float]
    close: float
    volume: Optional[float]  # 千股
    amount: Optional[float]  # 百萬元
    change_pct: Optional[float]
    source_file: str
    source_sha256: str


@dataclass
class NeonRow:
    id: int
    stock_id: str
    date: datetime.date
    open: Optional[float]
    high: Optional[float]
    low: Optional[float]
    close: Optional[float]
    volume: Optional[float]
    amount: Optional[float]
    change_pct: Optional[float]
    row_hash: str


# ── 解析工具 ──────────────────────────────────────────────────────


def _to_float(raw) -> Optional[float]:
    if raw is None:
        return None
    s = str(raw).strip().replace(",", "")
    if s in ("", "--", "N/A", "X", "nan"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _parse_sign(sign_html: str) -> int:
    h = str(sign_html).lower()
    if "red" in h:
        return 1
    if "green" in h:
        return -1
    return 0


def _change_pct(close: float, change_val: float, sign: int) -> Optional[float]:
    if close == 0:
        return None
    signed = sign * change_val
    prev = close - signed
    if prev == 0:
        return None
    return round(signed / prev * 100, 4)


def _row_hash(
    id_: int, stock_id: str, date_: datetime.date, o, h, low_, c, v, a, cp
) -> str:
    s = f"{id_}|{stock_id}|{date_}|{o}|{h}|{low_}|{c}|{v}|{a}|{cp}"
    return hashlib.sha256(s.encode()).hexdigest()


# ── TWSE JSON 解析 ────────────────────────────────────────────────

_VALID_CODE = re.compile(r"^[0-9A-Z]{4,6}$")


def parse_twse_json(json_path: Path, pool_ids: set[str]) -> list[InsertRow]:
    """Parse TWSE MI_INDEX tables[8] 並篩選 pool 股票。"""
    raw = json_path.read_bytes()
    sha256 = hashlib.sha256(raw).hexdigest()
    data = json.loads(raw)

    # 驗證 source manifest SHA256
    if SOURCE_MANIFEST.exists():
        src_mf = json.loads(SOURCE_MANIFEST.read_text())
        date_str = json_path.stem
        if date_str in src_mf and src_mf[date_str]["sha256"] != sha256:
            raise ValueError(
                f"SHA256 mismatch for {json_path.name}: "
                f"expected {src_mf[date_str]['sha256']}, got {sha256}"
            )

    table = data["tables"][8]
    date_str = json_path.stem  # e.g. "20261005"
    target_date = datetime.date(
        int(date_str[:4]), int(date_str[4:6]), int(date_str[6:])
    )

    rows: list[InsertRow] = []
    for r in table.get("data", []):
        code = str(r[0]).strip()
        if not _VALID_CODE.match(code):
            continue
        if code not in pool_ids:
            continue

        close = _to_float(r[8])
        if close is None:
            continue  # 無有效收盤價，不補

        vol_raw = _to_float(r[2])
        amt_raw = _to_float(r[4])
        change_val = _to_float(r[10]) if len(r) > 10 else None
        sign = _parse_sign(str(r[9])) if len(r) > 9 else 0

        cp = None
        if change_val is not None:
            cp = _change_pct(close, change_val, sign)

        rows.append(
            InsertRow(
                stock_id=code,
                date=target_date,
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
                change_pct=cp,
                source_file=json_path.name,
                source_sha256=sha256,
            )
        )
    return rows


# ── Neon 連線 ─────────────────────────────────────────────────────


def _get_neon_url() -> str:
    url = os.environ.get("NEON_URL") or os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError("NEON_URL / DATABASE_URL not set")
    return url.replace("postgres://", "postgresql://", 1)


def _get_pool_ids(conn) -> set[str]:
    with conn.cursor() as cur:
        cur.execute("SELECT stock_id FROM stocks WHERE is_excluded = false")
        return {r[0] for r in cur.fetchall()}


def _fetch_delete_rows(conn) -> list[NeonRow]:
    """Neon から Oct 9 全部列（含非pool）を取得。"""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, stock_id, date,
                   open, high, low, close,
                   volume, amount, change_pct
            FROM daily_prices
            WHERE date = %s
            ORDER BY id
            """,
            (str(TARGET_DELETE_DATE),),
        )
        rows = []
        for r in cur.fetchall():
            id_, stock_id, date_, o, h, low_, c, v, a, cp = r
            rh = _row_hash(id_, stock_id, date_, o, h, low_, c, v, a, cp)
            rows.append(
                NeonRow(
                    id=id_,
                    stock_id=stock_id,
                    date=date_,
                    open=o,
                    high=h,
                    low=low_,
                    close=c,
                    volume=v,
                    amount=a,
                    change_pct=cp,
                    row_hash=rh,
                )
            )
    return rows


# ── Manifest I/O ──────────────────────────────────────────────────

_DELETE_FIELDS = [
    "id",
    "stock_id",
    "date",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "amount",
    "change_pct",
    "row_hash",
]
_INSERT_FIELDS = [
    "stock_id",
    "date",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "amount",
    "change_pct",
    "source_file",
    "source_sha256",
]
_EXEC_FIELDS = ["op", "id", "stock_id", "date"]


def _write_delete_manifest(rows: list[NeonRow]) -> None:
    with DELETE_MANIFEST.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=_DELETE_FIELDS)
        w.writeheader()
        for r in rows:
            w.writerow(
                {
                    "id": r.id,
                    "stock_id": r.stock_id,
                    "date": r.date,
                    "open": r.open,
                    "high": r.high,
                    "low": r.low,
                    "close": r.close,
                    "volume": r.volume,
                    "amount": r.amount,
                    "change_pct": r.change_pct,
                    "row_hash": r.row_hash,
                }
            )


def _load_delete_manifest() -> list[NeonRow]:
    if not DELETE_MANIFEST.exists():
        raise FileNotFoundError(f"Delete manifest not found: {DELETE_MANIFEST}")
    rows = []
    with DELETE_MANIFEST.open() as f:
        for row in csv.DictReader(f):
            d = row["date"]
            date_ = datetime.date.fromisoformat(str(d)) if isinstance(d, str) else d
            rows.append(
                NeonRow(
                    id=int(row["id"]),
                    stock_id=row["stock_id"],
                    date=date_,
                    open=float(row["open"]) if row["open"] else None,
                    high=float(row["high"]) if row["high"] else None,
                    low=float(row["low"]) if row["low"] else None,
                    close=float(row["close"]) if row["close"] else None,
                    volume=float(row["volume"]) if row["volume"] else None,
                    amount=float(row["amount"]) if row["amount"] else None,
                    change_pct=float(row["change_pct"]) if row["change_pct"] else None,
                    row_hash=row["row_hash"],
                )
            )
    return rows


def _write_insert_manifest(rows: list[InsertRow]) -> None:
    with INSERT_MANIFEST.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=_INSERT_FIELDS)
        w.writeheader()
        for r in rows:
            w.writerow(
                {
                    "stock_id": r.stock_id,
                    "date": r.date,
                    "open": r.open,
                    "high": r.high,
                    "low": r.low,
                    "close": r.close,
                    "volume": r.volume,
                    "amount": r.amount,
                    "change_pct": r.change_pct,
                    "source_file": r.source_file,
                    "source_sha256": r.source_sha256,
                }
            )


def _write_execution_log(insert_ids: list[int], delete_ids: list[int]) -> None:
    with EXECUTION_LOG.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=_EXEC_FIELDS)
        w.writeheader()
        for id_ in insert_ids:
            w.writerow({"op": "INSERT", "id": id_, "stock_id": "", "date": ""})
        for id_ in delete_ids:
            w.writerow({"op": "DELETE", "id": id_, "stock_id": "", "date": ""})


def _load_execution_log() -> tuple[list[int], list[int]]:
    if not EXECUTION_LOG.exists():
        raise FileNotFoundError(f"Execution log not found: {EXECUTION_LOG}")
    inserts, deletes = [], []
    with EXECUTION_LOG.open() as f:
        for row in csv.DictReader(f):
            if row["op"] == "INSERT":
                inserts.append(int(row["id"]))
            elif row["op"] == "DELETE":
                deletes.append(int(row["id"]))
    return inserts, deletes


# ── Manifest 驗證 ─────────────────────────────────────────────────


def _verify_delete_manifest(conn, manifest_rows: list[NeonRow]) -> None:
    """確認 Neon 現有資料與 manifest 完全一致；任何差異均 raise。"""
    live = _fetch_delete_rows(conn)
    live_by_id = {r.id: r for r in live}
    mf_by_id = {r.id: r for r in manifest_rows}

    missing_in_neon = set(mf_by_id) - set(live_by_id)
    extra_in_neon = set(live_by_id) - set(mf_by_id)
    hash_mismatch = {
        id_
        for id_ in set(mf_by_id) & set(live_by_id)
        if mf_by_id[id_].row_hash != live_by_id[id_].row_hash
    }

    errors = []
    if missing_in_neon:
        errors.append(
            f"Missing in Neon (deleted since manifest?): {sorted(missing_in_neon)}"
        )
    if extra_in_neon:
        errors.append(
            f"Extra in Neon (new rows since manifest?): {sorted(extra_in_neon)}"
        )
    if hash_mismatch:
        errors.append(
            f"Row hash mismatch (data changed since manifest?): {sorted(hash_mismatch)}"
        )
    if errors:
        raise RuntimeError("Delete manifest verification FAILED:\n" + "\n".join(errors))

    logger.info("Delete manifest verified: %d rows match Neon", len(manifest_rows))


# ── Dry-run ───────────────────────────────────────────────────────


def cmd_dry_run() -> None:
    import psycopg2

    logger.info("=== DRY-RUN ===")
    conn = psycopg2.connect(_get_neon_url())
    try:
        pool_ids = _get_pool_ids(conn)
        logger.info("Analysis pool: %d stocks", len(pool_ids))

        # 1. Parse INSERT candidates
        all_insert: list[InsertRow] = []
        per_date: dict[str, int] = {}
        for ds in INSERT_DATE_FILES:
            jp = ARTIFACTS_DIR / f"{ds}.json"
            if not jp.exists():
                logger.warning("JSON not found: %s", jp)
                continue
            rows = parse_twse_json(jp, pool_ids)
            all_insert.extend(rows)
            per_date[ds] = len(rows)
            logger.info("  %s: %d candidate rows", ds, len(rows))

        logger.info("Total INSERT candidates: %d", len(all_insert))

        # Check which INSERT candidates already exist
        with conn.cursor() as cur:
            already = 0
            new_rows = 0
            for r in all_insert:
                cur.execute(
                    "SELECT 1 FROM daily_prices WHERE stock_id=%s AND date=%s LIMIT 1",
                    (r.stock_id, str(r.date)),
                )
                if cur.fetchone():
                    already += 1
                else:
                    new_rows += 1
        logger.info("  Already in Neon (will skip): %d", already)
        logger.info("  New rows to INSERT: %d", new_rows)

        # 2. Fetch DELETE candidates
        del_rows = _fetch_delete_rows(conn)
        logger.info("DELETE candidates (Oct 9 ALL rows): %d", len(del_rows))

        # Write manifests
        _write_delete_manifest(del_rows)
        _write_insert_manifest(all_insert)
        logger.info("Manifests written to %s", ARTIFACTS_DIR)

        # Summary per date
        print("\n=== DRY-RUN SUMMARY ===")
        print(f"Pool: {len(pool_ids)} stocks")
        print("\nINSERT candidates by date:")
        for ds, cnt in sorted(per_date.items()):
            print(f"  {ds[:4]}-{ds[4:6]}-{ds[6:]}: {cnt} pool rows in JSON")
        print(f"\nTotal INSERT candidates: {len(all_insert)}")
        print(f"  Already exist (skip): {already}")
        print(f"  New rows:            {new_rows}")
        print(f"\nDELETE (Oct 9) ALL rows: {len(del_rows)}")
        print("\nManifests:")
        print(f"  DELETE: {DELETE_MANIFEST}")
        print(f"  INSERT: {INSERT_MANIFEST}")
        print("\nREADY FOR: --execute (requires explicit authorization)")

    finally:
        conn.close()


# ── Execute ───────────────────────────────────────────────────────


def cmd_execute() -> None:
    import psycopg2

    if not DELETE_MANIFEST.exists() or not INSERT_MANIFEST.exists():
        raise RuntimeError("Run --dry-run first to generate manifests")

    logger.info("=== EXECUTE ===")
    manifest_del = _load_delete_manifest()
    logger.info("Loaded DELETE manifest: %d rows", len(manifest_del))

    conn = psycopg2.connect(_get_neon_url())
    conn.autocommit = False
    try:
        pool_ids = _get_pool_ids(conn)

        # Verify DELETE manifest against live Neon data
        _verify_delete_manifest(conn, manifest_del)

        # Re-parse INSERT rows
        all_insert: list[InsertRow] = []
        for ds in INSERT_DATE_FILES:
            jp = ARTIFACTS_DIR / f"{ds}.json"
            if not jp.exists():
                continue
            all_insert.extend(parse_twse_json(jp, pool_ids))

        logger.info("INSERT candidates: %d", len(all_insert))
        logger.info("DELETE targets: %d (Oct 9)", len(manifest_del))

        # === Single Neon transaction ===
        inserted_ids: list[int] = []
        deleted_ids: list[int] = []

        with conn.cursor() as cur:
            # 1. INSERT OR IGNORE with RETURNING
            for r in all_insert:
                cur.execute(
                    """
                    INSERT INTO daily_prices
                        (stock_id, date, open, high, low, close, volume, amount, change_pct)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (stock_id, date) DO NOTHING
                    RETURNING id
                    """,
                    (
                        r.stock_id,
                        str(r.date),
                        r.open,
                        r.high,
                        r.low,
                        r.close,
                        r.volume,
                        r.amount,
                        r.change_pct,
                    ),
                )
                row = cur.fetchone()
                if row:
                    inserted_ids.append(row[0])

            # 2. DELETE by fixed manifest id list (精確刪除)
            for mrow in manifest_del:
                # 逐筆確認欄位一致
                cur.execute(
                    """
                    SELECT id, open, high, low, close, volume, amount, change_pct
                    FROM daily_prices WHERE id = %s AND date = %s
                    """,
                    (mrow.id, str(TARGET_DELETE_DATE)),
                )
                live = cur.fetchone()
                if live is None:
                    raise RuntimeError(f"Row id={mrow.id} not found in Neon — aborting")
                live_hash = _row_hash(
                    live[0],
                    mrow.stock_id,
                    TARGET_DELETE_DATE,
                    live[1],
                    live[2],
                    live[3],
                    live[4],
                    live[5],
                    live[6],
                    live[7],
                )
                if live_hash != mrow.row_hash:
                    raise RuntimeError(
                        f"Hash mismatch for id={mrow.id}: "
                        f"manifest={mrow.row_hash} live={live_hash} — aborting"
                    )
                cur.execute(
                    "DELETE FROM daily_prices WHERE id = %s AND date = %s RETURNING id",
                    (mrow.id, str(TARGET_DELETE_DATE)),
                )
                deleted = cur.fetchone()
                if deleted:
                    deleted_ids.append(deleted[0])

        conn.commit()
        logger.info("Transaction committed")
        logger.info(
            "Inserted: %d rows, Deleted: %d rows", len(inserted_ids), len(deleted_ids)
        )

        _write_execution_log(inserted_ids, deleted_ids)
        logger.info("Execution log: %s", EXECUTION_LOG)

        print("\n=== EXECUTE COMPLETE ===")
        print(f"Inserted: {len(inserted_ids)} rows")
        print(f"Deleted:  {len(deleted_ids)} rows (Oct 9)")
        print(f"Log: {EXECUTION_LOG}")

    except Exception as e:
        conn.rollback()
        logger.error("Transaction rolled back: %s", e)
        raise
    finally:
        conn.close()


# ── Rollback ──────────────────────────────────────────────────────


def cmd_rollback() -> None:
    import psycopg2

    inserted_ids, deleted_ids = _load_execution_log()
    manifest_del = _load_delete_manifest()
    del_by_id = {r.id: r for r in manifest_del}

    logger.info("=== ROLLBACK ===")
    logger.info("Will DELETE inserted: %d rows", len(inserted_ids))
    logger.info("Will INSERT back deleted: %d rows", len(deleted_ids))

    conn = psycopg2.connect(_get_neon_url())
    conn.autocommit = False
    try:
        with conn.cursor() as cur:
            # Delete the inserted rows
            for id_ in inserted_ids:
                cur.execute("DELETE FROM daily_prices WHERE id = %s", (id_,))

            # Re-insert the deleted rows using manifest
            for id_ in deleted_ids:
                r = del_by_id.get(id_)
                if r is None:
                    raise RuntimeError(
                        f"id={id_} not in delete manifest — cannot restore"
                    )
                cur.execute(
                    """
                    INSERT INTO daily_prices
                        (id, stock_id, date, open, high, low, close, volume, amount, change_pct)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (id) DO NOTHING
                    """,
                    (
                        r.id,
                        r.stock_id,
                        str(r.date),
                        r.open,
                        r.high,
                        r.low,
                        r.close,
                        r.volume,
                        r.amount,
                        r.change_pct,
                    ),
                )

        conn.commit()
        logger.info("Rollback committed")
        print("\n=== ROLLBACK COMPLETE ===")
        print(f"Deleted (re-removed inserts): {len(inserted_ids)}")
        print(f"Re-inserted (restored deletes): {len(deleted_ids)}")

    except Exception as e:
        conn.rollback()
        logger.error("Rollback transaction failed: %s", e)
        raise
    finally:
        conn.close()


# ── CLI ───────────────────────────────────────────────────────────


def main() -> None:
    from dotenv import load_dotenv

    # Load .env from stock_platform (sibling to worktree parent)
    _env = REPO_ROOT.parent.parent / "stock_platform" / ".env"
    if _env.exists():
        load_dotenv(_env)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
    )

    parser = argparse.ArgumentParser(description="Oct 9 recovery script")
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--dry-run",
        action="store_true",
        default=True,
        help="Generate manifests only (default)",
    )
    group.add_argument(
        "--execute",
        action="store_true",
        help="Execute Neon transaction (requires manifests + authorization)",
    )
    group.add_argument(
        "--rollback", action="store_true", help="Rollback using execution_log.csv"
    )
    args = parser.parse_args()

    if args.execute:
        cmd_execute()
    elif args.rollback:
        cmd_rollback()
    else:
        cmd_dry_run()


if __name__ == "__main__":
    main()
