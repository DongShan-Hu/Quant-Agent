"""新浪分钟线抓取与落盘 —— 做T研究的数据底座。

## 硬约束（实测，不是文档说的）

新浪 `stock_zh_a_minute` **固定返回 1970 根 K 线**，周期决定能回溯多久：

    period=1   → 1970 根 =   9 个交易日
    period=5   → 1970 根 =  42 个交易日
    period=15  → 1970 根 = 124 个交易日
    period=30  → 1970 根 = 247 个交易日
    period=60  → 1970 根 = 493 个交易日

A股一天 240 分钟，1970/240 ≈ 8.2 —— 对得上，这是接口的硬上限，不是参数问题。
东财的分钟/逐笔接口在本机全线被墙；腾讯逐笔 106 秒/股票日，全量不可行。

**所以只能在「精度」和「历史长度」之间二选一。** 做T 的成本门槛约 0.15%（限价），
5 分钟的精度够用，42 天 × 300 只 = 12,600 个股票日是当前能拿到的最大样本。

## 每日增量

`--period 1 --accumulate` 每天跑一次，把 9 天窗口滚进本地库。跑满半年就有
真正的 1 分钟历史 —— 那是买不到便宜货的东西，**今天不开始，半年后还是只有 9 天**。

用法:
    py -3.12 -m quant_orchestrator.research.minute_data --n-stocks 300 --period 5
    py -3.12 -m quant_orchestrator.research.minute_data --period 1 --accumulate
"""
from __future__ import annotations

import argparse
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import numpy as np
import pandas as pd

from ..log import get_logger

logger = get_logger(__name__)

ROOT = Path(__file__).resolve().parents[2]
QLIB_V3 = Path("C:/Users/Administrator/.qlib/qlib_data/cn_data_v3")
WORKERS = 8          # 实测 8 并发成功率 8/8；再高新浪开始断连


def _sym(code: str) -> str:
    return ("sh" if code.startswith(("6", "5", "9")) else "sz") + code


def data_dir(period: str) -> Path:
    d = ROOT / "data" / "minute" / f"p{period}"
    d.mkdir(parents=True, exist_ok=True)
    return d


def universe(n: int | None, seed: int = 7) -> list[str]:
    """从 cn_data_v3 随机抽样（种子固定，可复现）。"""
    lines = (QLIB_V3 / "instruments" / "all.txt").read_text("utf-8").splitlines()
    codes = []
    for ln in lines:
        s = ln.split("\t")[0].strip()
        if not s:
            continue
        c = s[2:]
        if (s.startswith("SH") and c.startswith("000")) or \
           (s.startswith("SZ") and c.startswith("399")):
            continue
        codes.append(c)
    codes = sorted(set(codes))
    if n and n < len(codes):
        codes = sorted(np.random.default_rng(seed).choice(codes, n, replace=False))
    return codes


def _warmup(codes: list[str], period: str) -> None:
    """py_mini_racer 不是线程安全的，先单线程初始化一次（见 refresh_qlib_data）。"""
    import akshare as ak
    for c in codes[:3]:
        try:
            ak.stock_zh_a_minute(symbol=_sym(c), period=period, adjust="qfq")
            return
        except Exception:
            continue


def fetch_one(code: str, period: str, retries: int = 3) -> pd.DataFrame | None:
    import akshare as ak
    for attempt in range(retries):
        try:
            df = ak.stock_zh_a_minute(symbol=_sym(code), period=period, adjust="qfq")
            if df is None or df.empty:
                return None
            out = pd.DataFrame({
                "datetime": pd.to_datetime(df["day"], errors="coerce"),
                "open": pd.to_numeric(df["open"], errors="coerce"),
                "high": pd.to_numeric(df["high"], errors="coerce"),
                "low": pd.to_numeric(df["low"], errors="coerce"),
                "close": pd.to_numeric(df["close"], errors="coerce"),
                "volume": pd.to_numeric(df["volume"], errors="coerce"),
            }).dropna(subset=["datetime", "close"])
            return out.sort_values("datetime").reset_index(drop=True)
        except Exception as exc:
            logger.debug("%s 第%d次失败: %s", code, attempt + 1, type(exc).__name__)
            time.sleep(1.5 * (attempt + 1))
    return None


def merge_save(code: str, period: str, new: pd.DataFrame) -> int:
    """与已有数据合并去重 —— 每日增量靠这个把 9 天窗口滚成长历史。"""
    f = data_dir(period) / f"{code}.parquet"
    if f.exists():
        try:
            old = pd.read_parquet(f)
            new = pd.concat([old, new], ignore_index=True)
        except Exception:
            pass
    new = (new.drop_duplicates(subset=["datetime"])
              .sort_values("datetime").reset_index(drop=True))
    new.to_parquet(f)
    return new["datetime"].dt.date.nunique()


def fetch_all(codes: list[str], period: str, workers: int = WORKERS) -> dict:
    _warmup(codes, period)
    t0, ok, fail, days = time.time(), 0, 0, []
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(fetch_one, c, period): c for c in codes}
        for i, fut in enumerate(as_completed(futs), 1):
            code = futs[fut]
            try:
                df = fut.result()
            except Exception:
                df = None
            if df is None or df.empty:
                fail += 1
            else:
                days.append(merge_save(code, period, df))
                ok += 1
            if i % 25 == 0:
                el = time.time() - t0
                eta = (len(codes) - i) / (i / el) / 60
                print(f"  {i}/{len(codes)}  成功 {ok} 失败 {fail}  "
                      f"{i/el:.2f} 只/秒  剩余 {eta:.0f} 分钟", flush=True)
    return {"ok": ok, "fail": fail,
            "median_days": int(np.median(days)) if days else 0,
            "elapsed": time.time() - t0}


def load_panel(period: str, codes: list[str] | None = None) -> dict[str, pd.DataFrame]:
    d = data_dir(period)
    out = {}
    for f in d.glob("*.parquet"):
        if codes and f.stem not in codes:
            continue
        try:
            out[f.stem] = pd.read_parquet(f)
        except Exception:
            continue
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="新浪分钟线抓取")
    ap.add_argument("--n-stocks", type=int, default=300)
    ap.add_argument("--period", default="5", choices=["1", "5", "15", "30", "60"])
    ap.add_argument("--workers", type=int, default=WORKERS)
    ap.add_argument("--accumulate", action="store_true",
                    help="每日增量模式：与本地已有数据合并（1分钟数据靠它滚长）")
    args = ap.parse_args()

    codes = universe(args.n_stocks)
    print(f"股票池 {len(codes)} 只 | period={args.period} | 并发 {args.workers}")
    print(f"落盘: {data_dir(args.period)}")
    r = fetch_all(codes, args.period, args.workers)
    print(f"\n完成: 成功 {r['ok']}, 失败 {r['fail']}, "
          f"每只中位 {r['median_days']} 个交易日, 用时 {r['elapsed']/60:.1f} 分钟")
    panel = load_panel(args.period)
    total = sum(df["datetime"].dt.date.nunique() for df in panel.values())
    print(f"本地库现有 {len(panel)} 只，合计 {total:,} 个「股票×交易日」")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
