# Quant Agent 协作规则与有效决策

> 本文件面向所有接入本仓库的 AI 助手与开发者。**先读完本文件与 `当前状态.md`，再看代码或下结论。**
> 历史与被替代决策全量存档见 [`docs/决策记录.md`](docs/决策记录.md)；实施与验证事实见 [`当前状态.md`](当前状态.md)。

---

## 一、当前有效决策（仅记录用户明确确认的内容）

### D-001｜建立“防 AI 决策遗忘”机制与三步强制流程
- 状态：有效
- 日期：2026-11-14
- 适用范围：全仓库所有 AI 对话、研究与开发改动
- 决定：根目录使用 `AGENTS.md` 维护当前有效决策、`当前状态.md` 记录五级实施事实、`docs/决策记录.md` 存完整历史，同时配置 `CLAUDE.md` 与 `GEMINI.md` 规则入口；严格执行“开工先读 → 改动前核对防冲突 → 收工更新文档并输出五行交接回执”。
- 原因：此前多轮让不同 AI 优化时频繁遗忘已确认约束、把未验证假设当事实、重复提出已否决方案。
- 用户原话：`"之前决策失忆的问题你可以先这么弄，这个是必定要先做的"`
- 替代关系：无

### D-002｜实时影子 AI（`LiveShadow`）定位纯信号工具，不做交易成本底线拦截
- 状态：有效
- 日期：2026-11-14
- 适用范围：`quant_orchestrator/watch/live_brain.py`、`quant_orchestrator/watch/static/app.js`
- 决定：影子通道不做 `expected_space_pct > 往返成本(0.30%)` 的准入拦截，允许模型自由产出 `CANDIDATE` 供盘中参考（前端最多做弱提示，不隐藏或否决信号）；交易成本扣除留在事后评价与回测（`replay.evaluate_shadow_outcomes`）中计算。
- 原因：用户明确将影子通道作为辅助信号观察工具，不希望用固定手续费阈值拦死短线信号。已否决方案：在 `parse_verdict()` 直接因预期空间不足往返成本拦截 `CANDIDATE`。
- 用户原话：`"3 只是信号工具，不用成本底线。"` / `"3. “只是信号工具，不用成本底线” 认可"`
- 替代关系：无

### D-003｜现阶段做 T 暂不强制校验底仓股数，允许 `base_volume = 0` 运行
- 状态：已被 D-017 部分替代（线上 4 只标的已按 2 万元整手配置默认底仓/单笔做 T 股数，引擎底层仍兼容 `base_volume = 0` 新标的）
- 日期：2026-11-14
- 适用范围：`quant_orchestrator/watch/engine.py`（`confirm` 与实盘风控）
- 决定：允许配置文件中 `base_volume = 0`、`t_volume_limit = 0` 正常运行，未配置真实底仓时不拦截正/倒 T 信号或确认动作；待后续用户配置好底仓后再启用可用股数与 A 股 T+1 卖股校验。
- 原因：用户目前以观察信号与打磨系统为主，尚未绑定真实持仓底仓数量。已否决方案：立即阻断 `base_volume = 0` 标的做倒 T 确认。
- 用户原话：`"还是因为做T可以先不考虑底仓，后续再配"`
- 替代关系：线上 4 只标的股数配置已被 `D-017` 替代；未设底仓（`base_volume = 0`）的宽松兼容逻辑仍保留

### D-004｜驾驶舱改造范围不包含独立模拟盘 `paper/intraday.py`
- 状态：有效
- 日期：2026-11-14
- 适用范围：`quant_orchestrator/watch/` 与 `quant_orchestrator/paper/intraday.py` 边界
- 决定：围绕 AI 日内做 T 驾驶舱（`watch/`）的改造不改动 `quant_orchestrator/paper/intraday.py`，也不强行跨模块统一两者的“正T/倒T”术语定义；`paper/intraday.py` 相关问题作为其他独立模块问题留存记录，不混入当前施工。
- 原因：用户认为两套模块各自独立，`paper/intraday.py` 的术语冲突属于另一条线的问题，不纳入驾驶舱修补范围。已否决方案：联动修改 `paper/intraday.py`。
- 用户原话：`"第六 第一条我不认可不管驾驶舱，你可以理解为那是一个其他错误"`
- 替代关系：无

### D-005｜修复驾驶舱三项实锤代码 Bug（乱序覆盖、MFE 伪胜率、前后端字段错配）
- 状态：有效
- 日期：2026-11-14
- 适用范围：`quant_orchestrator/watch/{live_brain.py,engine.py,replay.py,journal.py,server.py}`、`quant_orchestrator/watch/static/app.js`
- 决定：
  1. `LiveShadow.collect()` 增加按标的全局最大已返回 `sequence` 单调校验，阻止跨批滞后结果误标 `current=1` 并覆盖 `memories`，同时把 `collect_live` 与 `payload()` 的状态读写纳入安全锁边界；
  2. `replay.grade_forwards()` 将 `fwd_{5,15,30}m_pct` 改为未来固定分钟到期收盘方向收益，最大有利极值只保留在 `fwd_*m_favorable_pct`，且不对 `PASS`（`direction="NONE"`）按做多评分；
  3. 打通前端与后端接口错配：`timeline`（显示时间戳与内容）、`push_log`（显示 `title`/`error`/`ms`）、`verdict-box`（读取 `confidence` 与 `note`）、所有动作按钮回显后端报错详情。
- 原因：2026-11-13 实盘库已证存在 7,948 条乱序中 4,296 条误标 `current=1`、MFE 指标把 98.1% 假正收益当参考掩盖 `-31.62%` 真实路径亏损、网页关键区域空白且按钮错误被静默吞掉。
- 用户原话：`"第一、最致命的现存 Bug（代码与接口错配、乱序污染、伪胜率）我认同"`
- 替代关系：无

### D-006｜`LiveShadow` 接入 API 异常退避熔断与输出上限扩容（防 JSON 截断）
- 状态：有效
- 日期：2026-11-14
- 适用范围：`quant_orchestrator/watch/live_brain.py`、`settings.py`、`static/app.js`
- 决定：当连续遇到 `429`/`402` 或连续超时/非 JSON 返回时启用指数退避熔断（暂停自动投递并在前端标红具体故障原因与手动恢复入口）；同时调高 `live_ai_max_tokens`（摆脱 700 token 硬上限导致截断）并精简输出字段冗余文案。
- 原因：2026-11-13 实盘库中出现 3,077 次 `429/402` 错误仍每 3 秒硬撞接口，且 1,923 次 `"AI回复不是JSON"` 中有 1,842 次（95.8%）因卡死 `completion_tokens=700` 被腰斩截断。
- 用户原话：针对退避熔断与扩容 `live_ai_max_tokens` 方案明确确认 `"这个可以"`
- 替代关系：无

### D-007｜修复 `confirm()` 止盈止损落库、跨日未平仓提醒与实盘账单扣费口径
- 状态：有效
- 日期：2026-11-14
- 适用范围：`quant_orchestrator/watch/engine.py`、`journal.py`、`settings.py`、`data/ai_watch.json`
- 决定：`confirm()` 改价重算后的 `target`/`stop` 必须同步写回 SQLite 并补齐 `position["op"]`；`new_day()` 扫描前序交易日仍为 `IN_POSITION` 的做 T 单并在前端与时间线高亮提醒了结，不再静默清零成 `IDLE`；`journal.report()` 计算 `real_net` 时扣除往返费用并清理无效静态字段 `cost_round_trip: 0.0015`。
- 原因：避免重启后读取旧触发价止盈止损或丢失隔夜未平单，且对齐全库“成本不得用写死旧常数”的铁律。
- 用户原话：`"第四也认可"`
- 替代关系：无

### D-008｜驾驶舱界面语义统一、本地图表化、热重载完善与局域网安全防护
- 状态：有效
- 日期：2026-11-14
- 适用范围：`quant_orchestrator/watch/static/{app.js,index.html,style.css}`、`engine.py`、`server.py`
- 决定：
  1. 全站统一 A 股红绿语义（涨/买/正T/托单优势/盈利红 `--up`，跌/卖/倒T/卖压/亏损绿 `--down`，状态达标用青蓝 `--accent`）；**分时主图“底仓”整条曲线、区域渐变、右侧现价标及图例色块严格以最新股价涨跌为准（`< 0` 全绿 `#00DC82`，`>= 0` 含平盘 `0.00%` 与初始默认全红 `#FF3B4E`），严禁出现白色 `#E2E8F0` 回退，且实盘盘中优先取实时 `quote` 最新股价计算**；
  2. 正常 `PASS` 不再标“已过期/淘汰”，改标“观望 (PASS)”；筛选文案 `全部 (含 WAIT)` 改为 `全部 (含 PASS)`；
  3. 价格模式龙头芯片标真实价格或加注“折算”；VWAP 偏离带改动态均线曲线；`lightweight-charts@4.2.0` 落地本地 `static/` 去 CDN 依赖；3 秒 SSE 改签名比对局部更新防选区/滚动重置；`PUSH_FIELDS` 补全 `email_smtp_host`/`email_smtp_port`；
  4. `_maybe_reload_config()` 支持增删改股票与全局参数热同步；`payload()` 彻底脱敏 Webhook URL；`--lan` 模式支持可选访问口令鉴权（本地 `127.0.0.1` 默认保持免密便捷访问）；
  5. **同花顺视角早/尾盘集合竞价、边缘防裁切、分时量能读数与半透明浮层**：
     - 盘前/休市开启 `allow_preview_minutes=True` 时对不足 240 根的最近交易日自动以腾讯分钟线补全 `242` 根完整同花顺序列（还原 `09:30` 开盘竞价及 `14:57–15:00` 尾盘竞价），不改写规则底层 `prev_days`；
     - 盘中 `09:15–09:29`（3s 轮询）与 `14:57–14:59` 实时抽取虚拟撮合价落入 `auction_points` 表并在 `15:00–15:03` 收盘撮合结算窗内快刷终盘分钟线（永不污染 `frames`/三算子，且 `vol=0` 防累计量拉爆坐标）；
     - 前端取消 `fixLeftEdge: true`，动态计算 `>= 22px` 左右边缘缓冲 `pad` 与 `minimumHeight: 30` 防 `09:30`/`15:00` 裁切，绘制 `09:30 竞价`/`早盘竞价`/`11:30|13:00`/`尾盘竞价` 区间标识；
     - 统一分时 `pt.vol`（股）按 `fmtShou(shares/100)` 转真实**手数**、成交额与相对均量倍数，在量能副图（`app.layers.volume`）增加分隔虚线、左侧 `峰值`/`半高` 标尺与 `#chart-vol-readout` 实时胶囊，并在 `#chart-tooltip` 展示 `分钟成交`/`额/均量`，悬浮窗保持高透毛玻璃（`rgba(8, 11, 18, 0.28)` + `blur(2px)` + 文字阴影）避免遮挡下方K线与分时线。
- 原因：消除视觉矛盾、误导文本、交互打断、边缘时间与早/尾盘竞价缺失、量柱不可读及局域网暴露风险。
- 用户原话：`"第五点我也都认可 第六点也认可"` / `"以最后（最新股价为准）比如最新是涨的就是红的，最新是跌的就是全部绿色 就是底仓的颜色不要是白色的"` / `"早早尾盘 竞价也得出来吧，参考同花顺"` / `"看不到K柱的量啊，不知道是多少你看看怎么显示合理一些"` / `"再半透明一些"`
- 替代关系：无

### D-009｜`LiveShadow` 热加载新闻、缓存并发锁与断档序号恢复修复
- 状态：有效
- 日期：2026-11-14
- 适用范围：`quant_orchestrator/watch/live_brain.py`、`quant_orchestrator/watch/feed.py`
- 决定：
  1. 修复 [live_brain.py](quant_orchestrator/watch/live_brain.py#L336-L344) `_refresh_news()` 闭包捕获初始 `codes` 的缺陷，每次刷新动态读取 `settings.symbols_of` 以支持热新增标的；
  2. 修复 [feed.py](quant_orchestrator/watch/feed.py#L106-L132) `_news_cache` 无线程锁且失败结果缓存 900s 的问题（加互斥锁、失败不长期缓存）；
  3. 修复 `LiveShadow.reset_day()` 用 `limit=60` 记录数推算 `sequence` 导致重启重号与乱序，改为从 SQLite `MAX(sequence)` 单调续接。
- 原因：避免热添加标的缺失新闻、并发线程污染缓存与重启后 `sequence` 回绕。
- 用户原话：`"003没问题"`
- 替代关系：替代待确认项 `S-003`

### D-010｜`LiveShadow` 极致压缩输入输出 Token 消耗与耗时（保留高 `max_tokens` 安全线）
- 状态：有效
- 日期：2026-11-14
- 适用范围：`quant_orchestrator/watch/live_brain.py`、`quant_orchestrator/watch/settings.py`
- 决定：在保持 `D-006`（`live_ai_max_tokens` 留足安全余量防 JSON 截断）的前提下，进一步极致压缩 `trim` 输入与输出 Schema：
  1. 将 `recent_bars` 冗长字典数组（2026-11-13 `hr=14` 样本 `6,383` 字符中仅 `recent_bars` 就占 `3,402` 字符）压成紧凑行表，裁剪重复字段并精简 `hypothesis_log`、`anchors` 与 `SYSTEM_PROMPT`；
  2. 压缩输出 JSON 冗余描述字段以降低 `completion_tokens`（此前均耗 ~`600` tok）与超时/429 占用，同时在工程上明确区分“缩 Token 已做到位”与“网关/模型本身固有耗时”。
- 原因：用户明确认可“策略本身需要实时参考”，要求尽可能压低输入输出 Token 与单次推理时间，后续若切换更低延迟模型可直接沿用精简协议。
- 用户原话：`"尽量得去缩减token输入输出时间，本身策略是对的，只是确实是模型问题"`
- 替代关系：吸收并明确 `S-001` 中的“极致降 Token”方向

### D-011｜三算子工程修复、偏离封顶与低振幅动态高胜率适配
- 状态：有效
- 日期：2026-11-14
- 适用范围：`quant_orchestrator/watch/{rules.py,indicators.py,history.py,settings.py,engine.py}`、`watch/static/app.js`
- 决定：
  1. **工程修复**：对齐 `rules.checks()` 与 `rules.evaluate()` 判定口径；修复 `indicators.ma20_5m` 跨夜连接跳变；修复 `history.outcome()` 对 `14:52` 及之后触发分钟的回测边界；`OP3`（脉冲衰竭）增加 `chg >= 0`，禁止深水低开反抽误报高抛；
  2. **阈值封顶与低振幅适配**：纠正对 [`LESSONS.md`](LESSONS.md#L750) `3.6%/7.2%`（保本需抓住日振幅的比例）的误读，给校准后 `|vwap_bias|` 设置合理封顶（`<= 0.60%`），避免 `002555` 被拉宽饿死或 `600111` 在 `+0.63%` 被 `+0.67%` 卡门外；默认 `rsi_oversold` 由 `25` 调至 `30`；按标的近期中位日振幅自动分档配 `TP/SL`（日振幅中位 `< 3%` 配 `0.7% / 1.0%`，高波维持 `1.1% / 1.5%`，配置显式覆写优先）；
  3. **双成本与样本风险披露**：`calib` 与评价报告同时核算并展示限价口径（`slippage=0`，2 万约 `0.10%`）与含滑点口径（`0.30%`）净收益；同时拒用 `R-003`“纯裸 `dev=0.4%~0.5%` + 窄止损”方案，并对小样本或近期弱回归标的（如 `002594`）给出明确警示。
- 原因：实盘复盘证实周五 `600111 10:11` 与 `002555` 主要受“偏离阈值向宽失控 + 低振幅沿用 `1.1%` 止盈”阻塞，分档匹配与限价对比兼具操盘逻辑和统计约束。
- 用户原话：`"这个好 / S-002怎么胜率高，你看着来操作，只要你是合理的符合操盘逻辑就行"`
- 替代关系：替代待确认项 `S-002`

### D-012｜`LiveShadow` 单票严格单飞、去五档噪音指纹与信息无损保障
- 状态：有效
- 日期：2026-11-14
- 适用范围：`quant_orchestrator/watch/live_brain.py`、`quant_orchestrator/watch/engine.py`、`tests/test_live_shadow.py`
- 决定：
  1. **单票严格单飞 + 最新快照覆盖排队**：同一只标的同时最多允许 1 个在途 LLM 请求，推理期间到达的新行情只覆盖待测最新快照，当前请求落盘并更新 `memory` 后立即携完整连续记忆发起下一轮；
  2. **去五档挂单微动噪音但保留传参完整**：`market_fingerprint()` 剔除一两手五档盘口抖动，避免无意义队列轰炸；同时与 `D-010` 紧凑格式配套通过单元测试校验，确保传给 AI 的核心信息（价格、涨跌、VWAP/偏离、量能、RSI、高低回撤速度、买一/卖一/托单比、龙头/ETF/大盘同步状态、分时序列、`memory`、`news` 与去冗余 `hypothesis_log`）100% 无损可读。
- 原因：消除多请求并发持旧记忆互不知情的因果断裂与配额浪费，同时响应用户对压缩后信息质量的硬要求。
- 用户原话：`"S-001你要保证你这么做token 输入的信息 没有问题就行 就是信息不会有问题就行"` / `"然后你就做吧"`
- 替代关系：替代待确认项 `S-001`

### D-013｜驾驶舱设置中心（本机 Magpie 级联、A+B 故障切备、推送拆分与 Apple Dark Pro 看板）
- 状态：有效
- 日期：2026-11-14
- 适用范围：`quant_orchestrator/watch/{llm.py,live_journal.py,settings.py,server.py,engine.py,live_brain.py}`、`quant_orchestrator/watch/static/{index.html,style.css,app.js}`
- 决定：
  1. **推送与设置分离、邮箱与通知整合**：顶栏拆分为 `#btn-push`（推送）与 `#btn-settings`（系统设置），`#settings-modal` 内设「模型与故障切换」「Token 与额度看板」「通知与 QQ 邮箱」三页签，统一安全管理邮件/Webhook 与 AI 路由且绝不明文回传敏感凭据或原始账号邮箱；
  2. **本机 Magpie 直连级联与 Token/额度看板**：直连本机 Magpie（`http://127.0.0.1:3425`）探测厂商、16+ 模型与托管账号配额/周期窗口，支持“先选厂商再选模型”级联下拉、`live_ai_model` 与正式裁判 `model` 同路/独立双配，以及实时测速校验；
  3. **A+B 双轨切备**：支持 **A 手动**随时切换并热生效（`POST /api/settings/ai` 写回 `data/ai_watch.json` 并热重载引擎、清零熔断），并支持用户显式开启 **B 自动**在 `429`/`402`/3连熔断触发时自动切备与一键「恢复主用」（`/api/settings/ai/restore_primary`），绝不擅自切往未配置模型；
  4. **Apple Sequoia Dark Pro 视觉与 Bento 看板**：设置弹窗与全局材质采用苹果暗黑磨砂玻璃（Graphite Obsidian、`--specular` 顶边微光、iOS `.apple-switch`、macOS 存储构成条、SVG 环形额度表、双堆叠柱状趋势图交互联动、路由拓扑条、Apple Blue `:focus-visible` 消除默认橙框，严格维持 `D-008` A 股红涨绿跌走势与禁白约束）。
- 原因：解决原本需手工改代理配置、难以可视化掌握多厂商限额与 Token 消耗、熔断后无主备热切换入口以及找不到邮箱通知设置的问题，同时按用户审美统一对齐苹果暗黑高阶质感。
- 用户原话：`"选择一个设置的界面...可以选择本地的模型厂商、以及模型...类似于token看板...邮箱之类的...熔断/耗尽后的切换方式：ab都要 推送和设置分开吧"` / `"看板设计的好看一些啊 / 配色也是 / 你参考一下苹果的设计"`
- 替代关系：无

### D-014｜项目运行边界：仅运行「实盘做T工作台」(`watch/`, `:8765`)，其余驾驶舱与子系统冷藏停用
- 状态：有效
- 日期：2026-11-14
- 适用范围：全仓库服务启停与模块范围边界
- 决定：当前仅运行并维护 **`quant_orchestrator/watch/`（`QUANT·T0 // 实盘做T工作台`，`http://127.0.0.1:8765/`）**；仓库其余部分（`ui/` Streamlit「决策驾驶舱」、`paper/` 模拟盘、`pipeline.py`、`screener/` 等）按“冷藏项目”原地封存，不再启动、不新开服务进程。
- 原因：用户明确聚焦实盘做T工作台单一主线，停用其他驾驶舱入口。
- 用户原话：`"那个驾驶舱得停掉他，不能再跑了 / 你就当是一个项目冷藏项目搁那放着就行，不要启动了 / 目前只跑实盘做T工作台"`
- 替代关系：强化并扩展 `D-004` 的隔离边界

---

### D-015｜做 T 出场升级为「三段式跨日护栏纪律」（日内严守止损 + 尾盘幸存单不强平 + 隔夜防毛刺宽护栏）
- 状态：有效
- 日期：2026-11-16
- 适用范围：`quant_orchestrator/watch/{settings.py,history.py,brain.py,engine.py,static/index.html,static/app.js}`、`data/ai_watch.json`、`tests/test_ai_watch.py`
- 决定：将做 T 出场纪律从“一律 `14:52` 尾盘强平”升级为三段式跨日护栏（配置项 `overnight_hold_enabled: true`、`overnight_stop_loss: 0.020`、`overnight_sl_start_at: "09:40"`、`overnight_max_days: 2`）：
  1. **Day 0 日内（`09:30–14:52`）**：严守日内硬止损（低波 `-1.0%` / 标准 `-1.5%`）与止盈（`+0.7%` / `+1.1%`），日内已触发止损的单绝不留过夜；
  2. **Day 0 尾盘（`14:52`）**：未触止损的幸存持仓不强平，保持 `IN_POSITION` 跨日结转（`weak_reversion` 标的如 `002594` 仍附弱均值回归警示；将 `overnight_hold_enabled` 设为 `false` 时保留旧强平行为）；
  3. **Day 1+ 隔夜护栏**：`09:30` 起全天盯盘止盈 `target`；`09:40` 前屏蔽开盘毛刺止损，`09:40` 起执行放宽止损 `max(orig_sl, 0.020)`（`-2.0%`）；最多顺延持有 `overnight_max_days = 2` 个交易日，超期未平于 `14:52` 尾盘了结；`overnight_positions` 非空期间拦截同标的重复新开仓信号。
- 原因：纯跨日持仓可避免优质单在 `14:52` 割在低点，但若不设边界会放大弱势股隔夜尾部风险；三段式护栏兼顾幸存单修复与风险封顶。
- 用户原话：`"二、最佳解决方案：「日内严守止损 + 尾盘幸存单不强平 + 隔夜防毛刺宽护栏」 / 那按这个改一下"`
- 替代关系：替代原固定 `14:52` 一刀切强平默认规则（保留 `overnight_hold_enabled` 开关兼容回退）

---

### D-016｜修正裁判正/倒T上下文、A+B 双轨放行与强确认、对标相关度实时脱钩
- 状态：有效
- 日期：2026-11-16
- 适用范围：`quant_orchestrator/watch/{settings.py,rules.py,brain.py,live_brain.py,notify.py,engine.py,static/index.html,static/app.js}`、`data/ai_watch.json`、`tests/test_ai_watch.py`
- 决定：针对 2026-11-13 实盘触发零自动放行与锚定标的偶发失真，落实三项协同改造：
  1. **裁判提示词与上下文纠偏（`brain.py`）**：严格区分 `BUY_T`（急跌企稳/补涨）与 `SELL_T`（脉冲衰竭高抛），禁止以“龙头仍红/底仓滞涨补涨”为由否决倒 T；`【历史回测】` 补入零滑点限价净收益 `avg_net_limit` 与 `D-015` 三段式跨日护栏说明，消除短样本误扣分；
  2. **A+B 双轨放行与人工强确认**：`ai_min_score` 由 `75` 调低至 `60`（`>= 60` 自动入 `PENDING` 并推送）；新增 `notify_on_rule_pass: true`，硬规则触发且基础硬风控（状态 `IDLE`、报价新鲜未漂移、非涨跌停、覆盖成本）均通过但 AI `< 60` 或 `PASS` 时，保持 `IDLE` 与 DB `PASS` 不阻塞后续触发，发送 `⚠️` 规则预警并在前端 `.verdict-box` 提供「忽略AI · 我已成交」表单（`can_force_confirm` + `Engine.confirm()` 直接建仓）；
  3. **对标联动度实时计算与低相关自动脱钩**：`rules.align()` 滚动计算近 60 分钟组合相关系数 `l_corr`/`e_corr`；低相关（`e_corr < 0.20`、`l_corr < 0.25` 且大盘无急跌）时在 `OP1` 豁免对应锚点，在 `OP3` 仅当双锚点低相关且自身显著超买（`dev >= +1.5%` 且 `RSI >= 75`）时放行 `indep_exhaust`（`evaluate()` 与 `checks()` 严格一致）；同时将实时联动度标签透传至 `brain`、`live_brain`、`/api/state` 与前端 `renderAnchors()`。
- 原因：解决周五 `600111` 倒 T 被误杀、“AI 打 58~68 分卡死”以及“错误/脱钩对标拖累信号”的实盘痛点。
- 用户原话：`"好的， / 能不能既要方案a也要b / 要是龙头选的不对，还有对标的不对，这个问题感觉也很严重"`
- 替代关系：调整原 `ai_min_score: 75` 单轨一票否决（见 `D-001` 前期初始设定）

---

### D-017｜配置 4 只标的 2 万元整手默认股数（1300/600/300/1500 股）并打通全链路统计与确认预填
- 状态：有效
- 日期：2026-11-16
- 适用范围：`data/ai_watch.json`、`quant_orchestrator/watch/{settings.py,engine.py,notify.py,journal.py,static/index.html,static/app.js}`、`tests/test_ai_watch.py`
- 决定：
  1. 在 `data/ai_watch.json` 为 4 只标的配齐约 ¥20,000 整手 `base_volume` / `t_volume_limit`：`002555` 三七互娱 `1300` 股、`600111` 北方稀土 `600` 股、`002594` 比亚迪 `300` 股、`002724` 海洋王 `1500` 股（`settings.DEFAULT` 对应写入 `t_volume_limit` 且保留 `base_volume = 0` 兼容单测及新增票）；
  2. `engine.py` 新增 `_default_shares()` 在 `on_verdict()`、`new_day()`、`confirm()`、`payload()` 统一继承并落盘默认股数，不传 `shares` 确认时自动继承 `t_volume_limit` 并校验超限与整百股；`payload()` 为每个标的暴露 `base_volume`/`t_volume_limit`/`default_shares` 及完整 `signals` 成交/盈亏字段；
  3. `notify.py` 信号与预警卡显示建议做 T 股数与名义金额；`journal.report()` 新增实盘累计净盈亏元数及 `60~75` 置信度分档；前端 `app.js`（`?v=29`）确认框 `#confirm-sh` 自动预填默认股数，并在持仓与跨日盯盘卡片实时展示股数与浮动盈亏元数。
- 原因：实现盘中“点确认免手敲股数 + 超底仓防呆校验 + 胜率与盈亏金额准确统计”。
- 用户原话：`"你觉着可以吗？我觉着需要每只票约 20,000 元整手默认股数（1300 / 600 / 300 / 1500 股） 配好，方便我后期做统计和胜率面板"`
- 替代关系：部分替代 `D-003`（线上 4 只票从 `0` 股切换为实配整手股数；代码层仍兼容 `base_volume = 0`）

### D-018｜放宽追价漂移、微漂转预警可强确认，并拆分正式（`codex/gpt-5.6-luna`）与影子（`marvis` 6000 token）路由
- 状态：有效
- 日期：2026-11-16
- 适用范围：`data/ai_watch.json`、`quant_orchestrator/watch/{settings.py,llm.py,engine.py,notify.py,static/index.html,static/app.js}`、`tests/test_ai_watch.py`
- 决定：
  1. `max_price_drift` 从 `0.003`（`0.30%`）调至 `0.005`（`0.50%`）；同时将 `engine.on_verdict()` 拦截拆为 `fatal_reason`（状态变更/过期/涨跌停/耗时超限/极端漂移 `> max(2*max_price_drift, 1.0%)`）与 `soft_reason`（温和漂移 `0.50%~1.0%` 或跨分钟 `op not in r.fired`），遇到 `soft_reason` 不自动入 `PENDING` 但保留 `can_force_confirm=true` 并照常推送 `⚠️` 待复核通知（`notify.rule_warn_message()` 与 `app.js` `?v=31` 明确区分低分预警与 AI 达标漂移复核）；
  2. 正式裁判 `model` 切至 `codex/gpt-5.6-luna`（实测 `~5.6s / 156 tokens`、`ai_max_tokens=3200`、`ai_timeout_sec=30s`）；实时影子 `live_ai_model` 保持 `marvis/deepseek-v4-1-flash-261017` 并把 `live_ai_max_tokens` 扩至 `6000`、`live_ai_timeout_sec`/`live_ai_max_latency_sec` 扩至 `30s`（修复早盘 `3200` 思考链截断误切 `codearts` 问题）；`ai_fallback_model` 设为 `marvis/deepseek-v4-1-flash-261017`（同一网关下 `live` 与 `formal` 各自独立时，影子切备不再拖累正式模型）。
- 原因：解决 2026-11-16 早盘“海洋王 `10:26` `82` 分信号因 11.5 秒等待漂移 `+0.38%` 被静默掐死（随后冲到 `+1.14%` 止盈）”及 “`marvis` 3200 截断拖累正式频道切去 20 秒超慢 `codearts`”两项实锤痛点。
- 用户原话：`"1和2的强烈建议先做一下，然后在仔细给我讲剩下的要改的建议"`
- 替代关系：调整 `D-006` 的 `3200` 输出上限为 `6000` 并细化 `D-013` / `D-016` 的双通道路由与漂移复核机制

### D-019｜算子三【脉冲衰竭】增加“早盘高点后局部波段高点条件兜底”（防开盘尖刺锁死全天倒 T）
- 状态：有效
- 日期：2026-11-16
- 适用范围：`quant_orchestrator/watch/{indicators.py,rules.py}`、`tests/test_ai_watch.py`
- 决定：日常倒 T 仍严守 `day_high` 高胜率回落口径（`-0.5% ~ -0.1%`）；仅当满足全部条件——① `day_high_age >= 15`（当日最高点出现在 `>= 15` 分钟前）、② 当前二次脉冲涨幅 `chg >= +3%`、③ 分时偏离 `dev >= +1.2%`、④ 距全天高点已跌出 `-0.5%`（`pullback < -0.005`）时——才改用“当日高点出现之后近 30 分钟局部波段高点（`wave_high`）”的回落幅度（`-0.5% ~ -0.1%`）判定 `脉冲衰竭`（`rules.evaluate` 与 `rules.checks` 共享 `_op3_wave_fallback_mask` 保持严格一致）。
- 原因：解决 2026-11-16 `002724` 海洋王 `09:31–09:32` 开盘尖刺后、`09:46` 二次冲高 `+7.46%`（`dev=+1.96%`）却被全天高点锁死导致随后暴跌无法高抛的问题，同时通过 `chg>=+3% / dev>=+1.2%` 门槛避免弱反抽稀释 11 天 `82.4%` 历史胜率。
- 用户原话：`"做下这个"`（确认上述条件兜底方案）
- 替代关系：增量补充 `D-011` 中 `OP3` 判定（保留 `chg >= 0` 等全部原有纪律）

### D-020｜早盘交易窗口由 `09:35-10:30` 延至 `09:35-11:00`（正/倒 T 统一延至 `11:00`，下午 `13:15-14:20` 不变）
- 状态：有效
- 日期：2026-11-16
- 适用范围：`quant_orchestrator/watch/settings.py`、`data/ai_watch.json`、`tests/test_ai_watch.py`
- 决定：将 `windows` 从 `["09:35-10:30", "13:15-14:20"]` 调整为 `["09:35-11:00", "13:15-14:20"]`，正 T 与倒 T 早盘统一开放至 `11:00`（靠 `codex` 正式裁判过滤弱势盘面），早盘不提前至 `09:20`/`09:30`（`09:35` 前缺完整 RSI/5分钟涨速且回测 `09:31`/`09:33` 全止损），下午维持 `13:15-14:20`。
- 原因：覆盖 10:30–11:00 的日内波段机会（11 天回测对比：30 笔、73.3% 胜率、含滑净 +0.15% / 限价净 +0.35%）。
- 用户原话：`"早盘结束时间从 10:30 往后延到 11:00，同意正 T倒t都延迟吧"`
- 替代关系：调整原 `windows` 早盘结束时点（其余早/午盘边界不变）

---

## 二、待确认方案与待核实历史（未经确认不得直接当既定事实）

> 详细反推数据与验证过程见 [`当前状态.md`](当前状态.md) 与 [`docs/决策记录.md`](docs/决策记录.md)。

- （当前无待确认核心策略/架构阻塞项；`D-005 ~ D-013` 均已获用户明确授权进入施工与测试阶段。）
- **待核实历史（严禁编造）**：
  - 当前 `feat/ai-watch-cockpit` 分支在提交 `69d3830`（2026-11-13 09:55）后存在 20 个未提交修改文件（`watch/*`、`README.md`、`data/paper_trading.db`、`tests/*`）与未跟踪的 `docs/`（`AI日内做T策略说明.pdf`、`build_*.py`、`current_logic.png`）及 `data/ai_watch.json.bak-20261113-*`，其产生轮次与具体未写明的设计上下文**待核实**。

---

## 三、项目既有核心铁律（合并自 README / HANDBOOK / LESSONS）

1. **运行环境**：Windows PowerShell，调用 Python **必须用 `py -3.12`**（不能用 `python`）。涉及跨语言/编码命令保持 UTF-8（`$env:PYTHONUTF8 = 1`）。
2. **安全与仓位红线**：本系统仅作研究与辅助决策，**绝不自动执行真实交易**。`.env`、`data/ai_watch.json`、`data/ai_watch.db`、`data/ai_watch_minutes/` 等含凭证与本地状态的文件已加入 `.gitignore`，禁止提交、禁止在任何输出/日志/文档中泄露密钥或 Webhook 全文。
3. **四仓隔离边界**：`TradingAgents/`、`qlib_repo/`、`FinRobot/` 保持独立，自研集成代码集中在 `quant_orchestrator/`；`screener/vendor/` 移植策略保持只读原样。
4. **成本与统计研究纪律（见 [`LESSONS.md`](LESSONS.md)）**：
   - 交易成本是单笔金额的函数，必须统一从 `fees.round_trip_pct()` / `watch/costs.round_trip_pct()` 现算，**禁止写死 0.15% 等虚假成本常数**；同名常数禁止多处定义；
   - **先查评价器，再谈策略**；严格区分“探索阶段”和“不可逆的样本外确证阶段”；禁止在样本量极小（如仅 8~11 天、数笔交易）上过拟合调参；凡零结果、未验证或功效不足必须如实汇报，禁止把理想化 MFE/假胜率当真实表现。

---

## 四、固定开工、改动、收工三步流程

1. **开工前（必须执行）**：
   - 阅读 `AGENTS.md`（本文件）、[`当前状态.md`](当前状态.md)，以及本次涉及模块在 [`docs/决策记录.md`](docs/决策记录.md) 或 [`LESSONS.md`](LESSONS.md) 中的相关条目；
   - 向用户或自己在工作记录中**简短复述本次必须遵守的约束**（如 D-002 不设成本门槛、D-003 不强制底仓、D-004 不动 `paper/intraday.py`）后再动手。
2. **改动中（必须执行）**：
   - 修改相关函数/配置前先核对有效决策；**不得静默改回已被否决的方案**（例如不能擅自加回 MFE 当收益、不能在未获许可时改回成本拦截、不能收紧 `SL` 却声称实证有效）；
   - 发现原有决策或逻辑与实测矛盾、或需要更换方案时，**先停止局部盲改并向用户说明实证原因与替代方案**，等用户确认后再修订记录（新决策代替旧决策并保留被替代历史）；
   - 用户当前明确的新指令优先级最高，需同步更新 `AGENTS.md` 与 `docs/决策记录.md`。
3. **收工时（必须执行）**：
   - 如实更新 [`当前状态.md`](当前状态.md)（严格区分：已确认 / 已实现 / 已测试 / 真实环境已验证 / 已上线，附具体命令或证据，未验证写明“未验证”）；
   - 如有新增或被替代的决策，先写入 `AGENTS.md`（若有效/历史条数变多，把完整历史沉淀至 [`docs/决策记录.md`](docs/决策记录.md)，根目录只保留有效决策摘要与索引）；
   - 在回复末尾固定输出**五行交接回执**：
     1. `任务和环境`：本次完成内容、分支、目录与 Python 环境
     2. `版本和提交`：基于的 commit 与当前工作区修改/未提交状态
     3. `已验证`：实际运行并观察到完整通过结果的检查与范围
     4. `未验证或阻塞`：未跑的测试、未在真实盘面验证的项及阻塞点
     5. `下一步`：按优先级待确认或待施工动作
