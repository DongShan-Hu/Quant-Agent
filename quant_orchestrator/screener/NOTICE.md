# 第三方代码出处

`vendor/` 下的代码来自 **KHunter**，MIT 许可，完整许可证见同目录 `LICENSE-KHunter`。

- 上游: https://github.com/ling-0729/KHunter
- KHunter 本身派生自 `a-share-quant-selector`（作者 Dzy-HW-XD），MIT
- 引入时间: 2026-08-13

## 取了什么

只取了**策略层**（选股 + 择时）—— KHunter 全仓约 9.5 万行，这里是其中约 1 万行。

| 本地路径 | 上游路径 |
|---|---|
| `vendor/technical.py` | `utils/technical.py` |
| `vendor/technical_indicators.py` | `trading/technical_indicators.py` |
| `vendor/base_strategy.py` | `strategy/base_strategy.py` |
| `vendor/strategies/*.py`（16 个选股） | `strategy/*.py` |
| `vendor/timing/base.py` | `trading/timing_strategies.py` |
| `vendor/timing/{bollinger,rsi,support,turtle}.py`（4 个择时） | `trading/*_strategy.py` |
| `params.yaml` | `config/strategy_params.yaml` |
| `strategy_weights.json` | `config/strategy_weights.json` |

### 择时策略为什么只有 4 个

上游是 5 个，缺的是**顺势宝(macd_bollinger)**。它在 `TimingStrategyFactory` 里被
`FeatureConfigChecker` 挡着，读 `config/87659999.json`（Fernet 加密的文件名 +
`expire_date`），是 KHunter 的**付费订阅功能**。我们没有也不该有那个授权文件，
所以策略本体和授权检查逻辑一起不移植。

### 五维评分是重写，不是移植

上游 5 个 scorer 合计约 5100 行，其中 4 个依赖 **tushare**（KHunter 自己说完整功能
要 6000 积分），全部依赖它自有的 SQLite 表。移植进来只会得到一堆跑不起来的代码。
所以 `score.py` 只借用**模型结构**（哪五维、什么权重、什么档位），实现全部走我们的数据源。
两处口径差异（先归一再加权、缺失维度重新归一而不是当 0 分）写在 `score.py` 的模块
docstring 里。

实测**资金面（权重最大的 35%）东财在本机直接拒连**，改用同花顺才通；
资金流的多日排行接口跨窗口返回完全相同的数值，不可信，只用了即时快照。

## 没取什么，以及为什么

| 上游模块 | 不取的原因 |
|---|---|
| `web/`（3.2 万行 Flask + JS） | 我们是 Streamlit，整套前端用不上 |
| `utils/db_manager.py`、各 `*_dao.py`、`data/DataSql.sql` | 自带一套 SQLite schema，和 `data/paper_trading.db` 冲突 |
| `utils/kline_*.py`、`csv_manager.py`、TickFlow 抓取 | 我们已有 akshare + qlib 管道，两个数据真源必然打架 |
| `trading/ptrade/` | **自动下单**。本项目明确不自动执行真实交易 |
| `config/87659999.json` + `utils/feature_config_checker.py` + `utils/crypto_utils.py` | 付费功能的授权文件与校验逻辑，见上 |
| `trading/macd_bollinger_strategy.py`（顺势宝） | 被上面那套授权挡着的付费策略 |
| `trading/*_scorer.py`（约 5100 行） | 4/5 依赖 tushare 付费积分 + 自有 SQLite 表 |
| `strategy/pattern_*.py` | DTW 形态匹配子系统，16 个策略都没用到它 |

## 改了什么

vendor 下的文件保持上游原样，只有两类必要改动，代码里都用 `[QO 移植]` 注释标出：

1. **import 路径**：绝对 import（`from utils.technical import ...`）改成包内相对 import。
   `sys.path.insert` 那种脚本式路径 hack 一并删掉。
2. **`immortal_guidance_strategy.py` 的两处 DB 调用**：原版查它自己的 `stock_kline`
   表判断交易日，改成读 `adapter.has_bar_on()` / `adapter.latest_trading_date()`
   （基于本地行情目录里的上证综指日历）。

> 注：这两个方法算出来的 `selection_date` 在上游 `base_strategy.execute_selection()`
> 里其实**没有被后续逻辑使用**（算完就丢）。所以这处改动目前不影响任何信号，
> 保留它只是为了别留一个必然抛异常的调用。

3. **`vendor/timing/base.py` 删掉顺势宝的授权检查和构造分支**（原因见上）。

**策略逻辑一行未改。** 判定条件、参数默认值、信号字段全部照搬 ——
形态判得准不准是上游的事，我们只负责把数据以正确的形态喂进去。

## 复用 vendored 对象时的一个坑（我们踩过）

`TechnicalIndicators` 的缓存键是 `(stock_code, 指标名, 参数)` —— **不含数据**，
而择时策略调用它时不传 `stock_code`，于是所有股票共用 key `""`。
上游每轮新建策略对象所以没事；我们为省开销缓存了实例，结果第二只票开始
全部拿到第一只的指标 —— 实测平安银行(11 元)的"布林下轨"报成 1228.74（茅台的），
**信号方向直接反过来**，还不抛异常。

修复在 `timing._reset_indicator_cache()`，回归测试
`test_screener_timing.py::test_indicators_do_not_leak_between_symbols` 守着。
日后若复用任何持有 `TechnicalIndicators` 的 vendored 对象，记得同样处理。

## 移植保真度验证

引入当天做过一次逐字段对拍：同一份行情、同一套参数，分别跑本地 vendored 版本和
上游原版，比较每条信号的全部字段。

- 覆盖：16 个策略 × 全市场 5003 只（`data/qlib_csv_market/`，截至 2026-08-10）
- 结果：**0 处不一致** —— 双方各出 118 条信号，逐字段完全相同

> 顺带说明一件事：对拍时上游的 `_has_kline_data` 因为没有数据库一路返回 False，
> 我们这边读日历返回 True，两边行为不同却仍然逐字段一致 ——
> 这反过来证实了上面那条"`selection_date` 算完就丢、不影响任何信号"。

对拍脚本没有入库（它依赖一份临时的上游 clone）。日后升级 vendor 时应重跑一次同样的
对拍；`tests/test_screener.py` 里的 golden 用例是这次对拍结果的常驻快照。
