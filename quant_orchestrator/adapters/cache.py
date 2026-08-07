"""Disk cache with TTL for market data fetches.

Daily OHLCV barely changes within a trading day, yet a single analyze() run
requests the same series several times (indicators, validator, dashboard).
Caching on disk avoids hammering sina/eastmoney and makes reruns near-instant.

Env knobs:
    QO_CACHE        0/false to disable entirely (default: on)
    QO_CACHE_TTL    seconds an entry stays fresh (default: 14400 = 4h)
    QO_CACHE_DIR    where entries live (default: <repo>/data/qo_cache)

Failures (None / empty DataFrame) are NEVER cached, so a transient network
blip retries on the next call.
"""

from __future__ import annotations

import functools
import hashlib
import os
import pickle
import tempfile
import time
from pathlib import Path

from ..log import get_logger

logger = get_logger(__name__)

_DEFAULT_TTL = 14400  # 4 hours — daily bars only change at the close


def cache_enabled() -> bool:
    return os.getenv("QO_CACHE", "1").strip().lower() not in ("0", "false", "no", "off")


def cache_ttl() -> int:
    try:
        return max(0, int(os.getenv("QO_CACHE_TTL", str(_DEFAULT_TTL))))
    except ValueError:
        return _DEFAULT_TTL


def cache_dir() -> Path:
    env = os.getenv("QO_CACHE_DIR")
    if env:
        d = Path(os.path.expanduser(env))
    else:
        # <repo root>/data/qo_cache (repo root = parent of the package dir)
        root = Path(__file__).resolve().parents[2]
        d = root / "data" / "qo_cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _cache_key(prefix: str, args: tuple, kwargs: dict) -> str:
    payload = pickle.dumps((args, sorted(kwargs.items())), protocol=4)
    digest = hashlib.md5(payload).hexdigest()[:24]
    return f"{prefix}_{digest}"


def _is_empty(result) -> bool:
    """True for results we never want to persist (None / empty DataFrame)."""
    if result is None:
        return True
    empty = getattr(result, "empty", None)  # pandas DataFrame/Series
    return bool(empty)


def disk_cache(prefix: str, ttl: int | None = None):
    """Decorator: cache a function's result on disk, keyed by its arguments.

    The result must be picklable (DataFrames, strings, dicts are fine).
    Cache misses or expired entries call through and persist the fresh result.
    """

    def decorator(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            if not cache_enabled():
                return fn(*args, **kwargs)

            ttl_s = cache_ttl() if ttl is None else ttl
            path = cache_dir() / (_cache_key(prefix, args, kwargs) + ".pkl")

            try:
                if path.exists() and (time.time() - path.stat().st_mtime) < ttl_s:
                    with open(path, "rb") as f:
                        logger.debug("cache HIT %s <- %s", prefix, args)
                        return pickle.load(f)
            except Exception as exc:  # corrupt entry -> recompute
                logger.debug("cache read failed for %s: %s", path, exc)

            result = fn(*args, **kwargs)

            if not _is_empty(result):
                try:
                    # write atomically so a crash never leaves a torn entry
                    fd, tmp = tempfile.mkstemp(dir=str(cache_dir()), suffix=".tmp")
                    with os.fdopen(fd, "wb") as f:
                        pickle.dump(result, f, protocol=4)
                    os.replace(tmp, path)
                except Exception as exc:
                    logger.debug("cache write failed for %s: %s", path, exc)
            return result

        return wrapper

    return decorator


def clear_cache() -> int:
    """Delete every cached entry. Returns the number of files removed."""
    removed = 0
    try:
        for p in cache_dir().glob("*.pkl"):
            p.unlink(missing_ok=True)
            removed += 1
    except FileNotFoundError:
        pass
    logger.info("cache cleared (%d entries)", removed)
    return removed
