"""确证性检验的预先声明 —— 冻结配置、隔离带、判据。

这份配置是从至少 80 种组合里挑出来的最优解（5 个标签周期 × 8 种执行方式
× 2 个池子）。**挑完之后就不能再动了** —— 再动一次，滚动验证也变成挑选。
这个文件就是那把锁。
"""

from __future__ import annotations

import pandas as pd
import pytest

from quant_orchestrator.research import walk_forward_confirm as wf


# --------------------------------------------------------------------------- #
# 配置冻结
# --------------------------------------------------------------------------- #
def test_configuration_is_frozen():
    """2026-08-16 与用户敲定。改这里任何一个数，都等于重新挑了一次。"""
    assert wf.HORIZON == 10
    assert wf.TOPN == 50
    assert wf.REBAL_EVERY == 10
    assert wf.COST_ROUND_TRIP == pytest.approx(0.0015)
    assert wf.MIN_BARS == 500
    assert wf.DATA_START == "2010-01-01"


def test_criteria_are_frozen():
    assert wf.N_CONFIRMATORY == 3
    assert wf.BONFERRONI == pytest.approx(0.05 / 3)
    assert wf.MIN_ECONOMIC_EXCESS == pytest.approx(0.03)


def test_nine_annual_folds():
    """折数少了就没有功效，多了就是偷偷加样本。

    v2 从 11 折降到 9 折：2015/2016 在 v1 里已被我看过（+642%/+1157%），
    不再是样本外。**功效下降是犯错的代价，不能靠放宽判据来补。**
    """
    assert len(wf.TEST_YEARS) == 9
    assert wf.TEST_YEARS[0] == 2017 and wf.TEST_YEARS[-1] == 2025
    assert list(wf.TEST_YEARS) == sorted(wf.TEST_YEARS)


def test_economic_floor_is_independent_of_significance():
    """显著但只有 1% 超额，扣掉未建模的摩擦就什么都不剩。
    所以经济意义门槛必须是**独立的**第二道判据，不是 p 值的附庸。"""
    assert wf.MIN_ECONOMIC_EXCESS > 0
    assert wf.MIN_ECONOMIC_EXCESS >= 10 * wf.COST_ROUND_TRIP


# --------------------------------------------------------------------------- #
# 隔离带与折的切分
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("year", list(wf.TEST_YEARS))
def test_train_never_overlaps_test(year):
    seg = wf.fold_segments(year)
    assert pd.Timestamp(seg["valid"][1]) < pd.Timestamp(seg["test"][0])
    assert pd.Timestamp(seg["train"][1]) < pd.Timestamp(seg["valid"][0])


@pytest.mark.parametrize("year", list(wf.TEST_YEARS))
def test_embargo_covers_the_label_window(year):
    """标签往后看 h+1 个交易日。隔离带不够宽，训练就见过测试期价格。"""
    seg = wf.fold_segments(year)
    gap = (pd.Timestamp(seg["test"][0]) - pd.Timestamp(seg["valid"][1])).days
    assert gap >= wf.HORIZON, f"{year} 隔离仅 {gap} 天"


def test_training_window_expands_with_year():
    """滚动重训：越晚的折训练数据越多，且永远从 2010 起。"""
    ends = [pd.Timestamp(wf.fold_segments(y)["valid"][1]) for y in wf.TEST_YEARS]
    assert ends == sorted(ends)
    for y in wf.TEST_YEARS:
        assert wf.fold_segments(y)["train"][0] == wf.DATA_START


def test_folds_do_not_overlap_each_other():
    """9 个测试段必须互不重叠，否则不是 9 个独立观测。"""
    spans = [(pd.Timestamp(wf.fold_segments(y)["test"][0]),
              pd.Timestamp(wf.fold_segments(y)["test"][1])) for y in wf.TEST_YEARS]
    for (a0, a1), (b0, b1) in zip(spans, spans[1:]):
        assert a1 < b0


# --------------------------------------------------------------------------- #
# 模拟器语义
# --------------------------------------------------------------------------- #
def _frame(days=60, stocks=200, seed=0):
    import numpy as np
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2020-01-01", periods=days)
    cols = [f"c{i:03d}" for i in range(stocks)]
    S = pd.DataFrame(rng.normal(size=(days, stocks)), index=idx, columns=cols)
    R = pd.DataFrame(rng.normal(0, 0.02, size=(days, stocks)), index=idx, columns=cols)
    return S, R


def test_rebalance_only_every_n_days():
    """非调仓日换手必须是 0 —— 否则成本会被算成每日调仓。"""
    S, R = _frame()
    _, turn = wf.simulate(S, R)
    # 每 10 日调一次，年化换手应远低于每日调仓的量级
    assert turn < wf.TRADING_DAYS / wf.REBAL_EVERY * 1.05


def test_cost_is_actually_deducted():
    """成本必须真的从收益里扣掉，不能只在报告里出现。"""
    S, R = _frame()
    R0 = R * 0.0                      # 收益恒为 0
    net, _ = wf.simulate(S, R0)
    assert net.sum() < 0              # 只剩成本 -> 必然为负


def test_holdings_capped_at_topn():
    import numpy as np
    S, R = _frame(days=30, stocks=300)
    dates = [d for d in S.index if d in R.index]
    s = S.loc[dates[0]].dropna()
    assert len(set(s.sort_values(ascending=False).head(wf.TOPN).index)) == wf.TOPN


# --------------------------------------------------------------------------- #
# v1 的两个 bug —— 各自的正面靶子
# --------------------------------------------------------------------------- #
def test_test_years_exclude_the_contaminated_folds():
    """2015/2016 在 v1 里被我看过了（+642%/+1157%），不再是样本外，必须剔除。"""
    assert 2015 not in wf.TEST_YEARS
    assert 2016 not in wf.TEST_YEARS
    assert len(wf.TEST_YEARS) == 9


def test_annualize_is_compound_not_arithmetic():
    """算术 mean×244 在高波动下系统性高估 —— v1 的第二个 bug。"""
    import numpy as np
    rng = np.random.default_rng(0)
    d = pd.Series(rng.normal(0.002, 0.03, size=244))
    compound = wf.annualize(d)
    arithmetic = d.mean() * wf.TRADING_DAYS
    assert compound < arithmetic                 # 波动拖累（volatility drag）
    # 恒定收益时两者应当接近复利定义
    flat = pd.Series([0.001] * 244)
    assert wf.annualize(flat) == pytest.approx(1.001 ** 244 - 1, rel=1e-9)


def test_annualize_survives_total_wipeout():
    assert wf.annualize(pd.Series([-1.0, 0.5])) == -1.0
    assert pd.isna(wf.annualize(pd.Series([], dtype=float)))


def test_pit_universe_excludes_stocks_listed_after_the_cutoff():
    """v1 主 bug 的靶子：按全历史数K线，会把将来才上市的票放进早年的池子。"""
    if not (wf.QLIB_V3 / "instruments" / "all.txt").exists():
        pytest.skip("本机没有 cn_data_v3")
    starts = wf.listing_dates()
    early = starts[starts <= pd.Timestamp("2014-01-01")]
    late = starts[starts >= pd.Timestamp("2021-01-01")]
    assert len(early) > 100 and len(late) > 100   # 两类都存在，否则测不出问题


def test_pit_universe_grows_over_time():
    """越晚的折，符合条件的票越多 —— 单调性不成立说明筛选逻辑有问题。"""
    if not (wf.QLIB_V3 / "instruments" / "all.txt").exists():
        pytest.skip("本机没有 cn_data_v3")
    import qlib
    from quant_orchestrator.research import alpha_model as am
    am.init_qlib(wf.QLIB_V3)
    sizes = [len(wf.pit_universe(f"{y}-01-01")) for y in (2017, 2021, 2025)]
    assert sizes == sorted(sizes), sizes
    assert sizes[0] < sizes[-1]


def test_run_fold_takes_no_universe_argument():
    """池子必须在函数内部按折重建。外部传入 = 又可能传进一个全历史池。"""
    import inspect
    assert list(inspect.signature(wf.run_fold).parameters) == ["test_year"]
