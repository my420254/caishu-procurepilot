# 领域文档

Engineering skills 探索 codebase 时，应如何消费这个 repo 的 domain documentation。

## 探索前先读取这些

- repo 根目录的 **`GLOSSARY.md`**（`/home/yang/ERP-AGENT-open-source/GLOSSARY.md`）
- **`docs/adr/`**（`/home/yang/ERP-AGENT-open-source/docs/adr/`）：读取与你即将处理区域相关的 ADRs。

如果这些文件不存在，**静默继续**。`domain-modeling` skill 会在 terms 或 decisions 实际被解决时懒创建它们。

## 文件结构

Single-context repo（`ERP-AGENT-open-source`）：

```
/home/yang/ERP-AGENT-open-source/
├── GLOSSARY.md
├── docs/adr/
│   ├── 0001-standard-erp-contract-and-postgresql-ssot.md
│   └── 0002-agent-copilot-boundary-and-prewrite-hitl.md
├── src/
├── erp-go/
└── frontend/
```

## 使用 glossary 的词汇

当你的输出命名某个 domain concept 时（issue title、refactor proposal、hypothesis、test name），使用 `GLOSSARY.md` 中定义的 term。不要漂移到 glossary 明确避免（`_Avoid_`）的 synonyms。

## 标记 ADR 冲突

如果你的输出与现有 ADR 矛盾，明确指出，而不是静默覆盖：

> _Contradicts ADR-0001 (...), but worth reopening because…_
