"""本地行情 → KHunter 策略期望的 DataFrame 形态.

KHunter 原本自带一整套数据管道（TickFlow / 腾讯 / 自己的 SQLite）。我们一样都不要 ——
`data/qlib_csv_market/` 里已经有 5000 只的日线，schema 恰好也是小写的
`date,open,high,low,close,volume`，和 KHunter 策略读的字段名完全对得上。
所以这一层只干两件事：**读盘** 和 **翻转排序**。

⚠️ 排序是整个移植里最容易静默出错的地方：
    我们的 CSV 是**升序**（最早在前），KHunter 策略默认**降序**（`df.iloc[0]` = 最新）。
    喂错方向不会抛异常，只会把"最近三根K线"读成"上市头三天"，然后安静地吐出错误信号。
    所有进策略的 DataFrame 必须且只能经由 `to_khunter()` 构造。

⚠️ 价格是**前复权**（refresh_qlib_data 用 adjust="qfq"）：
    除权日当天的 qfq 涨跌幅 ≠ 交易所口径涨跌幅，所以涨停类策略
    （LimitUpPullback / LimitUpSideways，判据是"涨幅≥9.5%"）在个股除权日附近
    可能漏判或误判。每只票一年就一两天，影响面很小，但排查异常信号时要想到这条。
"""

from __future__ import annotations

import os
from pathlib import Path

import pandas as pd

from ..adapters.cache import disk_cache
from ..log import get_logger

logger = get_logger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]

# 策略要的六列。CSV 里的 symbol/factor 不传进去 —— factor 恒为 1.0（qfq 已经调过了），
# 留着只会让策略里的 ffill() 多做无用功。
OHLCV_COLS = ("date", "open", "high", "low", "close", "volume")

# `_validate_data` 硬性要求 ≥20 根；低于这个数策略直接返回空，不如在读盘时就丢掉。
MIN_BARS = 20


def market_csv_dir() -> Path:
    """全市场日线 CSV 所在目录。"""
    env = os.getenv("QO_MARKET_CSV_DIR")
    if env:
        return Path(os.path.expanduser(env))
    return PROJECT_ROOT / "data" / "qlib_csv_market"


def list_symbols(csv_dir: Path | None = None) -> list[str]:
    """可扫描的股票代码（形如 `sh600000`），已剔除指数。

    指数文件（sh000001/sh000300/sh000905）和个股放在同一个目录里，
    但它们没有"涨停""换手"这些概念，喂进选股策略纯属噪声。
    """
    d = csv_dir or market_csv_dir()
    if not d.is_dir():
        raise FileNotFoundError(
            f"找不到行情目录 {d}。先跑: "
            f"py -3.12 -m quant_orchestrator.scripts.refresh_qlib_data --universe market"
        )
    out = [p.stem for p in d.glob("*.csv") if not p.stem.startswith(("sh000", "sz399"))]
    return sorted(out)


def to_khunter(df: pd.DataFrame) -> pd.DataFrame:
    """任意升序 OHLCV 帧 → KHunter 形态（降序、六列、date 为 Timestamp）。

    幂等地接受大小写两种列名，这样 `adapters.akshare_vendor.load_ashare_ohlcv()`
    的输出（Date/Open/...）也能直接送进来。
    """
    if df is None or df.empty:
        return pd.DataFrame(columns=list(OHLCV_COLS))

    out = df.rename(columns={c: c.lower() for c in df.columns})
    missing = [c for c in OHLCV_COLS if c not in out.columns]
    if missing:
        raise ValueError(f"缺少必要列 {missing}，实际列: {list(out.columns)}")

    out = out.loc[:, list(OHLCV_COLS)].copy()
    out["date"] = pd.to_datetime(out["date"])
    for c in ("open", "high", "low", "close", "volume"):
        out[c] = pd.to_numeric(out[c], errors="coerce")

    # 这里是全套移植的关键一行：降序 = 最新在 index 0。
    out = out.sort_values("date", ascending=False).reset_index(drop=True)
    return out


def load_bars(code: str, as_of: str | None = None,
              csv_dir: Path | None = None) -> pd.DataFrame | None:
    """读一只票的日线，返回 KHunter 形态；数据不够或读不到返回 None。

    `as_of` 截断到该日期**当天及以前**。回补历史扫描时必须传，否则策略能看到未来。
    """
    path = (csv_dir or market_csv_dir()) / f"{code}.csv"
    if not path.is_file():
        return None
    try:
        raw = pd.read_csv(path)
    except (OSError, pd.errors.ParserError) as exc:
        logger.debug("%s 读取失败: %s", code, exc)
        return None

    df = to_khunter(raw)
    if as_of:
        df = df[df["date"] <= pd.Timestamp(as_of)].reset_index(drop=True)
    if len(df) < MIN_BARS:
        return None
    return df


# --------------------------------------------------------------------------- #
# 交易日历
# --------------------------------------------------------------------------- #
# KHunter 的 ImmortalGuidanceStrategy 会问"这天有没有K线"，原版是查它自己的
# stock_kline 表。我们没有那张表，改成读上证综指 —— 指数每个交易日都有一根，
# 天然就是一份交易日历。
_CALENDAR_CACHE: set[str] | None = None
_CALENDAR_INDEX = "sh000001"


def trading_days(csv_dir: Path | None = None) -> set[str]:
    """本地数据覆盖到的全部交易日（`YYYY-MM-DD` 字符串）。"""
    global _CALENDAR_CACHE
    if _CALENDAR_CACHE is not None:
        return _CALENDAR_CACHE

    path = (csv_dir or market_csv_dir()) / f"{_CALENDAR_INDEX}.csv"
    try:
        dates = pd.read_csv(path, usecols=["date"])["date"]
        _CALENDAR_CACHE = set(pd.to_datetime(dates).dt.strftime("%Y-%m-%d"))
    except Exception as exc:
        logger.warning("交易日历读取失败（%s），按'每天都是交易日'降级", exc)
        _CALENDAR_CACHE = set()
    return _CALENDAR_CACHE


def has_bar_on(date_str: str) -> bool:
    """`date_str` 是不是有行情的交易日。日历缺失时返回 True（宁可放行不可全砍）。"""
    cal = trading_days()
    return True if not cal else date_str in cal


def latest_trading_date() -> str:
    """本地数据里最新的交易日。"""
    cal = trading_days()
    if cal:
        return max(cal)
    return pd.Timestamp.today().strftime("%Y-%m-%d")


def data_freshness(csv_dir: Path | None = None) -> dict:
    """本地行情有多新。

    screener 全程读本地 CSV，**不会**因为数据过期而报错 —— 它只会拿上周的
    行情一本正经地输出"今日信号"。所以新鲜度必须摆在界面最显眼的地方，
    而不是等人想起来去查。

    返回 {latest, days_behind, n_symbols, stale}。`days_behind` 是自然日，
    含周末；跨周末看到 3 天是正常的，跨一周就该刷数据了。
    """
    d = csv_dir or market_csv_dir()
    if not d.is_dir():
        return {"latest": None, "days_behind": None, "n_symbols": 0, "stale": True}

    latest = latest_trading_date()
    behind = (pd.Timestamp.today().normalize() - pd.Timestamp(latest)).days
    return {
        "latest": latest,
        "days_behind": int(behind),
        "n_symbols": len(list(d.glob("*.csv"))),
        # 5 个自然日 = 至少跨了一个完整周末还没更新
        "stale": behind > 5,
    }


@disk_cache("screener_names", ttl=7 * 24 * 3600)
def _fetch_names() -> dict[str, str]:
    import akshare as ak

    df = ak.stock_info_a_code_name()
    return {str(r["code"]).zfill(6): str(r["name"]) for _, r in df.iterrows()}


def stock_names() -> dict[str, str]:
    """`sh600000` → `浦发银行`。取不到就返回空字典。

    策略拿名字只做一件事：过滤 ST / 退市（`_validate_stock_name`）。
    refresh_qlib_data 建全市场池时已经剔过一轮 ST，所以名字缺失时策略退化成
    "不按名字过滤" —— 会漏掉建池之后**新戴帽**的票，是可接受的降级，不是致命问题。
    """
    try:
        by_digits = _fetch_names()
    except Exception as exc:
        logger.warning("股票名称取不到（%s），ST 名称过滤本轮失效", exc)
        return {}
    return {f"{'sh' if d.startswith('6') else 'sz'}{d}": n for d, n in by_digits.items()}
