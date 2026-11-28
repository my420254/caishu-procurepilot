# Langfuse 全景脱敏可观测与 Bad Case 飞轮

## 1. 环境配置（`.env` 勿提交）

```dotenv
ERP_LANGFUSE_ENABLED=true
LANGFUSE_BASE_URL=https://us.cloud.langfuse.com
LANGFUSE_PUBLIC_KEY=填写项目公钥
LANGFUSE_SECRET_KEY=填写项目密钥
ERP_TRACE_HASH_KEY=本地随机长字符串
ERP_TRACE_ENVIRONMENT=development
ERP_TRACE_RELEASE=填写Git版本
# 默认 redacted_full（全景脱敏）；极端合规现场可切回 metadata_only
ERP_LANGFUSE_CONTENT_POLICY=redacted_full
```

---

## 2. 全景脱敏策略（`redacted_full`）

`src/agent/observability.py` 提供递归脱敏器 `redact_payload(obj)`：

- **精准脱敏凭证与个人隐私**：
  - 键名命中 `password` / `secret` / `token` / `api_key` / `authorization` / `cookie` / `private_key` → `[REDACTED]`；
  - 文本命中 `Bearer <jwt>`、`sk-*` 密钥、11 位中国大陆手机号 → `[REDACTED]`；邮箱局部掩码为 `[REDACTED]@domain`。
- **100% 保留研发诊断上下文**：
  - 完整系统与子智能体提示词、按需披露的 Skill 正文、WARM/COLD 记忆召回、23 个原子 MCP 工具完整入参/回执、沙箱代码、Rubric 打分与扣分理由、脱敏后异常类型与堆栈；
  - 超长单字段按 `16,000` 字符头尾截断防撑爆上报接口。
- **零静默吞错与业务零阻断**：
  - 远端 Langfuse 断网或返回 500 时，通过 `agent_logger.warning` 输出明确告警，绝不 `except: pass`，同时保证对话主链路与 SSE 流 100% 正常完成。

---

## 3. 线上遥测、四维归因与 Bad Case 闭环飞轮（`evals/langfuse_flywheel.py` & `evals/replay_bad_case.py`）

采枢同时支持从离线导出 JSON 或在线 PostgreSQL `public.agent_turn_telemetry` + `agent_display_messages` + `agent_harness_traces` 自动挖掘显式与隐式 Bad Case（工具报错、循环护栏触发、高延迟、用户 👎 点踩、连续同义追问 Rephrase、负向纠错表达、HITL 中途放弃），经 `redact_payload` 二次脱敏后完成**四维根因归因**（`context_failure` / `tool_interface_failure` / `reasoning_failure` / `model_capability`）、**真实策略/Prompt 对比评估**（零硬编码倍率凑数）与**单会话沙箱无损重放 + 黄金回归集回流**：

```bash
# 1. 从追踪文件或 PostgreSQL 遥测表导出脱敏 Bad Case（含四维归因标签）
.venv/bin/python -m evals.langfuse_flywheel export-bad-cases \
  --input traces.json \
  --output evals/golden_suite/bad_cases.jsonl \
  --max-score 0.7

# 或直连 PostgreSQL 在线遥测表挖掘显式+隐式负向样本
.venv/bin/python -m evals.langfuse_flywheel mine-pg \
  --output evals/golden_suite/bad_cases.jsonl

# 2. 基于真实渲染长度、确定性路由与轨迹回放的新旧 Prompt / 策略对比
.venv/bin/python -m evals.langfuse_flywheel compare-prompts \
  --dataset evals/golden_suite/bad_cases.jsonl \
  --baseline main_v1 \
  --candidate main_compact_v2

# 3. 单会话 / Bad Case 沙箱零副作用回放（ShadowWriteShield 拦截写操作）并回流至 golden_200.jsonl 回归集
.venv/bin/python -m evals.replay_bad_case \
  --input evals/golden_suite/bad_cases.jsonl \
  --promote-to evals/golden_suite/golden_200.jsonl
```

## 4. 单元测试与发布门禁检查

```bash
.venv/bin/pytest src/test/test_observability.py src/test/test_langfuse_flywheel.py src/test/test_agentops_closed_loop.py -v
.venv/bin/python -m evals.release_gate
```
