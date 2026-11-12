"""AI 日内做T助手：实时AI主判影子通道 + 原规则审核对照；系统不下单。

实时主判：
    每个真实行情版本（约3秒数据源上限）都进入该票的AI判断队列（共享并发池），不经过三算子；
    DeepSeek读取分钟路径、盘口、龙头/ETF/大盘、连续记忆，输出形态/证据/反证/失效条件；
    所有结果独立落库，迟到结果只作研究，不推送、不进入正式信号状态机。

原规则对照：
    三个算子触发后才唤醒原AI风控；置信度<75强制PASS，推送后由人工确认、系统守止盈止损。

用法:
    py -3.12 -m quant_orchestrator.watch serve       # 网页驾驶舱 http://127.0.0.1:8765
    py -3.12 -m quant_orchestrator.watch calibrate   # 收盘后：更新分时库、重算阈值和历史胜率
    py -3.12 -m quant_orchestrator.watch report      # 成功率统计
    py -3.12 -m quant_orchestrator.watch.replay event 600111 2026-11-12 1112

配置：data/ai_watch.json（底仓票、锚定物、纪律参数、推送通道、实时AI开关）
"""
