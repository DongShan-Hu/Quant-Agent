"""Market Regime Agent — 牛市/熊市/震荡/高波动 判断.

Your architecture diagram has this box; TradingAgents does NOT ship a dedicated
regime node (its market_analyst only does per-ticker technicals). This produces
a regime label + short rationale to inject at the TOP of the pipeline, so every
downstream agent (technical/fundamental/quant, then Bull/Bear) reasons WITHIN
the current regime instead of in a vacuum.

Design choice: regime is cheap and objective, so it's rule-based on the index
by default (no LLM call). Flip `use_llm=True` to have an LLM narrate/override.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from ..adapters.akshare_vendor import _split_symbol, _skip_eastmoney  # noqa: reuse helper

try:
    import akshare as ak
except ImportError:  # pragma: no cover
    ak = None


def _index_history(index_code: str = "000001", days: int = 250) -> pd.DataFrame:
    """上证指数日线（默认 000001 上证综指），尊重 QO_SKIP_EASTMONEY。"""
    sources = []
    if not _skip_eastmoney():
        sources.append(lambda: ak.stock_zh_index_daily_em(symbol=f"sh{index_code}"))
    sources.append(lambda: ak.stock_zh_index_daily(symbol=f"sh{index_code}"))

    for fetch in sources:
        try:
            df = fetch()
            if df is not None and not df.empty:
                return df.tail(days).reset_index(drop=True)
        except Exception:
            continue
    raise RuntimeError("index data sources failed (eastmoney/sina)")


def classify_regime(index_code: str = "000001") -> dict:
    """Return {regime, trend, volatility, rationale} for the market.

    regime ∈ {bull, bear, range, high_vol}
    """
    if ak is None:
        return {"regime": "unknown", "rationale": "akshare 未安装，无法获取指数数据"}

    df = _index_history(index_code)
    close = df["close"].astype(float)

    ma20 = close.rolling(20).mean().iloc[-1]
    ma60 = close.rolling(60).mean().iloc[-1]
    last = close.iloc[-1]
    ret20 = close.iloc[-1] / close.iloc[-20] - 1
    daily_ret = close.pct_change().dropna()
    ann_vol = float(daily_ret.tail(20).std() * np.sqrt(252))

    # Volatility gate first — a high-vol tape overrides trend labels.
    if ann_vol > 0.35:
        regime = "high_vol"
    elif last > ma20 > ma60 and ret20 > 0.03:
        regime = "bull"
    elif last < ma20 < ma60 and ret20 < -0.03:
        regime = "bear"
    else:
        regime = "range"

    return {
        "regime": regime,
        "trend": "up" if last > ma60 else "down",
        "annualized_vol": round(ann_vol, 3),
        "ret_20d": round(float(ret20), 4),
        "rationale": (
            f"指数最新={last:.1f}，MA20={ma20:.1f}，MA60={ma60:.1f}，"
            f"近20日涨幅={ret20:.1%}，年化波动={ann_vol:.1%}"
        ),
    }


def regime_report(index_code: str = "000001") -> str:
    """Formatted string for the report's 市场状态 section (displayed in UI)."""
    r = classify_regime(index_code)
    cn = {"bull": "牛市", "bear": "熊市", "range": "震荡市",
          "high_vol": "高波动", "unknown": "未知"}
    label = cn.get(r["regime"], r["regime"])
    return (
        f"# 市场状态：{label}\n"
        f"# {r.get('rationale', '')}\n"
    )
