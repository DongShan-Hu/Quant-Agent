# Quant-Agent 迁移说明

迁移日期：2026-11-14

## 当前目录

- 根目录：GitHub `DongShan-Hu/Quant-Agent` 的 `master` 源码全量覆盖结果。
- `quant_orchestrator/watch/`：唯一允许运行的实盘做T工作台（D-014）。
- `data/`：由私有 Release `watch-state-20261114` 的加密迁移包恢复。
- `site-packages/`：本机保留的 Python 3.12 运行依赖目录，不属于 GitHub 源码。
- `python/`：独立 Python 3.12.16 运行时。
- `cloudflared/`：Cloudflare Tunnel 可执行文件、配置和凭据。
- `deploy/`：IPv6 直连反代、DDNS 与回滚脚本；默认保留 Tunnel，只有启用 `ipv6-direct.enabled` 后才切换 AAAA。
- `launchd/`：开机自启配置模板，目标路径均为根目录。
- `logs/`：运行日志。
- `start.sh`：手动启动工作台。

## 服务

- 工作台：`http://127.0.0.1:8765`
- 公网入口：`https://quant.yiyeying.com/`
- launchd 标签：`com.yiyeying.quant-cockpit`、`com.yiyeying.quant-tunnel`、`com.yiyeying.quant-awake`、`com.yiyeying.quant-ipv6-proxy`、`com.yiyeying.quant-ipv6-ddns`

## 运行边界

- 仅运行 `quant_orchestrator/watch/`，不启动 `ui/`、`paper/`、`pipeline.py`、`screener/`、`8501`、`8766`。
- 不修改 `quant_orchestrator/paper/intraday.py`（D-004）。
- 恢复的 `quant_orchestrator/.env`、`data/ai_watch.json*`、`data/ai_watch.db*` 与 `data/ai_watch_minutes/` 含凭据或本机状态，禁止提交、复制或写入文档与日志。
