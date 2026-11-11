"""按目标权重调仓。

重点验证三件事：先卖后买（否则现金不够会大面积拒单）、A股约束照样生效、
被拒的单子如实上报而不是静默消失。
"""

from __future__ import annotations

import pytest

from quant_orchestrator.paper import rebalance
from quant_orchestrator.paper.account import PaperAccount


@pytest.fixture
def acct(paper_db):
    return PaperAccount(initial_capital=1_000_000)


def _spot(price, name="X", limit_up=None, limit_down=None):
    return {"最新价": price, "名称": name,
            "涨停价": limit_up or price * 1.1, "跌停价": limit_down or price * 0.9}


@pytest.mark.parametrize("raw,expected", [
    ("SH600519", "600519"), ("SZ000001", "000001"), ("600519.SS", "600519"),
    ("600519", "600519"), ("510200", "510200"),
])
def test_symbol_normalization(raw, expected):
    assert rebalance.to_paper_symbol(raw) == expected


def test_plan_sizes_to_target_weights(acct, paper_db):
    spots = {"600519": _spot(100.0), "000001": _spot(10.0)}
    p = rebalance.plan(acct, "2026-08-11", {"SH600519": 0.6, "SZ000001": 0.4},
                       {k: v["最新价"] for k, v in spots.items()}, cash_buffer=0.0)
    # 100万全投：60万/100元=6000股, 40万/10元=40000股
    assert p["targets"] == {"600519": 6000, "000001": 40000}
    assert {b["symbol"] for b in p["buys"]} == {"600519", "000001"}
    assert p["sells"] == []


def test_cash_buffer_is_held_back(acct, paper_db):
    spots = {"600519": _spot(100.0)}
    p = rebalance.plan(acct, "2026-08-11", {"600519": 1.0},
                       {"600519": 100.0}, cash_buffer=0.10)
    assert p["investable"] == pytest.approx(900_000)
    assert p["targets"]["600519"] == 9000


def test_sells_execute_before_buys(acct, paper_db):
    """现金几乎为零时，只有先卖出才买得进 —— 顺序错了会全线拒单。"""
    paper_db.upsert_position("000001", 50_000, 10.0, "2026-08-01")
    acct.cash = 1000.0

    spots = {"000001": _spot(10.0), "600519": _spot(100.0)}
    res = rebalance.execute(acct, "2026-08-11", {"600519": 1.0}, spots, cash_buffer=0.05)

    assert not res["rejected"], rebalance.format_report(res)
    assert "000001" not in acct.positions          # 旧仓清掉
    assert acct.positions["600519"]["shares"] > 0  # 新仓建上


def test_t1_blocks_selling_todays_buy(acct, paper_db):
    spots = {"600519": _spot(100.0)}
    acct.buy_shares("2026-08-11", "600519", 100.0, 1000)
    # 同一天想减仓 → T+1 拒绝，且必须出现在 rejected 里
    res = rebalance.execute(acct, "2026-08-11", {}, spots)
    assert res["rejected"] and "T+1" in res["rejected"][0]["reason"]
    assert acct.positions["600519"]["shares"] == 1000


def test_limit_up_rejection_is_reported_not_swallowed(acct, paper_db):
    spots = {"600519": _spot(110.0, limit_up=110.0)}
    res = rebalance.execute(acct, "2026-08-11", {"600519": 1.0}, spots)
    assert not res["filled"]
    assert res["rejected"] and "涨停" in res["rejected"][0]["reason"]


def test_dry_run_places_no_orders(acct, paper_db):
    spots = {"600519": _spot(100.0)}
    res = rebalance.execute(acct, "2026-08-11", {"600519": 1.0}, spots, dry_run=True)
    assert res["dry_run"] and res["buys"] and not res["filled"]
    assert acct.positions == {}
    assert acct.cash == 1_000_000


def test_partial_trim_keeps_the_rest(acct, paper_db):
    paper_db.upsert_position("600519", 10_000, 100.0, "2026-08-01")
    spots = {"600519": _spot(100.0)}
    # 目标只占 20%，其余卖掉
    rebalance.execute(acct, "2026-08-11", {"600519": 0.2}, spots, cash_buffer=0.0)
    held = acct.positions["600519"]["shares"]
    assert 0 < held < 10_000


def test_buy_order_is_sorted_by_target_weight(acct, paper_db):
    """qlib 格式的键要能正确映射，否则排序失效 —— 现金不足时会先买错票。"""
    spots = {"600519": _spot(100.0), "000001": _spot(10.0), "300750": _spot(50.0)}
    p = rebalance.plan(acct, "2026-08-11",
                       {"SH600519": 0.2, "SZ000001": 0.5, "SZ300750": 0.3},
                       {k: v["最新价"] for k, v in spots.items()}, cash_buffer=0.0)
    assert [b["symbol"] for b in p["buys"]] == ["000001", "300750", "600519"]
    assert all(b["weight"] > 0 for b in p["buys"])
