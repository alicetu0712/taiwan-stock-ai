"""
apply_stock_exclusions.py — Apply is_excluded=True for 102 verified non-tradable stocks.

Authorization: Task D (Session final delivery)
- 3 ETFs, 10 TDRs, 86 likely-delisted, 3 recently-delisted
- Verified via TWSE t187ap03_L (official 1,098 common stocks list)
- ALL 102 absent from t187ap03_L → confirmed non-common-stock or delisted
- Writes ONLY is_excluded=True; never writes delisted_date (not officially verified)

Usage:
  python3 scripts/apply_stock_exclusions.py --dry-run   # preview
  python3 scripts/apply_stock_exclusions.py             # apply to SQLite
  python3 scripts/apply_stock_exclusions.py --neon      # apply to Neon (requires NEON_URL)
"""

import argparse
import json
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("apply_exclusions")

MANIFEST_PATH = Path(__file__).resolve().parent / "stock_exclusion_manifest.json"
_SCRATCHPAD_MANIFEST = Path(
    "/private/tmp/claude-501/-Users-alicetu-Desktop-Antigravity/"
    "0ed6b121-c38d-423d-aede-7d6ae302e9fc/scratchpad/exclusion_manifest.json"
)


def _load_manifest() -> list[dict]:
    for path in [MANIFEST_PATH, _SCRATCHPAD_MANIFEST]:
        if path.exists():
            with open(path) as f:
                data = json.load(f)
            logger.info(f"Loaded manifest from {path}: {len(data)} entries")
            return data
    raise FileNotFoundError(
        f"Manifest not found at {MANIFEST_PATH} or scratchpad. "
        "Copy exclusion_manifest.json to data/ first."
    )


def apply_exclusions(session, manifest: list[dict], dry_run: bool = False) -> dict:
    from src.database import Stock

    stats = {"found": 0, "already_excluded": 0, "applied": 0, "not_found": 0}
    not_found = []

    for entry in manifest:
        sid = entry["stock_id"]
        stock = session.query(Stock).filter_by(stock_id=sid).first()
        if stock is None:
            stats["not_found"] += 1
            not_found.append(sid)
            logger.debug(f"  {sid}: not in DB, skipping")
            continue

        stats["found"] += 1
        if getattr(stock, "is_excluded", None) is True:
            stats["already_excluded"] += 1
            continue

        if not dry_run:
            stock.is_excluded = True
            # NEVER write delisted_date — not officially verified
        stats["applied"] += 1
        logger.debug(
            f"  {sid} {stock.name} [{entry['category']}]: {'would set' if dry_run else 'set'} is_excluded=True"
        )

    if not dry_run and stats["applied"] > 0:
        session.commit()

    if not_found:
        logger.warning(
            f"  {len(not_found)} stock_ids not in DB: {not_found[:10]}{'...' if len(not_found)>10 else ''}"
        )

    return stats


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--dry-run", action="store_true", help="Preview only, no writes"
    )
    parser.add_argument(
        "--neon", action="store_true", help="Apply to Neon (requires NEON_URL)"
    )
    args = parser.parse_args()

    manifest = _load_manifest()

    # Category breakdown
    from collections import Counter

    cats = Counter(e["category"] for e in manifest)
    logger.info(f"Manifest: {dict(cats)}")

    if args.dry_run:
        logger.info("DRY RUN — no changes will be written")

    if args.neon:
        import os

        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker

        neon_url = os.environ.get("NEON_URL", "")
        if not neon_url:
            logger.error("NEON_URL not set")
            sys.exit(1)
        url = neon_url.replace("postgres://", "postgresql://", 1)
        engine = create_engine(
            url, pool_pre_ping=True, connect_args={"sslmode": "require"}
        )
    else:
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker

        from config import DB_PATH

        engine = create_engine(f"sqlite:///{DB_PATH}")

    from sqlalchemy.orm import sessionmaker

    Session = sessionmaker(bind=engine)
    session = Session()

    try:
        stats = apply_exclusions(session, manifest, dry_run=args.dry_run)
    finally:
        session.close()

    target = "Neon" if args.neon else "SQLite"
    mode = "DRY RUN" if args.dry_run else "APPLIED"
    logger.info(
        f"\n{mode} to {target}: "
        f"found={stats['found']}, applied={stats['applied']}, "
        f"already_excluded={stats['already_excluded']}, not_found={stats['not_found']}"
    )
    if not args.dry_run and stats["applied"] > 0:
        logger.info("Next step: run sync_to_neon.py to propagate exclusions to Neon")


if __name__ == "__main__":
    main()
