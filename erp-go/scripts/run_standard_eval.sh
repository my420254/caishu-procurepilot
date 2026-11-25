#!/bin/bash
set -euo pipefail
cd /home/yang/ERP-AGENT-open-source
.venv/bin/python -m evals.review_routing.run \
  --providers deepseek \
  --split test \
  --concurrency 2 \
  --output evals/review_routing/results/flash-test-20261111
.venv/bin/python -m evals.business.run \
  --extended \
  --out evals/business/results/extended-flash-20261111
