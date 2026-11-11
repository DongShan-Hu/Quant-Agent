"""Refresh qlib CN daily data from akshare (sina source).

The public qlib dataset is a static snapshot (ends ~2020-09). This script
fetches current A-share daily OHLCV from akshare, exports to CSV, and
converts to qlib binary format using qlib_repo/scripts/dump_bin.py.

⚠️ 关于 `full` 模式的致命坑（2026-08-10 踩过一次，全库静默损坏）：
    `DumpDataAll` 会**按输入 CSV 目录重写** `calendars/day.txt` 和
    `instruments/all.txt`，但不会碰目录里其它股票的 `.bin`。而 `.bin` 不存日期，
    只存一个指向日历的起始下标 —— 换了日历，那些没重写的股票就全部对错日期，
    并且不报任何错。往一个装了 3875 只的目录里 dump 6 只 CSV，结果是
    3872 只数据静默作废。
    现在 `dump_to_qlib()` 会挡住这种局部覆盖；full 模式请指定一个干净的
    `--qlib-dir`，并让 CSV 目录覆盖完整 universe。

Two modes:
    full     — rebuild everything from scratch (slow, ~1-2h for all stocks)
    update   — append new data to existing qlib data (faster, incremental)

Usage:
    # 重建一个干净的数据集（推荐：新目录 + 完整 universe + 基准指数）
    py -3.12 -m quant_orchestrator.scripts.refresh_qlib_data \
        --universe csi300 --with-index \
        --qlib-dir ~/.qlib/qlib_data/cn_data_v2 --csv-dir data/qlib_csv_v2 \
        --start 2018-01-01

    # Refresh watchlist only (fast, ~2 min) — 仅在 update 模式下安全
    py -3.12 -m quant_orchestrator.scripts.refresh_qlib_data --symbols 600519,000001 --mode update

    # Incremental update (append new days since last refresh)
    py -3.12 -m quant_orchestrator.scripts.refresh_qlib_data --universe all --mode update

刷新后自检:
    py -3.12 -m quant_orchestrator.scripts.check_qlib_data --qlib-dir <dir>
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd
from tqdm import tqdm

from quant_orchestrator.log import get_logger

logger = get_logger(__name__)

# --------------------------------------------------------------------------- #
# Paths
# --------------------------------------------------------------------------- #
PROJECT_ROOT = Path(__file__).resolve().parents[2]
QLIB_REPO_SCRIPTS = PROJECT_ROOT / "qlib_repo" / "scripts"
QLIB_CN_DATA = Path(os.getenv("QLIB_CN_DATA", str(Path.home() / ".qlib" / "qlib_data" / "cn_data")))
CSV_DIR = Path(os.getenv("QO_CSV_DIR", str(PROJECT_ROOT / "data" / "akshare_csv")))

# Import dump_bin from qlib_repo
sys.path.insert(0, str(QLIB_REPO_SCRIPTS))


# --------------------------------------------------------------------------- #
# Stock list
# --------------------------------------------------------------------------- #
# 基准指数（qlib 回测要用；akshare 的指数接口和个股接口不是同一个）
BENCHMARK_INDICES = {
    "sh000300": "沪深300",
    "sh000905": "中证500",
    "sh000001": "上证综指",
}


# 成分股代码列的优先顺序。踩过的坑：index_stock_cons_csindex 同时有「指数代码」和
# 「成分券代码」两列，按 "代码" 模糊匹配会命中前者，于是 300 行全是 000300 本身，
# 去重后只剩一个假票，universe 静默退化成纯历史快照。
_MEMBER_CODE_COLS = ("成分券代码", "品种代码", "证券代码", "股票代码", "代码", "code")


def _pick_member_code_column(df, index_code: str) -> str | None:
    """挑出真正的成分股代码列，并验证它不是指数代码列。"""
    candidates = [c for name in _MEMBER_CODE_COLS for c in df.columns
                  if c.strip() == name or (name in c and "指数" not in c)]
    seen, ordered = set(), []
    for c in candidates:
        if c not in seen:
            seen.add(c)
            ordered.append(c)
    for col in ordered:
        codes = {"".join(ch for ch in str(v) if ch.isdigit())[-6:].zfill(6) for v in df[col]}
        codes.discard("")
        # 真成分股列应该有几百个不同的代码，且不该全等于指数自身
        if len(codes) > 10 and codes != {index_code}:
            return col
        logger.debug("列 %s 不像成分股代码（%d 个唯一值）", col, len(codes))
    return None


def live_index_members(index_code: str = "000300") -> list[tuple[str, str]]:
    """当前指数成分股。本地 instruments/*.txt 的成分是 2020 年的快照，早就过期。"""
    import akshare as ak

    for fn, kw in (("index_stock_cons_csindex", {"symbol": index_code}),
                   ("index_stock_cons", {"symbol": index_code})):
        try:
            df = getattr(ak, fn)(**kw)
        except Exception as exc:
            logger.warning("%s 调用失败: %s", fn, exc)
            continue
        if df is None or df.empty:
            continue
        col = _pick_member_code_column(df, index_code)
        if col is None:
            logger.warning("%s 返回的列 %s 里找不到成分股代码列", fn, list(df.columns))
            continue
        out = []
        for raw in df[col].astype(str):
            code = "".join(ch for ch in raw if ch.isdigit())[-6:].zfill(6)
            if len(code) == 6 and code != index_code:
                out.append((code, "sh" if code.startswith("6") else "sz"))
        if len(out) > 10:
            logger.info("akshare %s: %d 只当前成分股（列 %s）", fn, len(out), col)
            return out
    logger.warning("拉取 %s 当前成分股失败，只能用本地快照（universe 会偏老）", index_code)
    return []


def get_stock_list(universe: str = "csi300",
                   include_st: bool = False) -> list[tuple[str, str]]:
    """Return list of (code, market) tuples for the given universe.

    universe: 'csi300' | 'csi500' | 'all' | 'watchlist' | 'market'

    `include_st` 是**研究口径和回测口径的分岔**：
      - 回测（默认 False）剔除 ST/*ST —— ±5% 涨跌停、面值退市股会凭空造收益。
      - 横截面因子研究（True）必须留着 —— ST 是基本面最差的那一档，
        剔掉等于人为删掉分布的一端，因子 IC 会被系统性高估。
        本来就拿不到已退市股（新浪/东财对退市代码 6/6 全部失败），
        再把还在市的 ST 也删掉，幸存者偏差就叠了两层。

    对 csi300/csi500 取「本地历史成分 ∪ 当前成分」：只用当前成分会有幸存者偏差
    （今天还在指数里的都是活下来的），只用 2020 年快照又拿不到新纳入的票。
    合并后偏差更小，代价是多抓一些已被剔除的股票。
    """
    import akshare as ak

    if universe == "watchlist":
        watchlist = os.getenv("QO_WATCHLIST", "600519,000001,300750").split(",")
        result = []
        for code in watchlist:
            code = code.strip()
            if not code:
                continue
            market = "sh" if code.startswith("6") else "sz"
            result.append((code, market))
        return result

    # Historical membership snapshot shipped with the qlib dataset (no network)
    result: list[tuple[str, str]] = []
    inst_file = QLIB_CN_DATA / "instruments" / f"{universe}.txt"
    if inst_file.exists():
        for line in inst_file.read_text().strip().splitlines():
            sym = line.split("\t")[0]          # e.g. SH600519
            if len(sym) >= 8:
                result.append((sym[2:8], sym[:2].lower()))

    # Union with today's membership so recently-added names are covered too
    index_code = {"csi300": "000300", "csi500": "000905", "csi100": "000903"}.get(universe)
    if index_code:
        result += live_index_members(index_code)

    if result:
        seen, deduped = set(), []
        for code, market in result:
            if code not in seen:
                seen.add(code)
                deduped.append((code, market))
        logger.info("universe %s: 本地快照 ∪ 当前成分 = %d 只", universe, len(deduped))
        return deduped

    # 'market' = 全市场 A股（扩池子用）。用**前缀白名单**而不是黑名单：
    # 北交所有 43x/83x/87x/920 好几段，黑名单必漏（920 就漏过一次，被当成沪市）。
    # ST/*ST 按名称剔除：±5% 涨跌停、退市风险高，回测买到面值退市股会凭空造收益。
    try:
        df = ak.stock_info_a_code_name()
        result, n_st, n_other = [], 0, 0
        for _, row in df.iterrows():
            code = str(row["code"]).zfill(6)
            name = str(row.get("name", ""))
            if ("ST" in name.upper() or "退" in name) and not include_st:
                n_st += 1
                continue
            if code.startswith(("600", "601", "603", "605", "688")):
                result.append((code, "sh"))          # 沪主板 + 科创
            elif code.startswith(("000", "001", "002", "003", "300", "301")):
                result.append((code, "sz"))          # 深主板/中小 + 创业
            else:
                n_other += 1                          # 北交所 / B股 / 其它
        logger.info("全市场 A股: %d 只（%s ST/退市 %d、剔除北交所及B股 %d）",
                    len(result), "保留" if include_st else "剔除", n_st, n_other)
        return result
    except Exception as exc:
        logger.warning("Could not fetch stock list: %s", exc)
        return [("600519", "sh"), ("000001", "sz"), ("300750", "sz")]


# --------------------------------------------------------------------------- #
# Fetch data from akshare
# --------------------------------------------------------------------------- #
def fetch_one(code: str, market: str, start_date: str, end_date: str) -> pd.DataFrame | None:
    """Fetch daily OHLCV for one stock from akshare (sina source, qfq).

    Returns DataFrame with columns: date, symbol, open, high, low, close, volume, factor
    or None on failure.
    """
    import akshare as ak

    try:
        df = ak.stock_zh_a_daily(
            symbol=f"{market}{code}",
            start_date=start_date.replace("-", ""),
            end_date=end_date.replace("-", ""),
            adjust="qfq",
        )
        if df is None or df.empty:
            return None

        # Normalize columns
        out = pd.DataFrame({
            "date": pd.to_datetime(df["date"]),
            "symbol": f"{market.upper()}{code}",
            "open": pd.to_numeric(df["open"], errors="coerce"),
            "high": pd.to_numeric(df["high"], errors="coerce"),
            "low": pd.to_numeric(df["low"], errors="coerce"),
            "close": pd.to_numeric(df["close"], errors="coerce"),
            "volume": pd.to_numeric(df["volume"], errors="coerce"),
            "factor": 1.0,  # qfq already adjusted; factor=1 for consistency
        })
        out = out.dropna(subset=["close"]).drop_duplicates("date").sort_values("date")
        return out.reset_index(drop=True)
    except Exception:
        return None


def fetch_index(symbol: str, start_date: str, end_date: str) -> pd.DataFrame | None:
    """Daily bars for a benchmark index (different akshare endpoint than stocks).

    qlib 的回测要拿 benchmark 算超额收益；指数缺了就只能裸看绝对收益。
    """
    import akshare as ak

    try:
        df = ak.stock_zh_index_daily(symbol=symbol)
        if df is None or df.empty:
            return None
        df = df.copy()
        df["date"] = pd.to_datetime(df["date"])
        df = df[(df["date"] >= start_date) & (df["date"] <= end_date)]
        if df.empty:
            return None
        return pd.DataFrame({
            "date": df["date"],
            "symbol": symbol.upper(),
            "open": pd.to_numeric(df["open"], errors="coerce"),
            "high": pd.to_numeric(df["high"], errors="coerce"),
            "low": pd.to_numeric(df["low"], errors="coerce"),
            "close": pd.to_numeric(df["close"], errors="coerce"),
            "volume": pd.to_numeric(df["volume"], errors="coerce"),
            "factor": 1.0,
        }).dropna(subset=["close"]).sort_values("date").reset_index(drop=True)
    except Exception as exc:
        logger.warning("指数 %s 拉取失败: %s", symbol, exc)
        return None


def _warmup_mini_racer(stocks: list[tuple[str, str]], start_date: str,
                       end_date: str) -> None:
    """先单线程跑一只，把 py_mini_racer 的 V8 引擎初始化掉。

    akshare 的新浪日线接口要用 `py_mini_racer` 跑一段 JS 解密，**它不是线程安全的**：
    多个线程同时首次初始化 V8 池会直接把进程打死（不是抛异常，是 FATAL）：

        [FATAL:partition_address_space.cc(243)]
        Check failed: !IsConfigurablePoolInitialized().

    低并发时往往侥幸不撞（6 worker 跑过 30 只没事），并发一高必崩 —— 属于
    「跑一半突然整个进程没了，日志里连异常都没有」的类型。初始化过一次之后
    并发调用是安全的，所以只要保证第一次是单线程的。
    """
    for code, market in stocks[:3]:
        try:
            if fetch_one(code, market, start_date, end_date) is not None:
                return
        except Exception:
            continue


def fetch_all(
    stocks: list[tuple[str, str]],
    start_date: str,
    end_date: str,
    max_workers: int = 8,
    csv_dir: Path | None = None,
    resume: bool = False,
) -> dict[str, pd.DataFrame]:
    """并行抓取。传 `csv_dir` 时**边抓边落盘**并返回空字典。

    全市场 5000 只 × 8 年攒在内存里要几百 MB，而且一旦限流中断全部白费。
    落盘 + `resume` 让中断可以接着跑（已有 CSV 的直接跳过）。
    """
    if csv_dir is not None:
        csv_dir.mkdir(parents=True, exist_ok=True)
    if resume and csv_dir is not None:
        have = {p.stem.lower() for p in csv_dir.glob("*.csv")}
        before = len(stocks)
        stocks = [(c, m) for c, m in stocks if f"{m}{c}".lower() not in have]
        logger.info("断点续传: 已有 %d 只，本次需抓 %d 只（原 %d）",
                    len(have), len(stocks), before)
        if not stocks:
            return {}

    _warmup_mini_racer(stocks, start_date, end_date)

    results: dict[str, pd.DataFrame] = {}
    errors: list[str] = []

    def _work(code: str, market: str):
        df = fetch_one(code, market, start_date, end_date)
        if df is not None and not df.empty and csv_dir is not None:
            df.to_csv(csv_dir / f"{market}{code}.csv", index=False)
            return True          # 已落盘，不占内存
        return df

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = {executor.submit(_work, code, market): f"{market.upper()}{code}"
                   for code, market in stocks}
        with tqdm(total=len(futures), desc="Fetching", unit="stock") as pbar:
            for future in as_completed(futures):
                sym = futures[future]
                try:
                    out = future.result()
                    if out is True:
                        pass                       # 落盘成功
                    elif out is not None and not out.empty:
                        results[sym] = out
                    else:
                        errors.append(sym)
                except Exception:
                    errors.append(sym)
                pbar.update(1)
                pbar.set_postfix(ok=pbar.n - len(errors), fail=len(errors))

    if errors:
        logger.warning("%d stocks failed: %s%s", len(errors), errors[:10],
                       '...' if len(errors) > 10 else '')
    return results


# --------------------------------------------------------------------------- #
# Export to CSV
# --------------------------------------------------------------------------- #
def export_csv(data: dict[str, pd.DataFrame], csv_dir: Path) -> list[Path]:
    """Save each stock's DataFrame to a CSV file. Returns list of file paths."""
    csv_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    for symbol, df in tqdm(data.items(), desc="Exporting CSV", unit="file"):
        # Filename: lowercase symbol without prefix (dump_bin convention)
        # e.g. SH600519 -> sh600519.csv
        fname = f"{symbol.lower()}.csv"
        path = csv_dir / fname
        df.to_csv(path, index=False)
        paths.append(path)
    return paths


# --------------------------------------------------------------------------- #
# Dump to qlib binary format
# --------------------------------------------------------------------------- #
def guard_partial_full_dump(csv_dir: Path, qlib_dir: Path, force: bool = False) -> None:
    """Refuse a `full` dump that would orphan instruments already in `qlib_dir`.

    `DumpDataAll` rewrites the calendar from `csv_dir` alone. Any instrument that
    exists in `qlib_dir` but not in `csv_dir` keeps its old `.bin`, which is then
    indexed against the new calendar — every price lands on the wrong date and
    nothing raises. This guard is the whole reason `check_qlib_data.py` exists.
    """
    feat = qlib_dir / "features"
    if not feat.exists():
        return
    existing = {p.name.lower() for p in feat.iterdir() if p.is_dir()}
    incoming = {p.stem.lower() for p in csv_dir.glob("*.csv")}
    orphans = existing - incoming
    if not orphans:
        return
    msg = (
        f"拒绝执行 full dump：{qlib_dir} 里有 {len(orphans)} 只股票不在 CSV 目录中"
        f"（例如 {sorted(orphans)[:5]}）。\n"
        f"DumpDataAll 会按 {len(incoming)} 个 CSV 重写日历，这 {len(orphans)} 只的 .bin "
        f"会被按新日历错位读取且不报错。\n"
        f"正确做法：--qlib-dir 指一个干净的新目录，或让 CSV 覆盖完整 universe，"
        f"或改用 --mode update。确认要覆盖请加 --force-partial-dump。"
    )
    if force:
        logger.warning("!!! 已用 --force-partial-dump 跳过保护 !!!\n%s", msg)
        return
    raise SystemExit(msg)


def dump_to_qlib(csv_dir: Path, qlib_dir: Path, mode: str = "full", max_workers: int = 8,
                 force_partial: bool = False) -> None:
    """Convert CSV files to qlib binary format using dump_bin.py.

    mode: 'full' (DumpDataAll) or 'update' (DumpDataUpdate)
    """
    from dump_bin import DumpDataAll, DumpDataUpdate

    if mode == "full":
        guard_partial_full_dump(csv_dir, qlib_dir, force=force_partial)

    include_fields = "open,high,low,close,volume,factor"

    if mode == "full":
        logger.info("Full rebuild: %s -> %s", csv_dir, qlib_dir)
        dumper = DumpDataAll(
            data_path=str(csv_dir),
            qlib_dir=str(qlib_dir),
            freq="day",
            max_workers=max_workers,
            include_fields=include_fields,
            date_field_name="date",
            symbol_field_name="symbol",
            file_suffix=".csv",
        )
    else:
        logger.info("Incremental update: %s -> %s", csv_dir, qlib_dir)
        dumper = DumpDataUpdate(
            data_path=str(csv_dir),
            qlib_dir=str(qlib_dir),
            freq="day",
            max_workers=max_workers,
            include_fields=include_fields,
            date_field_name="date",
            symbol_field_name="symbol",
            file_suffix=".csv",
        )

    dumper.dump()
    logger.info("qlib binary data updated.")


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def main():
    parser = argparse.ArgumentParser(description="Refresh qlib CN data from akshare")
    parser.add_argument(
        "--symbols", type=str, default=None,
        help="Comma-separated stock codes (e.g. 600519,000001). Overrides --universe.",
    )
    parser.add_argument(
        "--universe", type=str, default="csi300",
        choices=["watchlist", "csi300", "csi500", "all", "market"],
        help="Stock universe to refresh (default: csi300).",
    )
    parser.add_argument(
        "--mode", type=str, default="full",
        choices=["full", "update"],
        help="full=rebuild from scratch, update=incremental append (default: full).",
    )
    parser.add_argument(
        "--start", type=str, default="2020-01-01",
        help="Start date (default: 2020-01-01). For full mode, use 2018-01-01 for more history.",
    )
    parser.add_argument(
        "--end", type=str, default=None,
        help="End date (default: today).",
    )
    parser.add_argument(
        "--workers", type=int, default=8,
        help="Max parallel fetch workers (default: 8).",
    )
    parser.add_argument(
        "--csv-only", action="store_true",
        help="Only fetch and save CSV, skip dump_bin (for debugging).",
    )
    parser.add_argument(
        "--qlib-dir", type=Path, default=QLIB_CN_DATA,
        help="Target qlib data dir. For --mode full, point this at a CLEAN dir.",
    )
    parser.add_argument(
        "--csv-dir", type=Path, default=CSV_DIR,
        help="Where the intermediate CSVs go (must contain the whole universe for full).",
    )
    parser.add_argument(
        "--with-index", action="store_true",
        help="Also fetch benchmark indices (sh000300 etc) so backtests have a benchmark.",
    )
    parser.add_argument(
        "--resume", action="store_true",
        help="断点续传：跳过 CSV 目录里已存在的股票（限流中断后接着跑）",
    )
    parser.add_argument(
        "--include-st", action="store_true",
        help="保留 ST/*ST（--universe market 时生效）。因子研究数据集用它："
             "剔掉 ST 等于删掉基本面最差的一端，IC 会被高估。回测数据集别开。",
    )
    parser.add_argument(
        "--force-partial-dump", action="store_true",
        help="Bypass the guard against orphaning existing instruments. Corrupts data. Don't.",
    )
    args = parser.parse_args()

    qlib_dir: Path = args.qlib_dir.expanduser()
    csv_dir: Path = args.csv_dir.expanduser()
    end_date = args.end or datetime.now().strftime("%Y-%m-%d")

    # Determine stock list
    if args.symbols:
        stocks = []
        for code in args.symbols.split(","):
            code = code.strip()
            if code:
                market = "sh" if code.startswith("6") else "sz"
                stocks.append((code, market))
    else:
        stocks = get_stock_list(args.universe, include_st=args.include_st)

    logger.info(
        "Universe: %s | Stocks: %d | Mode: %s | Range: %s ~ %s",
        args.universe if not args.symbols else 'custom', len(stocks), args.mode, args.start, end_date,
    )
    logger.info("qlib data dir: %s", qlib_dir)
    logger.info("CSV temp dir:  %s", csv_dir)

    if not stocks:
        logger.error("No stocks to fetch. Check --universe or --symbols.")
        sys.exit(1)

    # Step 1: Fetch data from akshare
    logger.info("Step 1: Fetching data from akshare (sina source)")
    t0 = time.time()
    data = fetch_all(stocks, args.start, end_date, max_workers=args.workers,
                     csv_dir=csv_dir, resume=args.resume)
    logger.info("Fetched %d/%d stocks in %.1fs", len(data), len(stocks), time.time()-t0)

    if args.with_index:
        for sym, name in BENCHMARK_INDICES.items():
            idx = fetch_index(sym, args.start, end_date)
            if idx is not None:
                data[sym.upper()] = idx
                logger.info("基准指数 %s (%s): %d 根", sym, name, len(idx))



    # Step 2: 指数等仍在内存里的部分补落盘（个股已在 fetch_all 里边抓边写）
    if data:
        export_csv(data, csv_dir)
    n_csv = len(list(csv_dir.glob("*.csv")))
    logger.info("CSV 目录共 %d 个文件: %s", n_csv, csv_dir)
    if n_csv == 0:
        logger.error("没有任何 CSV，终止。")
        sys.exit(1)

    if args.csv_only:
        logger.info("--csv-only: skipping dump_bin. CSV files are ready for manual inspection.")
        return

    # Step 3: Dump to qlib binary format
    logger.info("Step 3: Converting to qlib binary format")
    dump_to_qlib(csv_dir, qlib_dir, mode=args.mode, max_workers=args.workers,
                 force_partial=args.force_partial_dump)

    # Step 4: integrity check — a dump that silently misaligns dates must not pass
    logger.info("Step 4: Integrity check")
    from quant_orchestrator.scripts.check_qlib_data import check, print_report

    rep = check(qlib_dir)
    print_report(rep)
    if rep.get("errors"):
        logger.error("数据自检未通过，不要拿这份数据训模型/回测。")
        sys.exit(1)

    logger.info("DONE. Total time: %.1fs", time.time() - t0)


if __name__ == "__main__":
    main()
