"""择时层：形态说"买什么"，择时说"现在是不是买点".

三个必须钉住的点，全都是错了不报错的类型：
  1. 跨股票污染 —— 复用策略对象时指标缓存串味，信号会直接反向
  2. live 口径   —— 用 T-1 指标会让信号整体慢一天
  3. 卖出优先    —— 投票规则不对称是故意的
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from quant_orchestrator.screener import adapter, timing

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "screener"


def test_four_strategies_build():
    """上游有 5 个，顺势宝是付费授权功能，不移植。"""
    built = timing.build()
    assert set(built) == {"bollinger", "rsi", "support", "turtle"}
    assert "macd_bollinger" not in built


def test_unknown_strategy_is_skipped():
    assert timing.build(["nope"]) == {}


def test_evaluate_returns_one_result_per_strategy():
    df = adapter.load_bars("sh600058", as_of="2026-08-10", csv_dir=FIXTURES)
    sigs = timing.evaluate(df)
    assert {s.strategy for s in sigs} == {"bollinger", "rsi", "support", "turtle"}


def test_short_series_returns_nothing():
    df = adapter.load_bars("sh600058", as_of="2026-08-10", csv_dir=FIXTURES).head(10)
    assert timing.evaluate(df) == []


# --------------------------------------------------------------------------- #
# 1. 跨股票污染（回归测试）
# --------------------------------------------------------------------------- #
def test_indicators_do_not_leak_between_symbols():
    """复用策略对象跨股票评估时，指标不能串味。

    `TechnicalIndicators` 的缓存键是 (stock_code, 指标名, 参数)，**不含数据**，
    而 vendored 策略调用时不传 stock_code —— 所有票共用 key ""。
    我们为了省开销缓存了策略对象，于是踩中：实测平安银行(11元)的"布林下轨"
    报成了 1228.74（上一只贵州茅台的）。不抛异常、数字也像模像样，
    直到把两只票摆在一起才看得出来，而且信号方向会直接反过来。
    """
    茅台 = adapter.load_bars("sh600519", as_of="2026-08-10")
    平安 = adapter.load_bars("sz000001", as_of="2026-08-10")
    if 茅台 is None or 平安 is None:
        pytest.skip("需要本地全市场行情")

    # 先跑贵重的那只把缓存"焐热"，再跑便宜的
    timing.evaluate(茅台, names=["bollinger"])
    after = timing.evaluate(平安, names=["bollinger"])[0]

    alone = timing.evaluate(平安, names=["bollinger"])[0]
    price = float(平安.iloc[0]["close"])

    assert after.support == pytest.approx(alone.support)
    # 支撑位必须和这只票自己的价格同量级，不能是上一只的
    assert 0.5 * price < after.support < 1.5 * price, (
        f"支撑位 {after.support} 与 {price} 不同量级 —— 指标缓存串味了")


def test_reset_indicator_cache_is_safe_on_strategies_without_one():
    """support / turtle 不持有 TechnicalIndicators，清缓存不该炸。"""
    for name in ("support", "turtle"):
        strat = timing.build([name])[name]
        timing._reset_indicator_cache(strat)   # 不抛异常即可


# --------------------------------------------------------------------------- #
# 2. live 口径
# --------------------------------------------------------------------------- #
def test_live_maps_to_t_day_signal(monkeypatch):
    """live=True 必须翻译成 use_prev_day_signal=False。

    上游默认 True（回测口径，拿 T-1 指标判断 T 日）。我们的模拟盘是
    D 日收盘算信号、D+1 开盘成交，和 rule_signal 同口径。
    传错这个参数信号会整体慢一天，而且只表现为收益变差。
    """
    seen = []

    class _Spy:
        name = "spy"

        def get_timing_result(self, df, position=None, cash=None, use_prev_day_signal=True):
            seen.append(use_prev_day_signal)
            raise RuntimeError("stop here")

    monkeypatch.setattr(timing, "build", lambda *a, **k: {"bollinger": _Spy()})
    df = adapter.load_bars("sh600058", as_of="2026-08-10", csv_dir=FIXTURES)

    timing.evaluate(df, live=True)
    timing.evaluate(df, live=False)
    assert seen == [False, True]


# --------------------------------------------------------------------------- #
# 3. 投票规则
# --------------------------------------------------------------------------- #
def _sig(name, buy=False, sell=False):
    return timing.TimingSignal(strategy=name, display=name, is_buy=buy, is_sell=sell,
                               message=f"{name} msg")


def test_sell_beats_buy():
    """卖出优先是刻意的不对称：漏掉一个卖点比错过一个买点贵。"""
    d, reason = timing.combine([_sig("a", buy=True), _sig("b", sell=True)])
    assert d == "short"
    assert "b" in reason


def test_all_buy_is_long():
    d, _ = timing.combine([_sig("a", buy=True), _sig("b", buy=True)])
    assert d == "long"


def test_no_signal_is_hold():
    d, reason = timing.combine([_sig("a"), _sig("b")])
    assert d == "hold"
    assert "2 个" in reason


def test_empty_is_hold():
    assert timing.combine([])[0] == "hold"


# --------------------------------------------------------------------------- #
# 接进模拟盘
# --------------------------------------------------------------------------- #
def test_paper_engine_timing_mode(paper_db, monkeypatch):
    """PaperEngine.timing_signal 只看 date 当天及以前的数据。"""
    from quant_orchestrator.paper.engine import PaperEngine

    df = adapter.load_bars("sh600058", csv_dir=FIXTURES)
    ascending = df.sort_values("date").reset_index(drop=True)

    eng = PaperEngine(watchlist=["600058"])
    eng._data["600058"] = ascending

    direction, reason = eng.timing_signal("600058", "2026-08-10")
    assert direction in ("long", "short", "hold")
    assert reason

    # 历史不够时老实说不知道，不能硬给方向
    eng._data["600058"] = ascending.head(5)
    assert eng.timing_signal("600058", "2026-08-10") == ("hold", "insufficient history")

    eng._data.pop("600058")
    assert eng.timing_signal("600058", "2026-08-10") == ("hold", "no data")
