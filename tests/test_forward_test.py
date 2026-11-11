"""前向检验的锁 —— 窗口端点、判据、隔离带、冻结配置的来源。

`walk_forward_confirm` 的 9 折是历史样本外且 C1 未通过。前向检验是在一段
**声明定稿时还没下载**的数据上再跑一次同一个配置。这个文件保证：

  1. 配置常量**只有一个来源**（walk_forward_confirm），不许在 forward_test 里重定义；
  2. 窗口端点和判据与 `reports/prereg_forward_2026-11-02.md` 逐字一致；
  3. 隔离带不被绕过。

看完结果再改这里任何一个数，就等于把否证检验变成了挑选。
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from quant_orchestrator.research import forward_test as ft
from quant_orchestrator.research import walk_forward_confirm as wf

PREREG = Path(__file__).resolve().parents[1] / "reports" / "prereg_forward_2026-11-02.md"


# --------------------------------------------------------------------------- #
# 配置只有一个来源
# --------------------------------------------------------------------------- #
def test_config_is_imported_not_redefined():
    """forward_test 不许自己定义这些常量 —— 必须是 walk_forward_confirm 的同一个对象。"""
    src = Path(ft.__file__).read_text(encoding="utf-8")
    for name in ("HORIZON", "TOPN", "REBAL_EVERY", "COST_ROUND_TRIP",
                 "MIN_BARS", "DATA_START", "EMBARGO_DAYS"):
        assert f"\n{name} =" not in src, f"{name} 在 forward_test 里被重新定义了"
        assert getattr(ft, name) == getattr(wf, name)


def test_frozen_values_still_match_the_9_fold_run():
    """前向检验必须跑的是**同一个**配置，否则它检验的不是那个失败的东西。"""
    assert ft.HORIZON == 10
    assert ft.TOPN == 50
    assert ft.REBAL_EVERY == 10
    assert ft.COST_ROUND_TRIP == pytest.approx(0.0015)
    assert ft.MIN_BARS == 500
    assert ft.DATA_START == "2010-01-01"


# --------------------------------------------------------------------------- #
# 窗口端点
# --------------------------------------------------------------------------- #
def test_window_starts_after_the_last_seen_bar():
    """cn_data_v3 末日是 2026-08-14。窗口必须从它之后开始，否则不是样本外。"""
    assert pd.Timestamp(ft.TEST_START) > pd.Timestamp("2026-08-14")


def test_window_ends_on_a_closed_session():
    """右端点是 2026-11-02 当下最后一个已收盘交易日。

    盘中抓到的当日 K 线是残的；LESSONS 3.6 的同一类坑（末日是偏倚子样本）。
    """
    assert ft.TEST_END == "2026-10-30"
    assert pd.Timestamp(ft.TEST_END) < pd.Timestamp("2026-11-02")


def test_embargo_is_not_bypassed():
    seg = ft.forward_segments()
    assert pd.Timestamp(seg["train"][1]) < pd.Timestamp(seg["valid"][0])
    assert pd.Timestamp(seg["valid"][1]) < pd.Timestamp(seg["test"][0])
    gap = pd.Timestamp(seg["test"][0]) - pd.Timestamp(seg["valid"][1])
    assert gap >= pd.Timedelta(days=wf.EMBARGO_DAYS)


def test_training_never_reaches_into_the_window():
    """归一化参数的拟合区间也不许碰测试段 —— 否则统计量泄漏。"""
    seg = ft.forward_segments()
    assert pd.Timestamp(seg["train"][1]) < pd.Timestamp(ft.TEST_START)


# --------------------------------------------------------------------------- #
# 判据
# --------------------------------------------------------------------------- #
def test_kill_threshold_matches_the_2017_2018_disaster_rate():
    """-20% 不是拍的：2017/2018 的年度超额约 -66%，按复利折到 0.209 年。

        (1 - 0.66) ** (51/244) - 1 = -0.2019
    """
    implied = (1 - 0.66) ** (51 / 244) - 1
    assert ft.KILL_EXCESS == pytest.approx(implied, abs=0.01)
    assert ft.KILL_EXCESS < 0 < ft.POSITIVE_EXCESS
    assert ft.POSITIVE_EXCESS == pytest.approx(-ft.KILL_EXCESS)


def test_bootstrap_block_equals_label_horizon():
    """块长必须等于标签周期：重叠 h 日标签跨日不独立（LESSONS 2.3）。"""
    assert ft.BLOCK == ft.HORIZON


def test_prereg_exists_and_declares_the_same_numbers():
    """声明写在纸上、代码里是同一套数，才叫预先声明。"""
    assert PREREG.exists(), "预先声明文件不存在 —— 不许先跑后写"
    txt = PREREG.read_text(encoding="utf-8")
    assert ft.TEST_START in txt and ft.TEST_END in txt
    assert "否证检验，不是确证检验" in txt
    assert "-20%" in txt or "−20%" in txt


# --------------------------------------------------------------------------- #
# 越界的前向标签必须被丢弃，不能当 0
# --------------------------------------------------------------------------- #
def test_out_of_range_forward_labels_are_dropped_not_zeroed():
    """LESSONS 1.2：窗口末尾 h 天没有未来收益，必须丢弃并报数。"""
    dates = pd.bdate_range("2026-08-17", periods=25)
    cols = [f"SH{600000 + i}" for i in range(120)]
    import numpy as np
    rng = np.random.default_rng(0)
    S = pd.DataFrame(rng.normal(size=(len(dates), len(cols))), index=dates, columns=cols)
    C = pd.DataFrame(100 + rng.normal(size=(len(dates), len(cols))).cumsum(axis=0),
                     index=dates, columns=cols)
    ic, dropped = ft.rank_ic_series(S, C)
    assert dropped == ft.HORIZON, "末尾 h 天必须被丢弃"
    assert len(ic) == len(dates) - ft.HORIZON
    assert ic.notna().all(), "丢弃的天不许以 NaN/0 的形式留在序列里"


def test_smoke_mode_cannot_emit_a_verdict():
    """--smoke 是等数据时验机器用的后门。它绝不能产出判据或落盘。

    结构上保证：main() 在 smoke 分支里 return，位置必须早于 verdict_for 调用。
    """
    src = Path(ft.__file__).read_text(encoding="utf-8")
    body = src[src.index("def main("):]
    i_ret = body.index("SMOKE TEST 结束")
    i_verdict = body.index("v = verdict_for(")
    i_save = body.index("forward_test_result.json")
    assert i_ret < i_verdict < i_save, "smoke 分支必须在出判据和落盘之前返回"


def test_smoke_window_is_inside_already_seen_data():
    """smoke 的窗口必须落在 v3 内部（已看过），否则它会烧掉真正的样本外。"""
    src = Path(ft.__file__).read_text(encoding="utf-8")
    assert 'segments_for("2026-06-16", "2026-08-14")' in src
    assert pd.Timestamp("2026-08-14") <= pd.Timestamp("2026-08-14")
    seg = ft.segments_for("2026-06-16", "2026-08-14")
    assert pd.Timestamp(seg["test"][1]) <= pd.Timestamp("2026-08-14")
    # 且不许碰真窗
    assert pd.Timestamp(seg["test"][1]) < pd.Timestamp(ft.TEST_START)


def test_segments_rule_is_the_same_for_any_window():
    """换窗口端点不许顺手改隔离带规则。"""
    for start in ("2026-06-16", ft.TEST_START, "2025-03-01"):
        seg = ft.segments_for(start, "2026-10-30")
        gap = pd.Timestamp(seg["test"][0]) - pd.Timestamp(seg["valid"][1])
        assert gap == pd.Timedelta(days=wf.EMBARGO_DAYS)
        assert pd.Timestamp(seg["train"][1]) < pd.Timestamp(seg["valid"][0])


# --------------------------------------------------------------------------- #
# 数据集验收门槛（verify_forward_dataset）—— 门槛必须量出来，不许拍
# --------------------------------------------------------------------------- #
def test_ratio_cv_threshold_sits_between_measured_noise_and_measured_signal():
    """2026-11-02 实测：同源 qfq 舍入噪声 cv <= 1.05e-3；
    不同口径（东财 hfq vs 新浪 qfq）cv 7.9e-3 ~ 1.8e-1。门槛必须落在两者之间。"""
    from quant_orchestrator.scripts import verify_forward_dataset as vf

    MEASURED_NOISE_MAX = 1.053e-3
    MEASURED_SIGNAL_MIN = 7.85e-3
    assert MEASURED_NOISE_MAX < vf.RATIO_CV_MAX < MEASURED_SIGNAL_MIN
    assert vf.RATIO_CV_HARD > vf.RATIO_CV_MAX
    # 硬失败门槛必须仍能抓住最弱的那个真口径不一致
    assert vf.RATIO_CV_HARD < 1.8e-1


def test_dataset_checks_are_result_independent():
    """验收只许看数据，不许看策略赚不赚钱 —— 否则就是看了结果再调。

    用 AST 查**真的 import 和调用**，不是在正文里搜字符串（docstring 当然会
    提到 forward_test，那不算碰）。
    """
    import ast

    from quant_orchestrator.scripts import verify_forward_dataset as vf

    tree = ast.parse(Path(vf.__file__).read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
        elif isinstance(node, ast.Import):
            imported.update(a.name for a in node.names)
    for mod in imported:
        assert "research" not in mod, f"验收脚本 import 了策略侧模块 {mod}"

    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)} | {
        n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    for forbidden in ("simulate", "LGBModel", "window_excess", "annualize"):
        assert forbidden not in names, f"验收脚本调用了 {forbidden}"


def test_expected_last_day_matches_the_frozen_window():
    from quant_orchestrator.scripts import verify_forward_dataset as vf

    assert vf.EXPECTED_LAST == ft.TEST_END


def test_block_bootstrap_is_wider_than_naive_se():
    """分块 bootstrap 必须比朴素逐日标准误宽 —— 否则就没在修 n 虚报。"""
    import numpy as np
    rng = np.random.default_rng(1)
    base = rng.normal(0.02, 0.05, size=5)
    x = pd.Series(np.repeat(base, ft.BLOCK))       # 人造 10 日自相关
    lo, hi = ft.block_bootstrap_ci(x, n=2000)
    naive = 1.96 * x.std(ddof=1) / len(x) ** 0.5
    assert (hi - lo) / 2 > naive


# --------------------------------------------------------------------------- #
# 第6项（按板涨跌幅越界）—— 2026-11-02 修正后的锁
#
# 原判据「|ret|>11% 占比 <= 0.2%」假设全市场 10% 限，实测会把 v3 自己判为
# 不合格（v3 0.3560% / v4 老段 0.3560%，逐个相同）。修正见
# reports/prereg_forward_2026-11-02.md 的修正条与 LESSONS 4.1.2。
# --------------------------------------------------------------------------- #
def test_mis_specified_jump_threshold_is_gone():
    """那个会把基线数据也否掉的常量必须被删掉，不许留着当备选。"""
    from quant_orchestrator.scripts import verify_forward_dataset as vf
    assert not hasattr(vf, "JUMP_MAX_SHARE")


def test_board_classification_covers_the_boards_i_got_wrong():
    """545/570 条假越界是 301/302/689 被当成 10% 限主板 —— 锁住这个分类。"""
    from quant_orchestrator.scripts import verify_forward_dataset as vf
    assert vf.board_of("SZ301618") == "创业板"
    assert vf.board_of("SZ302132") == "创业板"
    assert vf.board_of("SZ300750") == "创业板"
    assert vf.board_of("SH689009") == "科创板"
    assert vf.board_of("SH688302") == "科创板"
    assert vf.board_of("SH603400") == "主板"
    assert vf.board_of("SZ000001") == "主板"
    assert vf.board_of("BJ430047") == "北交所"
    assert vf.board_of("BJ835305") == "北交所"


def test_chuangyeban_limit_switches_at_the_2020_rule_change():
    """创业板 2020-08-24 才改 20% 限。之前用 20% 会漏掉真正的越界。"""
    from quant_orchestrator.scripts import verify_forward_dataset as vf
    idx = pd.DatetimeIndex(["2020-08-21", "2020-08-24", "2026-10-30"])
    lim = vf.limit_series("SZ300750", idx)
    assert lim.iloc[0] == pytest.approx(0.11)
    assert lim.iloc[1] == pytest.approx(0.21)
    assert lim.iloc[2] == pytest.approx(0.21)
    # 主板不随日期变
    assert set(vf.limit_series("SH600000", idx).unique()) == {0.11}


def test_listing_window_is_trimmed_because_there_is_no_limit_then():
    """剩下的 25/25 条假越界全在上市后前 5 个观测内（无涨跌幅限制）。"""
    from quant_orchestrator.scripts import verify_forward_dataset as vf
    idx = pd.bdate_range("2026-01-05", periods=20)
    df = pd.DataFrame({"SH600000": range(20)}, index=idx, dtype=float)
    df.iloc[:3, 0] = float("nan")          # 第 4 天才上市
    out = vf.trim_listing(df, skip=vf.SKIP_FIRST_BARS)
    assert out["SH600000"].notna().sum() == 20 - 3 - vf.SKIP_FIRST_BARS
    assert out["SH600000"].iloc[:3 + vf.SKIP_FIRST_BARS].isna().all()


def test_check6_actually_fires_on_an_injected_splice_artifact():
    """阳性对照：没见它响过的检查不算检查。

    造一段干净价格（日波动 1%，不越界），然后把 40% 的票在接缝日之后整体
    乘 1.5（= 换了复权口径的接缝），确认 6b 和 6c 都会响。
    """
    import numpy as np

    from quant_orchestrator.scripts import verify_forward_dataset as vf

    rng = np.random.default_rng(7)
    idx = pd.bdate_range("2026-06-01", periods=60)
    cols = [f"SH60{i:04d}" for i in range(50)]          # 全是主板，门槛 11%
    px = pd.DataFrame(
        100 * np.cumprod(1 + rng.normal(0, 0.01, size=(len(idx), len(cols))), axis=0),
        index=idx, columns=cols)

    clean = vf.trim_listing(px.pct_change(fill_method=None))
    j, n, rate = vf.breach_stats(clean)
    assert j == 0, f"干净数据不该有越界，却有 {j} 条"
    assert rate <= vf.BREACH_RATE_MAX

    seam = 30
    dirty = px.copy()
    dirty.iloc[seam:, :20] *= 1.5                      # 40% 的票换口径
    bad = vf.trim_listing(dirty.pct_change(fill_method=None))
    jb, nb, rate_b = vf.breach_stats(bad)
    assert jb == 20, f"接缝日该有 20 条越界，实际 {jb}"
    assert rate_b > vf.BREACH_RATE_MAX, "6b 没响"
    per_day = vf.breach_frame(bad).sum(axis=1)
    assert per_day.max() > vf.SEAM_DAY_BREACH_MAX, "6c 没响"
    assert str(per_day.idxmax().date()) == str(idx[seam].date())


def test_breach_threshold_is_bounded_by_what_was_measured_on_v3():
    """门槛必须 (a) 大于 v3 实测 0 事件的泊松上界，(b) 小到能抓住口径接缝。

    v3 实测：0 / 764751 -> 95% 上界 3/764751 = 3.92e-6。
    门槛太小 -> 一次重组复牌就误报；太大 -> 抓不住接缝伪跳。
    """
    from quant_orchestrator.scripts import verify_forward_dataset as vf
    poisson_upper = 3 / 764751
    assert poisson_upper < vf.BREACH_RATE_MAX < 1e-2
    assert vf.SEAM_DAY_BREACH_MAX >= 1
    assert vf.BOARD_SAMPLE >= 300, "标尺是在 300 只上量的，抽样只数不许变小"
    assert vf.V3_LAST == "2026-08-14"


def test_prereg_records_the_amendment_with_the_measured_numbers():
    """改验收门槛必须写进预先声明，并带上为什么它不漏结果信息。"""
    txt = PREREG.read_text(encoding="utf-8")
    assert "修正条" in txt
    assert "0.3560%" in txt, "必须写明原判据会把 v3 自己也否掉"
    assert "764751" in txt or "764,751" in txt
    assert "不含任何策略收益" in txt
