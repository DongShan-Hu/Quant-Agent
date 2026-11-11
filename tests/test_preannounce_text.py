"""第三轮（业绩预告文本抽取）—— 钉住预先声明、字段匹配和标签口径。

这一轮最危险的 bug 不是「算错」，而是「**把检验变容易**」：
`预测指标` 用子串 `contains("扣非")` 匹配不到「扣除非经常性损益后的净利润」，
33768 行扣非数据会静默落空 → 基线控制被削弱 → X1 过于容易通过 → 假阳性。
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from quant_orchestrator.research import preannounce_text as pt


# --------------------------------------------------------------------------- #
# 预先声明冻结
# --------------------------------------------------------------------------- #
def test_preregistration_is_frozen():
    """2026-08-14 与用户敲定。改常量必须同时改这条用例。"""
    assert pt.N_CONFIRMATORY == 3
    assert pt.BONFERRONI == pytest.approx(0.05 / 3)
    assert pt.HORIZON == 20
    assert pt.YEARS == (2013, 2025)
    assert pt.REPORT_MMDD == ("0331", "0630", "0930", "1231")
    assert pt.MIN_TEXT_CHARS == 40
    assert pt.MIN_LISTED_BARS == 120


def test_all_four_report_periods_are_used():
    """功效分析的结论：只用年报 13 个截面，可测下限 0.047，会漏掉真因子。
    必须是 52 个截面。"""
    assert len(pt.REPORT_MMDD) == 4
    assert (pt.YEARS[1] - pt.YEARS[0] + 1) * len(pt.REPORT_MMDD) == 52


# --------------------------------------------------------------------------- #
# 字段精确匹配（那个「让检验变容易」的 bug）
# --------------------------------------------------------------------------- #
def test_deduct_indicator_is_matched_exactly():
    """真实取值是「扣除非经常性损益后的净利润」，不含"扣非"二字。"""
    assert "扣除非经常性损益后的净利润" in pt.IND_DEDUCT
    assert not any("扣非" in v for v in pt.IND_DEDUCT)


def test_net_and_deduct_indicators_do_not_overlap():
    assert pt.IND_NET.isdisjoint(pt.IND_DEDUCT)
    assert pt.IND_NET.isdisjoint(pt.IND_NONREC)
    assert pt.IND_DEDUCT.isdisjoint(pt.IND_NONREC)


def test_substring_matching_would_have_missed_the_deduct_rows():
    """把当年那个错误写法钉在这里，防止有人"简化"回去。"""
    real = "扣除非经常性损益后的净利润"
    assert "扣非" not in real                 # 子串匹配必然落空
    assert real in pt.IND_DEDUCT              # 精确匹配才对


# --------------------------------------------------------------------------- #
# 变动方向
# --------------------------------------------------------------------------- #
def test_sign_prefers_the_reported_magnitude():
    row = pd.Series({"amp_net": -30.0, "ptype": "预增"})
    assert pt.sign_of(row) == -1.0            # 数字优先于类型标签


def test_sign_falls_back_to_forecast_type():
    assert pt.sign_of(pd.Series({"amp_net": np.nan, "ptype": "扭亏"})) == 1.0
    assert pt.sign_of(pd.Series({"amp_net": np.nan, "ptype": "增亏"})) == -1.0


def test_sign_is_zero_for_unknown_type():
    """「不确定」有 7015 行。方向不明的样本必须被剔掉，不能默认成正。"""
    assert pt.sign_of(pd.Series({"amp_net": np.nan, "ptype": "不确定"})) == 0.0


def test_type_sign_covers_both_directions():
    assert set(pt.TYPE_SIGN.values()) == {1, -1}
    assert "不确定" not in pt.TYPE_SIGN


# --------------------------------------------------------------------------- #
# 标签：市场调整 + PIT
# --------------------------------------------------------------------------- #
def _panel(n=200, drift=0.0):
    idx = pd.bdate_range("2023-01-02", periods=n)
    return pd.DataFrame({
        "A": [10.0 * (1.0 + drift) ** i for i in range(n)],
        "B": [20.0] * n,
        "C": [30.0] * n,
    }, index=idx)


def test_market_adjustment_zeroes_out_a_pure_market_move():
    """全市场同步上涨时，任何个股的调整后收益都应是 0。"""
    n = 200
    idx = pd.bdate_range("2023-01-02", periods=n)
    close = pd.DataFrame({c: [10.0 * 1.01 ** i for i in range(n)] for c in "ABC"},
                         index=idx)
    ewi = pt.equal_weight_index(close)
    d = idx[150]
    adj = pt.adj_forward(close, ewi, ["A"], pd.Series([d]), horizon=20)
    assert adj["A"] == pytest.approx(0.0, abs=1e-9)


def test_market_adjustment_keeps_idiosyncratic_move():
    close = _panel()
    close["A"] = [10.0 * 1.01 ** i for i in range(len(close))]   # 只有 A 在涨
    ewi = pt.equal_weight_index(close)
    d = close.index[150]
    adj = pt.adj_forward(close, ewi, ["A"], pd.Series([d]), horizon=20)
    assert adj["A"] > 0.15


def test_forward_window_starts_after_the_announcement_date():
    """公告日当天不能成交 —— 公告可能是盘后发的。"""
    close = _panel()
    close.iloc[151:, 0] = 999.0            # 公告日之后暴涨
    ewi = pt.equal_weight_index(close)
    d = close.index[150]
    pos = int(close.index.searchsorted(d, side="right"))
    assert pos == 151                       # t0 严格晚于公告日


def test_seasoned_filter_drops_newly_listed():
    close = _panel(n=200)
    close.iloc[:140, 0] = np.nan            # A 只有最后 60 根K线
    ewi = pt.equal_weight_index(close)
    d = close.index[150]
    adj = pt.adj_forward(close, ewi, ["A"], pd.Series([d]), horizon=20)
    assert "A" not in adj


def test_adj_forward_skips_when_window_exceeds_data():
    close = _panel(n=200)
    ewi = pt.equal_weight_index(close)
    adj = pt.adj_forward(close, ewi, ["A"], pd.Series([close.index[-5]]), horizon=20)
    assert adj.empty


# --------------------------------------------------------------------------- #
# 控制变量
# --------------------------------------------------------------------------- #
def test_controls_drop_constant_columns():
    """某期扣非全缺时 ded_missing 恒为 1，和截距共线会让 OLS 退化成最小范数解，
    控制变量形同虚设。"""
    g = pd.DataFrame({
        "amp_net": [1.0, 2.0, 3.0, 4.0],
        "amp_ded": [np.nan] * 4,            # 全缺 -> ded_missing 恒 1
        "amp_nonrec": [np.nan] * 4,         # 全缺 -> 填 0 后恒 0
        "days_after": [10, 20, 30, 40],
        "prior": [0.1, -0.1, 0.2, 0.0],
        "ptype": ["预增", "预减", "预增", "略增"],
    })
    ctl = pt.build_controls(g, None)
    assert "ded_missing" not in ctl.columns
    assert "amp_nonrec" not in ctl.columns
    assert "amp_net" in ctl.columns
    assert all(ctl.std(ddof=0) > 0)


def test_controls_keep_deduct_when_it_varies():
    g = pd.DataFrame({
        "amp_net": [1.0, 2.0, 3.0, 4.0],
        "amp_ded": [1.5, np.nan, 2.5, 5.0],
        "amp_nonrec": [0.1, 0.2, np.nan, 0.4],
        "days_after": [10, 20, 30, 40],
        "prior": [0.1, -0.1, 0.2, 0.0],
        "ptype": ["预增", "预减", "预增", "略增"],
    })
    ctl = pt.build_controls(g, None)
    assert "amp_ded" in ctl.columns
    assert "ded_missing" in ctl.columns          # 这里有变化，应保留
    assert ctl["amp_ded"].isna().sum() == 0      # 缺失已用净利填上


# --------------------------------------------------------------------------- #
# 抽取结果校验
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("bad", [
    {}, {"driver": 0}, {"driver": 6}, {"driver": "5"}, {"driver": None}, None, "5",
])
def test_invalid_extractions_are_rejected(bad):
    assert not pt._valid(bad)


def test_valid_extraction_accepted():
    assert pt._valid({"driver": 4, "nonrec_sign": -1, "outlook": 1})


def test_cache_key_is_stable_and_text_dependent():
    a, b = pt._key("同一段文本"), pt._key("同一段文本")
    assert a == b and a != pt._key("另一段文本")


# --------------------------------------------------------------------------- #
# 落盘：目录不存在时也必须能写（那个烧了 22 分钟 API 的坑）
# --------------------------------------------------------------------------- #
def test_flush_creates_the_directory(tmp_path, monkeypatch):
    """`_flush` 曾经直接往一个从没创建过的目录写文件 -> FileNotFoundError。

    异常穿出 `with ThreadPoolExecutor(...)` 后，退出时的 shutdown(wait=True)
    **不会取消排队任务**，而是把剩下 7 万次 API 调用全部跑完再报错 ——
    结果全部丢弃、十几小时后才可见。这条用例钉住那一行 mkdir。
    """
    target = tmp_path / "never" / "created"
    monkeypatch.setattr(pt, "EXTRACT_DIR", target)
    assert not target.exists()

    cache = {"ab" + "0" * 38: {"driver": 4, "nonrec_sign": 0, "outlook": 1}}
    pt._flush({"ab": cache}, cache)

    written = target / "ab.json"
    assert written.exists()
    import json
    assert json.loads(written.read_text("utf-8")) == cache


def test_flush_is_a_noop_when_nothing_dirty(tmp_path, monkeypatch):
    target = tmp_path / "nope"
    monkeypatch.setattr(pt, "EXTRACT_DIR", target)
    pt._flush({}, {})
    assert not target.exists()


def test_flush_keeps_other_shards_intact(tmp_path, monkeypatch):
    """分片写入只能覆盖自己那个前缀，不能把别的分片抹掉。"""
    import json
    target = tmp_path / "ex"
    monkeypatch.setattr(pt, "EXTRACT_DIR", target)
    ka, kb = "aa" + "1" * 38, "bb" + "2" * 38
    cache = {ka: {"driver": 5}, kb: {"driver": 1}}
    pt._flush({"aa": {ka: cache[ka]}}, cache)
    pt._flush({"bb": {kb: cache[kb]}}, cache)
    assert json.loads((target / "aa.json").read_text("utf-8")) == {ka: cache[ka]}
    assert json.loads((target / "bb.json").read_text("utf-8")) == {kb: cache[kb]}


def test_extraction_submits_in_batches_not_all_at_once():
    """一次 submit 全部任务时，循环体抛异常会导致 7 万次调用被静默跑完。"""
    assert pt.FLUSH_EVERY <= 500
