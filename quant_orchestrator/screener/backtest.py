"""选股策略回测 —— 每个策略到底能不能赚钱.

界面上摆着 16 个策略名字、却不告诉你哪个有效，等于没得选。这个模块补上
总收益率 / 胜率 / 盈亏比 / 最大回撤 / 夏普 + 净值曲线。

## 分成两阶段，是刻意的

    ① 信号面板（贵，约 1.5 小时，落盘缓存）
       5000 只 × N 个调仓日 × 16 个策略 → (date, code, strategy)
    ② 组合模拟（便宜，几秒）
       面板 + 一组规则 → 净值曲线 + 指标

因为**回测结论对假设极其敏感**：持有期、止损、最大持仓数、成本，改任何一条
数字都会变一大截。分开之后，换假设只要重跑第二阶段，几秒钟就能看到
"这个结论有多脆" —— 而不是等一个半小时再得到另一个同样可疑的数字。
所有假设都在 `BacktestConfig` 里显式列着，报告里也会原样打印。

## 无未来函数的执行口径

    D 日收盘后算信号（只用 ≤D 的数据）
      → D+1 开盘买入（和 PaperEngine 一个口径）
      → 持有 N 个交易日 / 触发止损止盈 → 当日开盘卖出

A股约束照做：T+1、涨跌停不能成交、100 股一手；成本走 `paper/fees.py`
（佣金 0.025% + 印花税 0.05% 卖出 + 滑点 0.1% 单边），和模拟盘同一套费率。

## 一定要看基准

单看"总收益率 45%"没有意义 —— 得知道同期指数涨了多少。所以指标里
永远带 `benchmark_return` 和 `excess_return`；牛市里跑输指数的策略，
收益率再好看也是负 alpha。
"""

from __future__ import annotations

import argparse
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from ..log import get_logger
from ..paper import fees
from . import adapter, registry

logger = get_logger(__name__)

PANEL_DIR = adapter.PROJECT_ROOT / "data" / "screener" / "panels"

# 策略最长的 lookback 是 250 天（底部趋势拐点）。窗口给到 260 才能保证
# 回测里每个策略看到的历史和实盘扫描时一样长 —— 截短了不会报错，
# 只会让信号悄悄变得跟线上对不上。
LOOKBACK = 260
MIN_BARS = 40


# --------------------------------------------------------------------------- #
# ① 信号面板
# --------------------------------------------------------------------------- #
def rebalance_dates(start: str, end: str, freq: str = "W-FRI") -> list[str]:
    """调仓日。默认每周五 —— 这些是波段形态，日频调仓对它们没有意义，
    只会把成本乘以 5。"""
    cal = sorted(adapter.trading_days())
    if not cal:
        raise RuntimeError("读不到交易日历，先跑 refresh_qlib_data")

    wanted = pd.bdate_range(start=start, end=end, freq=freq).strftime("%Y-%m-%d")
    cal_set = set(cal)
    out = []
    for d in wanted:
        # 调仓日撞上休市就往前找最近的交易日
        if d in cal_set:
            out.append(d)
            continue
        earlier = [c for c in cal if c <= d]
        if earlier:
            out.append(earlier[-1])
    return sorted(set(out))


def _panel_worker(job) -> list[tuple[str, str, str]]:
    codes, strategy_names, dates, csv_dir = job
    strategies = registry.build(strategy_names)
    dts = [pd.Timestamp(d) for d in dates]
    path = Path(csv_dir) if csv_dir else None

    rows: list[tuple[str, str, str]] = []
    for code in codes:
        bars = adapter.load_bars(code, csv_dir=path)   # 读一次，跨全部日期复用
        if bars is None:
            continue
        for d, dt in zip(dates, dts):
            window = bars[bars["date"] <= dt].head(LOOKBACK)
            if len(window) < MIN_BARS:
                continue
            for strat in strategies:
                try:
                    if strat.execute_selection(window.copy(), code, "", d):
                        rows.append((d, code, getattr(strat, "qo_key", type(strat).__name__)))
                except Exception:
                    continue
    return rows


def build_panel(dates: list[str], strategies: list[str] | None = None,
                symbols: list[str] | None = None, workers: int | None = None,
                progress=None, csv_dir: Path | None = None) -> pd.DataFrame:
    """(date, code, strategy) 三元组面板。一趟同时算出全部策略的信号。

    ⚠️ **调用方脚本必须有 `if __name__ == "__main__":` 保护。**
    Windows 用 spawn 起子进程，会把调用方的 `__main__` 整个重新 import 一遍；
    没有这层保护，子进程会再次执行 build_panel → 递归自我复制 →
    `BrokenProcessPool`，而报错信息完全不会提到真正的原因。
    `scan.scan()` 同理。
    """
    import os

    d = csv_dir or adapter.market_csv_dir()
    codes = symbols or adapter.list_symbols(d)
    names = strategies or registry.available()
    n_workers = workers if workers is not None else max(1, (os.cpu_count() or 4) - 1)

    total_evals = len(codes) * len(dates) * len(names)
    logger.info("信号面板: %d 只 × %d 个调仓日 × %d 个策略 = %.1fM 次评估，%d 进程",
                len(codes), len(dates), len(names), total_evals / 1e6, n_workers)
    t0 = time.time()

    size = max(20, len(codes) // max(1, n_workers * 4))
    chunks = [codes[i:i + size] for i in range(0, len(codes), size)]
    jobs = [(c, names, dates, str(d)) for c in chunks]

    rows, done = [], 0
    if n_workers <= 1:
        for job in jobs:
            rows.extend(_panel_worker(job))
            done += len(job[0])
            if progress:
                progress(done, len(codes), len(rows))
    else:
        with ProcessPoolExecutor(max_workers=n_workers) as pool:
            futs = {pool.submit(_panel_worker, j): len(j[0]) for j in jobs}
            for fut in as_completed(futs):
                rows.extend(fut.result())
                done += futs[fut]
                if progress:
                    progress(done, len(codes), len(rows))

    panel = pd.DataFrame(rows, columns=["date", "code", "strategy"])
    logger.info("面板完成: %d 条信号，耗时 %.1f 分钟", len(panel), (time.time() - t0) / 60)
    return panel


def panel_path(tag: str) -> Path:
    return PANEL_DIR / f"panel_{tag}.parquet"


def save_panel(panel: pd.DataFrame, tag: str) -> Path:
    PANEL_DIR.mkdir(parents=True, exist_ok=True)
    p = panel_path(tag)
    try:
        panel.to_parquet(p, index=False)
    except Exception:                      # pyarrow 没装就退回 csv
        p = p.with_suffix(".csv")
        panel.to_csv(p, index=False, encoding="utf-8")
    return p


def load_panel(tag: str) -> pd.DataFrame | None:
    for p in (panel_path(tag), panel_path(tag).with_suffix(".csv")):
        if p.exists():
            return pd.read_parquet(p) if p.suffix == ".parquet" else pd.read_csv(p)
    return None


# --------------------------------------------------------------------------- #
# ② 组合模拟
# --------------------------------------------------------------------------- #
@dataclass
class BacktestConfig:
    """回测假设。**每一条都会显著改变结果**，所以全部显式列在这里并打进报告。"""

    initial_capital: float = 1_000_000.0
    max_positions: int = 10          # 最多同时持有几只
    hold_days: int = 10              # 持有几个交易日后无条件卖出
    stop_loss: float = -0.08         # 跌破这个比例止损
    take_profit: float = 0.20        # 涨到这个比例止盈
    min_turnover: float = 3e7        # 20 日均额下限，买不进去的不买
    limit_move: float = 0.098        # 开盘涨跌幅超过这个当作封板，不能成交


@dataclass
class Trade:
    code: str
    buy_date: str
    buy_price: float
    sell_date: str
    sell_price: float
    shares: int
    pnl: float
    ret: float
    reason: str


def _bars_for(codes: set[str], csv_dir: Path | None = None) -> dict[str, pd.DataFrame]:
    """回测要反复按日期取价，转成升序 + date 索引一次到位。"""
    out = {}
    for c in codes:
        b = adapter.load_bars(c, csv_dir=csv_dir)
        if b is None:
            continue
        out[c] = b.sort_values("date").set_index("date")
    return out


def _tradable_open(bar_prev, bar) -> float | None:
    """当日开盘能不能成交、成交价多少。封板返回 None。"""
    if bar is None or bar_prev is None:
        return None
    o, pc = float(bar["open"]), float(bar_prev["close"])
    if pc <= 0 or not np.isfinite(o) or o <= 0:
        return None
    return o


def simulate(panel: pd.DataFrame, strategy: str, cfg: BacktestConfig | None = None,
             bars: dict[str, pd.DataFrame] | None = None,
             csv_dir: Path | None = None) -> dict:
    """按面板里某个策略的信号跑组合模拟。"""
    cfg = cfg or BacktestConfig()
    sigs = panel[panel["strategy"] == strategy]
    if sigs.empty:
        return {"strategy": strategy, "error": "该策略在面板里没有任何信号"}

    codes = set(sigs["code"])
    bars = bars if bars is not None else _bars_for(codes, csv_dir)
    cal = sorted(adapter.trading_days())
    sig_dates = sorted(sigs["date"].unique())
    start, end = sig_dates[0], sig_dates[-1]
    days = [d for d in cal if start <= d <= max(end, cal[-1])]
    if len(days) < 2:
        return {"strategy": strategy, "error": "交易日不足"}

    by_date: dict[str, list[str]] = {d: g["code"].tolist()
                                     for d, g in sigs.groupby("date")}

    cash = cfg.initial_capital
    positions: dict[str, dict] = {}
    trades: list[Trade] = []
    equity: list[tuple[str, float]] = []

    def bar_of(code, day):
        df = bars.get(code)
        if df is None:
            return None
        try:
            return df.loc[pd.Timestamp(day)]
        except KeyError:
            return None

    for i, day in enumerate(days):
        prev = days[i - 1] if i else None

        # --- 1) 先卖：到期 / 止损 / 止盈，按开盘价 --------------------------- #
        for code in list(positions):
            pos = positions[code]
            bar, pbar = bar_of(code, day), bar_of(code, prev) if prev else None
            price = _tradable_open(pbar, bar)
            if price is None:
                continue
            # T+1：买入当天不能卖
            if pos["held_days"] < 1:
                continue
            ret = price / pos["buy_price"] - 1
            reason = None
            if ret <= cfg.stop_loss:
                reason = "止损"
            elif ret >= cfg.take_profit:
                reason = "止盈"
            elif pos["held_days"] >= cfg.hold_days:
                reason = "到期"
            if reason is None:
                continue
            # 跌停封板卖不掉
            if pbar is not None and price <= float(pbar["close"]) * (1 - cfg.limit_move):
                continue

            exec_price = price * (1 - fees.SLIPPAGE)
            amount = exec_price * pos["shares"]
            proceeds = amount - fees.sell_cost(amount)
            cash += proceeds
            pnl = proceeds - pos["cost"]
            trades.append(Trade(code, pos["buy_date"], pos["buy_price"], day,
                                exec_price, pos["shares"], pnl, pnl / pos["cost"], reason))
            positions.pop(code)

        # --- 2) 再买：昨日收盘的信号，今日开盘执行 -------------------------- #
        picks = by_date.get(prev, []) if prev else []
        slots = cfg.max_positions - len(positions)
        for code in picks:
            if slots <= 0:
                break
            if code in positions:
                continue
            bar, pbar = bar_of(code, day), bar_of(code, prev)
            price = _tradable_open(pbar, bar)
            if price is None or pbar is None:
                continue
            # 涨停封板买不到
            if price >= float(pbar["close"]) * (1 + cfg.limit_move):
                continue
            # 流动性：20 日均额太小的买了也出不来。
            # 闸门关掉时连历史长度一起放行 —— 否则 min_turnover=0 仍会因为
            # "不够 20 根"把上市初期的信号全砍掉，那是另一回事。
            if cfg.min_turnover > 0:
                hist = bars[code].loc[:pd.Timestamp(prev)].tail(20)
                if (len(hist) < 20
                        or float((hist["close"] * hist["volume"]).mean()) < cfg.min_turnover):
                    continue

            budget = min(cash, cfg.initial_capital / cfg.max_positions)
            exec_price = price * (1 + fees.SLIPPAGE)
            # 股数要给佣金留出空间：直接拿 budget/price 取整，算上佣金后
            # cost 会**恰好**略超 budget，于是下面的 cost>cash 把单子毙掉。
            # max_positions=1 时每次都毙，多仓位时则是系统性买不满最后一个仓。
            shares = int(budget / (exec_price * (1 + fees.COMMISSION_RATE)) / 100) * 100
            if shares <= 0:
                continue
            amount = exec_price * shares
            cost = amount + fees.buy_cost(amount)
            if cost > cash:
                continue
            cash -= cost
            positions[code] = {"shares": shares, "buy_price": exec_price,
                               "buy_date": day, "cost": cost, "held_days": 0}
            slots -= 1

        # --- 3) 结算 ------------------------------------------------------- #
        mv = 0.0
        for code, pos in positions.items():
            bar = bar_of(code, day)
            close = float(bar["close"]) if bar is not None else pos["buy_price"]
            mv += close * pos["shares"]
            pos["held_days"] += 1
        equity.append((day, cash + mv))

    return _metrics(strategy, cfg, equity, trades)


# --------------------------------------------------------------------------- #
# 指标
# --------------------------------------------------------------------------- #
def _benchmark(days: list[str]) -> float:
    """同期上证综指涨幅。没有它，"总收益 45%" 是个无意义的数字。"""
    idx = adapter.load_bars("sh000001")
    if idx is None or not days:
        return float("nan")
    s = idx.sort_values("date").set_index("date")["close"]
    try:
        a = float(s.loc[:pd.Timestamp(days[0])].iloc[-1])
        b = float(s.loc[:pd.Timestamp(days[-1])].iloc[-1])
        return b / a - 1 if a > 0 else float("nan")
    except (KeyError, IndexError):
        return float("nan")


def _metrics(strategy: str, cfg: BacktestConfig,
             equity: list[tuple[str, float]], trades: list[Trade]) -> dict:
    if not equity:
        return {"strategy": strategy, "error": "没有净值序列"}

    eq = pd.Series({d: v for d, v in equity}).astype(float)
    eq.index = pd.to_datetime(eq.index)
    eq = eq.sort_index()

    total = eq.iloc[-1] / cfg.initial_capital - 1
    years = max((eq.index[-1] - eq.index[0]).days / 365.25, 1e-9)
    annual = (1 + total) ** (1 / years) - 1 if total > -1 else -1.0

    daily = eq.pct_change().dropna()
    sharpe = (float(daily.mean()) / float(daily.std()) * np.sqrt(252)
              if len(daily) > 5 and daily.std() > 0 else float("nan"))
    drawdown = float((eq / eq.cummax() - 1).min())

    wins = [t for t in trades if t.pnl > 0]
    losses = [t for t in trades if t.pnl <= 0]
    win_rate = len(wins) / len(trades) if trades else float("nan")
    avg_win = float(np.mean([t.pnl for t in wins])) if wins else 0.0
    avg_loss = abs(float(np.mean([t.pnl for t in losses]))) if losses else 0.0
    pl_ratio = avg_win / avg_loss if avg_loss > 0 else float("inf") if wins else float("nan")

    days = [d for d, _ in equity]
    bench = _benchmark(days)

    return {
        "strategy": strategy,
        "total_return": float(total),
        "annual_return": float(annual),
        "benchmark_return": bench,
        "excess_return": float(total - bench) if np.isfinite(bench) else float("nan"),
        "win_rate": win_rate,
        "pl_ratio": pl_ratio,
        "max_drawdown": drawdown,
        "sharpe": sharpe,
        "n_trades": len(trades),
        "start": days[0], "end": days[-1],
        "equity": eq,
        "trades": trades,
        "config": asdict(cfg),
    }


RESULT_DIR = adapter.PROJECT_ROOT / "data" / "screener" / "backtests"


def save_results(table: pd.DataFrame, curves: dict[str, pd.Series],
                 cfg: BacktestConfig, tag: str) -> Path:
    """指标表 + 净值曲线 + 假设，一起落盘供界面读取。

    假设跟着结果走：一张没有 config 的回测表在事后是无法解释的 ——
    看到"年化 30%"却不知道那是持有 3 天还是 30 天、扣没扣成本。
    """
    RESULT_DIR.mkdir(parents=True, exist_ok=True)
    out = RESULT_DIR / f"{tag}.pkl"
    pd.to_pickle({"table": table, "curves": curves,
                  "config": asdict(cfg), "saved_at": pd.Timestamp.now()}, out)
    return out


def load_results(tag: str | None = None) -> dict | None:
    """读回测结果。`tag=None` 时取最新的一份。"""
    if not RESULT_DIR.is_dir():
        return None
    if tag:
        p = RESULT_DIR / f"{tag}.pkl"
        return pd.read_pickle(p) if p.exists() else None
    files = sorted(RESULT_DIR.glob("*.pkl"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not files:
        return None
    got = pd.read_pickle(files[0])
    got["tag"] = files[0].stem
    return got


def run_all(panel: pd.DataFrame, cfg: BacktestConfig | None = None,
            csv_dir: Path | None = None,
            curves: dict | None = None) -> pd.DataFrame:
    """把面板里每个策略都跑一遍，返回汇总表（按超额收益排序）。"""
    cfg = cfg or BacktestConfig()
    bars = _bars_for(set(panel["code"]), csv_dir)     # 只读一次，全策略共用
    rows = []
    for name in sorted(panel["strategy"].unique()):
        r = simulate(panel, name, cfg, bars=bars)
        if "error" in r:
            logger.warning("%s: %s", name, r["error"])
            continue
        if curves is not None:
            curves[name] = r["equity"]
        rows.append({k: v for k, v in r.items() if k not in ("equity", "trades", "config")})
    if not rows:
        return pd.DataFrame()
    return pd.DataFrame(rows).sort_values("excess_return", ascending=False).reset_index(drop=True)


def main() -> None:
    ap = argparse.ArgumentParser(description="选股策略回测")
    ap.add_argument("--start", default="2024-08-01")
    ap.add_argument("--end", default="2026-08-10")
    ap.add_argument("--freq", default="W-FRI", help="调仓频率，默认每周五")
    ap.add_argument("--tag", help="面板缓存名，默认 <start>_<end>_<freq>")
    ap.add_argument("--rebuild", action="store_true", help="强制重建信号面板（很慢）")
    ap.add_argument("--limit", type=int, help="只用前 N 只股票，调试用")
    ap.add_argument("--workers", type=int)
    ap.add_argument("--hold-days", type=int, default=10)
    ap.add_argument("--max-positions", type=int, default=10)
    ap.add_argument("--stop-loss", type=float, default=-0.08)
    ap.add_argument("--take-profit", type=float, default=0.20)
    args = ap.parse_args()

    tag = args.tag or f"{args.start}_{args.end}_{args.freq}"
    panel = None if args.rebuild else load_panel(tag)

    if panel is None:
        dates = rebalance_dates(args.start, args.end, args.freq)
        symbols = adapter.list_symbols()[:args.limit] if args.limit else None
        print(f"构建信号面板: {len(dates)} 个调仓日（{dates[0]} ~ {dates[-1]}）")
        panel = build_panel(dates, symbols=symbols, workers=args.workers,
                            progress=lambda d, t, n: print(
                                f"\r  {d}/{t} 只，{n} 条信号", end="", flush=True))
        print()
        print(f"面板已存: {save_panel(panel, tag)}")
    else:
        print(f"复用已有面板 {tag}: {len(panel)} 条信号")

    cfg = BacktestConfig(max_positions=args.max_positions, hold_days=args.hold_days,
                         stop_loss=args.stop_loss, take_profit=args.take_profit)
    print(f"\n回测假设: {asdict(cfg)}\n")

    curves: dict[str, pd.Series] = {}
    table = run_all(panel, cfg, curves=curves)
    if table.empty:
        print("没有可用结果。")
        return

    show = table.copy()
    for c in ("total_return", "annual_return", "benchmark_return",
              "excess_return", "win_rate", "max_drawdown"):
        show[c] = (show[c] * 100).round(2)
    show["pl_ratio"] = show["pl_ratio"].round(2)
    show["sharpe"] = show["sharpe"].round(2)
    print(show.rename(columns={
        "strategy": "策略", "total_return": "总收益%", "annual_return": "年化%",
        "benchmark_return": "基准%", "excess_return": "超额%", "win_rate": "胜率%",
        "pl_ratio": "盈亏比", "max_drawdown": "最大回撤%", "sharpe": "夏普",
        "n_trades": "交易数",
    }).to_string(index=False))

    saved = save_results(table, curves, cfg, tag)
    csv_out = PANEL_DIR.parent / f"backtest_{tag}.csv"
    table.to_csv(csv_out, index=False, encoding="utf-8-sig")
    print(f"\n完整结果 -> {csv_out}\n界面读取 -> {saved}")

    bench = table["benchmark_return"].dropna()
    if not bench.empty:
        beat = (table["excess_return"] > 0).sum()
        print(f"\n同期基准(上证综指) {bench.iloc[0]:+.1%}；"
              f"{beat}/{len(table)} 个策略跑赢基准。")


if __name__ == "__main__":
    main()
