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

## 3. Bad Case 数据飞轮（`evals/langfuse_flywheel.py`）

```bash
# 1. 导出低分/失败/高耗时 Bad Case（自动二次脱敏）
python -m evals.langfuse_flywheel export-bad-cases \
  --input traces.json \
  --output evals/golden/bad_cases.jsonl \
  --max-score 0.7

# 2. 新旧 Prompt 对比回归
python -m evals.langfuse_flywheel compare-prompts \
  --dataset evals/golden/bad_cases.jsonl \
  --baseline v1-old \
  --candidate v2-new
```

## 4. 单元测试与静态检查

```bash
.venv/bin/pytest -p asyncio src/test/test_observability.py src/test/test_langfuse_flywheel.py -v
```
