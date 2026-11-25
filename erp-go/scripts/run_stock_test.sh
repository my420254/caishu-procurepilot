#!/bin/bash
set -euo pipefail
cd /home/yang/ERP-AGENT-open-source
PYTHONPATH=src .venv/bin/python -m unittest test.test_stock_idempotency -v
