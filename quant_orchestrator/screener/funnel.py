"""候选漏斗：全市场命中 → 能买的、值得深挖的十来只.

`scan.py` 只管"形态像不像"，一轮下来几十到上百条命中，里面混着大量买不进去的票。
这一层做三件事，然后把结果交给多智能体辩论：

    scan 命中 → ① 流动性闸门 → ② 共振度排序 → ③ top-N → pipeline.analyze()

⚠️ **为什么不用 `research/universe.tradable()`**

那个函数是为 qlib 回测写的，它的股票池来自 qlib 二进制库
（`~/.qlib/qlib_data/cn_data`，656/736 只），而 screener 读的是
`data/qlib_csv_market/`（5003 只）—— 是两个**不同的**数据集。
拿前者去过滤后者，八成以上的候选会被静默丢掉，而且正好踩中 HANDBOOK 四点五 E
记的那条"两个股票池不能混用"。

所以流动性在这里**用 screener 自己那份 CSV 现算**：同一份数据进、同一份数据出。
只有分档规则从 `universe` 复用（`slippage_map` 是纯函数，不碰 qlib）。
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from ..log import get_logger
from ..research.universe import slippage_map
from . import adapter, scan

logger = get_logger(__name__)

# 20 日均成交额低于这个数的票，几万块的单子就能把价格打出去，深挖了也没法执行。
# 绝对值而不是分位数：这里的目的是"我这点钱能不能进出"，是个绝对问题。
MIN_TURNOVER = 3e7          # 3000 万/日
LIQUIDITY_WINDOW = 20


def market_stats(codes: list[str], as_of: str | None = None,
                 window: int = LIQUIDITY_WINDOW,
                 csv_dir: Path | None = None) -> pd.DataFrame:
    """各票截至 `as_of` 的 `window` 日均成交额和最新收盘价，index=代码。

    读的是 screener 同一份 CSV，所以不存在股票池错配。

    收盘价从这里取、而不是从 signal dict 里取：16 个策略报价的字段和口径都不统一
    （有的 'close' 有的 'price'，有的报形态日而非最新日），同一只票被多个策略选中时
    "取哪个"就成了掷骰子。行情表里的最新收盘价没有这个歧义。
    """
    rows = {}
    for code in codes:
        df = adapter.load_bars(code, as_of=as_of, csv_dir=csv_dir)
        if df is None:
            continue
        recent = df.head(window)          # df 是降序的，最近 window 根就是前 window 行
        rows[code] = {
            "turnover": float((recent["close"] * recent["volume"]).mean()),
            "close": float(df.iloc[0]["close"]),
        }
    return pd.DataFrame.from_dict(rows, orient="index",
                                  columns=["turnover", "close"]).astype("float64")


def rank(hits: list[scan.ScanHit], as_of: str | None = None,
         min_strategies: int = 1, min_turnover: float = MIN_TURNOVER,
         csv_dir: Path | None = None) -> pd.DataFrame:
    """命中 → 排好序的候选表（一只票一行）。

    排序键：共振策略数 desc → 成交额 desc。
    共振度是"多少个互相独立的形态同时说买"，比任何单一策略的强弱分都可信。
    """
    df = scan.to_frame(hits)
    if df.empty:
        return df

    # 一只票可能被多个策略选中，合并成一行，策略名拼起来
    per_code = (df.groupby("code")
                  .agg(name=("name", "first"),
                       date=("date", "max"),
                       n_strategies=("n_strategies", "first"),
                       strategies=("display", lambda s: "+".join(sorted(set(s)))),
                       reasons=("reasons", lambda s: " | ".join(s)))
                  .reset_index())

    per_code = per_code[per_code["n_strategies"] >= min_strategies]
    if per_code.empty:
        logger.info("没有票达到 %d 个策略共振", min_strategies)
        return per_code

    stats = market_stats(per_code["code"].tolist(), as_of=as_of, csv_dir=csv_dir)
    per_code["turnover"] = per_code["code"].map(stats["turnover"])
    per_code["close"] = per_code["code"].map(stats["close"])

    before = len(per_code)
    per_code = per_code[per_code["turnover"].fillna(0) >= min_turnover]
    logger.info("流动性闸门: %d → %d 只（剔除 20 日均额 < %.0f 万）",
                before, len(per_code), min_turnover / 1e4)
    if per_code.empty:
        return per_code

    # 滑点分档只是给人看的参考值，让"这只票进出要付多少"摆在候选表上。
    # 注意它是**候选池内部**的横截面分位，不是全市场分位 —— 池子小的时候
    # "最活跃的一档"可能其实并不活跃。真正的硬闸门是上面的 min_turnover。
    slips = slippage_map(per_code.set_index("code")["turnover"])
    per_code["slippage"] = per_code["code"].map(slips)

    return per_code.sort_values(["n_strategies", "turnover"], ascending=False) \
                   .reset_index(drop=True)


def run(top_n: int = 10, as_of: str | None = None,
        strategies: list[str] | None = None,
        min_strategies: int = 1,
        min_turnover: float = MIN_TURNOVER,
        workers: int | None = None,
        with_score: bool = False,
        progress=None,
        csv_dir: Path | None = None) -> pd.DataFrame:
    """跑一次完整漏斗，返回 top-N 候选表。

    `with_score=True` 再补一层五维评分。评分要打外网（资金流/财务/新闻），
    所以**先截 top-N 再打分** —— 给 100 只候选逐个打分只会被限流。
    """
    hits = scan.scan(strategies=strategies, as_of=as_of, workers=workers,
                     progress=progress, csv_dir=csv_dir)
    ranked = rank(hits, as_of=as_of, min_strategies=min_strategies,
                  min_turnover=min_turnover, csv_dir=csv_dir).head(top_n)

    if with_score and not ranked.empty:
        from . import score
        ranked = score.score_candidates(ranked)
    return ranked


def with_timing(candidates: pd.DataFrame, as_of: str | None = None,
                csv_dir: Path | None = None) -> pd.DataFrame:
    """给候选表补上择时判断。

    形态说"这只值得看"，择时说"现在这个价位是不是买点" —— 两者经常打架，
    而打架本身就是信息：形态刚突破 + RSI 已超买，说明追进去是接盘。
    所以这里不合并成一个分，两列并排放着让人看。
    """
    if candidates.empty:
        return candidates

    from . import timing

    rows = []
    for code in candidates["code"]:
        sigs = timing.evaluate_symbol(code, as_of=as_of, csv_dir=csv_dir)
        direction, reason = timing.combine(sigs)
        rows.append({"code": code, "timing": direction, "timing_reason": reason})
    return candidates.merge(pd.DataFrame(rows), on="code", how="left")


def to_analysis_symbols(candidates: pd.DataFrame) -> list[str]:
    """候选表 → `pipeline.analyze()` 吃的裸代码（`sh600519` → `600519`）。"""
    if candidates.empty:
        return []
    return [c[2:] if c[:2] in ("sh", "sz", "bj") else c
            for c in candidates["code"].tolist()]


def analyze_candidates(symbols: list[str], trade_date: str | None = None,
                       max_runs: int = 3, **analyze_kwargs) -> list[dict]:
    """对候选逐只跑多智能体辩论。

    ⚠️ 每只都是一次完整的多空辩论，**要烧 DeepSeek token**，一只 1~3 分钟。
    所以 `max_runs` 默认只有 3，且是硬上限 —— 想跑更多必须显式抬高，
    不会因为筛出来 50 只就默默跑 50 次。
    """
    from ..pipeline import analyze

    todo = symbols[:max_runs]
    if len(symbols) > max_runs:
        logger.warning("候选 %d 只，按 max_runs=%d 只分析前 %d 只：%s",
                       len(symbols), max_runs, len(todo), ", ".join(todo))

    packets = []
    for i, sym in enumerate(todo, 1):
        logger.info("[%d/%d] 深度分析 %s ...", i, len(todo), sym)
        try:
            packets.append(analyze(sym, trade_date, **analyze_kwargs))
        except Exception as exc:
            logger.error("%s 分析失败: %s", sym, exc)
            packets.append({"symbol": sym, "error": str(exc)})
    return packets


def main() -> None:
    import argparse

    ap = argparse.ArgumentParser(description="全市场选股 → 候选漏斗")
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--as-of", help="扫描日期 YYYY-MM-DD")
    ap.add_argument("--strategies", help="逗号分隔的策略类名，默认全部")
    ap.add_argument("--min-strategies", type=int, default=1, help="最少几个策略共振")
    ap.add_argument("--min-turnover", type=float, default=MIN_TURNOVER,
                    help="20日均成交额下限（元）")
    ap.add_argument("--workers", type=int)
    ap.add_argument("--score", action="store_true",
                    help="补一层五维评分（要打外网取资金流/财务/新闻）")
    ap.add_argument("--timing", action="store_true",
                    help="补一列择时判断（本地算，免费）")
    ap.add_argument("--analyze", type=int, default=0,
                    help="对前 N 只跑多智能体辩论（烧 DeepSeek token，默认不跑）")
    args = ap.parse_args()

    cands = run(top_n=args.top, as_of=args.as_of,
                strategies=args.strategies.split(",") if args.strategies else None,
                min_strategies=args.min_strategies,
                min_turnover=args.min_turnover, workers=args.workers,
                with_score=args.score)

    if cands.empty:
        print("没有候选通过漏斗。")
        return

    cols = ["code", "name", "strategies", "n_strategies", "close", "turnover", "slippage"]
    if args.score:
        cols += ["score", "level", "coverage"]
    if args.timing:
        cands = with_timing(cands, as_of=args.as_of)
        cols += ["timing", "timing_reason"]

    show = cands[cols].copy()
    show["turnover"] = (show["turnover"] / 1e8).round(2)
    show = show.rename(columns={"turnover": "20日均额(亿)"})
    print(f"\n候选 Top {len(show)}:")
    print(show.to_string(index=False))

    if args.score:
        low = cands[cands["coverage"] < 0.6]
        if not low.empty:
            print(f"\n⚠️ {len(low)} 只的评分覆盖率 < 0.6（数据源缺太多），"
                  f"不建议按 score 排序: {', '.join(low['code'])}")

    if args.analyze:
        syms = to_analysis_symbols(cands)
        packets = analyze_candidates(syms, trade_date=args.as_of, max_runs=args.analyze)
        for p in packets:
            if "error" in p:
                print(f"\n{p['symbol']}: 分析失败 —— {p['error']}")
            else:
                print(f"\n{p['symbol']}: {p['decision']}  →  {p['report_path']}")


if __name__ == "__main__":
    main()
