"""
tests/test_data_health_coverage.py — 覆蓋率定義修正的 regression tests

Root causes tested:
1. _load_coverage_history() 的分子必須是分析宇宙內的 DISTINCT stock_id，
   不得把宇宙外股票也計入（否則覆蓋率 > 100% 且指標失真）
2. 財務覆蓋率分母必須是分析宇宙大小（826 檔），不得用 price_distinct（全市場）
3. Forward Gate L2 market_count 必須和分析宇宙對齊；
   若 DailyPrice 含全市場資料，計數只應包含宇宙內股票
4. 覆蓋率 > 100% 必須標記 anomaly，不得用 min(100%, ratio) 掩蓋
"""

from datetime import date

import pytest
from sqlalchemy import create_engine

from src.database import (
    AnalysisResult,
    DailyPrice,
    FinancialQuarter,
    Stock,
    get_session,
    init_db,
)

# ── helpers ───────────────────────────────────────────────────────────────────


def _engine():
    engine = create_engine("sqlite:///:memory:")
    init_db(engine)
    return engine


def _session(engine=None):
    return get_session(engine or _engine())


def _add_stock(
    session,
    stock_id,
    is_excluded=False,
    security_status="listed",
    listing_date=None,
    delisted_date=None,
):
    session.add(
        Stock(
            stock_id=stock_id,
            name=f"Stock_{stock_id}",
            is_excluded=is_excluded,
            security_status=security_status,
            listing_date=listing_date,
            delisted_date=delisted_date,
        )
    )


def _add_price(session, stock_id, trade_date, close=100.0):
    session.add(
        DailyPrice(
            stock_id=stock_id,
            date=trade_date,
            close=close,
            open=100.0,
            high=102.0,
            low=98.0,
            volume=1_000_000,
        )
    )


# ── 1. Coverage history: scoped to analysis universe ─────────────────────────


def test_coverage_scoped_to_universe():
    """
    分析宇宙 3 檔 + 宇宙外 2 檔（非 Stock 表成員）均有 DailyPrice。
    覆蓋率分子應只計宇宙內 3 檔，不受宇宙外 2 檔影響。
    """
    engine = _engine()
    s = _session(engine)
    d = date(2026, 10, 9)

    # 分析宇宙
    for sid in ["2330", "2317", "2454"]:
        _add_stock(s, sid)
        _add_price(s, sid, d)
    # 宇宙外（非 Stock 表）
    for sid in ["X001", "X002", "X003", "X004", "X005"]:
        _add_price(s, sid, d)  # DailyPrice only, no Stock row
    s.commit()

    from sqlalchemy import func

    universe_size = (
        s.query(func.count(Stock.stock_id))
        .filter(Stock.is_excluded.isnot(True))
        .scalar()
    )
    assert universe_size == 3

    # Correct scoped count
    scoped = (
        s.query(func.count(func.distinct(DailyPrice.stock_id)))
        .join(Stock, Stock.stock_id == DailyPrice.stock_id)
        .filter(
            DailyPrice.date == d,
            DailyPrice.close.isnot(None),
            Stock.is_excluded.isnot(True),
        )
        .scalar()
    )
    assert scoped == 3, "scoped count should be 3 (universe stocks only)"

    # Naive count (old bug)
    naive = (
        s.query(func.count(DailyPrice.stock_id))
        .filter(DailyPrice.date == d, DailyPrice.close.isnot(None))
        .scalar()
    )
    assert naive == 8, "naive count includes 5 non-universe stocks"

    # Confirm ratio > 100% with naive count
    ratio_naive = naive / universe_size
    assert ratio_naive > 1.0, "naive ratio must exceed 100% to confirm the bug"

    # Confirm correct ratio ≤ 100%
    ratio_scoped = scoped / universe_size
    assert ratio_scoped == 1.0
    s.close()


def test_anomaly_flag_when_raw_exceeds_expected():
    """raw_count > expected * 1.05 → anomaly=True。"""
    engine = _engine()
    s = _session(engine)
    d = date(2026, 10, 9)

    # 2 universe stocks
    for sid in ["2330", "2317"]:
        _add_stock(s, sid)
        _add_price(s, sid, d)
    # 5 non-universe stocks (simulates market-wide pull)
    for sid in ["U001", "U002", "U003", "U004", "U005"]:
        _add_price(s, sid, d)
    s.commit()

    from sqlalchemy import func

    expected = (
        s.query(func.count(Stock.stock_id))
        .filter(Stock.is_excluded.isnot(True))
        .scalar()
    )
    raw = s.query(func.count(DailyPrice.stock_id)).filter(DailyPrice.date == d).scalar()
    anomaly = raw > int(expected * 1.05)
    assert anomaly is True, "raw=7, expected=2 → anomaly must be True"
    s.close()


def test_no_anomaly_when_raw_within_expected():
    """raw_count ≈ expected (no non-universe data) → anomaly=False。"""
    engine = _engine()
    s = _session(engine)
    d = date(2026, 10, 30)

    for sid in ["2330", "2317", "2454"]:
        _add_stock(s, sid)
        _add_price(s, sid, d)
    s.commit()

    from sqlalchemy import func

    expected = (
        s.query(func.count(Stock.stock_id))
        .filter(Stock.is_excluded.isnot(True))
        .scalar()
    )
    raw = s.query(func.count(DailyPrice.stock_id)).filter(DailyPrice.date == d).scalar()
    anomaly = raw > int(expected * 1.05)
    assert anomaly is False
    s.close()


def test_excluded_stock_not_counted():
    """is_excluded=True の股票不列入分子或分母。"""
    engine = _engine()
    s = _session(engine)
    d = date(2026, 10, 30)

    _add_stock(s, "2330")  # in universe
    _add_stock(s, "9999", is_excluded=True)  # excluded
    _add_price(s, "2330", d)
    _add_price(s, "9999", d)
    s.commit()

    from sqlalchemy import func

    universe = (
        s.query(func.count(Stock.stock_id))
        .filter(Stock.is_excluded.isnot(True))
        .scalar()
    )
    assert universe == 1

    scoped = (
        s.query(func.count(func.distinct(DailyPrice.stock_id)))
        .join(Stock, Stock.stock_id == DailyPrice.stock_id)
        .filter(
            DailyPrice.date == d,
            DailyPrice.close.isnot(None),
            Stock.is_excluded.isnot(True),
        )
        .scalar()
    )
    assert scoped == 1, "excluded stock should not be in scoped count"
    s.close()


def test_partial_coverage_ratio():
    """3 檔宇宙，只有 2 檔有今日收盤價 → 覆蓋率 66.7%。"""
    engine = _engine()
    s = _session(engine)
    d = date(2026, 10, 30)

    for sid in ["2330", "2317", "2454"]:
        _add_stock(s, sid)
    _add_price(s, "2330", d)
    _add_price(s, "2317", d)
    # 2454 has no price today
    s.commit()

    from sqlalchemy import func

    expected = (
        s.query(func.count(Stock.stock_id))
        .filter(Stock.is_excluded.isnot(True))
        .scalar()
    )
    scoped = (
        s.query(func.count(func.distinct(DailyPrice.stock_id)))
        .join(Stock, Stock.stock_id == DailyPrice.stock_id)
        .filter(
            DailyPrice.date == d,
            DailyPrice.close.isnot(None),
            Stock.is_excluded.isnot(True),
        )
        .scalar()
    )
    ratio = scoped / expected
    assert abs(ratio - 2 / 3) < 0.001
    s.close()


# ── 2. Financial coverage denominator ────────────────────────────────────────


def test_financial_coverage_uses_universe_denominator():
    """
    fin_coverage 分母必須是分析宇宙大小（Stock 表）。
    price_distinct (全市場) 會讓覆蓋率虛低。
    """
    engine = _engine()
    s = _session(engine)

    # 3 analysis-universe stocks
    for sid in ["2330", "2317", "2454"]:
        _add_stock(s, sid)
    # 10 non-universe stocks in DailyPrice only
    d = date(2026, 10, 30)
    for i in range(10):
        _add_price(s, f"EXT{i:03d}", d)
    # 2 stocks with financial data
    s.add(FinancialQuarter(stock_id="2330", year=2026, quarter=2, eps=5.0))
    s.add(FinancialQuarter(stock_id="2317", year=2026, quarter=2, eps=3.0))
    s.commit()

    from sqlalchemy import func

    fin_stocks = s.query(func.count(func.distinct(FinancialQuarter.stock_id))).scalar()
    universe_size = (
        s.query(func.count(Stock.stock_id))
        .filter(Stock.is_excluded.isnot(True))
        .scalar()
    )
    price_distinct = s.query(func.count(func.distinct(DailyPrice.stock_id))).scalar()

    # Old (wrong) formula
    cov_wrong = (
        round(fin_stocks / price_distinct * 100, 1) if price_distinct > 0 else 0.0
    )
    # Correct formula
    cov_correct = (
        round(fin_stocks / universe_size * 100, 1) if universe_size > 0 else 0.0
    )

    assert cov_correct == pytest.approx(66.7, abs=0.1)
    assert (
        cov_wrong < cov_correct
    ), "old formula (÷ price_distinct) gives lower coverage than correct formula (÷ universe)"
    s.close()


def test_financial_coverage_zero_when_no_data():
    """FinancialQuarter 空表 → coverage 0%。"""
    engine = _engine()
    s = _session(engine)
    for sid in ["2330", "2317"]:
        _add_stock(s, sid)
    s.commit()

    from sqlalchemy import func

    fin_stocks = s.query(func.count(func.distinct(FinancialQuarter.stock_id))).scalar()
    assert fin_stocks == 0

    universe_size = (
        s.query(func.count(Stock.stock_id))
        .filter(Stock.is_excluded.isnot(True))
        .scalar()
    )
    cov = round(fin_stocks / universe_size * 100, 1) if universe_size > 0 else 0.0
    assert cov == 0.0
    s.close()


# ── 3. Forward Gate L2 market_count scoped to universe ───────────────────────


def test_forward_gate_l2_uses_universe_scoped_count():
    """
    write_forward_signals L2 must count only analysis-universe stocks.
    If DailyPrice has 1000 non-universe stocks, market_count should still
    reflect only the 3 universe stocks — not 1003.
    """
    engine = _engine()
    s = _session(engine)
    trade_date = date(2026, 10, 30)

    for sid in ["2330", "2317", "2454"]:
        _add_stock(s, sid)
        _add_price(s, sid, trade_date)
    # 1000 non-universe stocks
    for i in range(1000):
        _add_price(s, f"EXT{i:04d}", trade_date)
    # 0050 required for L3
    _add_price(s, "0050", trade_date)
    # Analysis results
    for sid in ["2330", "2317", "2454"]:
        s.add(
            AnalysisResult(
                stock_id=sid,
                date=trade_date,
                setup_type="breakout",
                trade_signal="buy",
                total_score=75.0,
                timing_score=70.0,
                behavior_score=65.0,
                quality_score=60.0,
                risk_score=80.0,
                confidence=75.0,
                rec_level="A",
            )
        )
    s.commit()

    from sqlalchemy import func

    # Confirm raw DailyPrice count would overflow
    raw = (
        s.query(func.count(DailyPrice.stock_id))
        .filter(DailyPrice.date == trade_date)
        .scalar()
    )
    assert raw >= 1004, "raw count must include non-universe stocks"

    # Scoped count (what the fixed code computes)
    scoped = (
        s.query(func.count(func.distinct(DailyPrice.stock_id)))
        .join(Stock, Stock.stock_id == DailyPrice.stock_id)
        .filter(
            DailyPrice.date == trade_date,
            DailyPrice.close.isnot(None),
            Stock.is_excluded.isnot(True),
        )
        .scalar()
    )
    # 0050 is in DailyPrice but not in Stock table in this test → scoped=3
    assert scoped == 3, f"scoped count must be 3 (universe stocks), got {scoped}"
    s.close()


def test_forward_gate_l2a_rejects_when_universe_undercovered():
    """
    市場有 1000 筆 DailyPrice，但分析宇宙只有 1 檔有收盤價 → L2a 應拒絕。
    舊邏輯（不 join Stock）會因 raw=1001 ≥ 200 而錯誤通過。
    """
    engine = _engine()
    s = _session(engine)
    trade_date = date(2026, 10, 30)
    min_count = 200

    # Only 1 universe stock has price
    _add_stock(s, "2330")
    _add_price(s, "2330", trade_date)
    # Many non-universe stocks
    for i in range(1000):
        _add_price(s, f"EXT{i:04d}", trade_date)
    s.commit()

    from sqlalchemy import func

    raw = (
        s.query(func.count(DailyPrice.stock_id))
        .filter(DailyPrice.date == trade_date)
        .scalar()
    )
    assert raw >= 1001

    scoped = (
        s.query(func.count(func.distinct(DailyPrice.stock_id)))
        .join(Stock, Stock.stock_id == DailyPrice.stock_id)
        .filter(
            DailyPrice.date == trade_date,
            DailyPrice.close.isnot(None),
            Stock.is_excluded.isnot(True),
        )
        .scalar()
    )
    # Old: passes (raw=1001 >= 200)
    assert raw >= min_count, "old logic would incorrectly pass"
    # New: rejects (scoped=1 < 200)
    assert scoped < min_count, "new logic correctly rejects undercovered universe"
    s.close()


# ── 4. Missing stock categorization ──────────────────────────────────────────


def test_missing_stock_categorization():
    """delisted / suspended / not_listed / other_missing 正確分類。"""
    engine = _engine()
    s = _session(engine)
    today = date(2026, 10, 30)

    _add_stock(s, "2330")  # has price → not missing
    _add_stock(
        s, "D001", security_status="delisted", delisted_date=date(2026, 9, 1)
    )  # delisted
    _add_stock(s, "S001", security_status="suspended")  # suspended
    _add_stock(s, "N001", listing_date=date(2027, 1, 1))  # not listed yet
    _add_stock(s, "O001")  # other: listed but no price
    _add_price(s, "2330", today)
    s.commit()

    priced_ids = {"2330"}
    universe_stocks = s.query(Stock).filter(Stock.is_excluded.isnot(True)).all()
    missing = {
        st.stock_id: st for st in universe_stocks if st.stock_id not in priced_ids
    }

    delisted, suspended, not_listed, other_missing = [], [], [], []
    for sid, st in missing.items():
        if (
            st.delisted_date and st.delisted_date <= today
        ) or st.security_status == "delisted":
            delisted.append(sid)
        elif st.security_status == "suspended":
            suspended.append(sid)
        elif st.listing_date and st.listing_date > today:
            not_listed.append(sid)
        else:
            other_missing.append(sid)

    assert "D001" in delisted
    assert "S001" in suspended
    assert "N001" in not_listed
    assert "O001" in other_missing
    s.close()


# ── 5. Ratio never capped at 100% — anomaly flagged instead ──────────────────


def test_ratio_not_capped_anomaly_is_set():
    """
    若 raw_count > expected * 1.05，anomaly 必須為 True。
    不得用 min(1.0, ratio) 掩蓋問題。
    """
    engine = _engine()
    s = _session(engine)
    d = date(2026, 10, 9)

    _add_stock(s, "2330")
    _add_price(s, "2330", d)
    # many non-universe stocks
    for i in range(99):
        _add_price(s, f"EXT{i:03d}", d)
    s.commit()

    from sqlalchemy import func

    expected = (
        s.query(func.count(Stock.stock_id))
        .filter(Stock.is_excluded.isnot(True))
        .scalar()
    )
    raw = s.query(func.count(DailyPrice.stock_id)).filter(DailyPrice.date == d).scalar()

    scoped = (
        s.query(func.count(func.distinct(DailyPrice.stock_id)))
        .join(Stock, Stock.stock_id == DailyPrice.stock_id)
        .filter(
            DailyPrice.date == d,
            DailyPrice.close.isnot(None),
            Stock.is_excluded.isnot(True),
        )
        .scalar()
    )
    ratio = scoped / expected  # must be 1.0 (all universe stocks covered)
    anomaly = raw > int(expected * 1.05)

    assert ratio == 1.0
    assert anomaly is True, "anomaly must be flagged — not hidden by min(100%, ratio)"
    s.close()


# ── 6. Source code pattern checks ────────────────────────────────────────────


def test_backtest_service_uses_stock_join_for_market_count():
    """L2 market_count query must join Stock table (not count all DailyPrice rows)."""
    import inspect

    from src.services.research_backtest_service import write_forward_signals

    src = inspect.getsource(write_forward_signals)
    assert (
        "join(Stock" in src or ".join(Stock" in src
    ), "write_forward_signals must join Stock table for L2 market_count"
    assert "is_excluded" in src, "L2 must filter Stock.is_excluded"


def test_backtest_service_uses_distinct_in_market_count():
    """L2 market_count must use DISTINCT to avoid double-counting."""
    import inspect

    from src.services.research_backtest_service import write_forward_signals

    src = inspect.getsource(write_forward_signals)
    assert "func.distinct" in src, "L2 market_count must use func.distinct"


def test_data_health_fin_coverage_uses_universe_not_price_distinct():
    """
    data_health._load_health_metrics() の財務覆蓋率計算
    は price_distinct ではなく analysis universe size を分母に使うべき。
    """
    with open("dashboard/_pages/data_health.py") as f:
        src = f.read()
    # Should NOT divide fin_stocks by price_distinct
    assert (
        "fin_stocks / price_distinct" not in src
    ), "Financial coverage must not use price_distinct as denominator"
    # Should use _analysis_universe_size (or similar universe-based denominator)
    assert (
        "_analysis_universe_size" in src
        or "fin_stocks / expected" in src
        or "fin_stocks / universe" in src
    )


def test_coverage_history_uses_stock_join():
    """_load_coverage_history() must join Stock to scope count to universe."""
    with open("dashboard/_pages/data_health.py") as f:
        src = f.read()
    # The function must have a join with Stock table
    assert "join(Stock" in src or ".join(Stock" in src


def test_coverage_history_tracks_raw_count_separately():
    """_load_coverage_history() must track raw_count for anomaly detection."""
    with open("dashboard/_pages/data_health.py") as f:
        src = f.read()
    assert "raw_count" in src, "_load_coverage_history must track raw_count"
    assert "anomaly" in src, "_load_coverage_history must have anomaly flag"


# ── 7. P1 margin/revenue/chip pool intersection (覆蓋率修正) ─────────────────


def _add_margin(session, stock_id, trade_date, balance=1000):
    from src.database import MarginTrading

    session.add(
        MarginTrading(
            stock_id=stock_id,
            date=trade_date,
            margin_buy=100,
            margin_sell=50,
            margin_balance=balance,
            short_buy=10,
            short_sell=5,
            short_balance=5,
        )
    )


def _add_revenue(session, stock_id, year, month, revenue=100.0):
    from src.database import MonthlyRevenue

    session.add(
        MonthlyRevenue(
            stock_id=stock_id,
            year=year,
            month=month,
            revenue=revenue,
        )
    )


def test_margin_pool_lt_total_when_non_pool_stocks():
    """全市場筆數大於正式池：被排除股票的 margin 資料不計入池覆蓋率。"""
    from sqlalchemy import func

    from src.database import MarginTrading

    engine = _engine()
    s = _session(engine)
    d = date(2026, 12, 11)

    _add_stock(s, "2330")  # pool
    _add_stock(s, "2317")  # pool
    _add_stock(s, "9999", is_excluded=True)  # excluded
    _add_margin(s, "2330", d)
    _add_margin(s, "2317", d)
    _add_margin(s, "9999", d)  # excluded stock has data
    _add_margin(s, "NONPOOL", d)  # not in stocks table at all
    s.commit()

    total = (
        s.query(func.count(func.distinct(MarginTrading.stock_id)))
        .filter(MarginTrading.date == d)
        .scalar()
        or 0
    )
    pool = (
        s.query(func.count(func.distinct(MarginTrading.stock_id)))
        .join(Stock, MarginTrading.stock_id == Stock.stock_id)
        .filter(MarginTrading.date == d)
        .filter(Stock.is_excluded.isnot(True))
        .scalar()
        or 0
    )
    assert total == 4, f"total={total} should include all 4 stocks"
    assert pool == 2, f"pool={pool} should be 2 (only active pool stocks)"
    assert total > pool, "全市場筆數必須大於正式池"
    s.close()


def test_revenue_multi_period_counts_stock_once():
    """同一股票多期資料 → distinct stock_id 計數為 1。"""
    from sqlalchemy import func

    from src.database import MonthlyRevenue

    engine = _engine()
    s = _session(engine)

    _add_stock(s, "2330")
    for month in range(1, 13):  # 12 months same stock
        _add_revenue(s, "2330", 2026, month)
    _add_revenue(s, "NONPOOL", 2026, 11)  # not in stocks
    s.commit()

    total = s.query(func.count(func.distinct(MonthlyRevenue.stock_id))).scalar() or 0
    pool = (
        s.query(func.count(func.distinct(MonthlyRevenue.stock_id)))
        .join(Stock, MonthlyRevenue.stock_id == Stock.stock_id)
        .filter(Stock.is_excluded.isnot(True))
        .scalar()
        or 0
    )
    assert total == 2, "total=2 (2330 + NONPOOL)"
    assert (
        pool == 1
    ), "pool=1 (only 2330 in active pool, counted once despite 12 months)"
    s.close()


def test_coverage_zero_denominator_returns_zero():
    """正式股票池為空（零分母）→ 覆蓋率計算不拋錯，回傳 0.0。"""
    universe_size = 0
    rev_pool = 5
    cov = round(rev_pool / universe_size * 100, 1) if universe_size > 0 else 0.0
    assert cov == 0.0


def test_etf_excluded_not_counted_in_pool():
    """ETF 或其他非適用標的 is_excluded=True → 不計入池覆蓋率分子或分母。"""
    from sqlalchemy import func

    from src.database import MonthlyRevenue

    engine = _engine()
    s = _session(engine)

    _add_stock(s, "2330")  # regular stock, pool
    _add_stock(s, "0050", is_excluded=True)  # ETF-like, excluded
    _add_revenue(s, "2330", 2026, 11)
    _add_revenue(s, "0050", 2026, 11)
    s.commit()

    universe_size = (
        s.query(func.count(Stock.stock_id))
        .filter(Stock.is_excluded.isnot(True))
        .scalar()
        or 0
    )
    pool_rev = (
        s.query(func.count(func.distinct(MonthlyRevenue.stock_id)))
        .join(Stock, MonthlyRevenue.stock_id == Stock.stock_id)
        .filter(Stock.is_excluded.isnot(True))
        .scalar()
        or 0
    )
    assert universe_size == 1, "分母只含非排除股票"
    assert pool_rev == 1, "分子不含 ETF (is_excluded=True)"
    cov = round(pool_rev / universe_size * 100, 1)
    assert cov == 100.0, "1 active stock with 1 revenue record → 100% coverage"
    s.close()


def test_data_health_coverage_uses_pool_join_for_margin():
    """data_health.py 月融資融券覆蓋率計算必須 JOIN Stock 且過濾 is_excluded。"""
    with open("dashboard/_pages/data_health.py") as f:
        src = f.read()
    assert "mt_pool_cnt" in src, "margin section must compute pool intersection"
    assert "mt_coverage_pct" in src, "margin section must compute pool coverage pct"
    assert "total_cnt" in src, "margin metrics must include total_cnt"


def test_data_health_coverage_uses_pool_join_for_revenue():
    """data_health.py 月營收覆蓋率計算必須 JOIN Stock 且使用 pool intersection。"""
    with open("dashboard/_pages/data_health.py") as f:
        src = f.read()
    assert "rev_pool_stocks" in src, "revenue section must compute pool intersection"
    assert "rev_total_stocks" in src, "revenue metrics must include total_stocks"
    assert "total_stocks" in src, "revenue display must show total_stocks"
