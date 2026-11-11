"""第三轮：LLM 做**抽取**（不是判断）—— 业绩预告的「业绩变动原因」文本。

## 为什么这一轮和前两轮不同

第一轮问 LLM「这家公司前景如何」（**判断**）：它的逐期 IC 和「六个数字等权相加」
相关 0.958，正交化残差 IC = -0.0048（p=0.68）。**没有增量** —— 因为财报数字
早就是结构化的，LLM 只是在做因子合成，那是 LightGBM 的活。

这一轮抽的东西**在任何结构化字段里都不存在**：公司自己对业绩变动的**归因叙述**。
同样是「净利润 +50%」，来自主营放量和来自卖楼是两回事 —— 数字分不出来，文本能。
经济机制是盈利的**持续性**（会计学里 accruals / earnings-quality 异象的文本代理）。

而且抽取任务的对错**可以人工核对**：20 条抽样人工复核约 16-17 条正确
（准确率 ~80-85%）。判断任务做不到这一点，只能靠 IC 反推。

## 预先声明（2026-08-14 定稿，用户确认后冻结；改它必须同时改测试）

    H0: 抽取字段在数值基线之上的横截面增量 = 0

    确证性检验 = 3 个，Bonferroni 阈值 p < 0.05/3 = 0.0167

    X1  F 对基线正交化后的**残差 IC**   ← 主检验：文本在数字之上有没有增量
    X2  F 的原始 IC
    X3  nonrec_sign 对基线正交化后的残差 IC

    **失败判据：X1 不过 = 抽取路径在这个任务上也没有增量，停，不找补丁。**

因子 **必须是交互项**：
    F = (driver - 3) × sign(业绩变动幅度)
`driver` 单独用必然接近零 —— 预增的公司主营驱动是好消息，预减的公司主营下滑
是坏消息，**方向相反**，混在一个横截面里互相抵消。

## 功效（跑之前算的，这是「会不会白跑」的答案）

    仅年报预告  13 截面 → 可测最小真实 |IC| = 0.047   ← 会漏掉 IC 0.03 的真因子
    年报+中报+季报 52 截面 → 可测最小真实 |IC| = 0.023 ← 低于「有用因子」门槛

对照：本项目 Alpha158 量价模型 RankIC = 0.0174。所以只有 52 截面这一版，
**零结果才是结论**而不是「没测出来」。

## 已知不利因素（先写在这里，免得事后当借口）

**扣非净利润本身就是结构化字段**，非经常性损益的会计定义是强制披露的。
所以 X1 是个**很难过的检验** —— 但这是对的：文本的价值若已被扣非吃掉，
它本来就没有增量。文本相对扣非只剩两个潜在优势：预告时点扣非常常还没给全；
以及会计口径抓不到的东西（前瞻表述、汇兑、一次性大单）。

## 口径

  - **PIT**：t0 = `公告日期` **之后**第一个交易日。这次是**真实公告日**，
    不是法定截止日的近似 —— 前两轮受限于数据只能用截止日。
  - **标签**：H=20 交易日的**市场调整**收益（减去同窗口全市场等权收益）。
    截面内各股公告日不同，不调整就是在比不同时间窗的原始收益。
  - 剔除 t0 前 120 根K线不足的次新股；股票池 = cn_data_v3（含 ST）。

用法:
    py -3.12 -m quant_orchestrator.research.preannounce_text --extract   # 抽取(19h,可续)
    py -3.12 -m quant_orchestrator.research.preannounce_text             # 出结果
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import numpy as np
import pandas as pd
import requests
from dotenv import load_dotenv
from scipy import stats

from ..log import get_logger
from . import growth_reversal as gr
from . import llm_signal as ls

logger = get_logger(__name__)
load_dotenv("quant_orchestrator/.env")
DEEPSEEK_KEY = os.getenv("DEEPSEEK_API_KEY")
DEEPSEEK_URL = "https://api.deepseek.com/chat/completions"

ROOT = Path(__file__).resolve().parents[2]
YJYG_DIR = ROOT / "data" / "announcements" / "yjyg"
EXTRACT_DIR = ROOT / "data" / "announcements" / "extract"
REPORT_DIR = ROOT / "data" / "announcements" / "report"
QLIB_V3 = Path(os.getenv("QLIB_CN_DATA", "C:/Users/Administrator/.qlib/qlib_data/cn_data_v3"))

# ─── 预先声明，冻结 ────────────────────────────────────────────────────────
N_CONFIRMATORY = 3
ALPHA = 0.05
BONFERRONI = ALPHA / N_CONFIRMATORY
HORIZON = 20                       # 交易日
YEARS = (2013, 2025)               # 2012 及以前文本覆盖率 <65%，不可用
REPORT_MMDD = ("0331", "0630", "0930", "1231")   # 52 个截面
MIN_TEXT_CHARS = 40
MIN_LISTED_BARS = 120
PRIOR_WINDOW = 60
# ──────────────────────────────────────────────────────────────────────────

SYSTEM = """你是财务公告信息抽取工具。给定A股公司「业绩变动原因」说明文字，
抽取公司**自己归因**的结构。只做信息抽取，不做预测、不做投资判断。

输出 JSON：
  driver: 业绩变动主要归因于哪一侧，1~5 的整数
     5 = 完全来自主营经营（营收/销量/订单/产能/价格/毛利率/成本费用）
     4 = 以主营为主，非经常性只是次要或仅例行披露金额
     3 = 主营与非经常性大致相当
     2 = 以非经常性为主，主营是次要因素
     1 = 完全来自非经常性（资产处置/政府补助/投资收益/公允价值变动/
         减值计提/债务重组/并购并表/会计政策变更/汇兑/股份支付/诉讼)
  nonrec_sign: 非经常性因素对本期利润的方向。1=增厚 -1=拖累 0=无或不明
  outlook: 文本是否提到**面向未来**的经营改善迹象（新增订单、产能投产、
     新产品放量、涨价、需求回升）。1=是 0=否

只输出 JSON。"""

# 预告类型 -> 变动方向。`业绩变动幅度` 缺失时的兜底。
TYPE_SIGN = {"预增": 1, "略增": 1, "扭亏": 1, "续盈": 1, "减亏": 1,
             "预减": -1, "略减": -1, "首亏": -1, "续亏": -1, "增亏": -1}

# `预测指标` 用**精确取值**匹配，不用子串。
# 踩过的坑：写 `contains("扣非")` 匹配不到「扣除非经常性损益后的净利润」——
# 那是 33768 行扣非数据，全部静默落空。后果是**基线控制被削弱、X1 变得过于
# 容易通过**，也就是往假阳性的方向错。基线越强，X1 才越有意义。
IND_NET = {"归属于上市公司股东的净利润", "净利润"}
IND_DEDUCT = {"扣除非经常性损益后的净利润"}
IND_NONREC = {"非经常性损益"}


# --------------------------------------------------------------------------- #
# 面板
# --------------------------------------------------------------------------- #
def load_panel() -> pd.DataFrame:
    """52 个截面的业绩预告，按 (股票, 报告期, 公告日) 去重。

    同一份公告会因 `预测指标`（净利润 / 扣非净利润）出现多行，文本相同。
    抽取按文本走，数值基线按 `预测指标` 透视 —— 扣非幅度正好成为一个控制变量。
    """
    frames = []
    for year in range(YEARS[0], YEARS[1] + 1):
        for mmdd in REPORT_MMDD:
            f = YJYG_DIR / f"{year}{mmdd}.parquet"
            if not f.exists():
                continue
            df = pd.read_parquet(f)
            df["报告期"] = f"{year}{mmdd}"
            frames.append(df)
    if not frames:
        raise SystemExit(f"没有预告数据，先抓取到 {YJYG_DIR}")
    raw = pd.concat(frames, ignore_index=True)
    raw["股票代码"] = raw["股票代码"].astype(str).str.zfill(6)
    raw["公告日期"] = pd.to_datetime(raw["公告日期"], errors="coerce")
    raw["业绩变动原因"] = raw["业绩变动原因"].astype(str)
    raw["业绩变动幅度"] = pd.to_numeric(raw["业绩变动幅度"], errors="coerce")
    raw = raw[raw["公告日期"].notna()]
    raw = raw[raw["业绩变动原因"].str.len() >= MIN_TEXT_CHARS]
    raw = raw[raw["业绩变动原因"] != "nan"]

    key = ["报告期", "股票代码", "公告日期"]
    ind = raw["预测指标"].astype(str)
    net = (raw[ind.isin(IND_NET)].groupby(key)["业绩变动幅度"]
           .median().rename("amp_net"))
    ded = (raw[ind.isin(IND_DEDUCT)].groupby(key)["业绩变动幅度"]
           .median().rename("amp_ded"))
    nonrec = (raw[ind.isin(IND_NONREC)].groupby(key)["业绩变动幅度"]
              .median().rename("amp_nonrec"))
    base = raw.groupby(key).agg(text=("业绩变动原因", "first"),
                                ptype=("预告类型", "first")).join([net, ded, nonrec])
    return base.reset_index()


# --------------------------------------------------------------------------- #
# 抽取（磁盘缓存，key = 文本哈希；可续跑）
# --------------------------------------------------------------------------- #
def _key(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def _shard(k: str) -> Path:
    EXTRACT_DIR.mkdir(parents=True, exist_ok=True)
    return EXTRACT_DIR / f"{k[:2]}.json"


def load_cache() -> dict[str, dict]:
    out: dict[str, dict] = {}
    if EXTRACT_DIR.exists():
        for f in EXTRACT_DIR.glob("*.json"):
            try:
                out.update(json.loads(f.read_text("utf-8")))
            except Exception:
                continue
    return out


def _valid(d) -> bool:
    return (isinstance(d, dict) and isinstance(d.get("driver"), int)
            and 1 <= d["driver"] <= 5)


def extract_one(text: str, retries: int = 3) -> dict | None:
    for attempt in range(retries):
        try:
            r = requests.post(
                DEEPSEEK_URL,
                headers={"Authorization": f"Bearer {DEEPSEEK_KEY}"},
                json={"model": "deepseek-chat", "temperature": 0, "max_tokens": 60,
                      "response_format": {"type": "json_object"},
                      "messages": [{"role": "system", "content": SYSTEM},
                                   {"role": "user", "content": text[:1200]}]},
                timeout=30)
            if r.status_code != 200:
                time.sleep(1.5 * (attempt + 1))
                continue
            d = json.loads(r.json()["choices"][0]["message"]["content"])
            if _valid(d):
                return {"driver": int(d["driver"]),
                        "nonrec_sign": int(d.get("nonrec_sign", 0) or 0),
                        "outlook": int(d.get("outlook", 0) or 0)}
        except Exception:
            time.sleep(1.5 * (attempt + 1))
    return None


FLUSH_EVERY = 200


def run_extraction(panel: pd.DataFrame, workers: int = 8) -> None:
    """并发上限 8 是量出来的（见 llm_signal.llm_judge）：>8 大面积 SSL 断连。

    **分批提交，不要一次 submit 全部 7 万个任务。** 踩过的坑：循环体里抛异常时，
    `with ThreadPoolExecutor(...)` 退出会 `shutdown(wait=True)` ——
    它不会取消排队的任务，而是**把剩下 7 万次调用全部跑完**再把异常抛出来。
    表现是：进程活着、CPU 满载、一条结果都不落盘、要等十几个小时才报错，
    期间每一次 API 调用的结果都被直接丢弃。分批之后最多只会多跑一批。
    """
    EXTRACT_DIR.mkdir(parents=True, exist_ok=True)     # ← 这行缺失就是上面那个坑
    cache = load_cache()
    texts = {_key(t): t for t in panel["text"].unique()}
    todo = [(k, t) for k, t in texts.items() if k not in cache]
    print(f"文本去重后 {len(texts)} 条，已缓存 {len(cache)}，待抽取 {len(todo)}")
    print(ls._cost_estimate(len(todo)))
    if not todo:
        return

    t0, done, fail = time.time(), 0, 0
    for start in range(0, len(todo), FLUSH_EVERY):
        batch = todo[start:start + FLUSH_EVERY]
        dirty: dict[str, dict] = {}
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = {ex.submit(extract_one, t): k for k, t in batch}
            for fut in as_completed(futs):
                k = futs[fut]
                try:
                    d = fut.result()
                except Exception:
                    d = None
                if d:
                    cache[k] = d
                    dirty.setdefault(k[:2], {})[k] = d
                else:
                    fail += 1
                done += 1
        _flush(dirty, cache)
        rate = done / max(time.time() - t0, 1e-9)
        eta = (len(todo) - done) / rate / 3600 if rate else float("inf")
        print(f"  {done}/{len(todo)}  失败 {fail}  {rate:.2f}/秒  剩余 {eta:.1f}h",
              flush=True)
    print(f"抽取完成：成功 {len(cache)}，失败 {fail}")


def _flush(dirty: dict, cache: dict) -> None:
    """按哈希前缀分片落盘。目录必须已存在 —— 见 run_extraction 的说明。"""
    if not dirty:
        return
    EXTRACT_DIR.mkdir(parents=True, exist_ok=True)
    for prefix in dirty:
        merged = {k: v for k, v in cache.items() if k.startswith(prefix)}
        (EXTRACT_DIR / f"{prefix}.json").write_text(
            json.dumps(merged, ensure_ascii=False), "utf-8")


# --------------------------------------------------------------------------- #
# 标签：市场调整收益
# --------------------------------------------------------------------------- #
def equal_weight_index(close: pd.DataFrame) -> pd.Series:
    """全市场等权累计净值。截面内各股公告日不同，必须按**各自窗口**扣市场。"""
    ret = close.pct_change()
    ew = ret.mean(axis=1, skipna=True).fillna(0.0)
    return (1.0 + ew).cumprod()


def adj_forward(close: pd.DataFrame, ewi: pd.Series, codes: list[str],
                ann_dates: pd.Series, horizon: int) -> pd.Series:
    """逐股：t0 = 公告日之后第一个交易日，持有 horizon 日，减去同窗口市场收益。"""
    idx = close.index
    out = {}
    for code, d in zip(codes, ann_dates):
        if code not in close.columns:
            continue
        pos = int(idx.searchsorted(d, side="right"))
        if pos + horizon >= len(idx) or pos - MIN_LISTED_BARS < 0:
            continue
        hist = close[code].iloc[pos - MIN_LISTED_BARS:pos]
        if hist.notna().sum() < MIN_LISTED_BARS * 0.8:
            continue                                   # 次新股
        p0, p1 = close[code].iloc[pos], close[code].iloc[pos + horizon]
        if not np.isfinite(p0) or not np.isfinite(p1) or p0 <= 0:
            continue
        mkt = ewi.iloc[pos + horizon] / ewi.iloc[pos] - 1.0
        out[code] = (p1 / p0 - 1.0) - mkt
    return pd.Series(out, dtype="float64")


def prior_ret(close: pd.DataFrame, codes: list[str], ann_dates: pd.Series) -> pd.Series:
    idx = close.index
    out = {}
    for code, d in zip(codes, ann_dates):
        if code not in close.columns:
            continue
        end = int(idx.searchsorted(d, side="right")) - 1
        if end - PRIOR_WINDOW < 0:
            continue
        a, b = close[code].iloc[end - PRIOR_WINDOW], close[code].iloc[end]
        if np.isfinite(a) and np.isfinite(b) and a > 0:
            out[code] = b / a - 1.0
    return pd.Series(out, dtype="float64")


# --------------------------------------------------------------------------- #
# 因子与基线
# --------------------------------------------------------------------------- #
def sign_of(row) -> float:
    if np.isfinite(row["amp_net"]):
        return float(np.sign(row["amp_net"]))
    return float(TYPE_SIGN.get(str(row["ptype"]), 0))


def build_controls(g: pd.DataFrame, close: pd.DataFrame) -> pd.DataFrame:
    """数值基线：净利幅度、扣非幅度（缺失补净利并打标）、预告类型、公告及时性、前期收益。"""
    ctl = pd.DataFrame(index=g.index)
    ctl["amp_net"] = g["amp_net"]
    ctl["amp_ded"] = g["amp_ded"].fillna(g["amp_net"])
    ctl["ded_missing"] = g["amp_ded"].isna().astype(float)
    ctl["amp_nonrec"] = g["amp_nonrec"].fillna(0.0)
    ctl["timeliness"] = g["days_after"]
    ctl["prior"] = g["prior"]
    for t in ("预增", "预减", "扭亏", "首亏", "续亏", "略增", "略减"):
        ctl[f"pt_{t}"] = (g["ptype"] == t).astype(float)
    # 常数列（例如某期扣非全缺 -> ded_missing 恒为 1）和截距共线，
    # 会让最小二乘退化成最小范数解，控制变量形同虚设。直接剔掉。
    return ctl.loc[:, ctl.std(ddof=0) > 1e-12]


def run_tests(panel: pd.DataFrame, close: pd.DataFrame) -> dict:
    ewi = equal_weight_index(close)
    recs = []
    for period, g in panel.groupby("报告期"):
        g = g.copy()
        g["prior"] = g["股票代码"].map(prior_ret(close, g["股票代码"].tolist(), g["公告日期"]))
        fwd = adj_forward(close, ewi, g["股票代码"].tolist(), g["公告日期"], HORIZON)
        g["fwd"] = g["股票代码"].map(fwd)
        g = g.dropna(subset=["fwd", "prior"])
        if len(g) < 100:
            continue
        g = g.set_index("股票代码")
        g = g[~g.index.duplicated(keep="first")]

        g["sign"] = g.apply(sign_of, axis=1)
        g = g[g["sign"] != 0]
        if len(g) < 100:
            continue
        F = (g["driver"] - 3.0) * g["sign"]
        ctl = build_controls(g, close)

        rec = {"报告期": period, "n": len(g),
               "X2_raw": ls.rank_ic(F, g["fwd"]),
               "X1_resid": ls.rank_ic(gr.neutralize(F, ctl), g["fwd"]),
               "X3_nonrec": ls.rank_ic(gr.neutralize(g["nonrec_sign"], ctl), g["fwd"]),
               "d_outlook": ls.rank_ic(g["outlook"], g["fwd"]),
               "d_amp": ls.rank_ic(g["amp_net"], g["fwd"])}
        recs.append(rec)
    return pd.DataFrame(recs)


def verdict(name: str, s: pd.Series) -> dict:
    s = s.dropna()
    if len(s) < 2:
        return {"检验": name, "n期": len(s)}
    t, p = stats.ttest_1samp(s, 0.0)
    return {"检验": name, "n期": len(s), "IC均值": s.mean(),
            "ICIR": s.mean() / s.std(ddof=1), "t值": t, "p值": p,
            "为正比例": float((s > 0).mean()),
            "通过": "是" if p < BONFERRONI else "否"}


def main() -> int:
    ap = argparse.ArgumentParser(description="业绩预告文本抽取 -> 因子检验")
    ap.add_argument("--extract", action="store_true", help="只跑 LLM 抽取（可续）")
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()

    ls.QLIB_DIR = QLIB_V3
    panel = load_panel()
    print(f"预告面板 {len(panel)} 条 | 截面 {panel['报告期'].nunique()} 个 "
          f"({panel['报告期'].min()} ~ {panel['报告期'].max()})")

    if args.extract:
        run_extraction(panel, args.workers)
        return 0

    cache = load_cache()
    print(f"抽取缓存 {len(cache)} 条")
    ext = panel["text"].map(lambda t: cache.get(_key(t)))
    for f in ("driver", "nonrec_sign", "outlook"):
        panel[f] = ext.map(lambda d, f=f: d.get(f) if isinstance(d, dict) else np.nan)
    panel = panel.dropna(subset=["driver"])
    cov = len(panel)
    print(f"有抽取结果 {cov} 条")
    if cov < 5000:
        print("抽取覆盖不足，先跑 --extract")
        return 1

    panel["days_after"] = (panel["公告日期"] -
                           pd.to_datetime(panel["报告期"], format="%Y%m%d")).dt.days

    close = ls.load_close(ls.universe(None))
    print(f"价格面板 {close.shape[0]}日 x {close.shape[1]}只\n")

    per = run_tests(panel, close)
    rows = [verdict("X1 残差IC（主检验）", per["X1_resid"]),
            verdict("X2 原始IC", per["X2_raw"]),
            verdict("X3 nonrec_sign 残差", per["X3_nonrec"])]
    conf = pd.DataFrame(rows)
    print(f"── 确证性检验（{len(per)} 个截面，Bonferroni p < {BONFERRONI:.4f}）──")
    print(conf.to_string(index=False, float_format=lambda v: f"{v:+.4f}"))

    x1 = conf.iloc[0]
    ok = x1.get("通过") == "是"
    print(f"\n{'✅ X1 通过 —— 文本抽取在数值基线之上有增量' if ok else '❌ X1 未通过 —— 按预先声明的失败判据，到此为止，不找补丁'}")

    print("\n── 描述性（不做显著性主张）──")
    for c, name in (("d_amp", "业绩变动幅度(基线数字)"), ("d_outlook", "outlook 字段")):
        s = per[c].dropna()
        print(f"  {name}: IC均值 {s.mean():+.4f}, ICIR {s.mean()/s.std(ddof=1):+.2f}")
    per["类型"] = per["报告期"].str[4:]
    print("\n  按报告期类型（X1 残差）:")
    print(per.groupby("类型")["X1_resid"].agg(["count", "mean"]).to_string(
        float_format=lambda v: f"{v:+.4f}"))

    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    conf.to_csv(REPORT_DIR / "confirmatory.csv", index=False, encoding="utf-8-sig")
    per.to_csv(REPORT_DIR / "ic_by_period.csv", index=False, encoding="utf-8-sig")
    print(f"\n已存：{REPORT_DIR}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
