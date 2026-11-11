"""逐股分档滑点的撮合器.

**为什么需要**：qlib 的 `Exchange` 只有全局的 `open_cost`/`close_cost`，
所有股票一个滑点。扩到全市场后这个假设会致命 —— 沪深300 大盘股按 0.1% 滑点
大致成立，日成交额几百万的小盘股真实冲击成本可能是它的 5~10 倍。
用一个统一滑点回测小盘策略，赚的都是假钱。

滑点属于**价格冲击**，不是佣金，所以作用点是成交价而不是费率。
`Exchange.get_deal_price()` 正好是这个钩子：买单往上推、卖单往下压。

用法（把它当 exchange 配置传给 backtest_daily）:

    exchange_kwargs = {
        "exchange": {
            "class": "TieredSlippageExchange",
            "module_path": "quant_orchestrator.research.exchange",
            "kwargs": {
                "slippage_map": {"SH600519": 0.0005, ...},
                "default_slippage": 0.003,
                "limit_threshold": 0.095, "deal_price": "close",
                "open_cost": 0.0005, "close_cost": 0.0015, "min_cost": 5,
            },
        },
    }
"""

from __future__ import annotations

import numpy as np

from ..log import get_logger

logger = get_logger(__name__)


def build_exchange_cls():
    """延迟导入 qlib，避免模块 import 期就把 qlib 拉起来。"""
    from qlib.backtest.decision import OrderDir
    from qlib.backtest.exchange import Exchange

    class TieredSlippageExchange(Exchange):
        """按股票分档施加滑点的 Exchange。

        `slippage_map` 缺失的股票用 `default_slippage` —— 缺省值刻意设得**偏保守**，
        因为查不到流动性的票通常就是最差的那批。
        """

        def __init__(self, *args, slippage_map: dict[str, float] | None = None,
                     default_slippage: float = 0.003, **kwargs):
            super().__init__(*args, **kwargs)
            self.slippage_map = dict(slippage_map or {})
            self.default_slippage = float(default_slippage)
            self._applied = 0

        def get_deal_price(self, stock_id, start_time, end_time, direction,
                           method="ts_data_last"):
            px = super().get_deal_price(stock_id, start_time, end_time,
                                        direction, method=method)
            if px is None:
                return px
            try:
                pxf = float(px)
            except (TypeError, ValueError):
                return px
            if not np.isfinite(pxf) or pxf <= 0:
                return px

            slip = self.slippage_map.get(stock_id, self.default_slippage)
            if slip <= 0:
                return px
            self._applied += 1
            # 买入被推高、卖出被压低 —— 两个方向都对自己不利，这才是冲击成本
            return pxf * (1 + slip) if direction == OrderDir.BUY else pxf * (1 - slip)

    return TieredSlippageExchange


# 供 init_instance_by_config 按 module_path 引用：qlib 会 import 本模块后取这个名字
def __getattr__(name):
    if name == "TieredSlippageExchange":
        return build_exchange_cls()
    raise AttributeError(name)
