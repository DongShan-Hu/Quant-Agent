"""资金前沿与真实成本模型 —— 钉住 2026-11-02 修掉的那个错误假设。

原来 `horizon_sweep.COST_ROUND_TRIP = 0.0015` 是写死的，注释声称"含 5 元最低
佣金，和 intraday_t 同源"。两句都不对：

    0.15% 反解  = 单笔 1 万元 **且滑点为零**  → TOPN=50 即隐含 50 万本金
    intraday_t  = 单笔 2 万元                → 只手续费 0.10%，口径不同
    15 万 / 50  = 单笔 3000 元               → 含滑点 0.58%，是写死值的 3.9 倍

这不是调参，是改错误假设 —— 它在前向检验之前就是错的。
这里的测试分两类：**算术**（纯函数，必须永远成立）和**实测**（依赖本地数据，
缺数据时跳过）。
"""

from __future__ import annotations

import math
import pathlib

import numpy as np
import pytest

from quant_orchestrator.paper import fees
from quant_orchestrator.research import capital_frontier as cf
from quant_orchestrator.research import horizon_sweep as hs


# --------------------------------------------------------------------------- #
# 成本是资金的函数
# --------------------------------------------------------------------------- #
def test_hardcoded_cost_constant_is_gone():
    """0.15% 不许再以字面量形式出现在成本口径里 —— 它隐含了一个账户规模。"""
    assert hs.COST_ROUND_TRIP != pytest.approx(0.0015), (
        "COST_ROUND_TRIP 又变回写死值了；它必须由 cost_round_trip() 从 CAPITAL 推出"
    )
    assert hs.COST_ROUND_TRIP == pytest.approx(hs.cost_round_trip())


def test_old_constant_reverse_solves_to_the_hidden_assumption():
    """0.15% 对应单笔 1 万元且滑点为零 —— 把那个被藏起来的假设钉在这里。"""
    assert fees.round_trip_pct(10_000, slippage=0.0) == pytest.approx(0.0015)
    # 含 fees 自己的默认滑点就不是 0.15% 了 —— 旧值连本项目的滑点都没算
    assert fees.round_trip_pct(10_000) == pytest.approx(0.0035)


def test_commission_floor_binds_below_twenty_thousand():
    """5/0.00025 = 2 万元。低于它，成本就开始由最低佣金主导。"""
    assert fees.floor_binds_below() == pytest.approx(20_000.0)
    below = fees.round_trip_pct(10_000, slippage=0.0)
    at = fees.round_trip_pct(20_000, slippage=0.0)
    above = fees.round_trip_pct(50_000, slippage=0.0)
    assert below > at
    assert at == pytest.approx(above), "地板之上，手续费率应该不随金额变"


def test_cost_is_monotone_decreasing_in_order_size():
    """单笔越小成本越高。反过来就是把小账户算便宜了。"""
    sizes = [1_000, 3_000, 10_000, 20_000, 100_000]
    costs = [fees.round_trip_pct(s) for s in sizes]
    assert costs == sorted(costs, reverse=True)


def test_fifteen_man_cost_is_nearly_four_times_the_old_constant():
    """15 万分 50 只的真实往返成本 —— 所有旧结论对这个账户都偏乐观。"""
    c = hs.cost_round_trip(capital=150_000, topn=50)
    assert c == pytest.approx(0.005833, abs=1e-5)
    assert c / 0.0015 > 3.5


def test_zero_capital_cost_is_not_silently_finite():
    assert math.isinf(fees.round_trip_pct(0.0))


# --------------------------------------------------------------------------- #
# 一手约束 —— 宽度的物理上限
# --------------------------------------------------------------------------- #
def test_lot_size_is_one_hundred_shares():
    assert fees.LOT_SIZE == 100


def test_lot_constraint_caps_names_for_a_small_account():
    """中位一手 1238 元，15 万每只 3 手 → 40 只。TOPN=50 本来就装不下。"""
    assert fees.max_names(150_000, 1238.0, min_lots=3) == 40
    assert fees.max_names(150_000, 1238.0, min_lots=1) == 121


def test_max_names_scales_linearly_with_capital():
    a = fees.max_names(150_000, 1238.0, 3)
    b = fees.max_names(1_500_000, 1238.0, 3)
    assert b == pytest.approx(10 * a, rel=0.02)


def test_max_names_is_zero_not_negative_for_no_capital():
    assert fees.max_names(0, 1238.0) == 0
    assert fees.max_names(150_000, 0.0) == 0


# --------------------------------------------------------------------------- #
# 宽度必须能随资金变
# --------------------------------------------------------------------------- #
def test_breadth_follows_topn_not_the_module_constant():
    """implied_ir 以前用模块全局 TOPN 算宽度，资金一变就算错。"""
    a = hs.implied_ir(0.0835, 0.3357, 0.8316, 10, 0.03, topn=50)
    b = hs.implied_ir(0.0835, 0.3357, 0.8316, 10, 0.03, topn=200)
    assert b["毛IR"] == pytest.approx(a["毛IR"] * 2.0, rel=1e-6)   # √4 = 2


def test_implied_ir_default_topn_is_unchanged():
    """不传 topn 时必须和改动前完全一致，否则旧结论的复现就断了。"""
    a = hs.implied_ir(0.0437, 0.5205, 0.7094, 1, 0.2597)
    b = hs.implied_ir(0.0437, 0.5205, 0.7094, 1, 0.2597, topn=hs.TOPN)
    assert a["净IR"] == pytest.approx(b["净IR"])


# --------------------------------------------------------------------------- #
# 验证年数 —— 比净 IR 本身更有决定性的一列
# --------------------------------------------------------------------------- #
def test_years_to_significance_inverts_t_equals_ir_sqrt_years():
    """t = IR×√年。反过来 年 = (1.96/IR)²，代回去 t 必须等于 1.96。"""
    for ir in (0.3, 0.9, 1.5, 3.0):
        yr = cf.years_to_significance(ir)
        assert ir * math.sqrt(yr) == pytest.approx(cf.CONFIDENCE_Z)


def test_years_to_significance_is_infinite_for_a_losing_strategy():
    """净 IR ≤ 0 的策略永远分不开 —— 不许返回一个有限的"再等等"。"""
    assert math.isinf(cf.years_to_significance(0.0))
    assert math.isinf(cf.years_to_significance(-1.0))


def test_a_small_ir_needs_an_unusable_number_of_years():
    """净 IR 0.5 要 15 年 —— 点估计再好看也不可用。"""
    assert cf.years_to_significance(0.5) == pytest.approx(15.4, abs=0.2)


# --------------------------------------------------------------------------- #
# 价格分布的取样口径
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("name,ok", [
    ("sz000001.csv", True), ("sh600000.csv", True), ("sz300750.csv", True),
    ("sz301618.csv", True), ("sh688009.csv", True), ("bj430047.csv", True),
    ("sh000001.csv", False),      # 上证指数
    ("sz399001.csv", False),      # 深证成指
    ("sh900901.csv", False),      # B 股
    ("_refresh.log", False),
])
def test_price_sample_excludes_indices_and_b_shares(name, ok):
    """指数混进价格分布会把一手市值算歪，而且不报错。"""
    assert bool(cf._STOCK.match(name)) is ok


# --------------------------------------------------------------------------- #
# 实测部分（缺数据时跳过）
# --------------------------------------------------------------------------- #
needs_sweep = pytest.mark.skipif(not cf.SWEEP_JSON.exists(),
                                 reason="没有 horizon_sweep.json")
needs_lot = pytest.mark.skipif(not cf.LOT_CACHE.exists(),
                               reason="没有 lot_value.json")


@needs_sweep
def test_measured_inputs_carry_no_cost_column():
    """成本必须在前沿里重算。把旧的年化成本带进来就等于没改。"""
    M = cf.load_measured()
    assert set(M.columns) == {"horizon", "RankIC", "信号自相关", "单次换手"}
    assert len(M) >= 4


@needs_sweep
@needs_lot
def test_daily_horizon_is_negative_at_every_capital_level():
    """h=1（短线）在 15 万到 300 万每一档都是负的 —— 这是整个前沿的结论。"""
    F = cf.frontier()
    d = F[F["horizon"] == 1]
    assert len(d) >= 4
    assert (d["净IR"] < 0).all(), f"h=1 居然有正的：\n{d}"
    assert d["需要年数"].map(math.isinf).all()


@needs_sweep
@needs_lot
def test_fifteen_man_cannot_verify_itself_within_a_useful_horizon():
    """15 万最好的一档也要 4 年以上才能和零分开 —— 这是"该咋办"的答案。"""
    F = cf.frontier(capitals=(150_000,))
    best = F.loc[F["净IR"].idxmax()]
    assert best["净IR"] > 0
    assert best["需要年数"] > 3.0, "如果这条松了，说明成本模型又被放宽了"
    assert int(best["持仓数"]) <= int(best["可行持仓上限"])


@needs_sweep
@needs_lot
def test_net_ir_improves_with_capital_at_the_viable_horizon():
    """资金是当前的绑定约束：同一个 h，钱多就是更好。"""
    F = cf.frontier(capitals=(150_000, 500_000, 1_000_000))
    s = F[F["horizon"] == 10].sort_values("本金")["净IR"].tolist()
    assert s == sorted(s), f"净 IR 没有随资金单调上升：{s}"


@needs_sweep
@needs_lot
def test_every_chosen_topn_respects_the_lot_constraint():
    """挑出来的持仓数不许超过一手约束 —— 超了就是买不进去的组合。"""
    F = cf.frontier()
    assert (F["持仓数"] <= F["可行持仓上限"]).all()
    assert (F["持仓数"] > 0).all()


@needs_lot
def test_measured_lot_value_is_in_the_right_order_of_magnitude():
    """中位一手约 1200 元。偏离一个数量级说明取样把指数或 B 股混进来了。"""
    lot = cf.measure_lot_value()
    assert 500 < lot["一手市值中位数"] < 5_000
    assert lot["只数"] > 4_000
    p = lot["价格分位"]
    assert float(p["10"]) < float(p["50"]) < float(p["90"])


# --------------------------------------------------------------------------- #
# 阳性对照 —— 没见它响过的检查不算检查（LESSONS 4.1.2）
# --------------------------------------------------------------------------- #
@needs_sweep
@needs_lot
def test_zero_cost_would_flip_the_daily_horizon_positive():
    """证明是成本在杀 h=1，而不是成本项没接上线。

    把成本置零后 h=1 必须转正；不转，说明 annual_cost 根本没进 implied_ir。
    （注意：这只检验代码接线，**不是**说零成本就能赚钱 —— 日内规则的毛收益
    本身就不显著，t≈1.0 p=0.23~0.35，见 LESSONS 4.2。）
    """
    M = cf.load_measured()
    row = M[M["horizon"] == 1].iloc[0]
    r = hs.implied_ir(float(row["RankIC"]), float(row["信号自相关"]),
                      float(row["单次换手"]), 1, annual_cost=0.0, topn=10)
    assert r["净IR"] > 0, "成本置零都不转正 —— 成本项没接上"
    assert r["成本拖累"] == 0.0

    real = cf.best_topn(row, 150_000, cap_names=40)
    assert real["净IR"] < 0
    assert real["成本拖累"] > 2.0          # 年化成本 55% / 波动 20%


# --------------------------------------------------------------------------- #
# 档案：数字必须和 LESSONS 对上，否则下次又得重新量一遍
# --------------------------------------------------------------------------- #
def test_lessons_records_the_wrong_assumption_with_the_measured_numbers():
    """把 1.7 的关键数字钉住 —— 文档和代码漂移是本项目栽过的一类。"""
    L = (pathlib.Path(__file__).resolve().parents[1] / 'LESSONS.md').read_text('utf-8')
    assert '### 1.7 成本常数把账户规模藏进去了' in L
    for token in ('A = 10,000 元/笔',      # 0.15% 的反解
                  '0.58%',                 # 15 万的真实往返
                  '3.9 倍',                # 倍数
                  '5 / 0.00025 = 2 万元',  # 地板拐点
                  '1,238 元',              # 中位一手市值
                  '40 只',                 # 一手约束下的持仓上限
                  '4.6 年',                # 15 万的验证年数
                  '49.76%'):               # 低点在前
        assert token in L, f'LESSONS 里找不到 {token}'


def test_lessons_separates_fixing_an_assumption_from_tuning_a_parameter():
    """这条规矩是本次最该留下的 —— 少了它，下次就会拿它当调参的借口。"""
    L = (pathlib.Path(__file__).resolve().parents[1] / 'LESSONS.md').read_text('utf-8')
    assert '改一个**错误假设**和**调一个参数**是两件事' in L
    assert '不需要重新训练任何模型' in L


# --------------------------------------------------------------------------- #
# 冻结的预先声明 —— 错的常数也不能就地改
# --------------------------------------------------------------------------- #
def test_the_frozen_cost_constant_stays_frozen():
    """0.0015 是错的，但 9 折和前向检验都在它之下产生，改掉就不可复现。"""
    from quant_orchestrator.research import walk_forward_confirm as wfc
    assert wfc.COST_ROUND_TRIP == pytest.approx(0.0015), (
        "冻结值被改了。错误假设要修，但修在 COST_ROUND_TRIP_REAL 上，"
        "不是就地覆盖 —— 否则旧结果不可复现，见 LESSONS 1.7"
    )


def test_the_real_cost_sits_next_to_the_frozen_one():
    """两个值必须同时在场：一个复现过去，一个供下次预先声明使用。"""
    from quant_orchestrator.research import walk_forward_confirm as wfc
    assert wfc.CAPITAL == 150_000
    assert wfc.COST_ROUND_TRIP_REAL == pytest.approx(
        hs.cost_round_trip(wfc.CAPITAL, wfc.TOPN))
    assert wfc.COST_ROUND_TRIP_REAL / wfc.COST_ROUND_TRIP > 3.5


def test_the_amendment_says_why_the_frozen_value_was_not_overwritten():
    """理由必须写在代码里。写在对话里的规矩下次就没了。"""
    src = (pathlib.Path(__file__).resolve().parents[1]
           / "quant_orchestrator" / "research" / "walk_forward_confirm.py"
           ).read_text("utf-8")
    assert "2026-11-02 成本修正记录" in src
    assert "不可复现" in src
    assert "看过结果之后动成本参数" in src
    assert "UNINFORMATIVE" in src


def test_forward_test_reports_both_costs_without_rejudging():
    """报告两个口径，但裁定不改 —— 把这个姿态钉住。"""
    src = (pathlib.Path(__file__).resolve().parents[1]
           / "quant_orchestrator" / "research" / "forward_test.py").read_text("utf-8")
    assert "COST_ROUND_TRIP_REAL" in src
    # 必须从 walk_forward_confirm 导入 —— 原来是从 horizon_sweep 导的，
    # 于是**打印的成本和 simulate 实际扣的成本是两个不同的常数**
    assert "from .walk_forward_confirm import" in src
    head = src.split("logger = get_logger")[0]
    assert "COST_ROUND_TRIP" in head.split("from .walk_forward_confirm import")[1]
    assert "不用来改判" in src


@pytest.mark.skipif(
    not (pathlib.Path(__file__).resolve().parents[1]
         / "data" / "alpha_model" / "forward_test_result.json").exists(),
    reason="没有前向检验结果")
def test_the_frozen_verdict_is_untouched():
    """冻结的裁定就是冻结的。成本修正把超额推过击杀线，也不许回头改它。"""
    import json
    j = json.loads((pathlib.Path(__file__).resolve().parents[1] / "data"
                    / "alpha_model" / "forward_test_result.json").read_text("utf-8"))
    assert j["verdict"] == "UNINFORMATIVE"
    assert j["window_excess"] == pytest.approx(-0.18955, abs=1e-4)
    assert j["window"] == ["2026-08-17", "2026-10-30"]


@pytest.mark.skipif(
    not (pathlib.Path(__file__).resolve().parents[1]
         / "data" / "alpha_model" / "forward_test_result.json").exists(),
    reason="没有前向检验结果")
def test_the_cost_correction_moves_the_excess_past_the_kill_line():
    """方向是已知的，而且对假设不利 —— 所以必须报告，不能藏。

    窗口累计换手 = 年化换手/244×天数。旧成本吃掉 0.605%，真实成本吃掉 2.354%。
    冻结超额 −18.96% → 约 −20.70%，越过 −20% 的击杀线。
    **这不是新的裁定**，是对冻结裁定稳健性的一个说明（见 LESSONS 1.7）。
    """
    import json
    j = json.loads((pathlib.Path(__file__).resolve().parents[1] / "data"
                    / "alpha_model" / "forward_test_result.json").read_text("utf-8"))
    from quant_orchestrator.research import walk_forward_confirm as wfc
    sum_tt = j["turnover_annual"] / hs.TRADING_DAYS * j["trading_days"]
    assert sum_tt == pytest.approx(4.036, abs=0.01)
    delta = sum_tt * (wfc.COST_ROUND_TRIP_REAL - wfc.COST_ROUND_TRIP)
    assert delta == pytest.approx(0.01749, abs=1e-4)
    corrected = j["window_excess"] - delta
    assert corrected == pytest.approx(-0.2070, abs=1e-3)
    assert corrected < -0.20, "若这条不成立，说明成本或换手被改过"
