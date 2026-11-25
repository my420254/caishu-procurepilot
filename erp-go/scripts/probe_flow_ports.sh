#!/bin/bash
set -euo pipefail
echo "=== ports ==="
ss -ltn | grep -E ':3000|:8010|:9000|:8081|:27017' || true
echo "=== health ==="
curl -fsS --max-time 5 http://127.0.0.1:8081/health || echo "go down"
echo
curl -fsS --max-time 5 http://127.0.0.1:8010/health || echo "api down"
echo
curl -fsS -o /dev/null -w "web %{http_code}\n" --max-time 5 http://127.0.0.1:3000/ || echo "web down"
