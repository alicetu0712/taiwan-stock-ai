"""
C3 — T1 sub-state display tests.

Verifies _compute_position_status() distinguishes the two T1 sub-states:
  1. T1 price touched, no partial exit yet (status="open")
  2. T1 price touched, partial exit records exist (status="partially_closed")
     → labelled "未確認是否為 T1 出場"; NOT claimed as "T1 completed per plan"

"partially_closed" only means DB exit records exist — it does NOT mean those exits
correspond to T1. The label explicitly says "未確認是否為 T1 出場".

No DB, no production connections — pure logic tests.
"""

from __future__ import annotations

import pytest


def _make_entry(status: str = "open", sc: str = "AT_T1") -> dict:
    """Minimal enriched-position dict for _compute_position_status."""
    return {
        "status": status,
        "status_code": sc,
        "current_price": 105.0,
        "avg_cost": 90.0,
        "effective_stop": 85.0,
        "effective_t1": 100.0,
        "effective_t2": 120.0,
        "ma20": 102.0,
        "ma60": 98.0,
        "price_stale": False,
    }


def _run(entry: dict) -> dict:
    from dashboard._pages.position import _compute_position_status

    return _compute_position_status(entry, {})


class TestT1StateOpen:
    """T1 price hit, no partial exits yet (status='open')."""

    def test_code_is_at_t1(self):
        result = _run(_make_entry(status="open"))
        assert result["code"] == "AT_T1"

    def test_label_says_no_exit_records(self):
        result = _run(_make_entry(status="open"))
        assert "尚無部分出場紀錄" in result["label"]

    def test_summary_no_exit_records(self):
        result = _run(_make_entry(status="open"))
        assert "尚無部分出場紀錄" in result["summary"]

    def test_summary_mentions_t1_price(self):
        result = _run(_make_entry(status="open"))
        assert "100.00" in result["summary"]

    def test_does_not_claim_completed(self):
        result = _run(_make_entry(status="open"))
        assert "完成" not in result["label"]


class TestT1StatePartiallyClosed:
    """T1 price hit, partial exit records exist (status='partially_closed').
    Label must NOT claim these exits are T1 exits."""

    def test_code_is_at_t1(self):
        result = _run(_make_entry(status="partially_closed"))
        assert result["code"] == "AT_T1"

    def test_label_mentions_partial_records(self):
        result = _run(_make_entry(status="partially_closed"))
        assert "部分出場紀錄" in result["label"]

    def test_label_disclaims_t1_attribution(self):
        # Key requirement: label must NOT claim these are T1 exits
        result = _run(_make_entry(status="partially_closed"))
        assert "未確認是否為 T1 出場" in result["label"]

    def test_summary_mentions_unconfirmed_attribution(self):
        result = _run(_make_entry(status="partially_closed"))
        assert (
            "無法確認是否為 T1 出場" in result["summary"]
            or "未確認是否為 T1 出場" in result["summary"]
        )

    def test_summary_still_mentions_t2(self):
        result = _run(_make_entry(status="partially_closed"))
        assert "T2" in result["summary"]

    def test_does_not_claim_t1_completed(self):
        result = _run(_make_entry(status="partially_closed"))
        assert "T1 出場" not in result["label"].replace("未確認是否為 T1 出場", "")
        assert "依既定計畫完成" not in result["label"]
        assert "依既定計畫完成" not in result["summary"]


class TestT1NoPlanCompletionClaim:
    """Neither status ever claims T1 is 'fully completed per plan'."""

    @pytest.mark.parametrize("status", ["open", "partially_closed"])
    def test_no_plan_completion_claim(self, status):
        result = _run(_make_entry(status=status))
        for key in ("label", "summary"):
            assert "依既定計畫完成" not in result[key]
            assert "T1 已完成" not in result[key]


class TestT1PriceTriggeredByPrice:
    """status_code != AT_T1 but cp >= t1 also triggers the AT_T1 block."""

    def test_price_trigger_open(self):
        entry = _make_entry(status="open", sc="ACTIVE")
        result = _run(entry)
        assert result["code"] == "AT_T1"
        assert "尚無部分出場紀錄" in result["label"]

    def test_price_trigger_partial_has_disclaimer(self):
        entry = _make_entry(status="partially_closed", sc="ACTIVE")
        result = _run(entry)
        assert result["code"] == "AT_T1"
        assert "未確認是否為 T1 出場" in result["label"]


class TestNonT1StatesUnchanged:
    """Ensure C3 did not break other state paths."""

    def test_active_state_unaffected(self):
        entry = {
            "status": "open",
            "status_code": "ACTIVE",
            "current_price": 95.0,
            "avg_cost": 90.0,
            "effective_stop": 85.0,
            "effective_t1": 110.0,
            "effective_t2": 130.0,
            "ma20": 96.0,
            "ma60": 93.0,
            "price_stale": False,
        }
        result = _run(entry)
        assert result["code"] not in (
            "AT_T1",
            "AT_T2",
            "STOP_TRIGGERED",
            "DATA_INSUFFICIENT",
        )

    def test_stop_triggered_unaffected(self):
        entry = {
            "status": "open",
            "status_code": "STOP_TRIGGERED",
            "current_price": 83.0,
            "avg_cost": 90.0,
            "effective_stop": 85.0,
            "effective_t1": 110.0,
            "effective_t2": None,
            "ma20": 84.0,
            "ma60": 90.0,
            "price_stale": False,
        }
        result = _run(entry)
        assert result["code"] == "STOP_TRIGGERED"
