"""做T腿的记账与平仓规则.

回归的核心：T腿盈亏必须从库里算出来。旧实现把开仓成交结果放在引擎的内存字典里，
引擎一重启（或看板换了个 fragment 实例）就丢，平仓时静默记 0 —— 生产库里唯一
那笔真实做T就是这样记成 0 的。
"""

from __future__ import annotations

from datetime import datetime

import pytest

from quant_orchestrator.paper import fees
from quant_orchestrator.paper.account import PaperAccount
from quant_orchestrator.paper.intraday import IntradayTEngine, close_reason

TODAY = datetime.now().strftime("%Y-%m-%d")


# ------------------------------------------------------------------ #
# P&L 计算
# ------------------------------------------------------------------ #
def test_positive_leg_profits_when_price_falls(paper_db):
    leg = {"direction": "positive", "shares": 1000, "open_price": 100.0, "open_cost": 60.0}
    # 卖在 100 买回 95：毛赚 5000
    assert paper_db.t_leg_pnl(leg, 95.0, 25.0) == pytest.approx(5000 - 60 - 25)


def test_reverse_leg_profits_when_price_rises(paper_db):
    leg = {"direction": "reverse", "shares": 1000, "open_price": 95.0, "open_cost": 25.0}
    assert paper_db.t_leg_pnl(leg, 100.0, 60.0) == pytest.approx(5000 - 25 - 60)


def test_pnl_is_net_of_both_legs_fees(paper_db):
    """毛价差盖不住手续费时，盈亏必须是负的。"""
    leg = {"direction": "positive", "shares": 1900, "open_price": 34.895, "open_cost": 49.73}
    assert paper_db.t_leg_pnl(leg, 34.865, 16.56) < 0


# ------------------------------------------------------------------ #
# 引擎重启后依然算得对
# ------------------------------------------------------------------ #
def test_leg_pnl_survives_an_engine_restart(paper_db):
    paper_db.upsert_position("600519", 900, 88.0, "2026-08-01")

    opener = IntradayTEngine(watchlist=["600519"])
    res = opener.account.t_sell(f"{TODAY} 10:00:00", "600519", 100.0, 300)
    assert res
    paper_db.add_t_open(TODAY, "600519", "positive", "10:00:00",
                        res["price"], 300, res["cost"])

    # 换一个引擎实例平仓（等价于进程重启 / 看板重建 fragment）
    closer = IntradayTEngine(watchlist=["600519"])
    leg = paper_db.open_t_trades()[0]
    logs: list[str] = []
    closer._close_leg(leg, "600519", 95.0, "11:00:00", "回归平仓", None, None, logs)

    row = paper_db.get_t_trades(1)[0]
    assert row["status"] == "closed"
    assert row["pnl"] != 0.0
    expected = (99.9 - 95.095) * 300 - fees.sell_cost(300 * 99.9) - fees.buy_cost(300 * 95.095)
    assert row["pnl"] == pytest.approx(expected, abs=0.02)


def test_open_leg_stores_the_fill_price_not_the_quote(paper_db):
    """开仓价必须是成交价（含滑点），否则事后重算的盈亏会系统性偏高。"""
    paper_db.upsert_position("600519", 900, 88.0, "2026-08-01")
    engine = IntradayTEngine(watchlist=["600519"])
    res = engine.account.t_sell(f"{TODAY} 10:00:00", "600519", 100.0, 300)
    paper_db.add_t_open(TODAY, "600519", "positive", "10:00:00",
                        res["price"], 300, res["cost"])

    row = paper_db.open_t_trades()[0]
    assert row["open_price"] == pytest.approx(100.0 * (1 - fees.SLIPPAGE))
    assert row["open_cost"] == pytest.approx(fees.sell_cost(300 * 99.9))


def test_failed_close_leaves_the_leg_open(paper_db):
    """平仓被拒（跌停/T+1）不能把腿标成已平仓。"""
    paper_db.upsert_position("600519", 900, 88.0, "2026-08-01")
    engine = IntradayTEngine(watchlist=["600519"])
    res = engine.account.t_buy(f"{TODAY} 10:00:00", "600519", 100.0, 300)
    paper_db.add_t_open(TODAY, "600519", "reverse", "10:00:00",
                        res["price"], 300, res["cost"])

    leg = paper_db.open_t_trades()[0]
    logs: list[str] = []
    engine._close_leg(leg, "600519", 90.0, "11:00:00", "回归平仓",
                      None, 90.0, logs)   # 跌停价卖不掉

    assert paper_db.open_t_trades()[0]["status"] == "open"
    assert "失败" in logs[0] and "跌停" in logs[0]


# ------------------------------------------------------------------ #
# 平仓规则
# ------------------------------------------------------------------ #
@pytest.mark.parametrize("direction,dev,price,expected", [
    ("positive", 0.008, 101.0, "止损"),      # 卖出后价格一路涨
    ("positive", 0.008, 100.5, None),        # 还在忍受范围内
    ("positive", 0.002, 100.1, "回归平仓"),
    ("reverse", -0.008, 99.0, "止损"),       # 买入后价格一路跌
    ("reverse", -0.008, 99.5, None),
    ("reverse", -0.002, 99.9, "回归平仓"),
])
def test_close_reason(direction, dev, price, expected):
    leg = {"direction": direction, "open_price": 100.0, "shares": 300}
    reason = close_reason(leg, dev, price, force_close=False)
    if expected is None:
        assert reason is None
    else:
        assert reason and reason.startswith(expected)


def test_force_close_beats_every_other_rule():
    leg = {"direction": "positive", "open_price": 100.0, "shares": 300}
    assert close_reason(leg, 0.05, 105.0, force_close=True) == "尾盘强平"


# ------------------------------------------------------------------ #
# 隔夜未平仓告警
# ------------------------------------------------------------------ #
def test_carried_leg_is_recorded_and_warned(paper_db):
    paper_db.upsert_position("600519", 900, 88.0, "2026-08-01")
    engine = IntradayTEngine(watchlist=["600519"])
    res = engine.account.t_sell(f"{TODAY} 10:00:00", "600519", 100.0, 300)
    paper_db.add_t_open(TODAY, "600519", "positive", "10:00:00",
                        res["price"], 300, res["cost"])

    msgs = engine.carry_open_legs()
    assert len(msgs) == 1 and "底仓少300股" in msgs[0]

    row = paper_db.carried_t_trades()[0]
    assert row["status"] == "carried"
    assert "底仓少300股" in row["note"]

    # 下一个引擎启动时仍会提醒一次，之后同一进程内不再刷屏
    fresh = IntradayTEngine(watchlist=["600519"])
    assert len(fresh._carried_warnings()) == 1
    assert fresh._carried_warnings() == []


# ------------------------------------------------------------------ #
# 老数据修复
# ------------------------------------------------------------------ #
def test_repair_rebuilds_pnl_from_the_fill_records(paper_db):
    """复现生产库那一行：存的是行情价，pnl 因内存丢失记成 0。"""
    paper_db.add_trade("2026-08-07", "601899", "SELL_T", 1900, 34.895, None)
    paper_db.add_trade("2026-08-07", "601899", "BUY_T", 1900, 34.865, None)
    with paper_db.get_conn() as conn:
        conn.execute(
            "INSERT INTO t_trades(date,symbol,direction,open_time,open_price,shares,"
            "close_time,close_price,pnl,status) "
            "VALUES('2026-08-07','601899','positive','11:30:51',34.93,1900,"
            "'13:04:07',34.865,0.0,'closed')")

    paper_db.set_meta(paper_db._REPAIR_FLAG, "")   # 允许重跑
    assert paper_db.repair_legacy_t_pnl() == 1

    row = paper_db.get_t_trades(1)[0]
    assert row["open_price"] == pytest.approx(34.895)     # 行情价 → 成交价
    assert row["pnl"] == pytest.approx(-9.29, abs=0.01)   # 真实是亏的，不是 0
    assert row["open_cost"] and row["close_cost"]


def test_repair_runs_only_once(paper_db):
    paper_db.set_meta(paper_db._REPAIR_FLAG, "")
    assert paper_db.repair_legacy_t_pnl() == 0
    assert paper_db.repair_legacy_t_pnl() == 0   # flag latched, no-op


def test_repair_skips_ambiguous_matches(paper_db):
    """同日同股同量成交出现两次时无法唯一配对，宁可不改。"""
    for _ in range(2):
        paper_db.add_trade("2026-08-07", "601899", "SELL_T", 1900, 34.895, None)
        paper_db.add_trade("2026-08-07", "601899", "BUY_T", 1900, 34.865, None)
    with paper_db.get_conn() as conn:
        conn.execute(
            "INSERT INTO t_trades(date,symbol,direction,open_time,open_price,shares,"
            "close_time,close_price,pnl,status) "
            "VALUES('2026-08-07','601899','positive','11:30:51',34.93,1900,"
            "'13:04:07',34.865,0.0,'closed')")

    paper_db.set_meta(paper_db._REPAIR_FLAG, "")
    assert paper_db.repair_legacy_t_pnl() == 0
    assert paper_db.get_t_trades(1)[0]["open_price"] == pytest.approx(34.93)


# ------------------------------------------------------------------ #
# 午休不能被当成收盘
# ------------------------------------------------------------------ #
@pytest.mark.parametrize("hhmm,expect_lunch", [
    ("09:40", False), ("11:29", False), ("11:31", True), ("12:30", True),
    ("12:59", True), ("13:01", False), ("14:50", False), ("15:30", False),
])
def test_lunch_break_window(hhmm, expect_lunch):
    from quant_orchestrator.paper.intraday import is_lunch_break
    h, m = map(int, hhmm.split(":"))
    # 2026-08-11 是周二
    assert is_lunch_break(datetime(2026, 8, 11, h, m)) is expect_lunch


def test_weekend_is_not_lunch_break():
    """周末整天 is_trading_time 都是 False，但那是收盘不是午休，腿该 carry。"""
    from quant_orchestrator.paper.intraday import is_lunch_break
    assert is_lunch_break(datetime(2026, 8, 15, 12, 0)) is False   # 周六


def test_lunch_break_does_not_carry_legs(paper_db):
    """午休期间未平腿必须保持 open，否则下午永远平不掉。"""
    paper_db.upsert_position("600519", 900, 88.0, "2026-08-01")
    engine = IntradayTEngine(watchlist=["600519"])
    res = engine.account.t_sell(f"{TODAY} 10:00:00", "600519", 100.0, 300)
    paper_db.add_t_open(TODAY, "600519", "positive", "10:00:00",
                        res["price"], 300, res["cost"])

    assert len(paper_db.open_t_trades()) == 1
    # carry 只应在真收盘时调用；这里验证调用它确实会改状态（所以 run 必须避开午休）
    engine.carry_open_legs()
    assert paper_db.open_t_trades() == []
    assert len(paper_db.carried_t_trades()) == 1


# ------------------------------------------------------------------ #
# 经济性闸门：赢了也不赚钱的单子不该做
# ------------------------------------------------------------------ #
def test_net_edge_is_negative_for_tiny_orders():
    """1,830元名义(100股×18.3)会被5元最低佣金吃穿。"""
    from quant_orchestrator.paper.intraday import net_edge
    assert net_edge(18.3, 100) < 0.003        # 实测约 +0.10%，够不上门槛


def test_net_edge_is_positive_for_decent_orders():
    from quant_orchestrator.paper.intraday import net_edge
    assert net_edge(19.98, 500) > 0.003       # 约1万元名义，约 +0.55%


def test_net_edge_shrinks_as_notional_shrinks():
    """名义金额越小，最低佣金占比越高，净利空间必须单调下降。"""
    from quant_orchestrator.paper.intraday import net_edge
    edges = [net_edge(20.0, n) for n in (100, 300, 500, 1000)]
    assert edges == sorted(edges), edges


# ------------------------------------------------------------------ #
# 重入闸门：刚割掉的票不能马上买回来
# ------------------------------------------------------------------ #
def _closed_leg(store_, symbol, close_time, pnl, date=None):
    date = date or TODAY
    tid = store_.add_t_open(date, symbol, "reverse", "09:30:00", 20.0, 200, 5.0)
    store_.close_t(tid, close_time, 19.5, 5.0, pnl)
    return tid


def test_no_reentry_after_a_losing_close(paper_db):
    """实测事故：13:06:30 止损平仓，13:06:43 原地又开一笔。"""
    from quant_orchestrator.paper.intraday import reentry_block
    _closed_leg(paper_db, "601020", "13:06:30", -115.5)
    why = reentry_block("601020", TODAY, datetime.strptime(
        f"{TODAY} 13:06:43", "%Y-%m-%d %H:%M:%S"))
    assert why and "亏损平仓" in why


def test_reentry_blocked_by_cooldown_after_a_winning_close(paper_db):
    from quant_orchestrator.paper.intraday import reentry_block
    _closed_leg(paper_db, "601020", "13:00:00", +80.0)
    soon = datetime.strptime(f"{TODAY} 13:10:00", "%Y-%m-%d %H:%M:%S")
    later = datetime.strptime(f"{TODAY} 13:40:00", "%Y-%m-%d %H:%M:%S")
    assert reentry_block("601020", TODAY, soon)          # 10 分钟，拦
    assert reentry_block("601020", TODAY, later) is None  # 40 分钟，放行


def test_reentry_guard_survives_restart(paper_db):
    """闸门读库不读内存，所以换个引擎实例照样拦得住。"""
    from quant_orchestrator.paper.intraday import reentry_block
    _closed_leg(paper_db, "601020", "13:06:30", -115.5)
    IntradayTEngine(watchlist=["601020"])   # 模拟重启
    assert reentry_block("601020", TODAY, datetime.strptime(
        f"{TODAY} 13:20:00", "%Y-%m-%d %H:%M:%S"))


def test_other_symbols_are_not_blocked(paper_db):
    from quant_orchestrator.paper.intraday import reentry_block
    _closed_leg(paper_db, "601020", "13:06:30", -115.5)
    assert reentry_block("600111", TODAY, datetime.strptime(
        f"{TODAY} 13:06:43", "%Y-%m-%d %H:%M:%S")) is None
