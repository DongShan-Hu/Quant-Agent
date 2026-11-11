"""数据新鲜度 + 扫描进度回调.

这两件事都是"界面上看不见就会出事"的类型：
  - 行情过期不报错，只会拿上周数据输出「今日信号」
  - 进度条按时间瞎猜的话，5000 只跑到 95% 卡住，人会以为死了
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from quant_orchestrator.screener import adapter, registry, scan

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "screener"


@pytest.fixture
def fake_market(tmp_path, monkeypatch):
    """造一个行情目录，日历停在指定日期。"""
    def _build(latest: str, n_stocks: int = 3):
        cal = pd.bdate_range(end=latest, periods=30).strftime("%Y-%m-%d")
        (tmp_path / "sh000001.csv").write_text(
            "date,close\n" + "\n".join(f"{d},3000" for d in cal), encoding="utf-8")
        for i in range(n_stocks):
            (tmp_path / f"sh60000{i}.csv").write_text("date,close\n", encoding="utf-8")
        monkeypatch.setattr(adapter, "_CALENDAR_CACHE", None)
        monkeypatch.setenv("QO_MARKET_CSV_DIR", str(tmp_path))
        return tmp_path
    return _build


def test_freshness_reports_latest_and_lag(fake_market, monkeypatch):
    fake_market("2026-08-10")
    monkeypatch.setattr(pd.Timestamp, "today", classmethod(lambda cls: pd.Timestamp("2026-08-13")))
    f = adapter.data_freshness()
    assert f["latest"] == "2026-08-10"
    assert f["days_behind"] == 3
    assert f["n_symbols"] == 4          # 3 只个股 + 1 个指数文件


def test_weekend_lag_is_not_stale(fake_market, monkeypatch):
    """周五收盘 → 周一来看，落后 3 天是正常的，不该报警。"""
    fake_market("2026-08-10")
    monkeypatch.setattr(pd.Timestamp, "today", classmethod(lambda cls: pd.Timestamp("2026-08-13")))
    assert adapter.data_freshness()["stale"] is False


def test_week_old_data_is_stale(fake_market, monkeypatch):
    """跨过一个完整周末还没更新 —— 必须报警。

    这里错了不会抛异常，只会让 screener 拿上周的行情输出「今日信号」。
    """
    fake_market("2026-07-31")          # 周五
    monkeypatch.setattr(pd.Timestamp, "today", classmethod(lambda cls: pd.Timestamp("2026-08-13")))
    f = adapter.data_freshness()
    assert f["latest"] == "2026-07-31"
    assert f["days_behind"] == 13
    assert f["stale"] is True


def test_missing_market_dir_is_stale(tmp_path, monkeypatch):
    monkeypatch.setenv("QO_MARKET_CSV_DIR", str(tmp_path / "nope"))
    f = adapter.data_freshness()
    assert f["stale"] is True
    assert f["n_symbols"] == 0


# --------------------------------------------------------------------------- #
# 扫描进度
# --------------------------------------------------------------------------- #
def test_progress_callback_reaches_total_single_process():
    seen = []
    scan.scan(strategies=["MorningStarStrategy"],
              symbols=["sh600058", "sh600073"], as_of="2026-08-10",
              workers=1, progress=lambda d, t, h: seen.append((d, t, h)),
              csv_dir=FIXTURES)
    assert seen and seen[-1][0] == seen[-1][1] == 2


def test_progress_is_monotonic_multiprocess():
    """多进程下进度只能往前走，且最终等于总数。

    用 as_completed 而不是 map 就是为了这个 —— 分片完成一个报一个，
    否则进度条只能按时间瞎猜。
    """
    codes = adapter.list_symbols()[:120]
    if len(codes) < 120:
        pytest.skip("需要本地全市场行情")

    seen = []
    scan.scan(strategies=["MorningStarStrategy"], symbols=codes,
              as_of="2026-08-10", workers=2,
              progress=lambda d, t, h: seen.append((d, t, h)))
    assert seen, "进度回调一次都没触发"
    dones = [d for d, _, _ in seen]
    assert dones == sorted(dones)
    assert seen[-1][0] == len(codes)
    assert all(t == len(codes) for _, t, _ in seen)


def test_scan_without_progress_still_works():
    hits = scan.scan(strategies=["MorningStarStrategy"],
                     symbols=["sh600058"], as_of="2026-08-10",
                     workers=1, csv_dir=FIXTURES)
    assert isinstance(hits, list)
