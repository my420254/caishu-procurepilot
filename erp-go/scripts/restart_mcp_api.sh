#!/bin/bash
set -euo pipefail
cd /home/yang/ERP-AGENT-open-source
for port in 9000 8010; do
  pid=$(ss -ltnp | awk -v p=":$port" '$0 ~ p { if (match($0, /pid=[0-9]+/)) print substr($0, RSTART+4, RLENGTH-4) }' | head -1)
  if [ -n "${pid}" ]; then
    kill "$pid" || true
  fi
done
for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do
  if ! ss -ltn | grep -E ':9000|:8010' >/dev/null; then
    break
  fi
  sleep 0.4
done
nohup .venv/bin/python -m src.mcp_server.server_main > /tmp/erp-mcp.log 2>&1 &
echo $! > /tmp/erp-mcp.pid
for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do
  if ss -ltn | grep -q ':9000'; then
    break
  fi
  sleep 0.4
done
nohup bash erp-go/scripts/start_api.sh > /tmp/erp-api.log 2>&1 &
echo $! > /tmp/erp-api.pid
for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do
  if curl -fsS --max-time 2 http://127.0.0.1:8010/health >/dev/null 2>&1; then
    echo "up mcp $(cat /tmp/erp-mcp.pid) api $(cat /tmp/erp-api.pid)"
    exit 0
  fi
  sleep 0.5
done
echo "failed" >&2
exit 1
