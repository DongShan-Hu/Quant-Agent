"""Refresh qlib CN daily data from akshare (sina source).

The public qlib dataset is a static snapshot (ends ~2020-09). This script
fetches current A-share daily OHLCV from akshare, exports to CSV, and
converts to qlib binary format using qlib_repo/scripts/dump_bin.py.

Two modes:
    full     — rebuild everything from scratch (slow, ~1-2h for all stocks)
    update   — append new data to existing qlib data (faster, incremental)

Usage:
    # Refresh watchlist only (fast, ~2 min)
    py -3.12 -m quant_orchestrator.scripts.refresh_qlib_data --symbols 600519,000001,300750

    # Refresh CSI300 universe (~15 min)
    py -3.12 -m quant_orchestrator.scripts.refresh_qlib_data --universe csi300

    # Full rebuild of all A-shares (~1-2h)
    py -3.12 -m quant_orchestrator.scripts.refresh_qlib_data --universe all --mode full

    # Incremental update (append new days since last refresh)
    py -3.12 -m quant_orchestrator.scripts.refresh_qlib_data --universe all --mode update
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
def get_stock_list(universe: str = "csi300") -> list[tuple[str, str]]:
    """Return list of (code, market) tuples for the given universe.

    universe: 'csi300' | 'csi500' | 'all' | 'watchlist'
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

    # Read from existing qlib instruments file (fast, no network)
    inst_file = QLIB_CN_DATA / "instruments" / f"{universe}.txt"
    if inst_file.exists():
        result = []
        for line in inst_file.read_text().strip().splitlines():
            parts = line.split("\t")
            sym = parts[0]  # e.g. SH600519
            code = sym[2:]  # 600519
            market = sym[:2].lower()  # sh
            result.append((code, market))
        return result

    # Fallback: try akshare
    try:
        df = ak.stock_info_a_code_name()
        result = []
        for _, row in df.iterrows():
            code = str(row["code"]).zfill(6)
            market = "sh" if code.startswith("6") else "sz"
            result.append((code, market))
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


def fetch_all(
    stocks: list[tuple[str, str]],
    start_date: str,
    end_date: str,
    max_workers: int = 8,
) -> dict[str, pd.DataFrame]:
    """Fetch data for multiple stocks in parallel. Returns {symbol: DataFrame}."""
    results = {}
    errors = []

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = {
            executor.submit(fetch_one, code, market, start_date, end_date): f"{market.upper()}{code}"
            for code, market in stocks
        }
        with tqdm(total=len(futures), desc="Fetching", unit="stock") as pbar:
            for future in as_completed(futures):
                sym = futures[future]
                try:
                    df = future.result()
                    if df is not None and not df.empty:
                        results[sym] = df
                    else:
                        errors.append(sym)
                except Exception:
                    errors.append(sym)
                pbar.update(1)
                pbar.set_postfix(ok=len(results), fail=len(errors))

    if errors:
        logger.warning("%d stocks failed: %s%s", len(errors), errors[:10], '...' if len(errors) > 10 else '')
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
def dump_to_qlib(csv_dir: Path, qlib_dir: Path, mode: str = "full", max_workers: int = 8) -> None:
    """Convert CSV files to qlib binary format using dump_bin.py.

    mode: 'full' (DumpDataAll) or 'update' (DumpDataUpdate)
    """
    from dump_bin import DumpDataAll, DumpDataUpdate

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
        choices=["watchlist", "csi300", "csi500", "all"],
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
    args = parser.parse_args()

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
        stocks = get_stock_list(args.universe)

    logger.info(
        "Universe: %s | Stocks: %d | Mode: %s | Range: %s ~ %s",
        args.universe if not args.symbols else 'custom', len(stocks), args.mode, args.start, end_date,
    )
    logger.info("qlib data dir: %s", QLIB_CN_DATA)
    logger.info("CSV temp dir:  %s", CSV_DIR)

    if not stocks:
        logger.error("No stocks to fetch. Check --universe or --symbols.")
        sys.exit(1)

    # Step 1: Fetch data from akshare
    logger.info("Step 1: Fetching data from akshare (sina source)")
    t0 = time.time()
    data = fetch_all(stocks, args.start, end_date, max_workers=args.workers)
    logger.info("Fetched %d/%d stocks in %.1fs", len(data), len(stocks), time.time()-t0)

    if not data:
        logger.error("No data fetched. Check network / akshare version.")
        sys.exit(1)

    # Step 2: Export to CSV
    logger.info("Step 2: Exporting to CSV")
    csv_paths = export_csv(data, CSV_DIR)
    logger.info("%d CSV files saved to %s", len(csv_paths), CSV_DIR)

    if args.csv_only:
        logger.info("--csv-only: skipping dump_bin. CSV files are ready for manual inspection.")
        return

    # Step 3: Dump to qlib binary format
    logger.info("Step 3: Converting to qlib binary format")
    dump_to_qlib(CSV_DIR, QLIB_CN_DATA, mode=args.mode, max_workers=args.workers)

    # Verify
    logger.info("Verification:")
    cal_file = QLIB_CN_DATA / "calendars" / "day.txt"
    if cal_file.exists():
        lines = cal_file.read_text().strip().splitlines()
        logger.info("Calendar: %s ~ %s (%d trading days)", lines[0], lines[-1], len(lines))
    inst_file = QLIB_CN_DATA / "instruments" / "all.txt"
    if inst_file.exists():
        logger.info("Instruments: %d stocks", len(inst_file.read_text().strip().splitlines()))

    logger.info("DONE. Total time: %.1fs", time.time()-t0)


if __name__ == "__main__":
    main()
