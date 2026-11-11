"""AI 日内做T助手（按用户的设计文档「AI日内T+0交易策略」实现，模式A：推送 + 人工下单，系统不下单）。

四层漏斗：
    1. 数据采集层   每 3 秒轮询：底仓股 + 对标龙头 + 行业ETF + 指数（腾讯免费接口）+ 个股资讯
    2. 量化硬规则层 三个算子（急跌错杀 / 龙头补涨 / 脉冲衰竭），阈值按每只票自己的分时历史每日校准
    3. AI 风控裁判层 规则触发才唤醒 DeepSeek，读上下文排雷；置信度 < 75 一律 PASS
    4. 执行与守卫层 飞书/企微/Server酱 推送卡片 → 你在网页点「已成交」→ 状态机盯止盈 / 止损 / 14:52 强平

用法:
    py -3.12 -m quant_orchestrator.watch serve       # 网页驾驶舱 http://127.0.0.1:8765（同时盯盘）
    py -3.12 -m quant_orchestrator.watch calibrate   # 收盘后：更新分时库、重算阈值和历史胜率
    py -3.12 -m quant_orchestrator.watch report      # 成功率统计

配置：data/ai_watch.json（底仓票、锚定物、时间窗口、纪律参数、推送通道）
"""
