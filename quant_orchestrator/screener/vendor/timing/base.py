"""
择时策略基类和工厂
"""
from abc import ABC, abstractmethod
import pandas as pd
import logging
from typing import Dict, Optional, Any

logger = logging.getLogger(__name__)


class TimingResult:
    """择时结果"""
    def __init__(self):
        self.is_buy = False        # 是否为买点
        self.is_sell = False       # 是否为卖点
        self.buy_quantity = 0      # 买入数量
        self.sell_quantity = 0     # 卖出数量（包括减仓）
        self.signal_strength = 0.0 # 信号强度（0-1）
        self.support_level = 0.0   # 支撑位
        self.resistance_level = 0.0 # 压力位
        self.indicators = {}       # 指标值
        self.message = ""          # 信号说明
        self.trade_type = ""       # 交易类型：buy, add, sell, reduce
        self.add_count = 0         # 加仓次数（用于海龟等加仓策略）


class TimingStrategy(ABC):
    """择时策略基类"""
    
    def __init__(self, config):
        """初始化策略
        
        Args:
            config: 策略配置
        """
        self.config = config or {}
    
    def calculate_indicators(self, df: pd.DataFrame) -> pd.DataFrame:
        """计算指标
        
        Args:
            df: 股票数据
            
        Returns:
            添加了指标的DataFrame
        """
        return df
    
    def is_buy_point(self, df: pd.DataFrame, position: Optional[Dict] = None, cash: Optional[float] = None) -> bool:
        """判断是否为买点
        
        Args:
            df: 股票数据
            position: 持仓信息
            cash: 可用资金
            
        Returns:
            是否为买点
        """
        result = self.get_timing_result(df, position, cash)
        return result.is_buy
    
    def is_sell_point(self, df: pd.DataFrame, position: Dict) -> bool:
        """判断是否为卖点
        
        Args:
            df: 股票数据
            position: 持仓信息
            
        Returns:
            是否为卖点
        """
        result = self.get_timing_result(df, position)
        return result.is_sell
    
    def calculate_support(self, df: pd.DataFrame, key_date: Optional[str] = None) -> float:
        """计算支撑位
        
        Args:
            df: 股票数据
            key_date: 关键日期
            
        Returns:
            支撑位价格
        """
        return 0.0
    
    @abstractmethod
    def get_timing_result(self, df: pd.DataFrame, position: Optional[Dict] = None, cash: Optional[float] = None, use_prev_day_signal: bool = True) -> TimingResult:
        """获取择时结果
        
        Args:
            df: 股票数据
            position: 持仓信息
            cash: 可用资金
            use_prev_day_signal: 是否使用前一天信号（回测模式），默认True
                - True: 使用倒数第二根K线判断前一天是否突破
                - False: 使用最新K线判断当天是否突破（狩猎场模式）
            
        Returns:
            择时结果
        """
        pass


class TimingStrategyFactory:
    """择时策略工厂"""
    
    @staticmethod
    def create_strategy(strategy_name: str, config: Dict) -> TimingStrategy:
        """创建择时策略
        
        Args:
            strategy_name: 策略名称
            config: 策略配置
            
        Returns:
            择时策略实例
        """
        logger.info(f"开始创建择时策略: {strategy_name}")
        
        # [QO 移植] 原版在这里对顺势宝(macd_bollinger)做授权检查：
        #   FeatureConfigChecker() -> config/87659999.json（Fernet 加密文件名 + expire_date）
        # 那是 KHunter 的**付费订阅功能**，我们没有也不该有那个授权文件。
        # 因此顺势宝策略整个不移植，这段检查逻辑和它的构造分支一并删除。
        # 5 个择时策略这里只有 4 个，缺的就是它。

        if strategy_name == "turtle":
            logger.info("创建海龟策略实例")
            from .turtle import TurtleStrategy
            return TurtleStrategy(config)
        elif strategy_name == "rsi":
            logger.info("创建RSI策略实例")
            from .rsi import RSIStrategy
            return RSIStrategy(config)
        elif strategy_name == "bollinger":
            logger.info("创建布林带策略实例")
            from .bollinger import BollingerStrategy
            return BollingerStrategy(config)
        elif strategy_name == "support":
            logger.info("创建支撑位策略实例")
            from .support import SupportStrategy
            return SupportStrategy(config)
        else:
            logger.error(f"未知的择时策略: {strategy_name}")
            raise ValueError(f"Unknown timing strategy: {strategy_name}")
