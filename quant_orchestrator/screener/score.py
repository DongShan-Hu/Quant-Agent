"""五维评分 —— KHunter 的评分模型，在我们的数据源上重新实现.

技术面 35% / 资金面 35% / 基本面 10% / 板块强度 10% / 事件 10%（权重照搬上游）。

## 为什么是重写而不是移植

上游 5 个 scorer 合计约 5100 行，其中 4 个依赖 **tushare**（KHunter 自己说完整功能
要 6000 积分），全部依赖它自有的 SQLite 表。移植进来只会得到一堆跑不起来的代码。
所以这里只借用**模型结构**（哪五维、什么权重、什么档位），实现全部走我们的数据源。

## 和上游的两处口径差异

**① 各维度先归一到 0~100 再加权。** 上游各维度区间互不相同（资金面 -100~100、
基本面 -60~60、板块 -100~200），却直接加权求和再套 "≥80 强烈推荐" 的档位表 ——
一个 -100 的资金面会给总分砸掉 35 分，档位边界因此没有一致含义。这里统一先归一
（50 = 中性）再加权，档位名沿用上游。

**② 缺失维度按剩余权重重新归一，而不是当 0 分。** 免费数据源随时会断
（详见下面「资金面」）。把缺的维度记成 0 会把所有票一起往下拽，看起来像"大家都一般"，
实际是"我们没数据" —— 这两件事必须能分清。所以 `coverage` 字段会告诉你
这个分数是由多少权重支撑的，低于 0.6 时不应该拿来排序。

## 各维度的数据来源和已知局限

| 维度 | 来源 | 局限 |
|---|---|---|
| 技术面 | screener 命中 + `strategy_weights.json` | 见下 |
| 资金面 | **同花顺**个股资金流（东财在本机被拒连） | 只有当日快照 |
| 基本面 | akshare 财务分析指标 | 季报，滞后 |
| 板块强度 | `data/sector_map.json` + 本地日线 | 板块表需定期刷新 |
| 事件 | akshare 个股新闻 | 排雷为主，见下 |

**技术面**：上游规则是 `Σ(策略权重 × 命中标志)`。但我们移植的 16 个策略权重
**全是 +50**（其中「趋势共振反转策略」上游权重表里根本没有，取默认 50）——
带负权重的两个（M头 -80、多死叉共振 -50）是看空策略，不在这 16 个里。
所以这一维目前等价于 `50 × 共振策略数`，和 funnel 的排序键是同一个信息，
不是独立的第五个意见。
保留它是为了权重可调、以及日后补上看空策略后能立刻生效。
同理，上游的一票否决规则（M头 + 多死叉共振同时命中 → -100）**当前永远不会触发**。

**事件**：不做情绪打分，只做关键词排雷。中文财经标题的情绪分类没有 LLM 基本做不准，
硬做只会产生看起来精确的噪声。而且实测 akshare 返回的"个股新闻"里混着大量
只是在表格中出现过该代码的无关内容，所以这一维只在命中明确的利空/利好词时才偏离中性。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from ..adapters.cache import disk_cache
from ..log import get_logger
from . import adapter

logger = get_logger(__name__)

WEIGHTS = {
    "technical": 0.35,
    "moneyflow": 0.35,
    "fundamental": 0.10,
    "sector": 0.10,
    "event": 0.10,
}

# 上游的档位表，沿用（分数含义已归一到 0~100，见模块 docstring）
LEVELS = ((80, "强烈推荐"), (60, "推荐"), (40, "中性"), (20, "谨慎"), (0, "回避"))

# coverage 低于此值时，分数由太少的维度支撑，不应该拿来排序
MIN_COVERAGE = 0.60

WEIGHTS_FILE = Path(__file__).resolve().parent / "strategy_weights.json"


@dataclass
class DimScore:
    """单个维度的评分。`available=False` 时 `score` 不参与加权。"""

    name: str
    score: float = 50.0          # 0~100，50 = 中性
    available: bool = False
    detail: str = ""


@dataclass
class StockScore:
    code: str
    name: str = ""
    total: float = 50.0
    level: str = "中性"
    coverage: float = 0.0        # 有效维度的权重占比
    dims: dict[str, DimScore] = field(default_factory=dict)

    @property
    def trustworthy(self) -> bool:
        return self.coverage >= MIN_COVERAGE


def level_of(total: float) -> str:
    for cut, name in LEVELS:
        if total >= cut:
            return name
    return "回避"


def _clamp(x: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, x))


def _pct_to_score(pct: float) -> float:
    """横截面分位（0~1）→ 0~100 分。分位天然就是"比多少同类强"。"""
    return _clamp(pct * 100.0)


# --------------------------------------------------------------------------- #
# ① 技术面
# --------------------------------------------------------------------------- #
def _strategy_weights() -> dict[str, float]:
    """中文策略名 → 权重。"""
    try:
        cfg = json.loads(WEIGHTS_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("读不到 %s（%s），技术面按每策略 50 分计",
                       WEIGHTS_FILE.name, exc)
        return {}
    return {s["name"]: float(s["weight"]) for s in cfg.get("strategies", [])}


def technical_dim(displays: list[str]) -> DimScore:
    """命中的中文策略名 → 技术面分。

    上游规则 Σ(权重)。150 分（三个正向策略共振）封顶到 100 —— 再多共振
    边际信息很小，不该让这一维把总分单独顶穿。
    """
    if not displays:
        # 注意 available=True：「没有形态命中」是一个**结论**（中性），不是「数据缺失」。
        # 记成缺失会把它踢出加权分母，于是一只没被选中的票靠资金面+板块面就能
        # 冲到"强烈推荐"——实测茅台这样拿到过 82 分。
        return DimScore("technical", 50.0, True, "无策略命中")

    table = _strategy_weights()
    raw = sum(table.get(d, 50.0) for d in displays)
    # 0 分 -> 50（中性）；+150 -> 100；-150 -> 0
    score = _clamp(50.0 + raw / 3.0)
    return DimScore("technical", score, True,
                    f"{len(displays)} 个策略命中，权重和 {raw:+.0f}")


# --------------------------------------------------------------------------- #
# ② 资金面（同花顺；东财在本机被拒连）
# --------------------------------------------------------------------------- #
@disk_cache("ths_fund_flow", ttl=1800)
def _fund_flow_table() -> pd.DataFrame:
    """全市场当日资金流快照，一次拿 5000 行。

    只用「即时」：3日/5日/10日排行实测跨窗口返回**完全相同**的阶段涨跌幅和
    换手率（同一个值出现在三个不同窗口里），显然不对，不敢用。
    """
    import akshare as ak

    df = ak.stock_fund_flow_individual(symbol="即时")
    if df is None or df.empty:
        return pd.DataFrame()

    def _num(s):
        """'3.42亿' / '757.38万' / '-1.39亿' → float(元)。"""
        s = str(s).strip()
        m = re.match(r"^(-?[\d.]+)\s*([亿万])?$", s)
        if not m:
            return float("nan")
        v = float(m.group(1))
        return v * {"亿": 1e8, "万": 1e4, None: 1.0}[m.group(2)]

    out = pd.DataFrame({
        "code": df["股票代码"].astype(str).str.zfill(6),
        "net": df["净额"].map(_num),
        "amount": df["成交额"].map(_num),
    })
    return out.dropna(subset=["net", "amount"])


def moneyflow_dim(code6: str, table: pd.DataFrame | None = None) -> DimScore:
    """净流入占成交额的比例，按全市场横截面分位打分。

    用比例而不是绝对额：几千万净流入对小盘股是主力进场，对茅台是零头。
    """
    tbl = _fund_flow_table() if table is None else table
    if tbl is None or tbl.empty:
        return DimScore("moneyflow", 50.0, False, "资金流数据不可用")

    row = tbl[tbl["code"] == code6]
    if row.empty:
        return DimScore("moneyflow", 50.0, False, "该股无资金流数据")

    ratio = tbl["net"] / tbl["amount"].where(tbl["amount"] > 0)
    mine = float(row["net"].iloc[0]) / float(row["amount"].iloc[0] or 1)
    pct = float((ratio.dropna() < mine).mean())
    return DimScore("moneyflow", _pct_to_score(pct), True,
                    f"净流入/成交额 {mine:+.1%}，强于全市场 {pct:.0%}")


# --------------------------------------------------------------------------- #
# ③ 基本面（排雷为主）
# --------------------------------------------------------------------------- #
@disk_cache("fin_indicator", ttl=7 * 24 * 3600)
def _fin_indicator(code6: str) -> pd.DataFrame:
    """财务分析指标，**按日期降序**返回。

    akshare 不保证行序，而下游只取第一行。不显式排序就可能把 2024 年一季度的
    ROE 当成最新值用 —— 不报错，只是排雷排了个寂寞。
    """
    import akshare as ak

    df = ak.stock_financial_analysis_indicator(symbol=code6, start_year="2024")
    if df is None or df.empty or "日期" not in df.columns:
        return df
    return (df.assign(_d=pd.to_datetime(df["日期"], errors="coerce"))
              .sort_values("_d", ascending=False)
              .drop(columns="_d")
              .reset_index(drop=True))


def fundamental_dim(code6: str) -> DimScore:
    """净资产报酬率 / 销售毛利率 / 资产负债率 三项，中性 50 上下加减。

    上游说这一维"排雷为主"——不指望它选出好公司，只指望它别让明显有问题的
    标的混进候选。所以加分保守、扣分果断。
    """
    try:
        df = _fin_indicator(code6)
    except Exception as exc:
        return DimScore("fundamental", 50.0, False, f"财务数据取不到: {type(exc).__name__}")
    if df is None or df.empty:
        return DimScore("fundamental", 50.0, False, "财务数据为空")

    latest = df.iloc[0]

    def _get(*names):
        for n in names:
            for col in df.columns:
                if n in col:
                    try:
                        v = float(latest[col])
                        if pd.notna(v):
                            return v
                    except (TypeError, ValueError):
                        continue
        return None

    roe = _get("净资产报酬率", "股本报酬率")
    margin = _get("销售毛利率")
    debt = _get("资产负债率")

    if roe is None and margin is None and debt is None:
        return DimScore("fundamental", 50.0, False, "三项指标都没取到")

    score, notes = 50.0, []
    if roe is not None:
        score += _clamp(roe, -20, 20)                 # ROE 20% -> +20
        notes.append(f"ROE {roe:.1f}%")
    if margin is not None:
        score += _clamp((margin - 20) / 2, -10, 10)   # 毛利率 40% -> +10
        notes.append(f"毛利率 {margin:.1f}%")
    if debt is not None:
        # 资产负债率 70% 以上开始扣分，90% 扣满
        score -= _clamp((debt - 70) / 2, 0, 20)
        notes.append(f"负债率 {debt:.1f}%")

    return DimScore("fundamental", _clamp(score), True, "，".join(notes))


# --------------------------------------------------------------------------- #
# ④ 板块强度
# --------------------------------------------------------------------------- #
@disk_cache("sector_strength", ttl=3600)
def _sector_returns(window: int = 20) -> dict[str, float]:
    """各板块近 `window` 日涨幅（等权），全部用本地 CSV 算，不打网络。"""
    from ..research.sector_factors import load_sector_map

    smap = load_sector_map()
    if not smap:
        return {}

    by_sector: dict[str, list[float]] = {}
    for code, sector in smap.items():
        qcode = f"{'sh' if code.startswith('6') else 'sz'}{code}"
        df = adapter.load_bars(qcode)
        if df is None or len(df) <= window:
            continue
        # df 降序：iloc[0] 最新，iloc[window] 是 window 日前
        now, then = df.iloc[0]["close"], df.iloc[window]["close"]
        if then > 0:
            by_sector.setdefault(sector, []).append(now / then - 1.0)

    return {s: float(pd.Series(v).mean()) for s, v in by_sector.items() if v}


def sector_dim(code6: str, returns: dict[str, float] | None = None) -> DimScore:
    """所属板块近 20 日涨幅在全部板块里的分位。"""
    from ..research.sector_factors import load_sector_map

    try:
        sector = load_sector_map().get(code6)
    except Exception as exc:
        return DimScore("sector", 50.0, False, f"板块表不可用: {type(exc).__name__}")
    if not sector:
        return DimScore("sector", 50.0, False, "查不到所属板块")

    rets = _sector_returns() if returns is None else returns
    if not rets or sector not in rets:
        return DimScore("sector", 50.0, False, f"板块 {sector} 无涨幅数据")

    mine = rets[sector]
    pct = float(pd.Series(list(rets.values())).lt(mine).mean())
    return DimScore("sector", _pct_to_score(pct), True,
                    f"{sector} 近20日 {mine:+.1%}，强于 {pct:.0%} 的板块")


# --------------------------------------------------------------------------- #
# ⑤ 事件（排雷，不做情绪打分）
# --------------------------------------------------------------------------- #
NEGATIVE_KW = ("立案", "调查", "退市风险", "被处罚", "警示函", "商誉减值", "业绩预减",
               "业绩变脸", "诉讼", "冻结", "违规", "问询函", "减持计划", "质押平仓")
POSITIVE_KW = ("中标", "增持", "回购", "业绩预增", "重大合同", "纳入指数", "扭亏")


@disk_cache("stock_news", ttl=3600)
def _news(code6: str) -> pd.DataFrame:
    import akshare as ak

    return ak.stock_news_em(symbol=code6)


def event_dim(code6: str) -> DimScore:
    """只在标题命中明确利空/利好词时偏离中性，其余一律 50。"""
    try:
        df = _news(code6)
    except Exception as exc:
        return DimScore("event", 50.0, False, f"新闻取不到: {type(exc).__name__}")
    if df is None or df.empty or "新闻标题" not in df.columns:
        return DimScore("event", 50.0, False, "无新闻")

    titles = [str(t) for t in df["新闻标题"].head(20)]
    neg = [k for t in titles for k in NEGATIVE_KW if k in t]
    pos = [k for t in titles for k in POSITIVE_KW if k in t]

    # 利空扣得比利好加得多：漏掉一个雷的代价远大于错过一个利好
    score = _clamp(50.0 - 15.0 * len(set(neg)) + 8.0 * len(set(pos)))
    if not neg and not pos:
        return DimScore("event", 50.0, True, f"{len(titles)} 条新闻，无关键词命中")
    parts = []
    if neg:
        parts.append("利空: " + "/".join(sorted(set(neg))))
    if pos:
        parts.append("利好: " + "/".join(sorted(set(pos))))
    return DimScore("event", score, True, "；".join(parts))


# --------------------------------------------------------------------------- #
# 汇总
# --------------------------------------------------------------------------- #
def score_one(code: str, displays: list[str] | None = None, name: str = "",
              flow_table: pd.DataFrame | None = None,
              sector_returns: dict[str, float] | None = None,
              dims: tuple[str, ...] = tuple(WEIGHTS)) -> StockScore:
    """给一只票打五维分。`code` 是 `sh600519` 或裸 6 位都行。"""
    code6 = code[2:] if code[:2] in ("sh", "sz", "bj") else code

    builders = {
        "technical": lambda: technical_dim(displays or []),
        "moneyflow": lambda: moneyflow_dim(code6, flow_table),
        "fundamental": lambda: fundamental_dim(code6),
        "sector": lambda: sector_dim(code6, sector_returns),
        "event": lambda: event_dim(code6),
    }

    got: dict[str, DimScore] = {}
    for d in dims:
        try:
            got[d] = builders[d]()
        except Exception as exc:            # 单个维度炸了不能带崩整只票
            logger.debug("%s 的 %s 维度异常: %s", code, d, exc)
            got[d] = DimScore(d, 50.0, False, f"异常: {type(exc).__name__}")

    live = {k: v for k, v in got.items() if v.available}
    coverage = sum(WEIGHTS[k] for k in live)
    if coverage <= 0:
        return StockScore(code, name, 50.0, "中性", 0.0, got)

    # 缺失维度按剩余权重重新归一 —— 不是当 0 分，见模块 docstring
    total = sum(v.score * WEIGHTS[k] for k, v in live.items()) / coverage
    return StockScore(code, name, round(total, 1), level_of(total),
                      round(coverage, 3), got)


def score_candidates(candidates: pd.DataFrame,
                     dims: tuple[str, ...] = tuple(WEIGHTS)) -> pd.DataFrame:
    """给 `funnel.rank()` 的候选表补上五维评分列。

    全市场级的数据（资金流、板块涨幅）在这里**取一次**给所有候选复用 ——
    逐只去打接口，几十只就会被限流。
    """
    if candidates.empty:
        return candidates

    flow = _fund_flow_table() if "moneyflow" in dims else None
    rets = _sector_returns() if "sector" in dims else None

    rows = []
    for _, r in candidates.iterrows():
        displays = [d for d in str(r.get("strategies", "")).split("+") if d]
        s = score_one(r["code"], displays, str(r.get("name") or ""),
                      flow_table=flow, sector_returns=rets, dims=dims)
        rows.append({
            "code": s.code, "score": s.total, "level": s.level,
            "coverage": s.coverage,
            **{f"d_{k}": round(v.score, 1) for k, v in s.dims.items()},
            "score_detail": "；".join(
                f"{k}={v.score:.0f}({v.detail})" for k, v in s.dims.items() if v.available),
        })

    out = candidates.merge(pd.DataFrame(rows), on="code", how="left")
    return out.sort_values("score", ascending=False).reset_index(drop=True)
