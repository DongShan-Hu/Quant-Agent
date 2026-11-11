"""标签周期扫描 —— 钉住隔离带和换手/自相关的语义。

最危险的一条：`SEGMENTS` 原本 valid 结束 2024-06-30、test 开始 2024-07-01，
只隔 1 天。标签往后看 h+1 天，h=60 时 valid 末尾 60 天的标签整个落在 test 段，
**模型训练时就见过测试期价格，IC 会好看得离谱且不报错**。
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from quant_orchestrator.research import alpha_model as am
from quant_orchestrator.research import horizon_sweep as hs


# --------------------------------------------------------------------------- #
# 隔离带
# --------------------------------------------------------------------------- #
def test_test_embargo_scales_with_horizon():
    """周期越长，valid 必须越早结束 —— 否则标签窗口伸进测试段。"""
    ends = [pd.Timestamp(hs.embargo_segments(h)["valid"][1]) for h in (1, 5, 20, 60)]
    assert ends == sorted(ends, reverse=True)          # 单调提前
    assert ends[-1] < ends[0]


def test_embargo_is_wider_than_the_label_window():
    """隔离天数必须严格大于标签往前看的天数。"""
    for h in (1, 5, 10, 20, 60):
        orig = pd.Timestamp(am.SEGMENTS["valid"][1])
        new = pd.Timestamp(hs.embargo_segments(h)["valid"][1])
        gap_days = (orig - new).days
        assert gap_days >= h, f"h={h} 隔离 {gap_days} 天，不足以覆盖标签窗口"


def test_embargo_never_touches_train_or_test_bounds():
    """只动 valid 末端。改到 train/test 边界就不是同一个实验了。"""
    for h in (1, 60):
        seg = hs.embargo_segments(h)
        assert seg["train"] == list(am.SEGMENTS["train"])
        assert seg["test"] == list(am.SEGMENTS["test"])


def test_label_expr_looks_forward_by_horizon():
    """标签必须是 t+1 买入、t+1+h 卖出 —— 不能包含信号日当天。"""
    assert am.label_expr(1) == "Ref($close, -2)/Ref($close, -1) - 1"
    assert am.label_expr(20) == "Ref($close, -21)/Ref($close, -1) - 1"


# --------------------------------------------------------------------------- #
# 信号自相关
# --------------------------------------------------------------------------- #
def _pred(days: int, n: int, shuffle_each_day: bool) -> pd.Series:
    rng = np.random.default_rng(0)
    base = rng.normal(size=n)
    rows = []
    dates = pd.bdate_range("2025-01-01", periods=days)
    for d in dates:
        v = rng.normal(size=n) if shuffle_each_day else base
        for i in range(n):
            rows.append((d, f"c{i:03d}", v[i]))
    idx = pd.MultiIndex.from_tuples([(r[0], r[1]) for r in rows],
                                    names=["datetime", "instrument"])
    return pd.Series([r[2] for r in rows], index=idx, name="score")


def test_autocorr_is_one_for_a_frozen_signal():
    s = hs.signal_autocorr(_pred(30, 100, shuffle_each_day=False), lag=1)
    assert s == pytest.approx(1.0, abs=1e-9)


def test_autocorr_is_near_zero_for_a_reshuffled_signal():
    s = hs.signal_autocorr(_pred(30, 200, shuffle_each_day=True), lag=1)
    assert abs(s) < 0.2


# --------------------------------------------------------------------------- #
# 换手
# --------------------------------------------------------------------------- #
def test_turnover_is_zero_for_a_frozen_signal():
    t = hs.topn_turnover(_pred(40, 100, shuffle_each_day=False), topn=20, every=5)
    assert t == pytest.approx(0.0)


def test_turnover_is_high_for_a_reshuffled_signal():
    """200 只里选 20，每天重排 -> 单次换手应接近 1-20/200 = 0.9。"""
    t = hs.topn_turnover(_pred(40, 200, shuffle_each_day=True), topn=20, every=1)
    assert t > 0.7


def test_turnover_respects_rebalance_spacing():
    """`every` 只改变抽样间隔，不改变 topn 的定义。"""
    p = _pred(60, 200, shuffle_each_day=True)
    assert 0 <= hs.topn_turnover(p, 20, 20) <= 1


# --------------------------------------------------------------------------- #
# 常量口径
# --------------------------------------------------------------------------- #
def test_the_mis_specified_cost_constant_is_gone():
    """0.15% 是个错误假设，不是口径 —— 2026-11-02 拆掉的。

    原注释声称"与 intraday_t 同源"，实际两处都不对：0.15% 反解是单笔 1 万元
    **且滑点为零**（TOPN=50 即隐含 50 万本金），而 intraday_t 用的是单笔 2 万元。
    15 万的真实往返是 0.58%。详细判据在 `test_capital_frontier.py`。
    """
    assert hs.COST_ROUND_TRIP != pytest.approx(0.0015)
    assert hs.COST_ROUND_TRIP == pytest.approx(hs.cost_round_trip(hs.CAPITAL, hs.TOPN))
    assert hs.CAPITAL == 150_000


def test_horizons_span_intraday_to_quarter():
    assert hs.HORIZONS[0] == 1
    assert hs.HORIZONS[-1] >= 60
    assert list(hs.HORIZONS) == sorted(hs.HORIZONS)


# --------------------------------------------------------------------------- #
# IR 合成：那个算出「净IR 3.53」的 bug
# --------------------------------------------------------------------------- #
def test_tc_formula_reproduces_the_measured_point():
    """h=1 日均换手 70.9% -> 推算 TC 应接近 portfolio_units 实测的 0.224。"""
    r = hs.implied_ir(ic=0.0437, autocorr=0.5205, turn=0.7094, horizon=1,
                      annual_cost=0.2597)
    assert r["TC"] == pytest.approx(0.224, abs=0.02)


def test_tc_is_unconstrained_when_turnover_fits_budget():
    """日均换手落在 10% 预算内时，约束不咬人，TC 取无约束值。"""
    r = hs.implied_ir(0.0989, 0.2128, 0.9152, 20, 0.0167)
    assert r["日均换手"] < hs.TURNOVER_BUDGET
    assert r["TC"] == pytest.approx(hs.TC_UNCONSTRAINED)


def test_breadth_is_discounted_by_autocorrelation():
    """自相关越高，有效调仓数越少 —— 不打折就会算出世界顶级基金的 IR。"""
    lo = hs.implied_ir(0.05, 0.0, 0.5, 5, 0.01)["有效调仓"]
    hi = hs.implied_ir(0.05, 0.9, 0.5, 5, 0.01)["有效调仓"]
    assert hi < lo / 5


def test_daily_label_is_net_negative_after_costs():
    """当前默认配置（h=1）在实测数字下净 IR 为负 —— 这是整个扫描的结论。

    这里的 annual_cost 用的是旧的 0.15% 口径（0.2597）。这是**公式检验**，
    显式传入成本，所以仍然有效；换成真实成本后只会更负（见资金前沿 −2.39）。
    """
    r = hs.implied_ir(0.0437, 0.5205, 0.7094, 1, 0.2597)
    assert r["净IR"] < 0
    assert r["成本拖累"] > 1.0          # 26% 年化成本 / 20% 波动


def test_medium_horizon_beats_daily():
    fast = hs.implied_ir(0.0437, 0.5205, 0.7094, 1, 0.2597)["净IR"]
    slow = hs.implied_ir(0.0835, 0.3357, 0.8316, 10, 0.0304)["净IR"]
    assert slow > fast + 1.0
