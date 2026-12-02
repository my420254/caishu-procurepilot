# 历史全局手册已归档（不再向主 Agent 重复注入）

采枢（CaiShu）的主提示词、子代理委派协议与三层记忆已统一收口至：
- `src/agent/memory/prompts.py::MAIN_SYSTEM_PROMPT`
- `src/agent/subagents/configs/*.yaml`
- `src/agent/memory/`（PostgreSQL `PostgresKVStore` 三层记忆）

此文件仅作目录归档占位，不再通过 `create_deep_agent(memory=[...])` 每轮重复注入。
