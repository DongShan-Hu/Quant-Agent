"""A股撮合约束：T+1 可卖股份、涨跌停、停牌、费用。

这些约束以前不存在，模拟盘因此能做出真实账户做不到的交易（当日买入当日卖出、
涨停价买进），做T的收益是虚的。
"""

from __future__ import annotations

import pytest

from quant_orchestrator.paper import fees
from quant_orchestrator.paper.account import PaperAccount


@pytest.fixture
def acct(paper_db):
    return PaperAccount(initial_capital=1_000_000)


def _seed_position(store, symbol="600519", shares=1000, cost=100.0, date="2026-08-01"):
    """A position carried in from an earlier day — fully sellable."""
    store.upsert_position(symbol, shares, cost, date)


# ------------------------------------------------------------------ #
# T+1
# ------------------------------------------------------------------ #
def test_shares_bought_today_cannot_be_sold_today(acct, paper_db):
    assert acct.buy("2026-08-10", "600519", 100.0, 200_000)
    assert acct.positions["600519"]["shares"] == 1900

    assert acct.sell("2026-08-10", "600519", 101.0) is None
    assert "T+1" in acct.last_reject
    assert acct.positions["600519"]["shares"] == 1900


def test_shares_bought_today_are_sellable_tomorrow(acct, paper_db):
    acct.buy("2026-08-10", "600519", 100.0, 200_000)
    res = acct.sell("2026-08-11", "600519", 101.0)
    assert res and res["shares"] == 1900
    assert "600519" not in acct.positions


def test_reverse_t_cannot_flip_todays_buy(acct, paper_db):
    """反T 卖的必须是昨仓；当日买入的那部分卖不掉。"""
    _seed_position(paper_db, shares=1000)
    assert acct.t_buy("2026-08-10 10:00:00", "600519", 100.0, 1000)
    assert acct.positions["600519"]["shares"] == 2000

    # 1000 股昨仓可卖
    assert acct.t_sell("2026-08-10 14:00:00", "600519", 102.0, 1000)
    # 再卖就是动当日买入的部分了
    assert acct.t_sell("2026-08-10 14:05:00", "600519", 102.0, 1000) is None
    assert "T+1" in acct.last_reject


def test_positive_t_roundtrip_locks_the_buyback(acct, paper_db):
    """正T 卖出再买回后，买回的股份当日不可再卖。"""
    _seed_position(paper_db, shares=900)
    assert acct.t_sell("2026-08-10 10:00:00", "600519", 100.0, 300)
    assert acct.sellable("600519", "2026-08-10") == 600
    assert acct.t_buy("2026-08-10 11:00:00", "600519", 99.0, 300)

    assert acct.positions["600519"]["shares"] == 900
    assert acct.sellable("600519", "2026-08-10") == 600      # 买回的 300 股锁住
    assert acct.sellable("600519", "2026-08-11") == 900      # 次日全部解锁


def test_sellable_defaults_to_all_shares_for_legacy_rows(acct, paper_db):
    """老数据没有 available/avail_date 两列的值，应视作全部可卖。"""
    _seed_position(paper_db, shares=500)
    assert acct.sellable("600519", "2026-08-10") == 500


# ------------------------------------------------------------------ #
# 涨跌停 / 停牌
# ------------------------------------------------------------------ #
def test_cannot_buy_at_limit_up(acct, paper_db):
    assert acct.buy("2026-08-10", "600519", 110.0, 200_000, limit_up=110.0) is None
    assert "涨停" in acct.last_reject


def test_cannot_sell_at_limit_down(acct, paper_db):
    _seed_position(paper_db, shares=1000)
    assert acct.sell("2026-08-10", "600519", 90.0, limit_down=90.0) is None
    assert "跌停" in acct.last_reject


def test_slippage_never_pushes_fill_through_the_limit(acct, paper_db):
    """滑点不能把成交价推到涨停价之上。"""
    res = acct.buy("2026-08-10", "600519", 109.95, 200_000, limit_up=110.0)
    assert res and res["price"] <= 110.0

    _seed_position(paper_db, symbol="000001", shares=1000, cost=10.0)
    res = acct.sell("2026-08-10", "000001", 90.05, limit_down=90.0)
    assert res and res["price"] >= 90.0


def test_suspended_stock_is_untradable(acct, paper_db):
    _seed_position(paper_db, shares=1000)
    assert acct.buy("2026-08-10", "000001", 0.0, 100_000) is None
    assert "停牌" in acct.last_reject
    assert acct.sell("2026-08-10", "600519", 0.0) is None
    assert "停牌" in acct.last_reject


def test_t_orders_respect_limits(acct, paper_db):
    _seed_position(paper_db, shares=1000)
    assert acct.t_sell("2026-08-10 10:00:00", "600519", 90.0, 300, limit_down=90.0) is None
    assert "跌停" in acct.last_reject
    assert acct.t_buy("2026-08-10 10:00:00", "600519", 110.0, 300, limit_up=110.0) is None
    assert "涨停" in acct.last_reject


# ------------------------------------------------------------------ #
# 费用与成本价
# ------------------------------------------------------------------ #
def test_t_trades_do_not_move_the_base_cost(acct, paper_db):
    _seed_position(paper_db, shares=900, cost=88.0)
    acct.t_sell("2026-08-10 10:00:00", "600519", 100.0, 300)
    acct.t_buy("2026-08-10 11:00:00", "600519", 95.0, 300)
    assert acct.positions["600519"]["avg_cost"] == pytest.approx(88.0)


def test_cash_reflects_commission_and_stamp_duty(acct, paper_db):
    _seed_position(paper_db, shares=1000, cost=100.0)
    cash0 = acct.cash
    res = acct.t_sell("2026-08-10 10:00:00", "600519", 100.0, 1000)
    amount = 1000 * 100.0 * (1 - fees.SLIPPAGE)
    expected = cash0 + amount - fees.sell_cost(amount)
    assert acct.cash == pytest.approx(expected, abs=0.01)
    assert res["cost"] == pytest.approx(fees.sell_cost(amount))


def test_breakeven_move_covers_round_trip_friction():
    """约 0.30%：佣金双边 + 印花税 + 双边滑点。低于它的做T必然亏。"""
    assert fees.breakeven_move_pct(35.0, 1900) == pytest.approx(0.0030, abs=2e-4)


# ------------------------------------------------------------------ #
# 部分买卖原语（组合再平衡用）
# ------------------------------------------------------------------ #
def test_buy_shares_weights_the_average_cost(acct, paper_db):
    assert acct.buy_shares("2026-08-10", "600519", 100.0, 1000)
    assert acct.buy_shares("2026-08-11", "600519", 120.0, 1000)
    pos = acct.positions["600519"]
    assert pos["shares"] == 2000
    # 成本 = (100*1.001*1000 + 120*1.001*1000) / 2000
    assert pos["avg_cost"] == pytest.approx((100.1 + 120.12) / 2, abs=0.01)


def test_buy_shares_rounds_down_to_lots(acct, paper_db):
    res = acct.buy_shares("2026-08-10", "600519", 100.0, 1550)
    assert res["shares"] == 1500


def test_sell_shares_is_partial_and_realizes_pnl(acct, paper_db):
    _seed_position(paper_db, shares=1000, cost=100.0)
    res = acct.sell_shares("2026-08-11", "600519", 110.0, 400)
    assert res["shares"] == 400 and res["pnl"] > 0
    assert acct.positions["600519"]["shares"] == 600
    # 底仓成本价不因部分卖出而改变
    assert acct.positions["600519"]["avg_cost"] == pytest.approx(100.0)


def test_sell_shares_respects_t1(acct, paper_db):
    acct.buy_shares("2026-08-10", "600519", 100.0, 1000)
    assert acct.sell_shares("2026-08-10", "600519", 105.0, 500) is None
    assert "T+1" in acct.last_reject
    assert acct.sell_shares("2026-08-11", "600519", 105.0, 500)


def test_sell_shares_caps_at_holding(acct, paper_db):
    _seed_position(paper_db, shares=500, cost=100.0)
    res = acct.sell_shares("2026-08-11", "600519", 110.0, 9999)
    assert res["shares"] == 500
    assert "600519" not in acct.positions


def test_partial_orders_respect_price_limits(acct, paper_db):
    _seed_position(paper_db, shares=1000, cost=100.0)
    assert acct.buy_shares("2026-08-11", "600519", 110.0, 100, limit_up=110.0) is None
    assert "涨停" in acct.last_reject
    assert acct.sell_shares("2026-08-11", "600519", 90.0, 100, limit_down=90.0) is None
    assert "跌停" in acct.last_reject
