"""全市场扫描 —— 把 16 个形态策略跑过 5000 只票.

和 KHunter 原版的循环方向是反的。原版是 **策略在外、股票在内**，每上一个策略就把
全市场的数据重读一遍；我们是 **股票在外、策略在内**：一只票的 DataFrame 读一次，
16 个策略轮着看。IO 少 16 倍，也让"按股票分片丢进子进程"变得理所当然。

子进程只收股票代码和策略名，各自建自己的策略对象 —— 不跨进程传 DataFrame，
也不依赖策略对象可 pickle。

CLI:
    py -3.12 -m quant_orchestrator.screener.scan
    py -3.12 -m quant_orchestrator.screener.scan --strategies MorningStarStrategy,WBottomStrategy
    py -3.12 -m quant_orchestrator.screener.scan --as-of 2026-06-30 --out data/screener/0630.csv
"""

from __future__ import annotations

import argparse
import os
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from pathlib import Path

import pandas as pd

from ..log import get_logger
from . import adapter, registry

logger = get_logger(__name__)

DEFAULT_OUT_DIR = adapter.PROJECT_ROOT / "data" / "screener"


@dataclass
class ScanHit:
    """一条命中：某策略在某天选中了某只票。"""

    code: str
    name: str
    strategy: str            # 类名，稳定标识
    display: str             # 中文显示名
    date: str                # 信号日
    key_date: str            # 形态关键日（突破日/反转确认日…），可能早于信号日
    close: float
    reasons: list[str] = field(default_factory=list)
    detail: dict = field(default_factory=dict)


def _as_date_str(value) -> str:
    return str(value).split()[0] if value is not None else ""


# 16 个策略的 signal dict 字段并不统一：5 个（阻力位突破、底部趋势拐点、金叉不绿、
# 涨停回马枪、趋势加速拐点）根本不发 'date'，有的用 'price' 而不是 'close'。
# 这是上游的历史包袱，不改 vendor —— 在我们这一层归一。
_DATE_KEYS = ("date", "signal_date")
_PRICE_KEYS = ("close", "price")


def _pick(sig: dict, keys: tuple[str, ...]):
    for k in keys:
        if sig.get(k) is not None:
            return sig[k]
    return None


def scan_symbol(code: str, strategies, name: str = "",
                as_of: str | None = None,
                csv_dir: Path | None = None) -> list[ScanHit]:
    """一只票过一遍所有策略。数据读不到或不够长就返回空。"""
    df = adapter.load_bars(code, as_of=as_of, csv_dir=csv_dir)
    if df is None:
        return []

    hits: list[ScanHit] = []
    for strat in strategies:
        try:
            # 16 个策略眼下都在 calculate_indicators 里先 df.copy() 再加指标列，
            # 所以这份拷贝目前是冗余的。仍然保留：一旦上游哪个策略改成原地加列，
            # 后面的策略就会读到前一个算出来的 volume_ma/ma5（列名大量重合），
            # 而且**不会报错**，只会出错误信号。拷贝很便宜，这个风险不便宜。
            # 该不变量由 tests/test_screener.py::test_strategies_do_not_mutate_input 守着。
            signals = strat.execute_selection(df.copy(), code, name, as_of)
        except Exception as exc:
            logger.debug("%s / %s 执行异常: %s", code, strat.name, exc)
            continue
        for sig in signals or []:
            # 缺 'date' 的策略一律落到最新一根K线的日期 —— 它们都是"看最近N根、
            # 今天成立才返回"的写法，所以信号日就是最新交易日。
            sig_date = _pick(sig, _DATE_KEYS) or df.iloc[0]["date"]
            price = _pick(sig, _PRICE_KEYS) or df.iloc[0]["close"]
            hits.append(ScanHit(
                code=code,
                name=name,
                strategy=getattr(strat, "qo_key", type(strat).__name__),
                display=strat.name,
                date=_as_date_str(sig_date),
                key_date=_as_date_str(sig.get("key_date")),
                close=float(price),
                reasons=list(sig.get("reasons") or []),
                detail={k: v for k, v in sig.items()
                        if k not in (*_DATE_KEYS, *_PRICE_KEYS, "key_date", "reasons")},
            ))
    return hits


def _worker(job: tuple[list[str], list[str], str | None, str | None]) -> list[dict]:
    """子进程入口：自建策略对象，跑完一批代码，回传纯 dict（可 pickle）。"""
    codes, strategy_names, as_of, csv_dir = job
    strategies = registry.build(strategy_names)
    names = adapter.stock_names()
    csv_path = Path(csv_dir) if csv_dir else None

    out: list[dict] = []
    for code in codes:
        for hit in scan_symbol(code, strategies, names.get(code, ""), as_of, csv_path):
            out.append(asdict(hit))
    return out


def _chunks(items: list[str], n_workers: int, per_worker: int = 4) -> list[list[str]]:
    """切片喂给进程池。

    刻意切成 `n_workers * per_worker` 份而不是正好 n_workers 份：股票之间耗时差很多
    （次新股几百根 vs 老票两千根），正好切满会让先跑完的进程干等最慢的那个。
    片太小又会让调度开销盖过收益，所以兜一个下限。
    """
    target = max(1, n_workers * per_worker)
    size = max(25, (len(items) + target - 1) // target)
    return [items[i:i + size] for i in range(0, len(items), size)]


def scan(strategies: list[str] | None = None,
         symbols: list[str] | None = None,
         as_of: str | None = None,
         workers: int | None = None,
         progress=None,
         csv_dir: Path | None = None) -> list[ScanHit]:
    """扫全市场（或指定股票池），返回全部命中。

    `progress(done, total, n_hits)` 每完成一个分片回调一次，用于界面进度条。

    ⚠️ **调用方脚本必须有 `if __name__ == "__main__":` 保护。**
    Windows 用 spawn 起子进程，会把调用方的 `__main__` 整个重新 import 一遍；
    没有这层保护，子进程会再次执行 scan() → 递归自我复制 →
    `BrokenProcessPool`，报错信息完全不会提到真正的原因。
    """
    d = csv_dir or adapter.market_csv_dir()
    codes = symbols or adapter.list_symbols(d)
    names = strategies or registry.available()
    n_workers = workers if workers is not None else max(1, (os.cpu_count() or 4) - 1)

    logger.info("扫描 %d 只 × %d 个策略，as_of=%s，%d 进程",
                len(codes), len(names), as_of or "最新", n_workers)
    t0 = time.time()

    # 先在主进程把名称缓存热起来，否则 N 个子进程会同时打 akshare。
    adapter.stock_names()

    if n_workers <= 1:
        rows = _worker((codes, names, as_of, str(d)))
        if progress:
            progress(len(codes), len(codes), len(rows))
    else:
        chunks = _chunks(codes, n_workers)
        jobs = [(chunk, names, as_of, str(d)) for chunk in chunks]
        rows, done = [], 0
        # as_completed 而不是 map：分片完成一个报一个，进度条才是真的。
        # 结果顺序无所谓 —— 后面按共振度重排。
        with ProcessPoolExecutor(max_workers=n_workers) as pool:
            futures = {pool.submit(_worker, job): len(job[0]) for job in jobs}
            for fut in as_completed(futures):
                rows.extend(fut.result())
                done += futures[fut]
                if progress:
                    progress(done, len(codes), len(rows))

    hits = [ScanHit(**r) for r in rows]
    logger.info("完成: %d 条命中 / %d 只去重，耗时 %.1fs",
                len(hits), len({h.code for h in hits}), time.time() - t0)
    return hits


def to_frame(hits: list[ScanHit]) -> pd.DataFrame:
    """命中列表 → 便于排序/落盘的表。`detail` 丢掉（每个策略的键都不一样）。"""
    if not hits:
        return pd.DataFrame(columns=["code", "name", "strategy", "display", "date",
                                     "key_date", "close", "reasons", "n_strategies"])
    df = pd.DataFrame([{
        "code": h.code, "name": h.name, "strategy": h.strategy,
        "display": h.display, "date": h.date, "key_date": h.key_date,
        "close": h.close, "reasons": "; ".join(h.reasons),
    } for h in hits])
    # 多个策略同时命中的票最值得看 —— 这一列就是最朴素的共振度排序键。
    df["n_strategies"] = df.groupby("code")["strategy"].transform("nunique")
    return df.sort_values(["n_strategies", "code", "strategy"],
                          ascending=[False, True, True]).reset_index(drop=True)


def candidates(hits: list[ScanHit], top_n: int = 20, min_strategies: int = 1) -> list[str]:
    """命中列表 → 交给辩论层的候选代码，按共振策略数排序。"""
    df = to_frame(hits)
    if df.empty:
        return []
    ranked = (df[df["n_strategies"] >= min_strategies]
              .drop_duplicates("code")
              .sort_values("n_strategies", ascending=False))
    return ranked["code"].head(top_n).tolist()


def main() -> None:
    ap = argparse.ArgumentParser(description="KHunter 形态策略全市场扫描")
    ap.add_argument("--strategies", help="逗号分隔的策略类名，默认全部")
    ap.add_argument("--symbols", help="逗号分隔的代码（如 sh600519），默认全市场")
    ap.add_argument("--as-of", help="扫描日期 YYYY-MM-DD，截断到当天，默认用最新数据")
    ap.add_argument("--limit", type=int, help="只扫前 N 只，调试用")
    ap.add_argument("--workers", type=int, help="进程数，默认 CPU-1")
    ap.add_argument("--top", type=int, default=20, help="打印/落盘的候选数")
    ap.add_argument("--out", type=Path, help="结果 CSV 路径")
    ap.add_argument("--list", action="store_true", help="列出可用策略后退出")
    args = ap.parse_args()

    if args.list:
        for name, meta in sorted(registry.describe().items()):
            print(f"  {meta['icon']} {name:<38} {meta['display_name']}")
        return

    symbols = args.symbols.split(",") if args.symbols else adapter.list_symbols()
    if args.limit:
        symbols = symbols[:args.limit]

    hits = scan(
        strategies=args.strategies.split(",") if args.strategies else None,
        symbols=symbols,
        as_of=args.as_of,
        workers=args.workers,
    )

    df = to_frame(hits)
    if df.empty:
        print("没有命中。")
        return

    print(f"\n共振度 Top {args.top}:")
    print(df.head(args.top).to_string(index=False))

    out = args.out or (DEFAULT_OUT_DIR / f"scan_{args.as_of or adapter.latest_trading_date()}.csv")
    out.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(out, index=False, encoding="utf-8-sig")
    print(f"\n完整结果 -> {out}")


if __name__ == "__main__":
    main()
