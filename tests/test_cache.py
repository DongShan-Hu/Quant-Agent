"""Disk cache layer: hit/miss, TTL expiry, empty results, disable switch."""

import os

import pandas as pd

from quant_orchestrator.adapters import cache


def _expire_all_entries():
    """Push every cached file's mtime into the past (older than any TTL)."""
    for p in cache.cache_dir().glob("*.pkl"):
        os.utime(p, (0, 0))


def test_second_call_served_from_disk():
    calls = []

    @cache.disk_cache(prefix="t_hit", ttl=3600)
    def f(x):
        calls.append(x)
        return {"v": x * 2}

    assert f(21) == {"v": 42}
    assert f(21) == {"v": 42}          # served from cache
    assert calls == [21]                # underlying fn ran exactly once


def test_different_args_are_different_keys():
    calls = []

    @cache.disk_cache(prefix="t_key", ttl=3600)
    def f(x):
        calls.append(x)
        return x

    f(1)
    f(2)
    assert calls == [1, 2]


def test_expired_entry_refetches():
    calls = []

    @cache.disk_cache(prefix="t_ttl", ttl=3600)
    def f():
        calls.append(1)
        return "data"

    f()
    _expire_all_entries()
    f()
    assert len(calls) == 2


def test_none_and_empty_dataframe_never_cached():
    calls = []

    @cache.disk_cache(prefix="t_empty", ttl=3600)
    def f(kind):
        calls.append(kind)
        return None if kind == "none" else pd.DataFrame()

    f("none")
    f("none")
    f("df")
    f("df")
    assert len(calls) == 4              # failures always retry


def test_dataframe_roundtrip():
    df = pd.DataFrame({"date": ["2024-01-02"], "close": [10.5]})

    @cache.disk_cache(prefix="t_df", ttl=3600)
    def f():
        return df

    out = f()
    out2 = f()
    pd.testing.assert_frame_equal(out2, df)
    assert out2 is not out              # second is a fresh unpickled copy


def test_disable_switch_bypasses_cache(monkeypatch):
    monkeypatch.setenv("QO_CACHE", "0")
    calls = []

    @cache.disk_cache(prefix="t_off", ttl=3600)
    def f():
        calls.append(1)
        return 1

    f()
    f()
    assert len(calls) == 2
    assert not list(cache.cache_dir().glob("*.pkl"))


def test_clear_cache():
    @cache.disk_cache(prefix="t_clear", ttl=3600)
    def f():
        return 1

    f()
    assert list(cache.cache_dir().glob("*.pkl"))
    removed = cache.clear_cache()
    assert removed >= 1
    assert not list(cache.cache_dir().glob("*.pkl"))
