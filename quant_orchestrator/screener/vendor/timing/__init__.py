"""KHunter 择时策略（vendored, MIT）—— 4 个，见 ../../NOTICE.md.

上游有 5 个，缺的那个是顺势宝(macd_bollinger)：它在工厂里被
`FeatureConfigChecker` 挡着，读 `config/87659999.json`（Fernet 加密 + 到期日），
是 KHunter 的付费订阅功能。不移植。
"""
