# Quant-Agent 当前交接记录（给其他 AI）

> 记录时间：2026-11-15，Asia/Shanghai。  
> 目的：让接手的 AI 不重复试错，不误停生产，不泄露敏感信息。  
> 本文件不替代 `AGENTS.md`；如与本文件冲突，以 `AGENTS.md`、`当前状态.md` 和用户最新指令为准。

---

## 0. 接手前先读

1. `AGENTS.md`：有效决策 D-001 ~ D-014、三步流程、五行交接回执。
2. `当前状态.md`：五级事实（已确认 / 已实现 / 已测试 / 真实环境已验证 / 已上线）。
3. `docs/决策记录.md`：完整历史与被否决方案。
4. `LESSONS.md`：成本、统计与研究纪律。
5. `docs/新电脑部署与迁移指南.md`：迁移包恢复流程。
6. `deploy/README-IPV6-DIRECT.md`：IPv6 直连备用链路细节。
7. 本文件：截至 2026-11-15 的综合交接。

接手后任何真实环境改动，收工必须更新 `当前状态.md` 五级事实，并在回复末尾输出五行交接回执。

---

## 1. 用户目标与当前结论

### 用户目标

- 用 GitHub `DongShan-Hu/Quant-Agent` 的 `master` **完全覆盖**当前项目，不是合并。
- GitHub 上的私有 Release 状态数据包也要迁移到本机。
- `https://quant.yiyeying.com/` 必须保持可访问。
- 后续用户希望：尽量不使用 `cloudflared`，让域名走本机宽带公网 IPv6 直连 + DDNS；IPv6 地址会变，需要自动更新 AAAA。
- 用户明确否决：不能把 SakuraCat 或类似代理作为常驻方案。
- 用户偏好：简洁中文；但给 AI 的交接文档可以详尽。

### 当前结论（最重要）

- **迁移已完成，现已应用户要求切换为「Cloudflare 灰云纯 DNS (`proxied=False`) + `:8443` 高位端口」IPv6 直连模式，彻底绕开 Cloudflare 洛杉矶（LAX）中转。**
- 当前生产 DNS 是灰云 `AAAA 2408:8256:7b5:30c0:1c44:ebc7:70f6:9df9`（`proxied=False, TTL=60`）；`deploy/ipv6-direct.enabled` 已启用，`deploy/switch_ipv6_direct.sh status` 为 `ipv6-direct: enabled`。
- 外网原生 IPv6 入口为 **`https://quant.yiyeying.com:8443/`**（使用本机已签发的 Let's Encrypt 正式证书）。`--resolve` 直连实测 `/`（`10.5ms`）、`app.js?v=25`（`17.5ms`）、`lightweight-charts`（`18.9ms`）、`/api/state`（`33.2ms`）全部 `200 OK`、`ssl=0`。
- `com.yiyeying.quant-tunnel`（`cloudflared`）、cockpit、awake、443/8443 反代、DDNS 均在线待命；如遇任何问题，执行 `deploy/switch_ipv6_direct.sh off` 即可一键回滚回原 Tunnel CNAME。
- **本机访问提醒**：本机因开启 SakuraCat「增强模式 / TUN（`utun8`）」与 Fake-IP（`198.18.0.24`），会拦截系统 DNS 并抹除 `AAAA` 记录（`networksetup -setproxybypassdomains` 无法绕过 TUN Fake-DNS）。本机在 TUN 开启时应访问 `http://127.0.0.1:8765/`（或在 SakuraCat 关增强模式 / 加直连绕过 Fake-IP）；外网需待用户在手机 4G/5G 流量实际验收。

### 2026-11-15 追加：反重力 Agent 报 400 与代理/fake-ip 的关系

- 用户给其他 AI 的截图显示「反重力」Agent 多次 `Agent execution terminated due to error`；错误详情为 `HTTP 400 Bad Request`，响应体 `User location is not supported for the API use.`，`status=FAILED_PRECONDITION`，响应头含 `Server: ESF`、`X-Cloudaicompanion-Trace-Id`。这是 Google/反重力 API 的地区限制，不是 Quant-Agent 后端或本仓库代码错误。
- 同一时段只读复核发现，`scutil --proxy` 中 `HTTPEnable=1`、`HTTPSEnable=1`、`SOCKSEnable=1`，代理地址为 `127.0.0.1:12451`；`dig` 将 `quant.yiyeying.com` 与 `generativelanguage.googleapis.com` 解析到 `198.18.0.24` / `198.18.0.28` 这类 fake-ip 段，说明 SakuraCat/TUN 已接管系统代理与 DNS 分流。
- 因此反重力 API 走代理出口后，被 Google 判断为不支持地区；同时本机访问 `https://quant.yiyeying.com/` 也可能被 fake-ip 代理接管，出现连接重置或看似「公网慢」。这不是 Cloudflare Tunnel、IPv6 AAAA、Origin CA 或 `:8765` 应用故障。
- 处理原则：要让反重力/Google API 正常工作，应关闭 SakuraCat 系统代理与 TUN/增强模式，或给反重力配置可用且被 API 支持的出口；不要为了修这个 400 去改 Quant-Agent、DNS、Cloudflare SSL 或 IPv6 开关。
- 若同时做 IPv6 直连验证，必须完全退出代理并确认 `scutil --proxy` 全为关闭、fake-ip 解析消失、`utun` 路由不再接管，否则短切 AAAA 的结果不可信。

---

## 2. 环境与代码基线

### 本机环境

- 工作目录：`/Users/tutu/App/Quant-Agent`
- 系统：macOS
- 项目 Python：`/Users/tutu/App/Quant-Agent/python/bin/python3.12`
- 当前目录**没有 `.git`**，不要依赖 `git status` / commit / branch；不要提交或建分支。
- 上游 GitHub `master` 合并推送记录曾为 `85c61cb`；当前本机是源码压缩包全量覆盖后的运行目录。
- 旧目录备份：
  - `/Users/tutu/App/Quant-Agent.backup-20261114-204332`
  - `/Users/tutu/App/Quant-Agent.old-20261114-210329`
- 运行边界：遵守 `D-014`，只运行 `quant_orchestrator/watch/` 的 `:8765` 工作台；`ui/`、`paper/`、`pipeline.py`、`screener/`、`8501`、`8766` 等冷藏不启动。
- `D-004`：不要改 `quant_orchestrator/paper/intraday.py`。

### 迁移事实

- GitHub `master` 源码压缩包 `Quant-Agent-master.zip` 已全量覆盖到 `/Users/tutu/App/Quant-Agent`。
- 保留并接入本机部署设施：`python/`、`cloudflared/`、`launchd/`、`logs/`、`site-packages/`、`start.sh`。
- 私有 Release `watch-state-20261114` 的加密包 `watch-state-20261114.qowatch` 已下载并用项目命令导入。
- 加密方式：AES-256-GCM；口令由用户单独提供，**未写入仓库、日志或本文件**。
- `.qowatch` 不能用 7-Zip / WinRAR / 系统解压直接打开；必须用项目命令解密并校验完整性。
- 恢复结果：
  - 写入 19 个文件，跳过 0 个。
  - `data/ai_watch.db`：`PRAGMA integrity_check = ok`。
  - `snapshots = 66587`，`live_ai_judgements = 13456`。
  - 4 个标的，推送通道 `Server酱` / `QQ邮箱` 就绪。
  - 校准缺失为空，无 SQLite `-wal` / `-shm` / `-journal` 残留。
- 迁移包 SHA-256 记录在 `当前状态.md`，此处不重复；如需校验请查该文件。

### 测试事实

- macOS 定向测试：`pytest tests/test_ai_watch.py tests/test_live_shadow.py -q` → `126 passed`。
- Windows 迁移前全仓测试：`664 passed`；迁移后 macOS 全仓测试出现 `20 failed, 624 passed, 20 skipped`，失败来自冷藏研究模块缺少外部数据，不在 `D-014` 允许运行边界内，未修复、未启动相关服务。
- 应用侧已实施：
  - `quant_orchestrator/watch/server.py` 添加 `GZipMiddleware`。
  - `/api/stream` 只在状态 JSON 变化时推送，避免重复全量 SSE。

---

## 3. 敏感信息红线

以下内容**禁止写入任何文档、日志、回复、提交或截图说明**，也不要打印文件全文：

- 迁移包一次性口令。
- `192.168.5.1` 路由器管理密码。
- `cloudflared/cert.pem` 内容（内含 Cloudflare API Token）。
- Cloudflare API Token / 账号邮箱 / 会话信息。
- `deploy/certs/cloudflare-origin.key` 私钥内容。
- `quant_orchestrator/.env`（含 DeepSeek Key 等）。
- `data/ai_watch.json`（含 Server酱 Key、QQ 邮箱授权码等）。
- `data/ai_watch.db` 内容、Webhook 全文、账号邮箱、推送目标。
- `*.qowatch` 内容。

已加入 `.gitignore` 的相关路径包括：

- `.env`、`.env.*`
- `data/ai_watch.db`、`data/ai_watch.json`、多种 `data/*.json`、`*.qowatch`
- `deploy/certs/`
- `deploy/ipv6-direct.enabled`
- `deploy/preferred-ipv6.txt`

如需重新登录路由器、重新导入迁移包或改 Cloudflare 设置，向用户索取凭据；不要从历史对话或文件中找口令并复用。

---

## 4. 当前生产拓扑

### 当前线上直连链路（灰云纯 DNS + 8443）

```text
手机 4G/5G 或支持原生 IPv6 的客户端
  ↓ DNS-only 灰云 AAAA (proxied=False, TTL=60) 直接解析到家里联通 IPv6，不经过 Cloudflare
  ↓ HTTPS :8443（Let's Encrypt 正式证书）
本机 IPv6:8443  deploy/ipv6_proxy.py
  ↓
127.0.0.1:8765  QUANT·T0 // 实盘做T工作台
```

### 一键回滚备用链路（Tunnel 仍在线待命）

```text
浏览器
  ↓ HTTPS :443
Cloudflare 橘云 CNAME（执行 switch_ipv6_direct.sh off 恢复）
  ↓
Cloudflare Tunnel（cloudflared）
  ↓
127.0.0.1:8765  QUANT·T0 // 实盘做T工作台
```

### DNS 与开关

- 当前 DNS：`quant.yiyeying.com` → `AAAA 2408:8256:7b5:30c0:1c44:ebc7:70f6:9df9`（`proxied=False, TTL=60`）。
- 原 DNS 记录 ID 备份在 `logs/quant-dns-backup-20261114.json`；不要输出文件全文。
- `2400:3200::1` / `2606:4700:4700::1111` 应返回本机 `AAAA`；若本机开启 SakuraCat TUN，本机查询 `223.5.5.5` 会被 TUN 拦截并返回 Fake-IP `198.18.0.24`。
- `deploy/ipv6-direct.enabled` 已创建；`deploy/cloudflare_ipv6.py` 默认 `QUANT_IPV6_PROXIED=0`。
- `cloudflared/cert.pem` 内 API Token 只有 DNS 读写权限；`/settings/ssl`、`/rulesets`、`/custom_certificates` 返回 `403`，不能用它改 SSL 或 Origin Rule。
- Cloudflare 控制台已登录；如需改 SSL / Origin Rule，使用已登录控制台，且先向用户确认。

### 当前 launchd / 监听

应在线：

- `com.yiyeying.quant-tunnel`
- `com.yiyeying.quant-cockpit`
- `com.yiyeying.quant-awake`
- `com.yiyeying.quant-ipv6-proxy`（`*:443`）
- `com.yiyeying.quant-ipv6-proxy-8443`（`*:8443`）
- `com.yiyeying.quant-ipv6-ddns`（定时只读检查，marker 不存在时不改 DNS）

应监听：

- `127.0.0.1:8765`
- `*:443`
- `*:8443`

`443` 的监听者就是本项目 `ipv6_proxy.py`，不是端口冲突。

---

## 5. 为什么公网慢

- 本地应用很快：`/`、`/api/state`、静态 JS 都是毫秒级。
- 迁移后 Cloudflare trace / `cf-ray` 落到 `LAX`；迁移前曾为 `HKG`。
- `cloudflared 2026.11.0` 的 `--region` 只能拼官方 SRV 名；实测无 `ap/hkg/sin/nrt/tpe` 等可用区域，不能强制亚太。
- 临时测试 `region: ap`、显式 HTTP(S) 代理、`protocol: quic`、隐藏 `--edge` 均未稳定改善，部分导致 `530`，已全部撤回为原始 `protocol: http2`、无代理环境变量。
- SakuraCat 临时 Clash 对照测试中，新加坡 `SIN` 相对最稳、香港 `HKG` 次之，但用户明确否决「一直开着 SakuraCat」，该方案已排除。
- 已做的应用侧优化：gzip + SSE 去重；本地 `/` 约 13KB → 3.7KB，`/api/state` 约 298KB → 60KB，`app.js?v=25` 约 210KB → 54KB。
- 结论：当前慢主要在 Cloudflare/Tunnel 边缘链路；若要显著改善，需要 Cloudflare 账户侧路由/Argo/近端主机，或稳定 IPv6 直连。

---

## 6. IPv6 直连已做的工作

### 用户网络与路由器事实

- 用户已开启宽带 IPv6，并完成 PPPoE 拨号。
- 当前委派前缀：`2408:8256:7b5:30c0::/60`。
- 当前 `en1` 稳定非临时 IPv6：`2408:8256:7b5:30c0:1c44:ebc7:70f6:9df9`。
- 另有临时 IPv6 出站地址；DDNS 会优先选择稳定非临时地址。
- 中兴路由器后台已确认：
  - WAN 为 `pppoe`，`ConnStatus=Connected`。
  - `Ipv6Level=Low`。
  - `Ipv4Level=High`。
  - `Ipv4Enable=1`、`Ipv6Enable=1`、`AntiAttack=1`。
- 用户提供的路由器管理密码只用于浏览器登录，未落盘；不要再输出或猜测。
- 「添加服务控制-IPv6」表单控制的是路由器本机服务，不是 LAN 主机端口映射；前缀字段不是端口转发目标地址，留空表示所有源地址。不要把它当 IPv6 端口映射来填。
- 上级光猫/运营商侧仍可能限制家宽 IPv6 入站；这是未解决阻塞。

### 80/443 与 8443

- 家宽公网入站 `80/443` 被上游挡住。
- 高端口 `8443` 可从公网到达本机源站。
- `443` 未被其他进程占用；监听者就是本项目反代。
- DNS-only 灰云 AAAA 测试也曾超时，排除「Cloudflare 橘云配置错误」和「SSL 模式」作为主因。

### Cloudflare 侧与证书最新状态

- SSL/TLS 模式：`Full (strict)`。
- 此前通过控制台生成了 15 年 Origin CA 证书（`deploy/certs/cloudflare-origin.pem`、`.key`），私钥权限 `600`。
- 2026-11-15 补充：已修复 `deploy/cloudflare_ipv6.py` 中 ACME DNS-01 的 4 处脚本缺陷并切换至 Let's Encrypt 生产环境，成功为 `quant.yiyeying.com` 签发浏览器与 Cloudflare 均信任的正式证书（`deploy/certs/quant.yiyeying.com.pem/.key`，有效期至 `2027-02-13`）。
- 已部署 Origin Rule：
  - 名称：`Quant IPv6 8443`
  - 表达式：`(http.host eq "quant.yiyeying.com")`
  - 动作：`Rewrite port to 8443`
  - 控制台显示 `1 active`。
- 不要把 SSL 改成 `Flexible`；保持 `Full (strict)`。

### 本机反代与 DDNS 文件

- `deploy/ipv6_proxy.py`
  - 默认 `:::443`，支持 `QUANT_IPV6_PROXY_PORT=8443`。
  - 默认优先加载 Let's Encrypt 正式证书 `deploy/certs/quant.yiyeying.com.pem`，传入 `--origin-cert` 或证书缺失时回退 Origin CA。
  - 代理到 `127.0.0.1:8765`；2026-11-15 已将 `httpx.AsyncClient` 迁入 `lifespan` 并加 `trust_env=False`（`proxy_ws` 同步隔离），彻底消除系统代理 `127.0.0.1:12451` 劫持本机回源引发的 `ConnectError` 与跨事件循环 `RuntimeError`。
  - 在 `_accept_connection2` 阶段对入站 IPv6 socket 钳制 `IPV6_USE_MIN_MTU=1` 与 `TCP_MAXSEG=1220`。
  - 已修复普通 HTTP 响应头重复 `date/server`、过滤 `Host`、丢失 `Content-Length` 的问题；`/api/stream` 独立保持流式。
  - 本地与本机公网 IPv6 直连 `:8443` 严格 TLS 校验（无 `-k`）：`/`、`/api/state`、`/static/app.js?v=25`、`/favicon.ico`、`/api/stream` 均在 `6ms ~ 42ms` 完整 `200`。
- `deploy/cloudflare_ipv6.py`
  - 从 `en1` 选择稳定非临时 IPv6。
  - `ddns` 默认只在 `deploy/ipv6-direct.enabled` 存在时改 DNS。
  - `enable` 命令先写 AAAA 成功，再创建 marker，避免 API 失败误开直连；默认 `QUANT_IPV6_PROXIED=0` 写灰云 `proxied=False`（`TTL=60`），设 `QUANT_IPV6_PROXIED=1` 可切橘云。
  - Cloudflare API 请求固定走 IPv4、带重试与写后回读；ACME 请求无代理直连并带 IPv6 回退。
- `deploy/restore_tunnel_dns.py`
  - 新增；幂等恢复原 Tunnel CNAME。
  - 固定 IPv4 访问 Cloudflare API，带 3 次重试和回读确认。
- `deploy/switch_ipv6_direct.sh`
  - `on` → 调用 `cloudflare_ipv6.py enable`。
  - `off` → 删除 marker 并调用 `restore_tunnel_dns.py`。
  - `status` → 打印 marker 状态并只读选择 IPv6。
- `deploy/com.yiyeying.quant-ipv6-proxy-8443.plist`
  - 8443 反代的 launchd 配置，已安装并在线。
- `deploy/README-IPV6-DIRECT.md`
  - 已更新高端口、Origin CA、Origin Rule、短切不稳定事实。

---

## 7. 短切 AAAA 的真实结果

### 已观察

- 短切橘云 AAAA 后，`/api/state`、`/favicon.ico` 有时 `200`。
- `/`、静态 JS、`favicon.ico` 多次 12–15 秒超时。
- `/api/state`、静态 JS 曾出现「HTTP 状态已 `200`，但响应体传到一半被截断」。
- 本地 `8443` 反代同路径、同静态资源均完整 `200`，说明不是本地 HTTP 层或 `Content-Length` 问题。
- 整体未达到「连续 3 轮 `/`、`/api/state`、`/static/app.js?v=25`、`/favicon.ico`、`/api/stream` 全部稳定 `200`」。
- 每次失败都回滚到 Tunnel CNAME；最终公网恢复 `200`。

### 结论（2026-11-15 下午实测定位）

- `ping6` 实测证实本机宽带 PPPoE 的真实 IPv6 Path MTU 为 **`1480` 字节**（`payload 1432` / 1480B 0% 丢包，`payload 1440+` / 1488B+ **100% 丢包**），而 Mac `en1` 默认 `MTU=1500` 会向对端通告 `MSS=1440` 造成 PMTUD 黑洞。
- 但进一步对照实验证实：**即使把 `en1` 网卡物理 MTU 降至 `1420`（握手 MSS=`1348`）**，通过本机 `en1` IPv6 走 Cloudflare 边缘 `2606:4700:3031::6815:1e12`（LAX）无论是原版 Tunnel 还是橘云 AAAA，仍会反复出现 5–20s 超时与大响应体中途截断（如 Tunnel 下 `app.js` 20s 停在 38KB，橘云 AAAA 下 `/api/state` 20s 停在 47KB）；且本机 `ping6 2606:4700:3031::6815:1e12` 为 100% 丢包。
- 因此：**根本瓶颈不只是本机 MTU，而是广州联通家宽 IPv6 往返 Cloudflare 美国洛杉矶（LAX）边缘节点本身的跨洋拥塞/丢包**；只要开启 Cloudflare 橘云中转，即便停用 `cloudflared` 改走 AAAA 也依然要跨洋绕 LAX，无法提速或稳定。
- 另一方面，若主域名 `quant.yiyeying.com` 直接切为灰云 `proxied=False`（仅 AAAA 无 A 记录），会导致 IPv4-only 网络和部分代理无法访问，且回滚后 `8.8.8.8` 会保留最长 1800s 的 `A` 记录负缓存。
- 不能在主域名启用 `deploy/ipv6-direct.enabled`，不能停用 `com.yiyeying.quant-tunnel`。

---

## 8. VPN / SakuraCat 排查结论

用户问「是不是刚刚开 VPN 的原因」。早期只读检查结论：

- SakuraCat 主进程已在 2026-11-14 晚运行约 17–18 小时，不像测试时刚刚启动。
- SakuraCat 面板显示：
  - `系统代理：已关闭`
  - `增强模式：已关闭`
- `scutil --proxy` 显示 HTTP/HTTPS/SOCKS/PAC 均关闭。
- IPv4 / IPv6 默认路由均走 `en1`，路由器网关正常。
- 但系统存在 `utun0`–`utun7` 多个虚拟网卡及多条 IPv6 默认路由，MTU 有 `1000/1380/1500/2000`；如果测试期间短暂开过 TUN/增强，可能影响回包或 MTU。
- 当前无法证明短切期间是否瞬时开过 TUN；也未做「完全退出 SakuraCat 后再短切 AAAA」的对照实验。
- 后续追加证据：用户给其他 AI 使用反重力时，Google API 返回 `User location is not supported for the API use.`；当时 `scutil --proxy` 显示 HTTP/HTTPS/SOCKS 代理已打开，DNS 出现 `198.18.0.x` fake-ip，说明代理/TUN 确实曾被开启并接管流量。这可以解释反重力 400 和本机公网测试异常，但不能单独证明之前所有 IPv6 入站失败全由 VPN 造成。
- 结论：VPN **会干扰本机出站/回包与 Google API 地区判断，也会污染短切 AAAA 结果**；Cloudflare 入站被挡仍可能叠加家宽 IPv6 入站路径质量或运营商侧限制。必须在完全退出代理后重新做对照实验。
- 若要彻底排除：完全退出 SakuraCat App 与 helper/core（不只是关系统代理），确认 `utun` 相关路由消失，再短切复测并自动回滚。

---

## 9. 当前状态分级（给接手 AI 的快照）

| 级别 | 事实 |
|---|---|
| 已确认 | 用户确认使用灰云纯 DNS + `:8443` 高位端口直连以彻底绕开 Cloudflare LAX；否决 SakuraCat 常驻。 |
| 已实现 | 源码覆盖、加密包恢复、gzip/SSE 优化、IPv6 反代（含 `trust_env=False` 与 MTU/MSS 钳制）、Let's Encrypt 正式证书、默认灰云 DDNS、8443 launchd、回滚脚本、`.gitignore` 加固、本交接文档。 |
| 已测试 | `py_compile`、`zsh -n`、`plutil -lint`、`switch_ipv6_direct.sh on`、公共 IPv6 DNS（`2400:3200::1`/`2606:4700:4700::1111`）解析到本机 IPv6、`--resolve` 直连 `:8443`（`ssl=0`）`10~33ms` 全部 `200`、迁移后定向测试 `126 passed`、DB `integrity_check=ok`。 |
| 真实环境已验证 | 当前 DNS 为灰云 `AAAA`（`proxied=False, TTL=60`）；`Ipv6Level=Low`；`80/443` 入站被挡、`8443` 可直连；本机 SakuraCat TUN（`utun8`）开启时会拦截系统 DNS 为 Fake-IP `198.18.0.24`（忽略 `ExceptionsList`），导致本机无法通过系统 DNS 走灰云 IPv6。 |
| 已上线 | `quant.yiyeying.com` 灰云 `AAAA` + `:8443` IPv6 反代（`https://quant.yiyeying.com:8443/`）与 120s DDNS；`cloudflared` Tunnel 保持在线待命供一键回滚；**外网手机 4G/5G 实际访问效果待用户实测验收**。 |

---

## 10. 其他 AI 必须遵守的禁区

1. 不要把 GitHub 项目与当前目录「合并」；用户要的是覆盖，且已覆盖完成。
2. 不要提交 Git、不建分支；当前目录无 `.git`。
3. 不要启动 `ui/`、`paper/`、`pipeline.py`、`screener/`、`8501`、`8766`。
4. 不要改 `quant_orchestrator/paper/intraday.py`。
5. 不要输出或复制任何口令、API Token、私钥、`.env`、`ai_watch.json`、DB 内容、Webhook、邮箱授权码。
6. 不要直接用 7-Zip / WinRAR / Finder 解压 `.qowatch`。
7. 不要启用 `deploy/ipv6-direct.enabled`，除非已完成完全退出 VPN 后的 3 轮短切稳定验证。
8. 不要停 `com.yiyeying.quant-tunnel` / `cloudflared`，除非直连已稳定且用户确认。
9. 不要把生产 DNS 长时间留在 AAAA；短切必须带自动回滚。
10. 不要用 SakuraCat 或任何代理作常驻方案。
11. 不要为了消除 `526` 把 SSL/TLS 降到 `Flexible`；保持 `Full (strict)`（当前已签发 Let's Encrypt 正式证书，Origin CA 备用）。
12. `cloudflare_ipv6.py` 已修复 ACME 缺陷并签发生产证书；避免短时间内频繁重复执行 `cert` 触发 Let's Encrypt 速率限制。
13. 不要把「服务控制-IPv6」表单当端口转发；它不是 LAN 主机映射。
14. 不要猜路由器密码；需要时向用户索取。
15. 不要修复冷藏研究模块导致的全仓测试失败，除非用户明确要求。

---

## 11. 常用复核命令

以下命令默认在 `/Users/tutu/App/Quant-Agent` 执行；使用项目 Python，不要裸 `python`。

### 状态与语法

```bash
deploy/switch_ipv6_direct.sh status
/Users/tutu/App/Quant-Agent/python/bin/python3.12 -m py_compile \
  deploy/ipv6_proxy.py deploy/cloudflare_ipv6.py deploy/restore_tunnel_dns.py
zsh -n deploy/switch_ipv6_direct.sh
plutil -lint deploy/com.yiyeying.quant-ipv6-proxy.plist \
  deploy/com.yiyeying.quant-ipv6-proxy-8443.plist \
  deploy/com.yiyeying.quant-ipv6-ddns.plist
```

### 运行态

```bash
launchctl list | rg 'yiyeying|cloudflared'
lsof -nP -iTCP -sTCP:LISTEN | rg ':(443|8443|8765)\b'
curl -sS -o /dev/null -w '%{http_code} %{time_total}s\n' --max-time 8 http://127.0.0.1:8765/
curl -sk -o /dev/null -w '%{http_code} %{time_total}s\n' --max-time 8 'https://[::1]:8443/'
curl -sk -o /dev/null -w '%{http_code} %{time_total}s\n' --max-time 8 'https://[2408:8256:7b5:30c0:1c44:ebc7:70f6:9df9]:8443/'
```

### 公网与 DNS

```bash
curl -sS -o /dev/null -w '%{http_code} %{time_total}s %{remote_ip}\n' --max-time 20 https://quant.yiyeying.com/
dig +short @1.1.1.1 AAAA quant.yiyeying.com
dig +short @8.8.8.8 AAAA quant.yiyeying.com
```

Cloudflare DNS 精确回读需要读取 `cloudflared/cert.pem` 内的 token；**只通过脚本读取，不要 `cat` 或打印该文件**。可用 `deploy/cloudflare_ipv6.py` 的 `api_request` 或 `deploy/restore_tunnel_dns.py` 的回读逻辑。

### 一键回滚

```bash
deploy/switch_ipv6_direct.sh off
```

该命令会删除 marker，并把 DNS 幂等恢复为原 Tunnel CNAME；脚本自带 IPv4 API 重试和回读确认。若仍遇 Cloudflare API SSL EOF，不要输出 token，直接重试或在已登录 Cloudflare 控制台手工恢复原 CNAME，再回读 `1.1.1.1` / `8.8.8.8`。

---

## 12. 若必须再试 IPv6 直连

只在用户明确要求、且能接受短暂风险时执行：

1. 完全退出 SakuraCat App、helper 与 core；确认系统代理关闭、`utun` 相关路由不再干扰。
2. 复核当前 DNS 是 Tunnel CNAME，`logs/quant-dns-backup-20261114.json` 可读取记录 ID。
3. 复核 `8443` 反代、Origin CA、Origin Rule `Quant IPv6 8443` 均在线。
4. 用 `deploy/switch_ipv6_direct.sh on` 短切；脚本现在会先写 AAAA 成功再创建 marker。
5. 连续 3 轮验证：
   - `/`
   - `/api/state`
   - `/static/app.js?v=25`
   - `/favicon.ico`
   - `/api/stream` 首事件
6. 每轮都必须完整、稳定、明显快于 Tunnel；任何超时、截断或 SSE 无首事件，立即 `deploy/switch_ipv6_direct.sh off`。
7. 只有 3 轮全过，才考虑保留 `deploy/ipv6-direct.enabled`，让 DDNS 自动维护 AAAA。
8. 只有直连稳定一段时间后，且用户确认，才考虑停用 `com.yiyeying.quant-tunnel`。

截至本文件记录时间，上述条件**未满足**。

---

## 13. 未解决与下一步

### 未解决

- 尚未由用户在外部国内手机 4G/5G 原生 IPv6 网络（关闭 Wi-Fi 与代理）实测 `https://quant.yiyeying.com:8443/` 的真实入站速度与稳定性（若仍出现跨省运营商大包丢包，可固定降低本机 `en1` MTU 至 `1420` 验证）。
- 灰云 `AAAA`（无 `A` 记录）模式不支持纯 IPv4 客户端，且不带 `:8443` 端口直接访问 `https://quant.yiyeying.com/` 无法穿透联通 `443` 封锁。
- 若本机同时运行 SakuraCat 增强模式（TUN），系统 DNS 会被拦截为 `198.18.0.24`；本机访问应走 `http://127.0.0.1:8765/`，或用户在代理内配置绕过 TUN Fake-DNS。

### 建议优先级

1. **外网验收**：用手机 4G/5G 流量打开 `https://quant.yiyeying.com:8443/` 验证实盘速度；如遇异常，执行 `/Users/tutu/App/Quant-Agent/deploy/switch_ipv6_direct.sh off` 秒回 Tunnel。
2. **可选双全方案**：若之后既想要默认 `443`（不输 `:8443`）与 IPv4 兼容，又想保留 `:8443` 极速直连，可将主域名 `quant.yiyeying.com` 回滚 Tunnel CNAME，另设子域名 `v6.quant.yiyeying.com` 专做灰云 `AAAA` + `:8443`。
3. **兜底稳定高速方案**：若联通家宽仍拦截国内跨省移动 IPv6 入站，可部署一台带公网 IPv4+IPv6 的近端国内/香港轻量云主机做反向代理或中转。

---

## 14. 回复格式提醒

按 `AGENTS.md` D-001，收工回复末尾固定输出五行交接回执：

1. `任务和环境`
2. `版本和提交`
3. `已验证`
4. `未验证或阻塞`
5. `下一步`

用户偏好简洁中文；不要把大段日志、密钥或数据库内容贴回对话。
