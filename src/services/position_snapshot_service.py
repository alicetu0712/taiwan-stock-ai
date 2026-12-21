"""
position_snapshot_service.py — 每日持倉狀態快照服務 (P4)

職責：
  接收已 enriched 的 ACTUAL 持倉列表，為每筆持倉計算並儲存當日快照。

設計原則：
  - Idempotent: (position_id, snapshot_date) 已存在 → skip，不覆蓋歷史判斷。
  - Fail-soft: 單筆失敗不阻斷批次；所有異常均 log，不靜默吞掉。
  - 純 DB 操作：不依賴 Streamlit。
  - 不回填虛構歷史：snapshot_date 不應早於 computed_at 超過 2 天。
  - 不受新推薦 Guard 影響：此步驟獨立於 main pipeline 推薦邏輯。
"""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, timezone
from typing import Optional

from sqlalchemy.orm import Session

from src.database import PositionDailySnapshot, PositionSnapshotRevision
from src.services.position_analysis_engine import PositionState, compute_position_state

logger = logging.getLogger(__name__)

_MAX_BACKFILL_DAYS = (
    2  # Snapshot date must not be more than this many days before computed_at
)


# ── Public API ─────────────────────────────────────────────────────────────────


def record_daily_snapshots(
    session: Session,
    enriched_positions: list[dict],
    snapshot_date: Optional[date] = None,
    today: Optional[date] = None,
) -> dict:
    """
    Compute and store PositionDailySnapshot for each enriched ACTUAL position.

    Args:
        session:            SQLAlchemy session (caller manages commit/rollback).
        enriched_positions: Output of enrich_positions_full() — each dict has
                            stock_id, position_id, current_price, ma20, ma60,
                            effective_stop, effective_t1, effective_t2,
                            price_stale, etc.
        snapshot_date:      Date to record. Defaults to today.
        today:              Override for calendar calculations. Defaults to today.

    Returns:
        {
            "snapshot_date": str,
            "total": int,
            "inserted": int,
            "skipped": int,   # already exists (idempotent)
            "failed": int,
            "errors": [{"position_id": ..., "stock_id": ..., "error": str}, ...]
        }
    """
    if snapshot_date is None:
        snapshot_date = date.today()
    if today is None:
        today = date.today()

    result = {
        "snapshot_date": snapshot_date.isoformat(),
        "total": len(enriched_positions),
        "inserted": 0,
        "skipped": 0,
        "failed": 0,
        "errors": [],
    }

    for e in enriched_positions:
        position_id = e.get("id")
        stock_id = e.get("stock_id", "?")

        if position_id is None:
            logger.warning(
                "record_daily_snapshots: position missing id, stock_id=%s — skip",
                stock_id,
            )
            result["failed"] += 1
            result["errors"].append(
                {"position_id": None, "stock_id": stock_id, "error": "missing id"}
            )
            continue

        try:
            prev = _load_prev_snapshot(session, position_id, snapshot_date)
            state = compute_position_state(
                e, ta=e.get("_ta"), today=today, prev_snapshot=prev
            )
            outcome = _insert_snapshot(session, position_id, snapshot_date, e, state)
            if outcome == "inserted":
                result["inserted"] += 1
            else:
                result["skipped"] += 1
        except Exception as exc:
            logger.error(
                "record_daily_snapshots: failed pos_id=%s stock=%s date=%s — %s",
                position_id,
                stock_id,
                snapshot_date,
                exc,
                exc_info=True,
            )
            result["failed"] += 1
            result["errors"].append(
                {
                    "position_id": position_id,
                    "stock_id": stock_id,
                    "error": str(exc),
                }
            )

    if result["failed"]:
        logger.warning(
            "record_daily_snapshots: %d/%d positions failed on %s",
            result["failed"],
            result["total"],
            snapshot_date,
        )

    return result


def add_snapshot_revision(
    session: Session,
    snapshot_id: int,
    reason: str,
    changes: dict,
) -> PositionSnapshotRevision:
    """
    Append a revision record to an existing snapshot.
    Does NOT modify the original snapshot row (append-only design).
    """
    rev = PositionSnapshotRevision(
        snapshot_id=snapshot_id,
        reason=reason,
        changes=json.dumps(changes, ensure_ascii=False),
        revised_at=datetime.now(timezone.utc),
    )
    session.add(rev)
    session.flush()
    logger.info(
        "add_snapshot_revision: revision %d added to snapshot %d", rev.id, snapshot_id
    )
    return rev


def get_snapshots_for_position(
    session: Session,
    position_id: int,
    limit: int = 30,
) -> list[dict]:
    """
    Fetch recent snapshots for a position, newest first.
    Returns dicts (not ORM objects) for easier template use.
    """
    rows = (
        session.query(PositionDailySnapshot)
        .filter(PositionDailySnapshot.position_id == position_id)
        .order_by(PositionDailySnapshot.snapshot_date.desc())
        .limit(limit)
        .all()
    )
    return [_snapshot_to_dict(r) for r in rows]


def get_latest_snapshot(
    session: Session,
    position_id: int,
) -> Optional[dict]:
    """Return the most recent snapshot dict for a position, or None."""
    row = (
        session.query(PositionDailySnapshot)
        .filter(PositionDailySnapshot.position_id == position_id)
        .order_by(PositionDailySnapshot.snapshot_date.desc())
        .first()
    )
    return _snapshot_to_dict(row) if row else None


# ── Internal helpers ───────────────────────────────────────────────────────────


def _load_prev_snapshot(
    session: Session, position_id: int, snapshot_date: date
) -> Optional[dict]:
    """Load most recent snapshot before snapshot_date, for delta computation."""
    from sqlalchemy import and_

    row = (
        session.query(PositionDailySnapshot)
        .filter(
            and_(
                PositionDailySnapshot.position_id == position_id,
                PositionDailySnapshot.snapshot_date < snapshot_date,
            )
        )
        .order_by(PositionDailySnapshot.snapshot_date.desc())
        .first()
    )
    return _snapshot_to_dict(row) if row else None


def _insert_snapshot(
    session: Session,
    position_id: int,
    snapshot_date: date,
    e: dict,
    state: PositionState,
) -> str:
    """
    Insert snapshot. Returns "inserted" or "skipped" (already exists).
    Raises on unexpected DB errors.
    """
    # Check existence first (avoids integrity error noise in logs)
    exists = (
        session.query(PositionDailySnapshot.id)
        .filter(
            PositionDailySnapshot.position_id == position_id,
            PositionDailySnapshot.snapshot_date == snapshot_date,
        )
        .first()
    )
    if exists:
        logger.debug(
            "_insert_snapshot: pos_id=%d date=%s already exists — skip",
            position_id,
            snapshot_date,
        )
        return "skipped"

    cp = e.get("current_price")
    mwac = e.get("avg_cost")
    stop = e.get("effective_stop")
    t1 = e.get("effective_t1")
    t2 = e.get("effective_t2")
    ma20 = e.get("ma20")
    ma60 = e.get("ma60")
    prev_cp = e.get("prev_close")  # may be None

    def _pct(a, b):
        if a is None or b is None or b == 0:
            return None
        return round((a - b) / b * 100, 2)

    source_dates = {}
    if e.get("price_date"):
        source_dates["price"] = str(e["price_date"])
    if e.get("chip_latest_date"):
        source_dates["chip"] = str(e["chip_latest_date"])
    if e.get("rev_latest_month"):
        source_dates["revenue"] = str(e["rev_latest_month"])
    if e.get("fin_latest_period"):
        source_dates["financials"] = str(e["fin_latest_period"])

    plan_snap = e.get("original_plan")

    row = PositionDailySnapshot(
        position_id=position_id,
        snapshot_date=snapshot_date,
        remaining_shares=e.get("remaining_shares"),
        status_code=state.code,
        current_price=cp,
        avg_cost=mwac,
        unrealized_pct=_pct(cp, mwac),
        stop_price=stop,
        t1_price=t1,
        t2_price=t2,
        dist_stop_pct=_pct(cp, stop) if cp and stop else None,
        dist_t1_pct=_pct(t1, cp) if cp and t1 else None,
        dist_t2_pct=_pct(t2, cp) if cp and t2 else None,
        ma20=ma20,
        ma60=ma60,
        prev_status_code=state.prev_code,
        status_changed=state.state_changed,
        price_change_pct=_pct(cp, prev_cp) if cp and prev_cp else None,
        decision_rule_version=state.decision_rule_version,
        reason_codes=json.dumps(state.reason_codes, ensure_ascii=False),
        evidence=json.dumps(state.evidence, ensure_ascii=False),
        summary=state.summary,
        risk_factors=json.dumps(state.risk, ensure_ascii=False),
        next_observation=json.dumps(state.next_watch, ensure_ascii=False),
        original_thesis_status=state.original_thesis_status,
        data_quality_status=state.data_quality,
        price_stale=bool(e.get("price_stale")),
        source_dates=(
            json.dumps(source_dates, ensure_ascii=False) if source_dates else None
        ),
        plan_snapshot=json.dumps(plan_snap, ensure_ascii=False) if plan_snap else None,
        computed_at=datetime.now(timezone.utc),
    )
    session.add(row)
    session.flush()
    logger.info(
        "_insert_snapshot: inserted pos_id=%d stock=%s date=%s state=%s",
        position_id,
        e.get("stock_id"),
        snapshot_date,
        state.code,
    )
    return "inserted"


def _snapshot_to_dict(row: Optional[PositionDailySnapshot]) -> Optional[dict]:
    if row is None:
        return None
    return {
        "id": row.id,
        "position_id": row.position_id,
        "snapshot_date": row.snapshot_date.isoformat() if row.snapshot_date else None,
        "remaining_shares": row.remaining_shares,
        "status_code": row.status_code,
        "current_price": row.current_price,
        "avg_cost": row.avg_cost,
        "unrealized_pct": row.unrealized_pct,
        "stop_price": row.stop_price,
        "t1_price": row.t1_price,
        "t2_price": row.t2_price,
        "dist_stop_pct": row.dist_stop_pct,
        "dist_t1_pct": row.dist_t1_pct,
        "dist_t2_pct": row.dist_t2_pct,
        "ma20": row.ma20,
        "ma60": row.ma60,
        "prev_status_code": row.prev_status_code,
        "status_changed": row.status_changed,
        "price_change_pct": row.price_change_pct,
        "decision_rule_version": row.decision_rule_version,
        "reason_codes": _load_json(row.reason_codes, []),
        "evidence": _load_json(row.evidence, {}),
        "summary": row.summary,
        "risk_factors": _load_json(row.risk_factors, []),
        "next_observation": _load_json(row.next_observation, []),
        "original_thesis_status": row.original_thesis_status,
        "data_quality_status": row.data_quality_status,
        "price_stale": row.price_stale,
        "source_dates": _load_json(row.source_dates, {}),
        "plan_snapshot": _load_json(row.plan_snapshot, None),
        "computed_at": row.computed_at.isoformat() if row.computed_at else None,
    }


def _load_json(value, default):
    if value is None:
        return default
    try:
        return json.loads(value)
    except Exception:
        return default
