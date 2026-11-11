"""净利增速反转效应验证 —— 钉住控制变量本身不能引入未来函数。

T4（前期收益中性）是整个验证里最关键的一个检验：它要回答「所谓增速反转是不是
短期价格反转穿了张财报的皮」。而它成立的前提是**前期收益和前向收益不重叠** ——
只要重叠一天，控制变量里就混进了被解释变量，残差 IC 立刻失去意义。
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from quant_orchestrator.research import growth_reversal as gr
from quant_orchestrator.research import llm_signal as ls


def _close(prices: list[float]) -> pd.DataFrame:
    idx = pd.bdate_range("2024-01-01", periods=len(prices))
    return pd.DataFrame({"600000": prices}, index=idx)


# --------------------------------------------------------------------------- #
# 前期收益 / 前向收益 的接缝
# --------------------------------------------------------------------------- #
def test_prior_and_forward_windows_do_not_overlap():
    """前期收益终点 = 信号日；前向收益起点 = 信号日**之后**第一天。不重不漏。"""
    close = _close([float(i) for i in range(1, 40)])
    sig = close.index[20]

    prior_end = int(close.index.searchsorted(sig, side="right")) - 1
    fwd_start = int(close.index.searchsorted(sig, side="right"))
    assert close.index[prior_end] == sig            # 前期收益吃到信号日为止
    assert fwd_start == prior_end + 1               # 前向收益从下一天开始，无缝无叠


def test_prior_return_uses_only_past_prices():
    """信号日之后的价格无论怎么变，前期收益必须纹丝不动。"""
    base = [10.0] * 20 + [10.0 * 1.05 ** i for i in range(1, 21)]
    spiked = base[:21] + [999.0] * 19
    sig = _close(base).index[20]
    a = gr.prior_return(_close(base), sig, window=10)
    b = gr.prior_return(_close(spiked), sig, window=10)
    assert a["600000"] == pytest.approx(b["600000"])


def test_prior_return_is_none_when_history_too_short():
    close = _close([10.0] * 30)
    assert gr.prior_return(close, close.index[5], window=60) is None


def test_prior_return_direction():
    close = _close([10.0 * 1.01 ** i for i in range(40)])
    r = gr.prior_return(close, close.index[30], window=10)
    assert r["600000"] == pytest.approx(1.01 ** 10 - 1, rel=1e-9)


# --------------------------------------------------------------------------- #
# 市值取数：PIT + 陈旧度
# --------------------------------------------------------------------------- #
def _mv(dates: list[str], vals: list[float]) -> dict[str, pd.Series]:
    return {"600000": pd.Series(vals, index=pd.to_datetime(dates))}


def test_mv_asof_never_looks_ahead():
    mv = _mv(["2024-01-31", "2024-02-29", "2024-03-31"], [100.0, 200.0, 300.0])
    got = gr.mv_asof(mv, ["600000"], pd.Timestamp("2024-02-29"))
    assert got["600000"] == pytest.approx(np.log(200.0))


def test_mv_asof_drops_stale_observations():
    """月频数据跨了一个季度还在用，等于拿上季度的市值当今天的。"""
    mv = _mv(["2024-01-31"], [100.0])
    fresh = gr.mv_asof(mv, ["600000"], pd.Timestamp("2024-02-15"))
    stale = gr.mv_asof(mv, ["600000"], pd.Timestamp("2024-09-30"))
    assert "600000" in fresh
    assert "600000" not in stale


def test_mv_asof_skips_nonpositive():
    mv = _mv(["2024-01-31"], [0.0])
    assert gr.mv_asof(mv, ["600000"], pd.Timestamp("2024-02-01")).empty


# --------------------------------------------------------------------------- #
# 中性化
# --------------------------------------------------------------------------- #
def test_neutralize_kills_a_factor_that_is_just_the_control():
    rng = np.random.default_rng(0)
    x = pd.Series(rng.normal(size=200))
    resid = gr.neutralize(x ** 3, pd.DataFrame({"c": x}))     # 单调重述
    assert resid.abs().max() < 1e-8


def test_neutralize_kills_a_pure_industry_bet():
    """因子若只是「某几个行业整体高」，行业中性后必须归零。"""
    sectors, vals = [], []
    for s in range(10):
        for _ in range(20):
            sectors.append(f"行业{s}")
            vals.append(float(s))                 # 因子 = 行业编号，组内无差异
    idx = [f"c{i:03d}" for i in range(len(vals))]
    resid = gr.neutralize(pd.Series(vals, index=idx), None,
                          pd.Series(sectors, index=idx))
    assert resid.abs().max() < 1e-8


def test_neutralize_keeps_within_industry_variation():
    rng = np.random.default_rng(1)
    sectors = [f"行业{i // 20}" for i in range(200)]
    idx = [f"c{i:03d}" for i in range(200)]
    x = pd.Series(rng.normal(size=200), index=idx)      # 与行业无关
    resid = gr.neutralize(x, None, pd.Series(sectors, index=idx))
    assert ls.rank_ic(resid, x) > 0.8

def test_neutralize_ignores_singleton_industries():
    """每只票自成一个行业时，哑变量会把因子完美解释掉，残差恒为 0 —— 假中性。"""
    idx = [f"c{i:03d}" for i in range(200)]
    rng = np.random.default_rng(2)
    x = pd.Series(rng.normal(size=200), index=idx)
    solo = pd.Series([f"行业{i}" for i in range(200)], index=idx)
    resid = gr.neutralize(x, None, solo)
    assert resid.abs().max() > 1e-6            # 单票行业被丢弃，残差没有被抹平


def test_neutralize_refuses_tiny_cross_sections():
    x = pd.Series(np.arange(10, dtype=float))
    assert gr.neutralize(x, pd.DataFrame({"c": x})).empty


# --------------------------------------------------------------------------- #
# 预先声明不能被事后修改
# --------------------------------------------------------------------------- #
def test_confirmatory_count_is_frozen():
    """上一轮就是栽在事后改检验数上。这条用例是那个教训的物理形态。"""
    assert gr.N_CONFIRMATORY == 5
    assert gr.BONFERRONI == pytest.approx(0.01)
    assert gr.HORIZON == 20
    assert gr.FACTOR == "profit_yoy"


# --------------------------------------------------------------------------- #
# 第二轮：预先声明同样必须冻结
# --------------------------------------------------------------------------- #
def test_oos_preregistration_is_frozen():
    """用户 2026-08-14 确认的口径。改这些常量必须同时改这条用例 ——
    这就是「预先声明」在代码里的物理形态。"""
    from quant_orchestrator.research import growth_reversal_oos as oos

    assert oos.FACTOR == "profit_yoy"
    assert oos.REPORT_MONTH == 9          # 三季报
    assert oos.HORIZON == 10              # 交易日
    assert oos.N_CONFIRMATORY == 3
    assert oos.BONFERRONI == pytest.approx(0.05 / 3)
    assert oos.OOS_YEARS == (2010, 2018)  # 上一轮完全没碰过的时间段
    assert oos.FULL_YEARS == (2010, 2025)
    assert oos.MIN_LISTED_BARS == 120


def test_oos_signal_dates_are_q3_deadlines_only():
    from quant_orchestrator.research import growth_reversal_oos as oos

    dates = oos.signal_dates(oos.OOS_YEARS)
    assert len(dates) == 9
    assert all(p.month == 9 and p.day == 30 for p, _ in dates)
    assert all(s.month == 10 and s.day == 31 for _, s in dates)
    assert [p.year for p, _ in dates] == list(range(2010, 2019))


def test_oos_uses_v3_not_v2():
    """指到 cn_data_v2 就只有 733 只、2018 年起 —— 9 期样本外会静默变成 1 期。"""
    from quant_orchestrator.research import growth_reversal_oos as oos

    assert "cn_data_v3" in str(oos.QLIB_V3)
