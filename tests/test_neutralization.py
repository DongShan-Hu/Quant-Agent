"""中性化检验 —— 钉住预先声明的每一个常量和判据。

预先声明：`reports/prereg_neutralization_2026-11-02.md`，冻结于 18:40，跑之前定稿。
本文件写在**跑之前**。任何一条在看到结果之后被放宽，都等于这个检验没做过。

最容易出的三类错，这里各有对照：
  · 对照组选错（拿全池 raw 对缩池中性）-> 缩池让分 −0.3158 会被错记
  · 幅度不够但统计显著 -> 预先声明判 NULL，`test_significant_but_too_small_is_null`
  · 功效不足却声称零结果 -> 判 UNDERPOWERED，`test_underpowered_beats_null`
"""

from __future__ import annotations

import json
import math
import pathlib

import numpy as np
import pandas as pd
import pytest

from quant_orchestrator.research import capital_frontier as cf
from quant_orchestrator.research import horizon_sweep as hs
from quant_orchestrator.research import neutralize as nz

ROOT = pathlib.Path(__file__).resolve().parents[1]
PREREG = ROOT / "reports" / "prereg_neutralization_2026-11-02.md"


# --------------------------------------------------------------------------- #
# 冻结的常量
# --------------------------------------------------------------------------- #
def test_frozen_constants_match_the_prereg():
    """逐项对预先声明。改一个就得改两处，这是故意的摩擦。"""
    assert nz.HORIZON == 20
    assert nz.TOPN == 40                   # 15 万的一手约束，不是 50
    assert nz.REBAL_EVERY == 20
    assert nz.CAPITAL == 150_000
    assert nz.BLOCK == nz.HORIZON          # 块长 = 标签周期
    assert nz.N_BOOT == 10_000
    assert nz.N_VARIANTS == 3
    assert len(nz.VARIANTS) == nz.N_VARIANTS
    assert nz.BONFERRONI == pytest.approx(0.05 / 3)
    assert nz.DELTA_IC_MEANINGFUL == pytest.approx(0.0599)
    assert nz.MIN_GROUP == 5
    assert nz.SIZE_WINDOW == 20
    assert nz.WINDOW == ("2024-07-01", "2026-08-05")


def test_topn_is_the_lot_constrained_number_not_fifty():
    """TOPN=50 对 15 万是买不进去的数（一手 1238 元 × 3 手 × 50 > 15 万）。"""
    lot = cf.measure_lot_value() if cf.LOT_CACHE.exists() else {"一手市值中位数": 1238.0}
    assert nz.TOPN == nz.TOPN and nz.TOPN <= 40
    from quant_orchestrator.paper import fees
    assert fees.max_names(nz.CAPITAL, lot["一手市值中位数"], 3) == nz.TOPN


def test_cost_comes_from_the_real_model_not_the_frozen_constant():
    """这个检验必须用真实成本 0.517%，不是写死的 0.15%（LESSONS 1.7）。"""
    from quant_orchestrator.paper import fees
    c = fees.round_trip_pct(nz.CAPITAL / nz.TOPN)
    assert c == pytest.approx(0.005167, abs=1e-5)
    assert c / 0.0015 > 3.0


def test_the_economic_threshold_is_derived_not_chosen():
    """+0.0599 必须能从资金前沿反推出来，不能是个看着顺眼的数。

    3 年内可验证 -> 净IR ≥ 1.96/√3；反解所需 RankIC；减去现值 0.0989。
    """
    M = cf.load_measured()
    r20 = M[M["horizon"] == 20].iloc[0]
    ic, ac, turn = (float(r20["RankIC"]), float(r20["信号自相关"]),
                    float(r20["单次换手"]))
    from quant_orchestrator.paper import fees
    cost = fees.round_trip_pct(nz.CAPITAL / nz.TOPN)
    annual_cost = turn * (hs.TRADING_DAYS / nz.HORIZON) * cost
    r = hs.implied_ir(ic, ac, turn, nz.HORIZON, annual_cost, topn=nz.TOPN)

    cover = 1480 / 2726
    sqrt_breadth = math.sqrt(nz.TOPN * r["有效调仓"] * cover)
    need_ir = cf.CONFIDENCE_Z / math.sqrt(3.0)
    need_ic = (need_ir + r["成本拖累"]) / (r["TC"] * sqrt_breadth)
    assert need_ic - ic == pytest.approx(nz.DELTA_IC_MEANINGFUL, abs=0.002)


def test_the_universe_shrinkage_handicap_is_what_the_prereg_says():
    """缩到 1480 只，净IR 从 +0.9115 掉到 +0.5957 —— 让分 −0.3158。

    这个数决定了对照组必须选同池 raw。它算错，整个检验的归因就错了。
    """
    M = cf.load_measured()
    r20 = M[M["horizon"] == 20].iloc[0]
    base = cf.best_topn(r20, nz.CAPITAL, cap_names=nz.TOPN)
    assert base["净IR"] == pytest.approx(0.9115, abs=0.002)
    assert base["需要年数"] == pytest.approx(4.6, abs=0.1)

    cover = 1480 / 2726
    net_restricted = (base["TC"] * base["毛IR"] * math.sqrt(cover)
                      - base["成本拖累"])
    assert net_restricted == pytest.approx(0.5957, abs=0.002)
    assert base["净IR"] - net_restricted == pytest.approx(0.3158, abs=0.002)
    assert cf.years_to_significance(net_restricted) == pytest.approx(10.8, abs=0.2)


# --------------------------------------------------------------------------- #
# 行业轴的三件必须做的事
# --------------------------------------------------------------------------- #
def test_non_industry_buckets_are_declared():
    """「次新股」「开发区」是时变标签，不是行业 —— 用它们做组会引入未来函数。"""
    assert "次新股" in nz.NON_INDUSTRY
    assert "开发区" in nz.NON_INDUSTRY


@pytest.mark.skipif(not nz.SECTOR_MAP.exists(), reason="没有 sector_map.json")
def test_tiny_and_non_industry_groups_are_merged_into_other():
    raw = json.loads(nz.SECTOR_MAP.read_text("utf-8"))
    names = sorted({f"SH{c}" if c.startswith("6") else f"SZ{c}" for c in raw})
    groups, diag = nz.load_industry(names)
    counts = pd.Series(groups).value_counts()
    for g, n in counts.items():
        if g == nz.OTHER:
            continue
        assert n >= nz.MIN_GROUP, f"{g} 只有 {n} 只，应该并进 {nz.OTHER}"
    for bad in nz.NON_INDUSTRY:
        assert bad not in set(groups.values()), f"{bad} 没并掉"
    assert diag["最终组数"] <= diag["原始桶数"]


@pytest.mark.skipif(not nz.SECTOR_MAP.exists(), reason="没有 sector_map.json")
def test_industry_coverage_gap_is_reported_and_not_random():
    """缺口系统性地漏创业板/科创板 —— 必须报出来，否则会被当成随机缺失。"""
    pred_names = [f"SZ30{i:04d}" for i in range(500)] + \
                 [f"SH60{i:04d}" for i in range(500)]
    groups, diag = nz.load_industry(pred_names)
    assert "缺口代码段" in diag
    assert diag["覆盖率"] < 1.0
    assert isinstance(diag["缺口代码段"], list)


# --------------------------------------------------------------------------- #
# 中性化本身：阳性对照 + 不许填 0
# --------------------------------------------------------------------------- #
def _panel(n_per_group=40, n_groups=6, seed=0):
    rng = np.random.default_rng(seed)
    names, groups = [], {}
    for g in range(n_groups):
        for i in range(n_per_group):
            s = f"SH6{g:02d}{i:03d}"
            names.append(s)
            groups[s] = f"行业{g}"
    offs = rng.normal(scale=2.0, size=n_groups)
    vals = {}
    for s in names:
        g = int(s[3:5])
        vals[s] = offs[g] + rng.normal(scale=0.5)
    return pd.Series(vals), groups


def test_industry_neutralization_removes_the_group_offsets():
    """阳性对照：注入纯行业偏移，中性化后组均值必须全部归零。"""
    s, groups = _panel()
    before = s.groupby(pd.Series(groups)).mean()
    assert before.abs().max() > 1.0                  # 偏移确实存在
    r = nz.neutralize_day(s, groups, None)
    after = r.groupby(pd.Series(groups)[r.index]).mean()
    assert after.abs().max() < 1e-9, f"组均值没归零：\n{after}"


def test_size_neutralization_removes_a_linear_size_tilt():
    """阳性对照：注入 score = 3×log规模 + 噪声，中性化后相关必须归零。"""
    rng = np.random.default_rng(1)
    names = [f"SH60{i:04d}" for i in range(400)]
    z = pd.Series(rng.normal(size=len(names)), index=names)
    s = 3.0 * z + pd.Series(rng.normal(scale=0.3, size=len(names)), index=names)
    assert abs(s.corr(z)) > 0.9
    r = nz.neutralize_day(s, None, z)
    assert abs(r.corr(z[r.index])) < 1e-9


def test_both_axes_together_remove_both_exposures():
    s, groups = _panel()
    rng = np.random.default_rng(2)
    z = pd.Series(rng.normal(size=len(s)), index=s.index)
    s = s + 2.0 * z
    r = nz.neutralize_day(s, groups, z)
    assert abs(r.corr(z[r.index])) < 1e-8
    after = r.groupby(pd.Series(groups)[r.index]).mean()
    assert after.abs().max() < 1e-8


def test_names_missing_an_axis_are_dropped_not_zero_filled():
    """缺轴的票必须被排除。填 0 会把「没有分类」伪装成「属于基准组」。"""
    s, groups = _panel()
    partial = {k: v for i, (k, v) in enumerate(groups.items()) if i % 2 == 0}
    r = nz.neutralize_day(s, partial, None)
    assert set(r.index) <= set(partial)
    assert len(r) == len(partial)
    assert not (r == 0.0).all()


def test_a_singleton_group_is_excluded_rather_than_forced_to_zero():
    """单成员哑变量会把那只票的残差强制归零 —— 必须整只排除。"""
    s, groups = _panel(n_per_group=40, n_groups=4)
    lone = "SH6990999"
    s = pd.concat([s, pd.Series({lone: 99.0})])
    groups = {**groups, lone: "独苗行业"}
    r = nz.neutralize_day(s, groups, None)
    assert lone not in r.index


def test_a_day_with_too_few_names_returns_empty_not_a_fake_number():
    s, groups = _panel(n_per_group=5, n_groups=3)       # 15 只 < MIN_NAMES_PER_DAY
    assert nz.neutralize_day(s, groups, None).empty


def test_size_axis_needs_a_full_window():
    """不足 SIZE_WINDOW 日的直接 NaN，不许用更短窗口凑一个值。"""
    idx = pd.bdate_range("2025-01-01", periods=30)
    C = pd.DataFrame(10.0, index=idx, columns=["SH600000"])
    V = pd.DataFrame(1e6, index=idx, columns=["SH600000"])
    z = nz.size_axis(C, V)
    assert z.iloc[:nz.SIZE_WINDOW - 1].isna().all().all()
    assert z.iloc[nz.SIZE_WINDOW - 1:].notna().all().all()


# --------------------------------------------------------------------------- #
# 判据表 —— 三条分支各有对照
# --------------------------------------------------------------------------- #
def _rec(name, dic, mde, p, lo, up):
    return {"变体": name, "ΔIC": dic, "MDE": mde, "p": p,
            "CI下界": lo, "CI上界": up}


def test_underpowered_beats_null():
    """功效不足时**不许**判 NULL —— LESSONS 4.1.1 栽过的那一下。"""
    rs = [_rec(v, 0.001, 0.08, 0.9, -0.05, 0.05) for v in nz.VARIANTS]
    v, notes = nz.verdict(rs)
    assert v == "UNDERPOWERED"
    assert any("不许声称零结果" in n for n in notes)


def test_significant_but_too_small_is_null():
    """统计显著但幅度不够 = NULL。这一条是预先声明里故意写的。"""
    rs = [_rec("V1_行业", 0.010, 0.02, 0.0001, 0.005, 0.015),
          _rec("V2_规模", 0.002, 0.02, 0.5, -0.01, 0.01),
          _rec("V3_行业+规模", 0.011, 0.02, 0.0001, 0.006, 0.016)]
    v, notes = nz.verdict(rs)
    assert v == "NULL"
    assert any("统计显著但幅度不够" in n for n in notes)
    assert any("这条杠杆用掉了" in n for n in notes)


def test_promising_needs_magnitude_and_ci_and_bonferroni_all_three():
    """三个条件缺一不可。"""
    big = nz.DELTA_IC_MEANINGFUL + 0.01
    assert nz.verdict([_rec("V1_行业", big, 0.02, 0.001, 0.02, 0.10)])[0] == "PROMISING"
    # 幅度够、CI 下界过零，但 p 没过 Bonferroni
    assert nz.verdict([_rec("V1_行业", big, 0.02, 0.03, 0.001, 0.14)])[0] == "NULL"
    # 幅度够、p 过了，但 CI 下界压线以下
    assert nz.verdict([_rec("V1_行业", big, 0.02, 0.001, -0.001, 0.14)])[0] == "NULL"
    # p 和 CI 都过，幅度不够
    assert nz.verdict([_rec("V1_行业", 0.02, 0.01, 0.001, 0.01, 0.03)])[0] == "NULL"


def test_promising_does_not_authorize_a_position():
    """正结果只是假设。判词里必须写明它不授权仓位、需要新窗口确证。"""
    big = nz.DELTA_IC_MEANINGFUL + 0.01
    v, notes = nz.verdict([_rec("V1_行业", big, 0.02, 0.001, 0.02, 0.10)])
    assert v == "PROMISING"
    joined = " ".join(notes)
    assert "不授权任何仓位" in joined
    assert "2026-11-03" in joined
    assert "假设" in joined


def test_multiple_promising_variants_incur_another_bonferroni():
    big = nz.DELTA_IC_MEANINGFUL + 0.01
    v, notes = nz.verdict([_rec("V1_行业", big, 0.02, 0.001, 0.02, 0.10),
                           _rec("V3_行业+规模", big, 0.02, 0.001, 0.02, 0.10)])
    assert v == "PROMISING"
    assert any("再乘一次" in n for n in notes)


def test_realized_mde_uses_block_effective_n_not_raw_days():
    """有效 n 是块数，不是天数。用天数会把 MDE 低估约 √20 = 4.5 倍。"""
    rng = np.random.default_rng(3)
    d = pd.Series(rng.normal(scale=0.05, size=500))
    m = nz.realized_mde(d)
    assert m["有效块数"] == pytest.approx(500 / nz.BLOCK)
    naive_se = d.std(ddof=1) / math.sqrt(len(d))
    assert m["SE"] > naive_se * 4.0


def test_bootstrap_p_is_near_one_for_pure_noise():
    rng = np.random.default_rng(4)
    d = pd.Series(rng.normal(scale=0.05, size=500))
    assert nz.bootstrap_p(d, n=2000) > 0.2


def test_bootstrap_p_is_tiny_for_a_clear_shift():
    rng = np.random.default_rng(5)
    d = pd.Series(rng.normal(loc=0.10, scale=0.02, size=500))
    assert nz.bootstrap_p(d, n=2000) < nz.BONFERRONI


# --------------------------------------------------------------------------- #
# 预先声明文件本身
# --------------------------------------------------------------------------- #
def test_prereg_exists_and_declares_it_is_not_a_confirmation():
    assert PREREG.exists()
    t = PREREG.read_text("utf-8")
    assert "**跑之前定稿**" in t
    assert "这不是确证检验" in t
    assert "零结果今天就能定案" in t
    assert "正结果今天不能定案" in t


def test_prereg_records_the_three_pre_run_numbers():
    t = PREREG.read_text("utf-8")
    for token in ("+0.0599",        # 经济门槛
                  "−0.3158",        # 缩池让分
                  "10.8 年",        # 缩池后的验证年数
                  "25.5",           # 有效块数
                  "54.3%",          # 行业覆盖率
                  "22.4%",          # 真实市值覆盖率
                  "0.016667"):      # Bonferroni
        assert token in t, f"预先声明里找不到 {token}"


def test_prereg_declares_the_known_defects_before_running():
    t = PREREG.read_text("utf-8")
    assert "行业分类没有日期" in t
    assert "覆盖缺口不是随机的" in t
    assert "规模轴是代理" in t
    assert "不重新训练模型" in t


def test_prereg_lists_exactly_three_variants():
    t = PREREG.read_text("utf-8")
    assert "**只有这三个，不许加**" in t
    for v in ("V1", "V2", "V3"):
        assert v in t
    assert "V4" not in t


# --------------------------------------------------------------------------- #
# 标签口径 —— 第一次跑错在这里
# --------------------------------------------------------------------------- #
def test_label_matches_the_frozen_project_label():
    """必须是 t+1 买入、t+1+h 卖出。写成 t 买入就是未来函数。"""
    from quant_orchestrator.research import alpha_model as am
    expr = am.label_expr(nz.HORIZON)
    assert "-21" in expr and "-1" in expr, expr
    assert expr == "Ref(" + chr(36) + "close, -21)/Ref(" + chr(36) + "close, -1) - 1"
    src = (ROOT / "quant_orchestrator" / "research" / "neutralize.py").read_text("utf-8")
    assert "i + 1 + HORIZON" in src
    assert "all_dates[i + 1]" in src


def test_ic_label_does_not_see_the_signal_day_jump():
    """阳性对照：唯一和打分相关的涨跌发生在 t -> t+1 这一跳。

    冻结标签（t+1 买入）必须测不到它；错标签（t 买入）会看到一个巨大的 IC。
    两个都算出来对比 —— 只断言"正确的接近零"是不够的，得证明这个构造确实
    有东西可被看见。
    """
    idx = pd.bdate_range("2025-01-01", periods=80)
    names = [f"SH60{i:04d}" for i in range(300)]
    rng = np.random.default_rng(7)
    score = pd.Series(rng.normal(size=len(names)), index=names)

    # t=0 收盘 10 元；t=1 按打分跳一下；之后是与打分无关的随机游走
    px = np.empty((len(idx), len(names)))
    px[0] = 10.0
    px[1] = 10.0 * (1 + 0.05 * score.to_numpy())
    steps = rng.normal(scale=0.002, size=(len(idx) - 2, len(names)))
    px[2:] = px[1] * np.cumprod(1 + steps, axis=0)
    C = pd.DataFrame(px, index=idx, columns=names)
    S = pd.DataFrame([score.to_numpy()] * len(idx), index=idx, columns=names)

    ic_correct, _, _ = nz.paired_rank_ic(S, S, C)
    assert len(ic_correct) > 0

    # 同样的数据，用错标签（t 买入）手算第一天
    fwd_wrong = C.iloc[0 + nz.HORIZON] / C.iloc[0] - 1.0
    ic_wrong = score.corr(fwd_wrong, method="spearman")

    assert abs(ic_wrong) > 0.9, f"构造无效：错标签也没看到那一跳 ({ic_wrong:+.3f})"
    assert abs(ic_correct.iloc[0]) < 0.25, (
        f"冻结标签看到了 t->t+1 的那一跳（IC={ic_correct.iloc[0]:+.4f}，"
        f"错标签 {ic_wrong:+.4f}）—— 说明买入日写错了")


# --------------------------------------------------------------------------- #
# 打分来源 —— 第二次跑错在这里
# --------------------------------------------------------------------------- #
def test_prediction_source_matches_the_declared_horizon():
    """声明 h=20 就必须用 h=20 的打分。pred_market.pkl 是 h=1 的模型。"""
    assert nz.PRED.name == "pred_market_h20.pkl"
    assert nz.PRED_H1.name == "pred_market.pkl"
    assert nz.PRED != nz.PRED_H1
    src = (ROOT / "quant_orchestrator" / "research" / "neutralize.py").read_text("utf-8")
    assert "是 h=1 的模型" in src, "必须在代码里写明为什么不能用那一份"


def test_prereg_records_both_amendments_with_the_evidence():
    """两次返工都得记在预先声明里。只报最后一次 = 没有预先声明。"""
    t = PREREG.read_text("utf-8")
    assert "修正条 —— 2026-11-02 19:05" in t          # 标签写错
    assert "修正条二 —— 2026-11-02 19:30" in t        # 打分来源写错
    assert "预先声明自己内部矛盾" in t
    # 标签那次的证据
    assert "本身是未来函数" in t
    # 打分来源那次的证据：IC 曲线 + 已实测排除的池子假设
    assert "+0.0506" in t and "+0.0989" in t
    assert "差距不是池子造成的" in t
    # 两次作废的结果都照报
    assert t.count("作废") >= 3
    # 窗口失效次数要累计
    assert "0.005556" in t


def test_prereg_amendments_did_not_move_the_goalposts():
    """两次修正都必须声明：判据、门槛、Bonferroni、变体集合一个没改。"""
    t = PREREG.read_text("utf-8")
    assert t.count("一个都没有改") + t.count("一个都没改") >= 2
    assert "把门槛往下挪" in t
    assert "方向未知" in t


# --------------------------------------------------------------------------- #
# 冻结结果 —— 跑完之后钉住，防止以后被静默重算
# --------------------------------------------------------------------------- #
RESULT = ROOT / "data" / "alpha_model" / "neutralization_result.json"
needs_result = pytest.mark.skipif(not RESULT.exists(), reason="还没跑")


@needs_result
def test_the_verdict_is_null_and_stays_null():
    j = json.loads(RESULT.read_text("utf-8"))
    assert j["verdict"] == "NULL"
    by = {r["变体"]: r for r in j["results"]}
    assert set(by) == set(nz.VARIANTS)
    # 三个变体的 ΔIC 全部为负，没有一个接近门槛
    for v, r in by.items():
        assert r["ΔIC"] < 0, f"{v} 的 ΔIC 变正了：{r['ΔIC']}"
        assert r["ΔIC"] < nz.DELTA_IC_MEANINGFUL
    assert by["V1_行业"]["ΔIC"] == pytest.approx(-0.0076, abs=5e-4)
    assert by["V2_规模"]["ΔIC"] == pytest.approx(-0.0217, abs=5e-4)
    assert by["V3_行业+规模"]["ΔIC"] == pytest.approx(-0.0309, abs=5e-4)


@needs_result
def test_the_run_was_adequately_powered():
    """不是功效不足导致的零结果 —— 这是 NULL 和 UNDERPOWERED 的分界。"""
    j = json.loads(RESULT.read_text("utf-8"))
    for r in j["results"]:
        assert r["MDE"] <= nz.DELTA_IC_MEANINGFUL, (
            f"{r['变体']} 的 MDE {r['MDE']} 超过门槛，裁定应该是 UNDERPOWERED")
        assert r["配对相关"] > 0.8          # 预先声明预期 >0.9，实测 0.88~0.95


@needs_result
def test_industry_neutral_is_a_wash_and_size_neutral_actively_hurts():
    """两个结论的性质不同，不许混成一句「中性化没用」。"""
    j = json.loads(RESULT.read_text("utf-8"))
    by = {r["变体"]: r for r in j["results"]}
    # 行业中性：CI 跨零，是平手
    assert by["V1_行业"]["CI下界"] < 0 < by["V1_行业"]["CI上界"]
    assert by["V1_行业"]["p"] > nz.BONFERRONI
    # 规模中性：CI 整段在零以下，是显著变差
    assert by["V2_规模"]["CI上界"] < 0
    assert by["V2_规模"]["p"] < nz.BONFERRONI
    # 两者同做最差
    assert by["V3_行业+规模"]["ΔIC"] < by["V2_规模"]["ΔIC"] < by["V1_行业"]["ΔIC"]


@needs_result
def test_restricting_to_the_classified_pool_costs_breadth_not_ic():
    """有分类的子集 raw IC ≈ 全池 IC -> 缩池只伤宽度。这修正了我的跑前估计。"""
    j = json.loads(RESULT.read_text("utf-8"))
    by = {r["变体"]: r for r in j["results"]}
    assert by["V1_行业"]["同池raw_IC"] == pytest.approx(0.0814, abs=5e-4)
    assert by["V2_规模"]["同池raw_IC"] == pytest.approx(0.0844, abs=5e-4)
    # 两个池子（1468 只 vs 2697 只）的 raw IC 差不到 0.005
    assert abs(by["V1_行业"]["同池raw_IC"] - by["V2_规模"]["同池raw_IC"]) < 0.005


@needs_result
def test_lessons_records_the_neutralization_result():
    L = (ROOT / "LESSONS.md").read_text("utf-8")
    assert "### 1.8 一次检验里返工两次" in L
    for token in ("-0.0076", "-0.0217", "-0.0309", "+0.0599",
                  "缩池只伤宽度，不伤 IC", "最后一个免费杠杆没有了"):
        assert token in L, f"LESSONS 里找不到 {token}"


def test_lessons_records_the_forward_test_ic_correction():
    """前向检验 IC 被未来函数抬高了 20% —— 这是我对用户说法的实质性修正。"""
    L = (ROOT / "LESSONS.md").read_text("utf-8")
    assert "+0.0708" in L
    assert "裁定不变" in L
    src = (ROOT / "quant_orchestrator" / "research" / "forward_test.py").read_text("utf-8")
    assert "2026-11-02 缺陷记录" in src
    assert "买入日是对的" in src
