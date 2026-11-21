# 设置与对账双端视觉验收

2026-11-21，Windows 本机实盘做 T 工作台。以用户选定的 1672 × 941 行情图为风格参考，检查已载入真实数据的设置、额度与对账界面。[参考图](<C:/Users/Administrator/AppData/Local/Temp/codex-clipboard-f2e1569f-dd84-49f0-bb74-e7f0ce5e2ef1.png>)

| 工具 | 桌面 1440 × 900 | 手机 390 × 844 |
| --- | --- | --- |
| 模型路由 | [桌面实拍](<C:/Users/Administrator/.codex/visualizations/2026/11/21/01a1fce0-259d-74d1-94a8-e0d9469f3130/workbench-settings-v50-desktop.png>) | [手机实拍](<C:/Users/Administrator/.codex/visualizations/2026/11/21/01a1fce0-259d-74d1-94a8-e0d9469f3130/workbench-settings-v50-mobile.png>) |
| 用量与额度 | [桌面实拍](<C:/Users/Administrator/.codex/visualizations/2026/11/21/01a1fce0-259d-74d1-94a8-e0d9469f3130/workbench-settings-v50-tokens-desktop.png>) | [手机实拍](<C:/Users/Administrator/.codex/visualizations/2026/11/21/01a1fce0-259d-74d1-94a8-e0d9469f3130/workbench-settings-v50-tokens-mobile.png>) |
| 用量与额度 · v51 绿色定稿 | [桌面实拍](<C:/Users/Administrator/.codex/visualizations/2026/11/21/01a1fce0-259d-74d1-94a8-e0d9469f3130/workbench-usage-green-v51-desktop.png>) | [手机实拍](<C:/Users/Administrator/.codex/visualizations/2026/11/21/01a1fce0-259d-74d1-94a8-e0d9469f3130/workbench-usage-green-v51-mobile.png>) |
| 成交与策略对账 | [桌面实拍](<C:/Users/Administrator/.codex/visualizations/2026/11/21/01a1fce0-259d-74d1-94a8-e0d9469f3130/workbench-report-v50-desktop.png>) | [手机实拍](<C:/Users/Administrator/.codex/visualizations/2026/11/21/01a1fce0-259d-74d1-94a8-e0d9469f3130/workbench-report-v50-mobile.png>) |

用量与额度的现行版使用用户另外提供的额度看板设计。主卡标明全机用量周期，三个独立指标分别标明影子请求、近七日影子 Token 与接入账号。桌面以三列对齐厂商，手机以单列保留账号明细和操作。[额度设计参考](<C:/Users/Administrator/AppData/Local/Temp/codex-clipboard-d08aeee6-ae3c-4a44-97bf-ab03bcd179ec.png>) · [桌面 1586 × 992](<C:/Users/Administrator/.codex/visualizations/2026/11/21/01a1fce0-259d-74d1-94a8-e0d9469f3130/workbench-usage-v52-desktop.png>) · [手机 390 × 844](<C:/Users/Administrator/.codex/visualizations/2026/11/21/01a1fce0-259d-74d1-94a8-e0d9469f3130/workbench-usage-v52-mobile.png>)

截图像素与表中 CSS 视口均为 1∶1。行情参考图提供桌面行情的配色、字体层级和选中态。设置、对账及手机界面的布局依据各自的数据和操作验收。

- 两个工具共享行情页的图标和界面字体。截图主要数据面为 `#0d1623` 与 `#121d2d`，参考图最常见的两个墨蓝色为 `#0e1624` 与 `#0e1725`。亮蓝用于导航和选中项，收益额与收益率保留 A 股红涨绿跌。
- 旧设置在 390px 视口的首个服务源控件位于约 y=810。压紧路由和告警后约为 y=491。逐行检查了长模型名及运行状态的换行，并修正 320px 状态行的孤字。
- 原对账首屏由虚拟止盈率主导。新版先显示人工成交笔数和实际结果，再显示虚拟结算金额、止盈率与样本数。复核了盈亏正负号、元／百分比单位、按信号日期筛选的样本范围和无成交状态。
- 320、390、768、1440px 均可到达原有控件。另以隔离回包检查刷新后保留草稿、单一周期请求失败时仍显示已返回数据的原周期、报告无数据及刷新失败。真机触感和盘中长时间运行未验证。

final result `passed`

### 设置页签配色一致性 · v53

在 1440、600、390px 宽度分别切换模型路由、用量与额度和通知渠道。三个页签的标题、导航、正文和选中色取值一致，弹窗位置相同。320px 的标题说明预留两行，切页后三个导航起点均在 y=110。下图使用本机只读数据，手机对照图从左至右为三个设置页签。[手机三页并排](<C:/Users/Administrator/.codex/visualizations/2026/11/21/01a1fce0-259d-74d1-94a8-e0d9469f3130/settings-colors-v53-mobile.png>) · [桌面模型路由](<C:/Users/Administrator/.codex/visualizations/2026/11/21/01a1fce0-259d-74d1-94a8-e0d9469f3130/settings-colors-v53-desktop.png>)

### 模型路由参考图 · v54.1

在 1672×941 视口，模型卡、主路由和独立正式裁判依次出现在 y=179、327、618，参考图中分别为 178、329、616。故障切换区从 y=823 开始，开关和说明均在首屏。390px 的角色卡纵排，告警保留展开详情和两个真实操作。两张图均取自本机工作台。[设计参考](<C:/Users/Administrator/AppData/Local/Temp/codex-clipboard-0f7f5af1-ba1d-412b-9b0c-ebb28ac77c50.png>) · [桌面 1672×941](<C:/Users/Administrator/.codex/visualizations/2026/11/21/01a1fce0-259d-74d1-94a8-e0d9469f3130/settings-routing-v54-desktop.png>) · [手机 390×844](<C:/Users/Administrator/.codex/visualizations/2026/11/21/01a1fce0-259d-74d1-94a8-e0d9469f3130/settings-routing-v54-mobile.png>)

### 额度状态配色 · v55

汇总、标签、卡片边缘和额度图采用统一配色。实拍取自本机实际额度；四态对照使用示例读数，包含实际填充为零的耗尽态。[桌面实拍](<C:/Users/Administrator/.codex/visualizations/2026/11/21/01a1fce0-259d-74d1-94a8-e0d9469f3130/settings-quota-v55-desktop.png>) · [手机实拍](<C:/Users/Administrator/.codex/visualizations/2026/11/21/01a1fce0-259d-74d1-94a8-e0d9469f3130/settings-quota-v55-mobile.png>) · [四态对照](<C:/Users/Administrator/.codex/visualizations/2026/11/21/01a1fce0-259d-74d1-94a8-e0d9469f3130/settings-quota-v55-states.png>)

### 路由、额度和通知状态配色 · v56

三页实际状态共用高饱和绿、金黄和红。截图中各页为本机 390×844 触屏视口，依次显示模型路由、用量与额度、通知渠道。异常、混合投递结果和登录失效在隔离浏览器中验收。[三页并排](<C:/Users/Administrator/.codex/visualizations/2026/11/21/01a1fce0-259d-74d1-94a8-e0d9469f3130/settings-status-v56-mobile.png>)

### 对账和历史回看配色 · v57

标题背景与系统设置共用。两个弹窗保留各自的统计和筛选入口，交易盈亏色与系统状态色分别使用已有口径。截图取自本机工作台，手机使用 390×844 触屏视口。[对账桌面](<C:/Users/Administrator/.codex/visualizations/2026/11/21/01a1fce0-259d-74d1-94a8-e0d9469f3130/report-v57-desktop.png>) · [对账手机](<C:/Users/Administrator/.codex/visualizations/2026/11/21/01a1fce0-259d-74d1-94a8-e0d9469f3130/report-v57-mobile.png>) · [历史桌面](<C:/Users/Administrator/.codex/visualizations/2026/11/21/01a1fce0-259d-74d1-94a8-e0d9469f3130/history-v57-desktop.png>) · [历史手机](<C:/Users/Administrator/.codex/visualizations/2026/11/21/01a1fce0-259d-74d1-94a8-e0d9469f3130/history-v57-mobile.png>)
