#!/usr/bin/env python3
"""Write the project .env using the DeepSeek key already on this machine."""
from pathlib import Path

src = Path("/home/yang/support-agent/.env")
key = ""
for line in src.read_text(encoding="utf-8").splitlines():
    if line.startswith("DEEPSEEK_API_KEY="):
        key = line.split("=", 1)[1].strip().strip('"').strip("'")
        break
if len(key) < 10:
    raise SystemExit("existing DeepSeek key was not usable")

text = f"""DEEPSEEK_API_KEY={key}
LLM_MODEL=deepseek-flash
LLM_BASE_URL=https://api.deepseek.com
WEB_SEARCH_MODEL=deepseek-flash
DEEPSEEK_RESPONSES_URL=https://api.deepseek.com/responses
MONGODB_URI=mongodb://127.0.0.1:27017
MONGODB_DB_NAME=erp_agent
ERP_BASE_URL=http://127.0.0.1:8081
MCP_SERVER_URL=http://127.0.0.1:9000
SANDBOX_IMAGE=python:3.11-slim
SANDBOX_WARM_POOL_SIZE=0
MEMORY_WARM_EPISODE_DAYS=7
MEMORY_EPISODE_TTL_DAYS=90
MEMORY_RETRIEVAL_K=5
MEMORY_MAX_EPISODES=200
MEMORY_TOOLS_ENABLED=true
MEMORY_LLM_EXTRACTION=false
REVIEW_ROUTER_PROVIDER=deepseek
"""
dest = Path("/home/yang/ERP-AGENT-open-source/.env")
dest.write_text(text, encoding="utf-8")
print(f"wrote {dest} key_len={len(key)}")
