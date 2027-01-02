"""
recovery_oct9.py — Oct 8 replace + Oct 9 delete + gap backfill

在同一個 Neon transaction 中執行三項操作（任一步失敗整體 rollback）：
  1. INSERT：官方 TWSE MI_INDEX 資料補缺口（23 個交易日 JSON 檔案）
  2. DELETE：Oct 9（國慶日補假）的污染資料（固定 delete_manifest.csv）
  3. REPLACE Oct 8（數值錯標）：
       a. DELETE 現有 7,723 列（oct8_delete_manifest.csv）
       b. INSERT 官方 TWSE Oct 8 正確資料 721 列（oct8_insert_manifest.csv）

Modes:
  --dry-run    讀 Neon 生成 manifests，不寫入 DB（預設）
  --execute    執行 Neon transaction（必須先存在 manifests）
  --rollback   根據 execution_log.csv 還原（DELETE 已插入 / INSERT 已刪除）

Sources:
  artifacts/oct9_recovery/*.json
    TWSE MI_INDEX tables[8] 官方原始資料（gap 補缺）
    SHA256 見 artifacts/oct9_recovery/source_manifest.json

  /Users/alicetu/Desktop/Antigravity/artifacts/oct9_recovery/oct8_insert_manifest.csv
    Oct 8 官方正確資料（721 pool 股票，來源 20261008_ALL.json table[8]）

DELETE targets:
  Oct 9: date = 2026-10-09，全部 7,101 列（delete_manifest.csv）
  Oct 8: date = 2026-10-08，全部 7,723 列（oct8_delete_manifest.csv）
  禁止以動態 stocks 集合批次 DELETE

Rollback:
  根據 execution_log.csv 的 PK 清單精確還原
  INSERT 段：DELETE by id
  DELETE 段：INSERT 原始欄位值（來自 delete_manifest / oct8_delete_manifest）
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
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

# ── 常數 ─────────────────────────────────────────────────────────

TARGET_DELETE_DATE = datetime.date(2026, 10, 9)
TARGET_REPLACE_DATE = datetime.date(2026, 10, 8)
_VOLUME_DIVISOR = 1_000
_AMOUNT_DIVISOR = 1_000_000

REPO_ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS_DIR = REPO_ROOT / "artifacts" / "oct9_recovery"
# Manifests write to permanent location outside production
MANIFEST_DIR = Path("/Users/alicetu/Desktop/Antigravity/artifacts/oct9_recovery")
DELETE_MANIFEST = MANIFEST_DIR / "delete_manifest.csv"
INSERT_MANIFEST = MANIFEST_DIR / "insert_manifest.csv"
OCT8_DELETE_MANIFEST = MANIFEST_DIR / "oct8_delete_manifest.csv"
OCT8_INSERT_MANIFEST = MANIFEST_DIR / "oct8_insert_manifest.csv"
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
class Oct8InsertRow:
    """Oct 8 official replacement row (from pre-built manifest)."""

    stock_id: str
    date: datetime.date
    open: Optional[float]
    high: Optional[float]
    low: Optional[float]
    close: float
    volume: Optional[float]
    amount: Optional[float]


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
    # Normalize: None (psycopg2 NULL) and "" (CSV empty cell) both → "".
    # This ensures manifest build (psycopg2 path) and verification (same path)
    # produce identical hashes regardless of whether fields are NULL.
    def _n(x):
        return "" if x is None else x

    s = f"{id_}|{stock_id}|{date_}|{_n(o)}|{_n(h)}|{_n(low_)}|{_n(c)}|{_n(v)}|{_n(a)}|{_n(cp)}"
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
        raise RuntimeError(
            "NEON_URL / DATABASE_URL not set — cannot connect to Neon. "
            "Ensure .env is present and contains NEON_URL."
        )
    return url.replace("postgres://", "postgresql://", 1)


def _get_pool_ids(conn) -> set[str]:
    with conn.cursor() as cur:
        cur.execute("SELECT stock_id FROM stocks WHERE is_excluded = false")
        return {r[0] for r in cur.fetchall()}


def _fetch_delete_rows(conn, target_date: datetime.date) -> list[NeonRow]:
    """Neon から指定日の全部列（含非pool）を取得。"""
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
            (str(target_date),),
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
_OCT8_INSERT_FIELDS = [
    "stock_id",
    "date",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "amount",
    "row_hash",
]
_EXEC_FIELDS = ["op", "id", "stock_id", "date", "op_group"]


def _write_delete_manifest(rows: list[NeonRow], path: Path) -> None:
    with path.open("w", newline="") as f:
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


def _load_delete_manifest(path: Path, expected_date: datetime.date) -> list[NeonRow]:
    if not path.exists():
        raise FileNotFoundError(f"Delete manifest not found: {path}")
    rows = []
    with path.open() as f:
        for row in csv.DictReader(f):
            d = row["date"]
            date_ = datetime.date.fromisoformat(str(d)) if isinstance(d, str) else d
            if date_ != expected_date:
                raise ValueError(
                    f"Manifest date mismatch: got {date_}, expected {expected_date} in {path}"
                )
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


def _load_oct8_insert_manifest() -> list[Oct8InsertRow]:
    """Load the pre-built Oct 8 insert manifest (official TWSE data, pool only)."""
    if not OCT8_INSERT_MANIFEST.exists():
        raise FileNotFoundError(
            f"Oct 8 insert manifest not found: {OCT8_INSERT_MANIFEST}"
        )
    rows = []
    with OCT8_INSERT_MANIFEST.open() as f:
        for row in csv.DictReader(f):
            rows.append(
                Oct8InsertRow(
                    stock_id=row["stock_id"],
                    date=datetime.date.fromisoformat(row["date"]),
                    open=float(row["open"]) if row["open"] else None,
                    high=float(row["high"]) if row["high"] else None,
                    low=float(row["low"]) if row["low"] else None,
                    close=float(row["close"]),
                    volume=float(row["volume"]) if row["volume"] else None,
                    amount=float(row["amount"]) if row["amount"] else None,
                )
            )
    if rows and rows[0].date != TARGET_REPLACE_DATE:
        raise ValueError(
            f"Oct8 insert manifest date mismatch: "
            f"got {rows[0].date}, expected {TARGET_REPLACE_DATE}"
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


def _write_execution_log(
    gap_insert_ids: list[int],
    oct9_deleted_ids: list[int],
    oct8_deleted_ids: list[int],
    oct8_insert_ids: list[int],
) -> None:
    with EXECUTION_LOG.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=_EXEC_FIELDS)
        w.writeheader()
        for id_ in gap_insert_ids:
            w.writerow(
                {
                    "op": "INSERT",
                    "id": id_,
                    "stock_id": "",
                    "date": "",
                    "op_group": "gap",
                }
            )
        for id_ in oct9_deleted_ids:
            w.writerow(
                {
                    "op": "DELETE",
                    "id": id_,
                    "stock_id": "",
                    "date": "",
                    "op_group": "oct9",
                }
            )
        for id_ in oct8_deleted_ids:
            w.writerow(
                {
                    "op": "DELETE",
                    "id": id_,
                    "stock_id": "",
                    "date": "",
                    "op_group": "oct8",
                }
            )
        for id_ in oct8_insert_ids:
            w.writerow(
                {
                    "op": "INSERT",
                    "id": id_,
                    "stock_id": "",
                    "date": "",
                    "op_group": "oct8_replace",
                }
            )


def _load_execution_log() -> tuple[list[int], list[int], list[int], list[int]]:
    if not EXECUTION_LOG.exists():
        raise FileNotFoundError(f"Execution log not found: {EXECUTION_LOG}")
    gap_inserts, oct9_deletes, oct8_deletes, oct8_inserts = [], [], [], []
    with EXECUTION_LOG.open() as f:
        for row in csv.DictReader(f):
            op = row["op"]
            group = row.get("op_group", "")
            id_ = int(row["id"])
            if op == "INSERT" and group == "gap":
                gap_inserts.append(id_)
            elif op == "DELETE" and group == "oct9":
                oct9_deletes.append(id_)
            elif op == "DELETE" and group == "oct8":
                oct8_deletes.append(id_)
            elif op == "INSERT" and group == "oct8_replace":
                oct8_inserts.append(id_)
    return gap_inserts, oct9_deletes, oct8_deletes, oct8_inserts


# ── Manifest 驗證 ─────────────────────────────────────────────────


def _verify_delete_manifest(
    conn, manifest_rows: list[NeonRow], target_date: datetime.date, label: str
) -> None:
    """確認 Neon 現有資料與 manifest 完全一致；任何差異均 raise。"""
    live = _fetch_delete_rows(conn, target_date)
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
        raise RuntimeError(
            f"{label} manifest verification FAILED:\n" + "\n".join(errors)
        )

    logger.info("%s manifest verified: %d rows match Neon", label, len(manifest_rows))


# ── Manifest metadata ─────────────────────────────────────────────

_META_SUFFIX = ".meta.json"


def _db_host(neon_url: str) -> str:
    try:
        return urlparse(neon_url).hostname or "unknown"
    except Exception:
        return "unknown"


def _get_head_commit() -> str:
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def _check_clean_worktree() -> None:
    result = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    if result.stdout.strip():
        raise RuntimeError(
            "--dry-run requires a clean worktree (no uncommitted changes):\n"
            + result.stdout.rstrip()
        )


def _write_manifest_meta(
    manifest_path: Path, *, commit: str, source_db: str, row_count: int
) -> None:
    meta = {
        "generated_commit": commit,
        "generated_at": datetime.datetime.now(datetime.timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        ),
        "source_db": source_db,
        "row_count": row_count,
    }
    Path(str(manifest_path) + _META_SUFFIX).write_text(
        json.dumps(meta, indent=2) + "\n"
    )


def _check_manifest_meta(manifest_path: Path, current_commit: str) -> None:
    meta_path = Path(str(manifest_path) + _META_SUFFIX)
    if not meta_path.exists():
        raise RuntimeError(
            f"Manifest metadata missing: {meta_path.name} — re-run --dry-run first."
        )
    meta = json.loads(meta_path.read_text())
    gen_commit = meta.get("generated_commit", "")
    if gen_commit != current_commit:
        raise RuntimeError(
            f"Manifest commit mismatch ({manifest_path.name}): "
            f"generated at {gen_commit[:12]}, current HEAD {current_commit[:12]}. "
            "Re-run --dry-run to regenerate manifests."
        )


# ── Dry-run ───────────────────────────────────────────────────────


def cmd_dry_run() -> None:
    import psycopg2

    _check_clean_worktree()
    commit = _get_head_commit()

    logger.info("=== DRY-RUN ===")
    logger.info("Commit: %s", commit[:12])
    neon_url = _get_neon_url()
    db_host = _db_host(neon_url)
    conn = psycopg2.connect(neon_url)
    try:
        pool_ids = _get_pool_ids(conn)
        logger.info("Analysis pool: %d stocks", len(pool_ids))

        # 1. Parse gap INSERT candidates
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

        logger.info("Total gap INSERT candidates: %d", len(all_insert))

        # Check which gap INSERT candidates already exist
        with conn.cursor() as cur:
            already = 0
            new_gap = 0
            for r in all_insert:
                cur.execute(
                    "SELECT 1 FROM daily_prices WHERE stock_id=%s AND date=%s LIMIT 1",
                    (r.stock_id, str(r.date)),
                )
                if cur.fetchone():
                    already += 1
                else:
                    new_gap += 1
        logger.info("  Already in Neon (will skip): %d", already)
        logger.info("  New gap rows to INSERT: %d", new_gap)

        # 2. Fetch DELETE candidates (Oct 9)
        del_rows_oct9 = _fetch_delete_rows(conn, TARGET_DELETE_DATE)
        logger.info("DELETE candidates (Oct 9 ALL rows): %d", len(del_rows_oct9))

        # 3. Oct 8 replace candidates
        del_rows_oct8 = _fetch_delete_rows(conn, TARGET_REPLACE_DATE)
        logger.info("DELETE candidates (Oct 8 ALL rows): %d", len(del_rows_oct8))

        oct8_insert_rows = _load_oct8_insert_manifest()
        logger.info("Oct 8 official INSERT (pool only): %d rows", len(oct8_insert_rows))

        # Write manifests + metadata
        _write_delete_manifest(del_rows_oct9, DELETE_MANIFEST)
        _write_insert_manifest(all_insert)
        _write_delete_manifest(del_rows_oct8, OCT8_DELETE_MANIFEST)
        _write_manifest_meta(
            DELETE_MANIFEST,
            commit=commit,
            source_db=db_host,
            row_count=len(del_rows_oct9),
        )
        _write_manifest_meta(
            INSERT_MANIFEST, commit=commit, source_db=db_host, row_count=len(all_insert)
        )
        _write_manifest_meta(
            OCT8_DELETE_MANIFEST,
            commit=commit,
            source_db=db_host,
            row_count=len(del_rows_oct8),
        )
        _write_manifest_meta(
            OCT8_INSERT_MANIFEST,
            commit=commit,
            source_db=db_host,
            row_count=len(oct8_insert_rows),
        )
        logger.info("Manifests written to %s", MANIFEST_DIR)

        # Summary
        print("\n=== DRY-RUN SUMMARY ===")
        print(f"Commit: {commit}")
        print(f"Pool: {len(pool_ids)} stocks")
        print("\nGAP INSERT candidates by date:")
        for ds, cnt in sorted(per_date.items()):
            print(f"  {ds[:4]}-{ds[4:6]}-{ds[6:]}: {cnt} pool rows in JSON")
        print(f"\nTotal gap INSERT candidates: {len(all_insert)}")
        print(f"  Already exist (skip): {already}")
        print(f"  New rows:            {new_gap}")
        print(f"\nDELETE (Oct 9) ALL rows:     {len(del_rows_oct9)}")
        print("\nOct 8 REPLACE:")
        print(f"  DELETE existing rows:        {len(del_rows_oct8)}")
        print(f"  INSERT official rows:        {len(oct8_insert_rows)}")
        print("\nManifests:")
        print(f"  DELETE (Oct9): {DELETE_MANIFEST}")
        print(f"  INSERT (gap):  {INSERT_MANIFEST}")
        print(f"  DELETE (Oct8): {OCT8_DELETE_MANIFEST}")
        print(f"  INSERT (Oct8): {OCT8_INSERT_MANIFEST}")
        print("\nREADY FOR: --execute (requires explicit authorization)")

    finally:
        conn.close()


# ── Execute ───────────────────────────────────────────────────────


def cmd_execute() -> None:
    import psycopg2

    for mf in (
        DELETE_MANIFEST,
        INSERT_MANIFEST,
        OCT8_DELETE_MANIFEST,
        OCT8_INSERT_MANIFEST,
    ):
        if not mf.exists():
            raise RuntimeError(f"Manifest not found: {mf} — run --dry-run first")

    current_commit = _get_head_commit()
    for mf in (
        DELETE_MANIFEST,
        INSERT_MANIFEST,
        OCT8_DELETE_MANIFEST,
        OCT8_INSERT_MANIFEST,
    ):
        _check_manifest_meta(mf, current_commit)

    logger.info("=== EXECUTE ===")
    manifest_del_oct9 = _load_delete_manifest(DELETE_MANIFEST, TARGET_DELETE_DATE)
    logger.info("Loaded DELETE manifest (Oct9): %d rows", len(manifest_del_oct9))

    manifest_del_oct8 = _load_delete_manifest(OCT8_DELETE_MANIFEST, TARGET_REPLACE_DATE)
    logger.info("Loaded DELETE manifest (Oct8): %d rows", len(manifest_del_oct8))

    oct8_insert_rows = _load_oct8_insert_manifest()
    logger.info("Loaded Oct8 INSERT manifest: %d rows", len(oct8_insert_rows))

    conn = psycopg2.connect(_get_neon_url())
    conn.autocommit = False
    try:
        pool_ids = _get_pool_ids(conn)

        # Verify both DELETE manifests against live Neon data
        _verify_delete_manifest(conn, manifest_del_oct9, TARGET_DELETE_DATE, "Oct9")
        _verify_delete_manifest(conn, manifest_del_oct8, TARGET_REPLACE_DATE, "Oct8")

        # Re-parse gap INSERT rows
        all_insert: list[InsertRow] = []
        for ds in INSERT_DATE_FILES:
            jp = ARTIFACTS_DIR / f"{ds}.json"
            if not jp.exists():
                continue
            all_insert.extend(parse_twse_json(jp, pool_ids))

        logger.info("Gap INSERT candidates: %d", len(all_insert))
        logger.info(
            "DELETE targets: %d (Oct 9) + %d (Oct 8)",
            len(manifest_del_oct9),
            len(manifest_del_oct8),
        )
        logger.info("Oct 8 official INSERT: %d", len(oct8_insert_rows))

        # === Single Neon transaction ===
        gap_insert_ids: list[int] = []
        oct9_deleted_ids: list[int] = []
        oct8_deleted_ids: list[int] = []
        oct8_insert_ids: list[int] = []

        with conn.cursor() as cur:
            # 1. Gap INSERT OR IGNORE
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
                    gap_insert_ids.append(row[0])

            # 2. DELETE Oct 9 by manifest id list
            for mrow in manifest_del_oct9:
                cur.execute(
                    """
                    SELECT id, open, high, low, close, volume, amount, change_pct
                    FROM daily_prices WHERE id = %s AND date = %s
                    """,
                    (mrow.id, str(TARGET_DELETE_DATE)),
                )
                live = cur.fetchone()
                if live is None:
                    raise RuntimeError(
                        f"Oct9 row id={mrow.id} not found in Neon — aborting"
                    )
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
                        f"Oct9 hash mismatch id={mrow.id}: "
                        f"manifest={mrow.row_hash} live={live_hash} — aborting"
                    )
                cur.execute(
                    "DELETE FROM daily_prices WHERE id = %s AND date = %s RETURNING id",
                    (mrow.id, str(TARGET_DELETE_DATE)),
                )
                deleted = cur.fetchone()
                if deleted:
                    oct9_deleted_ids.append(deleted[0])

            # 3. DELETE Oct 8 by manifest id list
            for mrow in manifest_del_oct8:
                cur.execute(
                    """
                    SELECT id, open, high, low, close, volume, amount, change_pct
                    FROM daily_prices WHERE id = %s AND date = %s
                    """,
                    (mrow.id, str(TARGET_REPLACE_DATE)),
                )
                live = cur.fetchone()
                if live is None:
                    raise RuntimeError(
                        f"Oct8 row id={mrow.id} not found in Neon — aborting"
                    )
                live_hash = _row_hash(
                    live[0],
                    mrow.stock_id,
                    TARGET_REPLACE_DATE,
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
                        f"Oct8 hash mismatch id={mrow.id}: "
                        f"manifest={mrow.row_hash} live={live_hash} — aborting"
                    )
                cur.execute(
                    "DELETE FROM daily_prices WHERE id = %s AND date = %s RETURNING id",
                    (mrow.id, str(TARGET_REPLACE_DATE)),
                )
                deleted = cur.fetchone()
                if deleted:
                    oct8_deleted_ids.append(deleted[0])

            # 4. INSERT official Oct 8 data (pool only)
            for r in oct8_insert_rows:
                cur.execute(
                    """
                    INSERT INTO daily_prices
                        (stock_id, date, open, high, low, close, volume, amount)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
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
                    ),
                )
                row = cur.fetchone()
                if row:
                    oct8_insert_ids.append(row[0])

        conn.commit()
        logger.info("Transaction committed")
        logger.info(
            "Gap inserted: %d | Oct9 deleted: %d | Oct8 deleted: %d | Oct8 re-inserted: %d",
            len(gap_insert_ids),
            len(oct9_deleted_ids),
            len(oct8_deleted_ids),
            len(oct8_insert_ids),
        )

        _write_execution_log(
            gap_insert_ids, oct9_deleted_ids, oct8_deleted_ids, oct8_insert_ids
        )
        logger.info("Execution log: %s", EXECUTION_LOG)

        print("\n=== EXECUTE COMPLETE ===")
        print(f"Gap inserted:       {len(gap_insert_ids)} rows")
        print(f"Oct 9 deleted:      {len(oct9_deleted_ids)} rows")
        print(f"Oct 8 deleted:      {len(oct8_deleted_ids)} rows (contaminated)")
        print(f"Oct 8 re-inserted:  {len(oct8_insert_ids)} rows (official)")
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

    gap_inserts, oct9_deletes, oct8_deletes, oct8_inserts = _load_execution_log()
    manifest_del_oct9 = _load_delete_manifest(DELETE_MANIFEST, TARGET_DELETE_DATE)
    manifest_del_oct8 = _load_delete_manifest(OCT8_DELETE_MANIFEST, TARGET_REPLACE_DATE)
    del_by_id_oct9 = {r.id: r for r in manifest_del_oct9}
    del_by_id_oct8 = {r.id: r for r in manifest_del_oct8}

    logger.info("=== ROLLBACK ===")
    logger.info("Will DELETE gap-inserted: %d rows", len(gap_inserts))
    logger.info("Will INSERT back Oct9-deleted: %d rows", len(oct9_deletes))
    logger.info("Will INSERT back Oct8-deleted: %d rows", len(oct8_deletes))
    logger.info("Will DELETE Oct8-re-inserted: %d rows", len(oct8_inserts))

    conn = psycopg2.connect(_get_neon_url())
    conn.autocommit = False
    try:
        with conn.cursor() as cur:
            # Delete the gap-inserted rows
            for id_ in gap_inserts:
                cur.execute("DELETE FROM daily_prices WHERE id = %s", (id_,))

            # Re-insert the Oct9-deleted rows
            for id_ in oct9_deletes:
                r = del_by_id_oct9.get(id_)
                if r is None:
                    raise RuntimeError(
                        f"id={id_} not in Oct9 delete manifest — cannot restore"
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

            # Delete the Oct8-re-inserted rows
            for id_ in oct8_inserts:
                cur.execute("DELETE FROM daily_prices WHERE id = %s", (id_,))

            # Re-insert the Oct8-deleted rows
            for id_ in oct8_deletes:
                r = del_by_id_oct8.get(id_)
                if r is None:
                    raise RuntimeError(
                        f"id={id_} not in Oct8 delete manifest — cannot restore"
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
        print(f"Deleted (re-removed gap inserts): {len(gap_inserts)}")
        print(f"Re-inserted (restored Oct9 deletes): {len(oct9_deletes)}")
        print(f"Deleted (re-removed Oct8 re-inserts): {len(oct8_inserts)}")
        print(f"Re-inserted (restored Oct8 contaminated): {len(oct8_deletes)}")

    except Exception as e:
        conn.rollback()
        logger.error("Rollback transaction failed: %s", e)
        raise
    finally:
        conn.close()


# ── CLI ───────────────────────────────────────────────────────────


def main() -> None:
    from dotenv import load_dotenv

    # Load .env from production stock_platform directory (absolute path)
    _env = Path("/Users/alicetu/Desktop/Antigravity/stock_platform/.env")
    if _env.exists():
        load_dotenv(_env)

    # Fail-closed: verify NEON_URL is available before proceeding
    _get_neon_url()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
    )

    parser = argparse.ArgumentParser(
        description="Oct 8 replace + Oct 9 delete + gap backfill recovery"
    )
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
