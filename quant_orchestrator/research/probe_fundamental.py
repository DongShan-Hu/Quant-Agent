"""探测财务数据源可用性（东财被墙环境）。只读测试，不落地数据。"""
from __future__ import annotations

import time

import akshare as ak

print("akshare 版本:", ak.__version__)


def probe(name, fn, *args, **kwargs):
    t0 = time.time()
    try:
        df = fn(*args, **kwargs)
        dt = time.time() - t0
        if df is None or getattr(df, "empty", True):
            print(f"[空] {name}: 返回空 ({dt:.1f}s)")
            return None
        print(f"[OK] {name}: {df.shape} ({dt:.1f}s)")
        print(f"     列: {list(df.columns)}")
        print(f"     头1行:\n{df.head(1).to_string()}")
        print(f"     尾2行:\n{df.tail(2).to_string()}")
        return df
    except Exception as e:
        dt = time.time() - t0
        print(f"[FAIL] {name}: {type(e).__name__}: {e} ({dt:.1f}s)")
        return None


# 百度估值：日频历史估值因子
probe("baidu 市盈率TTM 全部", ak.stock_zh_valuation_baidu,
      symbol="600519", indicator="市盈率(TTM)", period="全部")
probe("baidu 市净率 近三年", ak.stock_zh_valuation_baidu,
      symbol="600519", indicator="市净率", period="近三年")
probe("baidu 总市值 近一年", ak.stock_zh_valuation_baidu,
      symbol="600519", indicator="总市值", period="近一年")

# 同花顺财务摘要：季度历史质量因子
probe("ths 财务摘要 按报告期", ak.stock_financial_abstract_ths,
      symbol="600519", indicator="按报告期")

print("\n探测完成")
