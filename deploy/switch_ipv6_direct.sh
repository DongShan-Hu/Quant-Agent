#!/bin/zsh
set -e
ROOT="/Users/tutu/App/Quant-Agent"
MODE="${1:-status}"
MARKER="$ROOT/deploy/ipv6-direct.enabled"

case "$MODE" in
  on)
    "$ROOT/python/bin/python3.12" "$ROOT/deploy/cloudflare_ipv6.py" enable
    ;;
  off)
    rm -f "$MARKER"
    "$ROOT/python/bin/python3.12" "$ROOT/deploy/restore_tunnel_dns.py"
    ;;
  status)
    if [ -f "$MARKER" ]; then echo 'ipv6-direct: enabled'; else echo 'ipv6-direct: disabled'; fi
    "$ROOT/python/bin/python3.12" "$ROOT/deploy/cloudflare_ipv6.py" ddns
    ;;
  *)
    echo "usage: $0 [on|off|status]" >&2
    exit 2
    ;;
esac
