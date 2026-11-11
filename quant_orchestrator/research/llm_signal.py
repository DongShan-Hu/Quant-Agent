"""AI 读财报验证 —— LLM 的「综合判断」相对纯数值因子有没有**增量 alpha**。

## 旧版的结论全部作废（三个 bug，任何一个都足以让实验无效）

1. **标签方向反了**。`Ref($close,-1)/Ref($close,-250)-1` 在 qlib 里是
   `P(t+1)/P(t+250)-1` —— 前向收益取了负号。IC 的符号整个是反的：
   LLM 真有 alpha 时，旧版会打印负 IC，你会得出完全相反的结论。
2. **窗口越界**。`LABEL_START=2025-11-01` 往后根本没有 250 个交易日的数据，
   `Ref($close,-250)` 全是 NaN，`dropna` 之后面板是空的。
3. **提示词字段不存在**。同花顺 `stock_financial_abstract_ths` 没有
   `销售毛利率`（只有 `销售净利率`），那一行永远输出「缺失」。

## 但真正致命的不是 bug，是统计功率

旧版：n=40 只票、**单一横截面**。Spearman 相关在 n=40 时标准误约
`1/√39 ≈ 0.16`，而真实有效因子的 IC 就在 0.02~0.05 量级 —— 用刻度 0.16 的尺
量 0.03 的东西，无论量出什么都是噪声。更要命的是单一时点意味着**独立观测数
是 1 而不是 40**：测的其实是「那半年哪种风格跑赢了」。

这一版：**22 个季度截面 × 全市场**，逐期算 RankIC 再做时序统计，
标准误降到 ~0.015，才有资格说「有用」或「没用」。

## 设计口径（每一条都是为了让结论站得住）

- **PIT 对齐**：信号日 = 该报告期的**法定披露截止日**（Q1→04-30、
  半年报→08-31、三季报→10-31），不是报告期末。用报告期末就是提前一个月
  知道财报。年报（12-31）截止日和 Q1 撞在 04-30，被 Q1 覆盖，故不单列。
- **同季度 YoY 口径**：A股财务摘要是**年初至今累计**，ROE/同比增速每年 Q1
  归零重算。喂 3 个**连续**季度给 LLM，它会把 Q4→Q1 的自然回落读成
  「基本面恶化」—— 那是季节性伪信号。而对照的数值因子是同期横截面比较、
  不受影响。口径不对等的比较不算数，所以取**最近 3 年的同一季度**。
- **匿名化**（默认）：提示词不含股票代码、公司名、任何绝对年份。
  DeepSeek 的训练语料覆盖回测期，给它「贵州茅台 2023Q1」等于直接泄漏答案 ——
  回测虚高、实盘归零。匿名后 LLM 的输出是纯数字的函数，这才是我们想问的问题：
  **它的金融先验能不能打过一个拟合出来的数值组合**。
  `--arm identified` 会把代码和真实报告期放回去，两臂之差就是**泄漏幅度**本身。
- **增量检验**：LLM 打分对数值因子做横截面正交化，取残差再算 IC。
  这才是「LLM 有没有超出数字之外的东西」的正确问法 —— 只比总 IC 的话，
  LLM 赢也可能只是因为它在做一个非线性因子合成（那 LightGBM 更便宜）。

## 已知局限（写在这里，免得又拿它当铁证）

- **幸存者偏差**：qlib 池子是当下还在交易的票，退市股不在里面。绝对 IC 偏高。
  但 LLM 臂和数值因子臂用**同一个池子**，两者之差仍然可信。
- **财务数据被追溯重述**：同花顺给的是当前口径，不是当年首次披露的口径。
  免费数据源无解，只能承认。

用法:
    # 1) 先拉财务数据（~730 只，可续跑，落盘后重跑免费）
    py -3.12 -m quant_orchestrator.research.llm_signal --fetch

    # 2) 看一眼提示词长什么样 + 估算调用量和费用，不花钱
    py -3.12 -m quant_orchestrator.research.llm_signal --dry-run

    # 3) 正式跑（LLM 打分带磁盘缓存，中断可续）
    py -3.12 -m quant_orchestrator.research.llm_signal --limit 300 --workers 16
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import numpy as np
import pandas as pd
import requests
from dotenv import load_dotenv

from ..log import get_logger

logger = get_logger(__name__)

load_dotenv("quant_orchestrator/.env")
load_dotenv(".env")
DEEPSEEK_KEY = os.getenv("DEEPSEEK_API_KEY")
DEEPSEEK_URL = "https://api.deepseek.com/chat/completions"
DEEPSEEK_MODEL = os.getenv("QO_LLM_SIGNAL_MODEL", "deepseek-chat")

ROOT = Path(__file__).resolve().parents[2]
CACHE_DIR = ROOT / "data" / "fundamental" / "llm_signal"
THS_DIR = CACHE_DIR / "ths"
SCORE_DIR = CACHE_DIR / "scores"
QLIB_DIR = Path(os.getenv("QLIB_CN_DATA", "C:/Users/Administrator/.qlib/qlib_data/cn_data_v2"))

# 首个信号日。qlib 数据自 2018-01-02 起，留一年历史避开次新股。
FIRST_SIGNAL_YEAR = 2019
HORIZONS = (20, 60)          # 前向持有期（交易日）

# 数值对照因子：字段名 -> (中文名, 方向)。方向 +1 = 越大越好。
NUMERIC_FACTORS = {
    "roe":         ("净资产收益率", +1),
    "profit_yoy":  ("净利润同比增速", +1),
    "deduct_yoy":  ("扣非净利同比增速", +1),
    "rev_yoy":     ("营收同比增速", +1),
    "net_margin":  ("销售净利率", +1),
    "debt_ratio":  ("资产负债率", -1),
}

# 同花顺列名 -> 我们的字段名
THS_COLUMNS = {
    "净资产收益率": "roe",
    "净利润同比增长率": "profit_yoy",
    "扣非净利润同比增长率": "deduct_yoy",
    "营业总收入同比增长率": "rev_yoy",
    "销售净利率": "net_margin",
    "资产负债率": "debt_ratio",
    "基本每股收益": "eps",
    "每股净资产": "bps",
    "每股经营现金流": "ocf_ps",
}

QUARTER_LABEL = {3: "一季报（年初至3月31日累计）",
                 6: "半年报（年初至6月30日累计）",
                 9: "三季报（年初至9月30日累计）"}


# --------------------------------------------------------------------------- #
# PIT：报告期 -> 法定披露截止日
# --------------------------------------------------------------------------- #
def disclosure_deadline(period: pd.Timestamp) -> pd.Timestamp:
    """报告期末 -> 该期财报的**法定披露截止日**（信号最早可用的日子）。

    用报告期末当信号日 = 提前一个月拿到财报，是最经典的未来函数。
    年报（12-31）截止日 04-30 与次年 Q1 相同、且被 Q1 的更新数据覆盖，
    因此不作为独立截面（`signal_dates` 只产出 3/6/9 月三个报告期）。
    """
    m = period.month
    if m == 3:
        return pd.Timestamp(period.year, 4, 30)
    if m == 6:
        return pd.Timestamp(period.year, 8, 31)
    if m == 9:
        return pd.Timestamp(period.year, 10, 31)
    if m == 12:
        return pd.Timestamp(period.year + 1, 4, 30)
    raise ValueError(f"不是季末报告期: {period.date()}")


def signal_dates(first_year: int = FIRST_SIGNAL_YEAR,
                 today: pd.Timestamp | None = None) -> list[tuple[pd.Timestamp, pd.Timestamp]]:
    """产出 [(报告期, 信号日), ...]，只保留截止日已过的期。"""
    today = pd.Timestamp(today or pd.Timestamp.today().normalize())
    out = []
    for year in range(first_year, today.year + 1):
        for month, day in ((3, 31), (6, 30), (9, 30)):
            period = pd.Timestamp(year, month, day)
            sig = disclosure_deadline(period)
            if sig <= today:
                out.append((period, sig))
    return out


# --------------------------------------------------------------------------- #
# 财务数据（同花顺，一次调用拿全部报告期，落盘缓存）
# --------------------------------------------------------------------------- #
def _num(v) -> float | None:
    """'1.47%' / '823.20亿' / 'False' / '--' -> float | None"""
    if v is None:
        return None
    s = str(v).strip()
    if s in ("False", "", "nan", "None", "--", "-"):
        return None
    s = s.replace(",", "").replace("%", "")
    m = re.search(r"-?\d+\.?\d*", s)
    return float(m.group()) if m else None


def fetch_ths(code: str, force: bool = False, retries: int = 4) -> pd.DataFrame | None:
    """同花顺财务摘要（全部报告期），解析成数值表并落盘。

    同花顺对并发有限流，失败是**瞬时**的（同一只票单独重试立刻成功）。
    不重试的话一轮下来能丢掉一半股票 —— 而丢掉的那一半不是随机的，
    是并发窗口里排在后面的，会给股票池引入一个说不清的选择偏差。
    """
    THS_DIR.mkdir(parents=True, exist_ok=True)
    cache = THS_DIR / f"{code}.json"
    if cache.exists() and not force:
        try:
            df = pd.read_json(cache, orient="split")
            df.index = pd.to_datetime(df.index)
            return df
        except Exception:
            pass  # 缓存坏了就重拉

    import akshare as ak
    raw = None
    for attempt in range(retries):
        try:
            raw = ak.stock_financial_abstract_ths(symbol=code, indicator="按报告期")
            if raw is not None and not raw.empty:
                break
        except Exception as exc:
            logger.debug("拉取 %s 第 %d 次失败: %s", code, attempt + 1, exc)
        time.sleep(1.5 * (attempt + 1))
    if raw is None or raw.empty or "报告期" not in raw.columns:
        return None

    out = pd.DataFrame(index=pd.to_datetime(raw["报告期"], errors="coerce"))
    for ths_col, field in THS_COLUMNS.items():
        out[field] = [_num(v) for v in raw[ths_col]] if ths_col in raw.columns else np.nan
    out = out[out.index.notna()].sort_index()
    out = out[~out.index.duplicated(keep="last")]
    out.to_json(cache, orient="split", date_format="iso")
    return out


def fetch_all(codes: list[str], workers: int = 6) -> int:
    """批量拉取（跳过已缓存），返回成功数。"""
    THS_DIR.mkdir(parents=True, exist_ok=True)
    todo = [c for c in codes if not (THS_DIR / f"{c}.json").exists()]
    print(f"财务数据：{len(codes)} 只，已缓存 {len(codes) - len(todo)} 只，待拉 {len(todo)} 只")
    if not todo:
        return len(codes)

    ok = 0
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(fetch_ths, c): c for c in todo}
        for i, fut in enumerate(as_completed(futs), 1):
            code = futs[fut]
            try:
                if fut.result() is not None:
                    ok += 1
            except Exception as exc:
                logger.debug("拉取 %s 失败: %s", code, exc)
            if i % 50 == 0:
                print(f"  {i}/{len(todo)} …", flush=True)
    print(f"完成，新增 {ok}/{len(todo)}")
    return ok


def financials_asof(df: pd.DataFrame, period: pd.Timestamp, years: int = 3) -> dict | None:
    """取 period 及其前 years-1 年的**同一季度**报告期。缺最新期直接判无效。"""
    wanted = [pd.Timestamp(period.year - k, period.month, period.day)
              for k in range(years - 1, -1, -1)]      # 从早到晚
    if wanted[-1] not in df.index:
        return None
    rows = [df.loc[p] if p in df.index else None for p in wanted]
    latest = rows[-1]
    # 最新期至少要有 ROE 和净利增速，否则这只票这一期不进面板
    if pd.isna(latest.get("roe")) and pd.isna(latest.get("profit_yoy")):
        return None
    return {"periods": wanted, "rows": rows,
            **{f: (None if pd.isna(latest.get(f)) else float(latest[f]))
               for f in THS_COLUMNS.values()}}


# --------------------------------------------------------------------------- #
# 提示词
# --------------------------------------------------------------------------- #
PROMPT_FIELDS = [
    ("净资产收益率(%)", "roe"), ("净利润同比增速(%)", "profit_yoy"),
    ("扣非净利同比增速(%)", "deduct_yoy"), ("营收同比增速(%)", "rev_yoy"),
    ("销售净利率(%)", "net_margin"), ("资产负债率(%)", "debt_ratio"),
    ("基本每股收益(元)", "eps"), ("每股净资产(元)", "bps"),
    ("每股经营现金流(元)", "ocf_ps"),
]


def build_prompt(fin: dict, code: str | None = None) -> str:
    """匿名（默认）或具名的财报描述。

    匿名臂**刻意**不给代码、公司名和绝对年份：LLM 的训练语料覆盖整个回测期，
    一旦它认出「这是 2023 年的某白酒龙头」，输出的就不是判断而是记忆。
    """
    period: pd.Timestamp = fin["periods"][-1]
    head = ["一家 A 股上市公司最近三年**同一报告期**的关键财务指标",
            f"口径：{QUARTER_LABEL[period.month]}，年初至今累计数"]
    if code:
        head.insert(0, f"股票代码：{code}")
        cols = [p.strftime("%Y-%m") for p in fin["periods"]]
    else:
        cols = ["前年同期", "去年同期", "最新一期"]

    lines = head + ["", "指标".ljust(22) + "".join(c.ljust(12) for c in cols)]
    for label, field in PROMPT_FIELDS:
        vals = []
        for row in fin["rows"]:
            v = None if row is None else row.get(field)
            vals.append("缺失" if v is None or pd.isna(v) else f"{float(v):.2f}")
        lines.append(label.ljust(22) + "".join(v.ljust(12) for v in vals))

    lines += [
        "",
        "请判断该公司未来一个季度的基本面前景（相对全市场平均水平），只输出一个整数：",
        "+2 明显好于市场平均  +1 略好  0 中性  -1 略差  -2 明显差于市场平均",
        "只输出数字，不要解释。",
    ]
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# LLM 打分（磁盘缓存，key = prompt 哈希）
# --------------------------------------------------------------------------- #
def _score_file(arm: str, period: pd.Timestamp) -> Path:
    d = SCORE_DIR / arm
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{period.strftime('%Y%m%d')}.json"


def _load_scores(arm: str, period: pd.Timestamp) -> dict[str, int]:
    f = _score_file(arm, period)
    if f.exists():
        try:
            return {k: v for k, v in json.loads(f.read_text("utf-8")).items() if v is not None}
        except Exception:
            return {}
    return {}


def llm_judge(prompt: str, retries: int = 4) -> int | None:
    """实测的吞吐上限在 ~1.1 次/秒，且**并发超过 8 就大面积 SSL 断连**：

        并发 8  → 1.14 次/秒，成功率 100%
        并发 24 → 1.41 次/秒，成功率  39%
        并发 64 → 1.68 次/秒，成功率   0%

    也就是说堆并发换不来吞吐，只换来重试风暴。默认 workers=8 是量出来的，
    不是拍的。超时压到 30s：真实成功调用的中位延迟只有 6.6s，60s 超时唯一的
    作用是让已经死掉的连接多占 30 秒的坑。
    """
    for attempt in range(retries):
        try:
            resp = requests.post(
                DEEPSEEK_URL,
                headers={"Authorization": f"Bearer {DEEPSEEK_KEY}"},
                json={"model": DEEPSEEK_MODEL, "temperature": 0,
                      "messages": [{"role": "user", "content": prompt}],
                      "max_tokens": 8},
                timeout=30,
            )
            if resp.status_code != 200:
                logger.debug("LLM %s: %s", resp.status_code, resp.text[:120])
                time.sleep(1.5 * (attempt + 1))
                continue
            txt = resp.json()["choices"][0]["message"]["content"].strip()
            m = re.search(r"[+-]?[0-2]", txt)
            if m:
                return int(m.group())
        except Exception as exc:
            logger.debug("LLM 调用失败(%d): %s", attempt, type(exc).__name__)
            time.sleep(1.5 * (attempt + 1))
    return None


def score_period(period: pd.Timestamp, prompts: dict[str, str], arm: str,
                 workers: int = 16) -> dict[str, int]:
    """给一期的所有股票打分，已缓存的跳过；每 200 条落一次盘（中断可续）。"""
    scores = _load_scores(arm, period)
    todo = [c for c in prompts if c not in scores]
    if not todo:
        return scores

    print(f"  {period.date()}: {len(prompts)} 只，缓存 {len(scores)}，待打分 {len(todo)}", flush=True)
    done = 0
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(llm_judge, prompts[c]): c for c in todo}
        for fut in as_completed(futs):
            code = futs[fut]
            try:
                s = fut.result()
            except Exception:
                s = None
            if s is not None:
                scores[code] = s
            done += 1
            if done % 200 == 0:
                _score_file(arm, period).write_text(
                    json.dumps(scores, ensure_ascii=False), "utf-8")
                print(f"    {done}/{len(todo)} …", flush=True)
    _score_file(arm, period).write_text(json.dumps(scores, ensure_ascii=False), "utf-8")
    return scores


# --------------------------------------------------------------------------- #
# 前向收益
# --------------------------------------------------------------------------- #
def load_close(codes: list[str], start: str = "2005-01-01") -> pd.DataFrame:
    """qlib 复权收盘价，index=交易日, columns=6位代码。

    `start` 早于数据起点是安全的（qlib 自己夹到日历范围）；写晚了则是**静默截断**：
    这里原来硬编码 `2018-01-01`（给 cn_data_v2 写的），换到有 2010 年历史的
    cn_data_v3 之后，2010-2017 的截面会全部变成空，而且不报错 ——
    表现是「回补了 8 年数据，可用截面数一个没多」。
    """
    import qlib
    from qlib.data import D
    qlib.init(provider_uri=str(QLIB_DIR), region="cn", expression_cache=None,
              dataset_cache=None)
    qsym = [f"{'SH' if c.startswith(('6', '5', '9')) else 'SZ'}{c}" for c in codes]
    df = D.features(qsym, ["$close"], start_time=start, end_time="2030-12-31")
    wide = df["$close"].unstack(level="instrument")
    wide.columns = [c[2:] for c in wide.columns]
    return wide.sort_index()


def forward_return(close: pd.DataFrame, signal_date: pd.Timestamp,
                   horizon: int) -> pd.Series | None:
    """信号日**之后**第一个交易日 t0 收盘买入，持有 horizon 个交易日的收益。

    `side="right"` 是关键：信号在披露截止日当天收盘才算已知，t0 必须严格晚于它。
    取 `side="left"` 会在截止日恰为交易日时当天成交 —— 一天的未来函数。
    """
    idx = close.index
    pos = int(idx.searchsorted(signal_date, side="right"))
    if pos + horizon >= len(idx):
        return None
    p0 = close.iloc[pos]
    p1 = close.iloc[pos + horizon]
    ret = p1 / p0 - 1.0
    return ret.replace([np.inf, -np.inf], np.nan)


# --------------------------------------------------------------------------- #
# 统计
# --------------------------------------------------------------------------- #
def rank_ic(x: pd.Series, y: pd.Series) -> float:
    """横截面 Spearman。

    最少取值数是 **2** 不是 3：0/1 二值字段的秩相关完全良定义，
    卡在 3 会让所有二值因子静默返回 NaN（`outlook` 字段就这么整列没了）。
    真正要挡的是**样本太小**（n<30，见 test_rank_ic_refuses_tiny_cross_sections）
    和**常数列**。
    """
    both = pd.concat([x, y], axis=1).dropna()
    if len(both) < 30 or both.iloc[:, 0].nunique() < 2:
        return np.nan
    return float(both.iloc[:, 0].corr(both.iloc[:, 1], method="spearman"))


def _zrank(s: pd.Series) -> pd.Series:
    """横截面 rank -> 均值0方差1。缺失保持缺失。"""
    r = s.rank()
    if r.notna().sum() < 3:
        return pd.Series(np.nan, index=s.index)
    return (r - r.mean()) / (r.std(ddof=0) or 1.0)


def orthogonalize(y: pd.Series, X: pd.DataFrame) -> pd.Series:
    """y 对 X 做横截面 OLS，返回残差。

    **在秩空间做**，不是原值空间：和 Spearman IC 同一口径，且 LLM 打分本来就是
    -2~+2 的序数、财务因子又满是极端值（增速动辄 ±1000%）。用原值做 OLS，
    几只票的离群值就能把回归系数拽跑，残差里剩下的全是那几只票。
    """
    yz = _zrank(y)
    Xz = X.apply(_zrank)
    both = pd.concat([yz, Xz], axis=1).dropna()
    if len(both) < 30:
        return pd.Series(np.nan, index=y.index)
    yv = both.iloc[:, 0].to_numpy()
    Xv = np.column_stack([np.ones(len(both)), both.iloc[:, 1:].to_numpy()])
    beta, *_ = np.linalg.lstsq(Xv, yv, rcond=None)
    return pd.Series(yv - Xv @ beta, index=both.index)


def ic_stats(ics: pd.Series) -> dict:
    ics = ics.dropna()
    n = len(ics)
    if n < 2:
        return {"n期": n, "IC均值": np.nan, "IC标准差": np.nan,
                "ICIR": np.nan, "t值": np.nan, "胜率": np.nan}
    mean, sd = ics.mean(), ics.std(ddof=1)
    return {"n期": n, "IC均值": mean, "IC标准差": sd,
            "ICIR": mean / sd if sd else np.nan,
            "t值": mean / sd * np.sqrt(n) if sd else np.nan,
            "胜率": float((ics > 0).mean())}


# --------------------------------------------------------------------------- #
# 主流程
# --------------------------------------------------------------------------- #
# deepseek-v4-flash 实测单价（USD / 1M token，2026-08-14 查自官方文档）。
# `deepseek-chat` 这个别名当前解析到 v4-flash —— API 返回体里的 model 字段确认过。
# 缓存命中比未命中便宜 **50 倍**，而固定不变的 system prompt 会整段命中，
# 所以不区分命中/未命中的估算会高估好几倍（原来那版就高估了约 6 倍）。
PRICE_CACHE_HIT = 0.0028
PRICE_CACHE_MISS = 0.14
PRICE_OUTPUT = 0.28
# 实测 token 画像（业绩预告抽取任务；换提示词要重测）
TOK_CACHED = 256          # system prompt，每次全命中
TOK_FRESH = 165           # 随每条文本变化的部分
TOK_OUT = 23
THROUGHPUT = 1.1          # 次/秒，实测的账号侧上限，堆并发不涨（见 llm_judge）


def _cost_estimate(n_calls: int) -> str:
    hit = TOK_CACHED * n_calls / 1e6
    miss = TOK_FRESH * n_calls / 1e6
    out = TOK_OUT * n_calls / 1e6
    usd = hit * PRICE_CACHE_HIT + miss * PRICE_CACHE_MISS + out * PRICE_OUTPUT
    hours = n_calls / THROUGHPUT / 3600
    return (f"      token: 命中缓存 {hit:.2f}M / 未命中 {miss:.2f}M / 输出 {out:.2f}M\n"
            f"      费用约 ${usd:.2f}  |  耗时约 {hours:.1f} 小时（吞吐 {THROUGHPUT}/秒是量出来的，"
            f"加并发不涨）")


def universe(limit: int | None, seed: int = 42) -> list[str]:
    """all.txt 去掉指数；limit 时**随机抽样**而不是取前 N 个。

    取前 N 个（旧版做法）会全是 SH6000xx —— 上海主板的银行和大盘股，
    整个池子是一个行业暴露，横截面 IC 没有意义。
    """
    inst = QLIB_DIR / "instruments" / "all.txt"
    codes = []
    for line in inst.read_text("utf-8").splitlines():
        sym = line.split("\t")[0].strip()
        if not sym:
            continue
        code = sym[2:]
        if (sym.startswith("SH") and code.startswith("000")) or \
           (sym.startswith("SZ") and code.startswith("399")):
            continue                      # 指数不是股票
        codes.append(code)
    codes = sorted(set(codes))
    if limit and limit < len(codes):
        codes = sorted(random.Random(seed).sample(codes, limit))
    return codes


def main() -> int:
    ap = argparse.ArgumentParser(description="AI 读财报验证（多期横截面）")
    ap.add_argument("--fetch", action="store_true", help="只拉财务数据并缓存")
    ap.add_argument("--dry-run", action="store_true", help="打印样例提示词+调用量估算，不花钱")
    ap.add_argument("--limit", type=int, default=None, help="股票池上限（随机抽样）")
    ap.add_argument("--arm", choices=["anonymous", "identified"], default="anonymous",
                    help="identified = 提示词带股票代码和真实年份，用来量化训练数据泄漏")
    ap.add_argument("--workers", type=int, default=8,
                    help="LLM 并发。实测 >8 会大面积 SSL 断连且吞吐不涨，见 llm_judge")
    ap.add_argument("--fetch-workers", type=int, default=3,
                    help="财务数据并发。同花顺限流，调高只会让失败率上升")
    ap.add_argument("--first-year", type=int, default=FIRST_SIGNAL_YEAR)
    args = ap.parse_args()

    codes = universe(args.limit)
    print(f"股票池 {len(codes)} 只 | 臂={args.arm} | 模型={DEEPSEEK_MODEL}")

    if args.fetch:
        fetch_all(codes, workers=args.fetch_workers)
        return 0

    # --- 组面板：只用已缓存的财务数据 ---
    fins: dict[str, pd.DataFrame] = {}
    for c in codes:
        f = THS_DIR / f"{c}.json"
        if not f.exists():
            continue
        try:
            df = pd.read_json(f, orient="split")
            df.index = pd.to_datetime(df.index)
            fins[c] = df
        except Exception:
            continue
    if not fins:
        print("没有财务数据缓存。先跑 --fetch。")
        return 1
    print(f"财务数据覆盖 {len(fins)}/{len(codes)} 只")

    periods = signal_dates(args.first_year)
    panels: dict[pd.Timestamp, dict] = {}
    for period, sig in periods:
        rows, prompts = {}, {}
        for code, df in fins.items():
            fin = financials_asof(df, period)
            if fin is None:
                continue
            rows[code] = {f: fin[f] for f in NUMERIC_FACTORS}
            prompts[code] = build_prompt(fin, code if args.arm == "identified" else None)
        if len(rows) >= 50:
            panels[period] = {"signal": sig, "num": pd.DataFrame(rows).T, "prompts": prompts}

    total_calls = sum(len(p["prompts"]) for p in panels.values())
    cached = sum(len(_load_scores(args.arm, per)) for per in panels)
    print(f"截面 {len(panels)} 期（{min(panels).date()} ~ {max(panels).date()}），"
          f"平均每期 {total_calls // max(len(panels), 1)} 只")
    print(f"LLM 调用：共 {total_calls}，已缓存 {cached}，待调用 {total_calls - cached}")

    if args.dry_run:
        per = sorted(panels)[-1]
        any_code = next(iter(panels[per]["prompts"]))
        print(f"\n────── 样例提示词（{per.date()} / {any_code}）──────")
        print(panels[per]["prompts"][any_code])
        print("──────────────────────────────────────────")
        need = total_calls - cached
        print(f"\n估算：{need} 次调用\n{_cost_estimate(need)}")
        return 0

    if not DEEPSEEK_KEY:
        print("缺 DEEPSEEK_API_KEY（quant_orchestrator/.env）")
        return 1

    # --- LLM 打分 ---
    print("\n开始打分（带缓存，中断可续）…")
    for period in sorted(panels):
        panels[period]["llm"] = pd.Series(
            score_period(period, panels[period]["prompts"], args.arm, args.workers),
            dtype="float64")

    # --- 前向收益 + 逐期 IC ---
    close = load_close(sorted({c for p in panels.values() for c in p["num"].index}))

    results: dict[int, pd.DataFrame] = {}
    for horizon in HORIZONS:
        recs = []
        for period in sorted(panels):
            p = panels[period]
            fwd = forward_return(close, p["signal"], horizon)
            if fwd is None:
                continue
            num, llm = p["num"], p["llm"]
            idx = num.index.intersection(fwd.dropna().index)
            if len(idx) < 50:
                continue
            fwd_i, num_i, llm_i = fwd[idx], num.loc[idx], llm.reindex(idx)

            rec = {"报告期": period.strftime("%Y-%m"), "信号日": p["signal"].date(),
                   "n": len(idx), "n_llm": int(llm_i.notna().sum())}
            for f, (_, sign) in NUMERIC_FACTORS.items():
                rec[f] = rank_ic(num_i[f], fwd_i)
            rec["数值合成"] = rank_ic(
                pd.concat([_zrank(num_i[f]) * sign for f, (_, sign) in NUMERIC_FACTORS.items()],
                          axis=1).mean(axis=1), fwd_i)
            rec["LLM"] = rank_ic(llm_i, fwd_i)
            rec["LLM残差"] = rank_ic(orthogonalize(llm_i, num_i), fwd_i)
            recs.append(rec)
        results[horizon] = pd.DataFrame(recs)

    # --- 报告 ---
    out_dir = CACHE_DIR / "report"
    out_dir.mkdir(parents=True, exist_ok=True)
    for horizon, per_period in results.items():
        if per_period.empty:
            continue
        print(f"\n{'=' * 78}\n持有期 {horizon} 交易日 | 臂={args.arm} | "
              f"{len(per_period)} 个截面 | 平均每期 {int(per_period['n'].mean())} 只\n{'=' * 78}")
        cols = list(NUMERIC_FACTORS) + ["数值合成", "LLM", "LLM残差"]
        stats = pd.DataFrame({c: ic_stats(per_period[c]) for c in cols}).T
        names = {f: n for f, (n, _) in NUMERIC_FACTORS.items()}
        stats.index = [names.get(c, c) for c in stats.index]
        with pd.option_context("display.float_format", lambda v: f"{v:+.4f}"):
            print(stats.to_string())
        print("\n判读： |t值| > 2 才算统计显著；ICIR > 0.3 才算稳定。")
        print("      「LLM残差」显著 → LLM 有超出这些数字之外的增量；不显著 → "
              "它只是在做数值因子的非线性合成（那 LightGBM 更便宜更快）。")

        tag = f"{args.arm}_h{horizon}"
        per_period.to_csv(out_dir / f"ic_by_period_{tag}.csv", index=False, encoding="utf-8-sig")
        stats.to_csv(out_dir / f"ic_summary_{tag}.csv", encoding="utf-8-sig")
    print(f"\n明细已存：{out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
