#!/bin/bash
set -e
cd /home/yang/ERP-AGENT-open-source
exec .venv/bin/python -m uvicorn src.api_view.web_main:app --host 0.0.0.0 --port 8010
