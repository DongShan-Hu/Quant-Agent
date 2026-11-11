"""KHunter 选股策略层的移植守卫.

策略代码是 vendored 的，我们不改它的逻辑，所以这里不测"形态判得对不对"——
那是上游的事。这里只钉死**移植接缝**上的三件事，因为它们错了都不会抛异常：

  1. 排序方向  —— 喂正序进去，策略会把"最近三根K线"读成"上市头三天"
  2. as_of 截断 —— 少一行就是未来函数，回测结果会好看得离谱
  3. 参数装配  —— yaml 没接上时策略静默退回代码内默认值

外加一组 golden：真实数据上已知会命中的两只票，输出被钉住。
上游升级或 import 重写之后，这组测试是"还是原来那套逻辑"的凭据。
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from quant_orchestrator.screener import adapter, registry, scan

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "screener"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """股票名只用于 ST 过滤；测试里不打网络。"""
    monkeypatch.setattr(adapter, "stock_names", lambda: {})


def _ascending_bars(n: int = 30) -> pd.DataFrame:
    """升序的合成日线，close 单调递增，方便一眼看出方向。"""
    dates = pd.bdate_range("2026-01-01", periods=n)
    return pd.DataFrame({
        "date": dates,
        "open": range(100, 100 + n),
        "high": range(101, 101 + n),
        "low": range(99, 99 + n),
        "close": range(100, 100 + n),
        "volume": [1_000_000] * n,
    })


# --------------------------------------------------------------------------- #
# 1. 排序方向
# --------------------------------------------------------------------------- #
def test_to_khunter_puts_newest_first():
    out = adapter.to_khunter(_ascending_bars())
    assert out.iloc[0]["date"] > out.iloc[-1]["date"]
    # 合成数据里 close 随日期递增，所以"最新"必然是最大的那个
    assert out.iloc[0]["close"] == out["close"].max()


def test_to_khunter_is_idempotent():
    once = adapter.to_khunter(_ascending_bars())
    twice = adapter.to_khunter(once)
    pd.testing.assert_frame_equal(once, twice)


def test_to_khunter_accepts_capitalized_columns():
    """load_ashare_ohlcv() 出来的是 Date/Open/... ，也要能直接送进来。"""
    df = _ascending_bars().rename(columns=str.capitalize)
    out = adapter.to_khunter(df)
    assert list(out.columns) == list(adapter.OHLCV_COLS)
    assert out.iloc[0]["date"] > out.iloc[-1]["date"]


def test_to_khunter_rejects_missing_columns():
    with pytest.raises(ValueError, match="缺少必要列"):
        adapter.to_khunter(_ascending_bars().drop(columns=["volume"]))


# --------------------------------------------------------------------------- #
# 2. as_of 截断（未来函数防线）
# --------------------------------------------------------------------------- #
def test_load_bars_as_of_excludes_future():
    full = adapter.load_bars("sh600058", csv_dir=FIXTURES)
    cut = adapter.load_bars("sh600058", as_of="2026-06-30", csv_dir=FIXTURES)
    assert cut is not None
    assert cut["date"].max() <= pd.Timestamp("2026-06-30")
    assert len(cut) < len(full)


def test_load_bars_as_of_is_inclusive():
    """截到 T 日必须**包含** T 日那根，否则当天信号永远出不来。"""
    df = adapter.load_bars("sh600058", csv_dir=FIXTURES)
    last = df.iloc[0]["date"].strftime("%Y-%m-%d")
    cut = adapter.load_bars("sh600058", as_of=last, csv_dir=FIXTURES)
    assert cut.iloc[0]["date"] == df.iloc[0]["date"]


def test_load_bars_drops_too_short_series():
    """不足 20 根的直接判空 —— 策略拿到也只会返回 []。"""
    assert adapter.load_bars("sh600058", as_of="2000-01-01", csv_dir=FIXTURES) is None


def test_load_bars_missing_symbol_returns_none():
    assert adapter.load_bars("sh999999", csv_dir=FIXTURES) is None


def test_list_symbols_excludes_indices(tmp_path):
    for name in ("sh600000", "sh000001", "sh000300", "sz399006", "sz000001"):
        (tmp_path / f"{name}.csv").write_text("date\n", encoding="utf-8")
    assert adapter.list_symbols(tmp_path) == ["sh600000", "sz000001"]


# --------------------------------------------------------------------------- #
# 3. 参数装配
# --------------------------------------------------------------------------- #
def test_registry_discovers_every_vendored_strategy():
    assert len(registry.available()) == 16
    assert "MorningStarStrategy" in registry.available()


def test_registry_applies_yaml_params():
    """yaml 里的值必须真的盖过策略代码里的默认值。"""
    strat = registry.build(["MorningStarStrategy"])[0]
    yaml_params = registry._all_params()["MorningStarStrategy"]["params"]
    assert yaml_params, "params.yaml 里 MorningStarStrategy 没有 params 段"
    for key, value in yaml_params.items():
        assert strat.params[key] == value


def test_registry_overrides_beat_yaml():
    strat = registry.build(["MorningStarStrategy"],
                           overrides={"MorningStarStrategy": {"volume_ratio": 9.9}})[0]
    assert strat.params["volume_ratio"] == 9.9


def test_registry_coerces_ma_periods_string():
    """yaml 里 ma_periods 可能写成 "5,10,20"，不转成 int 列表会静默算错。"""
    assert registry._coerce({"ma_periods": "5,10,20"})["ma_periods"] == [5, 10, 20]
    assert registry._coerce({"ma_periods": "[5, 10]"})["ma_periods"] == [5, 10]
    assert registry._coerce({"volume_ratio_max": "null"})["volume_ratio_max"] is None


def test_registry_skips_unknown_name(caplog):
    assert registry.build(["NoSuchStrategy"]) == []


def test_every_strategy_has_yaml_params():
    """16 个策略都得在 params.yaml 里有 params 段。

    缺一条不会报错，只会让那个策略悄悄用代码内默认值 —— 于是 UI 上调参对它无效，
    而且日后和上游对拍时会莫名其妙地不一致。
    """
    cfg = registry._all_params()
    for name in registry.available():
        assert name in cfg, f"{name} 在 params.yaml 里没有条目"
        assert cfg[name].get("params"), f"{name} 的 params 段是空的"


def test_yaml_only_entries_are_ignored():
    """params.yaml 里还留着几个上游已删或不属于选股层的条目（如 TurtleStrategy），
    它们没有对应的类，不该被当成可用策略。"""
    assert "TurtleStrategy" in registry._all_params()
    assert "TurtleStrategy" not in registry.available()
    assert registry.build(["TurtleStrategy"]) == []


# --------------------------------------------------------------------------- #
# 4. Golden —— 真实数据上钉死的命中
# --------------------------------------------------------------------------- #
# 取自 2026-08-10 收盘后的全市场扫描，并已与上游 KHunter 原版逐字段对拍一致。
GOLDEN = {
    ("sh600058", "ImmortalGuidanceStrategy"): "2026-08-10",
    ("sh600073", "TrendStartStrategy"): "2026-08-10",
    # 这条最值钱：ResistanceBreakout 的 signal dict 里根本没有 'date'/'close'
    # 两个键（用的是 key_date/price），归一化一旦回退就会在这里露出来。
    ("sh600272", "ResistanceBreakoutStrategy"): "2026-08-10",
}


@pytest.mark.parametrize("code,strategy_name", sorted(GOLDEN))
def test_golden_signal_still_fires(code, strategy_name):
    strategies = registry.build([strategy_name])
    hits = scan.scan_symbol(code, strategies, as_of="2026-08-10", csv_dir=FIXTURES)
    assert len(hits) == 1, f"{code}/{strategy_name} 期望 1 条命中，实际 {len(hits)}"
    assert hits[0].date == GOLDEN[(code, strategy_name)]
    assert hits[0].strategy == strategy_name
    assert hits[0].close > 0


def test_strategies_do_not_mutate_input():
    """策略必须先拷贝再加指标列。

    列名在各策略间大量重合（ma5 / volume_ma / dif / dea …），谁要是原地改，
    下一个策略就会读到上一个算出来的值 —— 不抛异常，只出错误信号。
    """
    df = adapter.load_bars("sh600058", as_of="2026-08-10", csv_dir=FIXTURES)
    before = df.copy()
    for strat in registry.build():
        strat.execute_selection(df, "sh600058", "", "2026-08-10")
    pd.testing.assert_frame_equal(df, before)


def test_signal_schema_is_normalized_across_strategies():
    """16 个策略的 signal dict 字段不统一（5 个不发 'date'，3 个用 'price' 而非
    'close'）。归一化没做到位不会报错，只会在结果表里留下空日期和 0 价格。"""
    for code in ("sh600058", "sh600073", "sh600272"):
        for hit in scan.scan_symbol(code, registry.build(), as_of="2026-08-10",
                                    csv_dir=FIXTURES):
            assert hit.date, f"{code}/{hit.strategy} 的信号日为空"
            assert hit.close > 0, f"{code}/{hit.strategy} 的价格为 0"
            assert hit.reasons, f"{code}/{hit.strategy} 没给出选中理由"


def test_golden_symbols_do_not_fire_everything():
    """反向守卫：如果哪天所有策略都对同一只票命中，多半是数据或装配坏了。"""
    hits = scan.scan_symbol("sh600058", registry.build(), as_of="2026-08-10",
                            csv_dir=FIXTURES)
    assert 0 < len(hits) < 5


# --------------------------------------------------------------------------- #
# 5. 扫描结果整形
# --------------------------------------------------------------------------- #
def _hit(code, strategy, date="2026-08-10"):
    return scan.ScanHit(code=code, name="", strategy=strategy, display=strategy,
                        date=date, key_date=date, close=10.0)


def test_to_frame_ranks_by_strategy_resonance():
    hits = [_hit("sh000002", "A"), _hit("sh000001", "A"), _hit("sh000001", "B")]
    df = scan.to_frame(hits)
    assert df.iloc[0]["code"] == "sh000001"      # 两个策略共振的排前面
    assert df.iloc[0]["n_strategies"] == 2
    assert df[df["code"] == "sh000002"]["n_strategies"].iloc[0] == 1


def test_candidates_dedupes_and_limits():
    hits = [_hit("sh000001", "A"), _hit("sh000001", "B"), _hit("sh000002", "A")]
    assert scan.candidates(hits, top_n=5) == ["sh000001", "sh000002"]
    assert scan.candidates(hits, top_n=1) == ["sh000001"]
    assert scan.candidates(hits, min_strategies=2) == ["sh000001"]


def test_empty_scan_shapes_are_safe():
    assert scan.to_frame([]).empty
    assert scan.candidates([]) == []
