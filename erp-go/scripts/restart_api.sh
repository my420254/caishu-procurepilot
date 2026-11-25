#!/bin/bash
set -euo pipefail
cd /home/yang/ERP-AGENT-open-source
pid=$(ss -ltnp | awk '/:8010/ { if (match($0, /pid=[0-9]+/)) print substr($0, RSTART+4, RLENGTH-4) }' | head -1)
if [ -n "${pid}" ]; then
  kill "$pid"
  for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do
    if ! ss -ltn | grep -q ':8010'; then
      break
    fi
    sleep 0.4
  done
fi
if ss -ltn | grep -q ':8010'; then
  echo "8010 still busy" >&2
  exit 1
fi
nohup bash erp-go/scripts/start_api.sh > /tmp/erp-api.log 2>&1 &
echo $! > /tmp/erp-api.pid
for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do
  if curl -fsS --max-time 2 http://127.0.0.1:8010/health >/dev/null 2>&1; then
    echo "api up pid $(cat /tmp/erp-api.pid)"
    exit 0
  fi
  sleep 0.5
done
echo "api failed" >&2
tail -n 30 /tmp/erp-api.log >&2 || true
exit 1
