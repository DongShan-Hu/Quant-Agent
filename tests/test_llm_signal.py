"""AI 读财报验证的实验设计 —— 钉住四个「错了不报错」的点。

旧版 `llm_signal.py` 同时踩中前三个，结论整个作废：

  1. **标签方向反了** —— `Ref($close,-1)/Ref($close,-250)-1` 算的是前向收益的
     负数。IC 符号全反，LLM 真有 alpha 时反而会被判定为无效。
  2. **窗口越界** —— 未来 250 天的数据根本不存在，标签整列 NaN，
     `dropna` 之后面板是空的，却照样打印一个 IC。
  3. **提示词字段不存在** —— 同花顺接口没有 `销售毛利率`，那一行永远是「缺失」。
  4. **口径不对等** —— A股财务摘要是年初至今累计，连续 3 个季度喂给 LLM，
     Q4→Q1 的自然归零会被读成「基本面恶化」。

第 5 个不在这里测但同样致命：单一横截面没有统计功率（见模块 docstring）。
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from quant_orchestrator.research import llm_signal as ls


# --------------------------------------------------------------------------- #
# 1 + 2：前向收益
# --------------------------------------------------------------------------- #
def _close_panel(prices: list[float], start: str = "2024-01-01") -> pd.DataFrame:
    idx = pd.bdate_range(start, periods=len(prices))
    return pd.DataFrame({"600000": prices}, index=idx)


def test_forward_return_is_forward_not_backward():
    """单调上涨的价格序列，前向收益必须为**正**。

    旧版把分子分母写反，这里会拿到负值 —— 这条用例是那个 bug 的正面靶子。
    """
    close = _close_panel([10.0 * (1.01 ** i) for i in range(30)])
    ret = ls.forward_return(close, close.index[0], horizon=10)
    assert ret is not None
    assert ret["600000"] > 0
    # t0 = 第 1 天（信号日之后），t0+10 = 第 11 天
    assert ret["600000"] == pytest.approx(1.01 ** 10 - 1, rel=1e-9)


def test_forward_return_starts_after_signal_date():
    """信号日当天不能成交 —— 财报截止日收盘才算已知。

    价格只在信号日当天暴涨，之后走平：如果误用了当天收盘价做起点，
    收益会是 0；正确口径下起点是次日，收益同样是 0 —— 所以这里反过来构造：
    信号日之后第一天暴涨，正确口径**买不到**这一段。
    """
    close = _close_panel([10.0, 10.0, 20.0, 20.0, 20.0, 20.0, 20.0])
    sig = close.index[1]                       # 信号日 = 第 2 个交易日
    ret = ls.forward_return(close, sig, horizon=2)
    # t0 = index[2] = 20.0（暴涨已经发生在开盘前，我们只能在那之后买）
    assert ret["600000"] == pytest.approx(0.0)

    # 反证：若起点误取信号日当天(10.0)，收益会是 +100%
    assert ret["600000"] != pytest.approx(1.0)


def test_forward_return_returns_none_when_window_exceeds_data():
    """未来窗口越界必须**明确返回 None**，而不是悄悄给一列 NaN。

    旧版正是在这里静默失败：面板被 dropna 清空后，IC 仍然照常打印。
    """
    close = _close_panel([10.0] * 15)
    assert ls.forward_return(close, close.index[0], horizon=250) is None
    assert ls.forward_return(close, close.index[-1], horizon=5) is None


def test_forward_return_handles_suspension_as_nan():
    """停牌（t0 或 t0+h 无报价）必须是 NaN 被剔除，不能拿相邻价格顶上。"""
    # t0 = index[1]，t0+2 = index[3] —— 让终点停牌
    close = _close_panel([10.0, 11.0, 12.0, np.nan, 14.0, 15.0])
    assert pd.isna(ls.forward_return(close, close.index[0], horizon=2)["600000"])
    # 让起点停牌
    close2 = _close_panel([10.0, np.nan, 12.0, 13.0, 14.0, 15.0])
    assert pd.isna(ls.forward_return(close2, close2.index[0], horizon=2)["600000"])


# --------------------------------------------------------------------------- #
# PIT：报告期 -> 披露截止日
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("period, expected", [
    ("2025-03-31", "2025-04-30"),      # 一季报
    ("2025-06-30", "2025-08-31"),      # 半年报
    ("2025-09-30", "2025-10-31"),      # 三季报
    ("2025-12-31", "2026-04-30"),      # 年报，跨年
])
def test_disclosure_deadline(period, expected):
    """信号日必须是法定披露截止日。用报告期末就是提前一个月拿到财报。"""
    assert ls.disclosure_deadline(pd.Timestamp(period)) == pd.Timestamp(expected)


def test_signal_dates_skip_undisclosed_periods():
    """2026-08-14 时，2026 半年报（截止 08-31）还没披露完，不能进面板。"""
    dates = ls.signal_dates(2019, today=pd.Timestamp("2026-08-14"))
    periods = [p.strftime("%Y-%m-%d") for p, _ in dates]
    assert periods[-1] == "2026-03-31"
    assert "2026-06-30" not in periods
    assert all(sig <= pd.Timestamp("2026-08-14") for _, sig in dates)


def test_signal_dates_are_strictly_increasing_and_unique():
    """年报截止日与次年 Q1 相同，不能产生两个同日截面。"""
    sigs = [s for _, s in ls.signal_dates(2019, today=pd.Timestamp("2026-08-14"))]
    assert len(sigs) == len(set(sigs))
    assert sigs == sorted(sigs)


# --------------------------------------------------------------------------- #
# 3：提示词字段必须真实存在
# --------------------------------------------------------------------------- #
def test_every_prompt_field_is_actually_parsed():
    """`销售毛利率` 那种同花顺根本不返回的字段，会让整行永远是「缺失」。"""
    parsed = set(ls.THS_COLUMNS.values())
    for label, field in ls.PROMPT_FIELDS:
        assert field in parsed, f"提示词字段 {label}({field}) 不在解析结果里"


def test_numeric_factors_are_parsed_fields():
    assert set(ls.NUMERIC_FACTORS) <= set(ls.THS_COLUMNS.values())


# --------------------------------------------------------------------------- #
# 4：同季度 YoY 口径 + PIT
# --------------------------------------------------------------------------- #
def _fin_frame() -> pd.DataFrame:
    """2021Q1 ~ 2025Q3 的季度财务表，数值随时间线性递增便于断言。"""
    idx = pd.to_datetime([f"{y}-{m}" for y in range(2021, 2026)
                          for m in ("03-31", "06-30", "09-30", "12-31")])
    data = {f: np.arange(len(idx), dtype=float) for f in ls.THS_COLUMNS.values()}
    return pd.DataFrame(data, index=idx).sort_index()


def test_financials_asof_takes_same_quarter_across_years():
    """取的必须是同一季度的三年，不是连续三个季度。"""
    fin = ls.financials_asof(_fin_frame(), pd.Timestamp("2025-09-30"))
    assert fin is not None
    got = [p.strftime("%Y-%m-%d") for p in fin["periods"]]
    assert got == ["2023-09-30", "2024-09-30", "2025-09-30"]


def test_financials_asof_never_uses_future_periods():
    fin = ls.financials_asof(_fin_frame(), pd.Timestamp("2024-03-31"))
    assert all(p <= pd.Timestamp("2024-03-31") for p in fin["periods"])


def test_financials_asof_requires_the_latest_period():
    """最新一期缺失（财报还没出）就不能进面板，不能拿去年的顶上。"""
    df = _fin_frame().drop(index=pd.Timestamp("2025-09-30"))
    assert ls.financials_asof(df, pd.Timestamp("2025-09-30")) is None


# --------------------------------------------------------------------------- #
# 匿名化：防 LLM 训练数据泄漏
# --------------------------------------------------------------------------- #
def test_anonymous_prompt_leaks_neither_code_nor_year():
    """LLM 训练语料覆盖回测期。给它代码或年份 = 直接给答案。"""
    fin = ls.financials_asof(_fin_frame(), pd.Timestamp("2025-09-30"))
    prompt = ls.build_prompt(fin, code=None)
    assert "600519" not in prompt
    for year in range(2015, 2027):
        assert str(year) not in prompt, f"匿名提示词泄漏了年份 {year}"
    assert "三季报" in prompt          # 季度口径要保留，它不泄漏年份


def test_identified_prompt_includes_code_and_real_periods():
    """对照臂：两臂之差就是泄漏幅度。"""
    fin = ls.financials_asof(_fin_frame(), pd.Timestamp("2025-09-30"))
    prompt = ls.build_prompt(fin, code="600519")
    assert "600519" in prompt
    assert "2025-09" in prompt


# --------------------------------------------------------------------------- #
# 统计层
# --------------------------------------------------------------------------- #
def test_load_close_default_start_predates_the_data():
    """默认起点必须早于任何数据集的起点。

    这里原来硬编码 `2018-01-01`（给 cn_data_v2 写的）。换到有 2010 年历史的
    cn_data_v3 之后，2010-2017 的截面全部变空且**不报错** —— 表现是
    「回补了 8 年数据，可用截面一个没多」。实测就这么翻过一次车。
    """
    import inspect
    sig = inspect.signature(ls.load_close)
    assert pd.Timestamp(sig.parameters["start"].default) <= pd.Timestamp("2005-01-01")


def test_rank_ic_refuses_tiny_cross_sections():
    """n=40 单截面测不出 IC=0.03。样本不够就返回 NaN，不返回一个像模像样的数。"""
    rng = np.random.default_rng(0)
    x = pd.Series(rng.normal(size=20))
    y = pd.Series(rng.normal(size=20))
    assert np.isnan(ls.rank_ic(x, y))


def test_rank_ic_recovers_a_known_relationship():
    x = pd.Series(np.arange(100, dtype=float))
    assert ls.rank_ic(x, x) == pytest.approx(1.0)
    assert ls.rank_ic(x, -x) == pytest.approx(-1.0)


def test_orthogonalize_removes_a_monotone_restatement_of_one_factor():
    """LLM 若只是把某个因子换了种说法（任意单调变换），残差必须归零。

    注意正交化是在**秩空间**做的（和 Spearman IC 同一口径，且 LLM 打分本来
    就是 -2~+2 的序数）。所以「归零」的判据是**单调**而不是线性：
    `y = a**3` 与 `a` 的秩完全一致 → 残差 0；而线性组合 `2a-3b` 经过秩变换
    后不再是 rank(a)、rank(b) 的线性组合，留下残差是正常的。
    """
    rng = np.random.default_rng(1)
    a = pd.Series(rng.normal(size=200))
    b = pd.Series(rng.normal(size=200))
    resid = ls.orthogonalize(a ** 3, pd.DataFrame({"a": a, "b": b}))
    assert resid.abs().max() < 1e-8


def test_orthogonalize_keeps_the_independent_component():
    rng = np.random.default_rng(2)
    a = pd.Series(rng.normal(size=200))
    extra = pd.Series(rng.normal(size=200))
    resid = ls.orthogonalize(a + extra, pd.DataFrame({"a": a}))
    assert resid.std() > 0.3


def test_ic_stats_t_value_scales_with_number_of_periods():
    """同样的 IC 均值，截面越多 t 值越大 —— 这正是旧版单截面缺的东西。"""
    few = ls.ic_stats(pd.Series([0.03, 0.01, 0.02, 0.04]))
    many = ls.ic_stats(pd.Series([0.03, 0.01, 0.02, 0.04] * 9))
    assert few["IC均值"] == pytest.approx(many["IC均值"])
    assert many["t值"] > few["t值"] * 2.5
    assert many["胜率"] == 1.0


def test_universe_limit_samples_instead_of_taking_the_prefix():
    """取前 N 个（旧版做法）会全是 SH6000xx —— 一个行业暴露，横截面没意义。"""
    if not (ls.QLIB_DIR / "instruments" / "all.txt").exists():
        pytest.skip("本机没有 qlib 数据目录")
    full = ls.universe(None)
    sub = ls.universe(80)
    assert len(sub) == 80
    assert sub != full[:80]
    assert set(sub) <= set(full)
    assert ls.universe(80) == sub                 # 固定 seed，可复现


def test_rank_ic_handles_binary_factors():
    """0/1 二值字段的秩相关是良定义的。曾经卡在 nunique<3，导致 `outlook`
    这类二值抽取字段整列静默返回 NaN。"""
    rng = np.random.default_rng(7)
    x = pd.Series(rng.integers(0, 2, size=200).astype(float))
    y = x * 2 + rng.normal(scale=0.1, size=200)
    ic = ls.rank_ic(x, y)
    assert not np.isnan(ic) and ic > 0.8


def test_rank_ic_still_rejects_constant_factors():
    x = pd.Series(np.ones(200))
    y = pd.Series(np.arange(200, dtype=float))
    assert np.isnan(ls.rank_ic(x, y))
