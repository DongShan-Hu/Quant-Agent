# IPv6 直连反代准备说明

本目录用于把 `https://quant.yiyeying.com/` 从 Cloudflare Tunnel 逐步切换到本机公网 IPv6 直连。切换前必须满足：宽带已分配公网 IPv6、路由器 IPv6 防火墙允许外部访问本机 TCP 443、Cloudflare DNS 可写入 `yiyeying.com`。

## 文件

- `ipv6_proxy.py`：默认监听 `:::443`，可用 `QUANT_IPV6_PROXY_PORT`（如 `8443`/`8444`）改端口、`QUANT_IPV6_UPSTREAM`（默认 `http://127.0.0.1:8765`，波段工作台为 `http://127.0.0.1:8766`）改上游，用本机源站证书代理 HTTP、SSE、WebSocket 风格请求。
- `com.yiyeying.quant-ipv6-proxy-8443.plist`：8443 高端口反代的 launchd 常驻配置（代理到 `127.0.0.1:8765` 做 T 工作台）；证书存在时自动优先使用 `certs/quant.yiyeying.com.pem/.key`。
- `com.yiyeying.quant-ipv6-proxy-8444.plist`：8444 高端口反代的 launchd 常驻配置（代理到 `127.0.0.1:8766` `QUANT·SWING` 波段选股工作台）；复用同一 Let's Encrypt 正式证书与 DDNS。
- `cloudflare_ipv6.py`：从活动的以太网或 Wi-Fi 网口选取公网 IPv6，优先使用 IPv6 默认路由网口的稳定地址，按开关更新 `quant.yiyeying.com` 的 `AAAA`（默认 `QUANT_IPV6_PROXIED=0` 灰云纯 DNS，`TTL=60`，不经过 Cloudflare 代理中转）；也包含 Let's Encrypt 生产 ACME DNS-01 签发逻辑。
- `restore_tunnel_dns.py`：把 DNS 幂等恢复为原 Tunnel CNAME；Cloudflare API 固定走 IPv4，并带重试与回读校验。
- `ensure_self_signed.py`：在正式源站证书不可用前，生成长期自签源站证书；浏览器侧仍由 Cloudflare 提供正式证书。
- `switch_ipv6_direct.sh on|off|status`：启用/回滚/查看 IPv6 直连开关；`on` 先写入 AAAA 成功后才创建 `deploy/ipv6-direct.enabled`。
- `com.yiyeying.quant-ipv6-proxy.plist`：443 反代的 launchd 常驻配置。
- `com.yiyeying.quant-ipv6-ddns.plist`：每 120 秒检查 IPv6 变化；默认不自动覆盖 Tunnel DNS。
- `certs/`：源站证书与私钥，私钥权限 `600`。

## 当前模式（灰云纯 DNS + 8443 直连）

- 当前已通过 `switch_ipv6_direct.sh on` 创建 `deploy/ipv6-direct.enabled`，并将 `quant.yiyeying.com` 切换为 **Cloudflare 灰云纯 DNS（`proxied=False`，`TTL=60`）+ `:8443` 高位端口 + Let's Encrypt 正式证书**，彻底绕开 Cloudflare 洛杉矶（LAX）中转。
- 具备原生 IPv6 的外部设备可打开：
  - 做 T 工作台（`:8765`）：**`https://quant.yiyeying.com:8443/`**
  - 波段选股工作台（`:8766`，`D-052`/`D-053`）：**`https://quant.yiyeying.com:8444/`**（经反代强制口令鉴权，默认继承与 `:8443` 相同的远程访问口令，本机 `127.0.0.1:8766` 直连免密）
- 后台 `com.yiyeying.quant-ipv6-ddns` 每 120 秒检查活动网口，并同步当前选中的公网 IPv6 地址（同时服务 `:8443` 与 `:8444`）。
- 本机 `com.yiyeying.quant-tunnel` 已停用。`D-041` 要求沿原域名的 IPv6 直连排查，若要更改公网方式，先取得用户明确授权。

## 切换条件

1. 在中兴路由器后台把 `IPv6 防火墙级别` 设为「低」，或添加允许外部访问本机 IPv6 TCP 443 的规则。
2. 确认上级光猫/运营商侧也允许入站 IPv6 TCP 443。2026-11-15 实测中兴 `Ipv6Level=Low` 后，Cloudflare AAAA 回源仍全部超时；中兴 WAN 地址为 `192.168.1.2`、上级网关 `192.168.1.1` 是「中国联通家庭网关」，公网入口并非只由中兴路由器控制。用户随后完成 PPPoE 拨号，IPv6 段变为 `2408:8256:7b5:30c0::/60` 后，登录中兴后台确认防火墙仍为 `Low`、WAN 已是 PPPoE；橘云 AAAA 与 DNS-only 灰云 AAAA 均 15 秒超时，因此拨号与中兴防火墙低级别均未解决公网入站阻断，问题指向运营商侧入站过滤。
3. 确认公网 Cloudflare 回源到本机 IPv6 的 443/80 可连通。用户可先执行：
   ```bash
   /Users/tutu/App/Quant-Agent/deploy/switch_ipv6_direct.sh on
   ```
4. 验证 `https://quant.yiyeying.com/` 连续 3 次 `200` 且速度正常后，再考虑停用 `com.yiyeying.quant-tunnel`。

## 2026-11-15 高端口实测补充

- 本机 `443` 未被其它进程占用，监听者就是 `com.yiyeying.quant-ipv6-proxy`。
- 家宽公网入站 `80/443` 被上游阻断；临时测试 `8443` 高端口可通，DNS-only 灰云 `https://quant.yiyeying.com:8443/` 曾返回 `200`。
- Cloudflare 橘云访问高端口需要「Origin Rule」把根域名回源端口改到 `8443`，并把源站 SSL 设为可接收当前自签证书的 `Full`；当前 `cloudflared/cert.pem` 内的 API Token 仅有 DNS 编辑权限，`/settings/ssl`、`/rulesets`、`/custom_certificates` 均返回 `403`，无法自动完成。
- 已通过 Cloudflare 控制台创建 15 年 `*.yiyeying.com` / `yiyeying.com` Origin CA 证书并保存为 `certs/cloudflare-origin.pem/.key`；SSL/TLS 模式保持 `Full (strict)`。已部署 Origin Rule `Quant IPv6 8443`：`Hostname equals quant.yiyeying.com` → `Rewrite port to 8443`。
- 2026-11-15 临时把 `quant.yiyeying.com` 切到橘云 AAAA 直连做 5 次验证：`/api/state`、`/favicon.ico` 返回 `200`，但 `/`、静态 JS 出现 3 次 15 秒超时，整体仍不稳定；已立即恢复 Tunnel CNAME。恢复后公网 3 次 `200`，但耗时仍约 8–16 秒。未停用 `cloudflared`。
- 2026-11-15 再次做 3 轮短切验证：Cloudflare AAAA 回源仍出现 `/` 超时、`/api/state` / 静态 JS「200 后传输中断」与 `favicon.ico` 超时；本地 8443 反代已验证普通响应 `Content-Length` 正确且 SSE 首事件可读，因此问题不在本地 HTTP 层，而在公网 IPv6 入站路径质量。所有失败均已回滚到 Tunnel CNAME。
- `deploy/ipv6_proxy.py` 已保留 `Host` 过滤、去掉重复 `date/server` 响应头，并让 `/api/stream` 单独保持流式；普通 HTTP 响应使用正确 `Content-Length`。`cloudflare_ipv6.py` 与 `restore_tunnel_dns.py` 的 Cloudflare API 调用固定走 IPv4，避免本机 IPv6 出口偶发 SSL EOF；`switch_ipv6_direct.sh on` 改为 DNS 写入成功后再启用 marker。
- 当前已签发 Let's Encrypt 正式证书（`deploy/certs/quant.yiyeying.com.pem/.key`，Cloudflare Origin CA 保留作备用），`ipv6_proxy.py` 已接入 `trust_env=False` 与入站 IPv6 MTU/MSS 钳制，并开启 `quant.yiyeying.com` 灰云 `AAAA`（`proxied=False`）直指 `:8443`。
- 实测本机直连 `https://quant.yiyeying.com:8443/`（Let's Encrypt 正式证书 `ssl_verify_result=0`）：`/` `10.5ms`、`app.js?v=25` `17.5ms`、`lightweight-charts` `18.9ms`、`/api/state` `33.2ms` 全部 `200 OK`。
- 注意：若本机同时开启代理的 TUN/Fake-IP 模式，系统 DNS 可能被拦截为假 IPv4（`198.18.x.x`）并抹除 `AAAA` 记录；此环境下本机请访问 `http://127.0.0.1:8765/` 或在代理软件关闭增强模式 / 将 `*.yiyeying.com` 加入 Fake-IP 直连规则，外网建议用手机 4G/5G 访问 `https://quant.yiyeying.com:8443/` 复核。

## 经用户授权后恢复历史 Tunnel 方式

```bash
launchctl enable "gui/$(id -u)/com.yiyeying.quant-tunnel"
launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/com.yiyeying.quant-tunnel.plist"
curl --noproxy '*' --fail http://127.0.0.1:20241/ready && \
  /Users/tutu/App/Quant-Agent/deploy/switch_ipv6_direct.sh off
```

该命令把 DNS 恢复为原 Cloudflare Tunnel CNAME，备份记录见 `logs/quant-dns-backup-20261114.json`。
