# 02_agent_core：Harness 四阶段状态机、混合审查路由与三层渐进 Skills

> **文件归属**：[`src/agent/harness.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/harness.py)、[`src/agent/review_policy.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/review_policy.py)、[`src/agent/jev_router.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/jev_router.py)、[`src/agent/middlewares/review_gate.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/middlewares/review_gate.py)、[`src/agent/progressive_skills.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/progressive_skills.py)、[`src/agent/observability.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/observability.py)  
> **模块定位**：B 端可靠 Agent 工程灵魂。把阶段状态流转从“前端正则猜阶段”升级为 Graph State 一等公民；用“规则快筛 + 有界模型路由 + 事后补救门禁”实现高精度选择性审查；并将 9 项采购技能压减至目录摘要按需披露，系统提示词瘦身 **86%**。

---

## 一、Harness 四阶段状态机 (`HarnessPhaseState`)

早期做法由网关正则看字符串“规划/执行”猜前端阶段指示灯，极其脆弱。[`harness.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/harness.py#L36-L59) 扩展 LangGraph `AgentState` 新增结构化字段：
- `phase`：`planning -> executing -> reviewing -> result`（持久化在 Checkpoint 中，供 `chat.py` `values` 流消费）；
- `plan` / `review_result` / `review_decision`；
- `PrivateStateAttr` 私有隔离状态：`_harness_rubric_source`（防手动传入自定义 `rubric` 被下一轮自动清理误删）、`_review_start`（记录本轮真实用户消息起始索引）、`_review_signals`（触发事后补救审查信号栈）。

---

## 二、混合审查路由（`ReviewPolicy`）+ 执行后补救门禁（`ReviewExecutionGate`）

```mermaid
sequenceDiagram
    autonumber
    participant BeforeHook as HarnessPhaseMiddleware.before_agent
    participant RuleFast as 确定性规则 rule()
    participant RouterBackend as 路由器(DeepSeek 93.46% / JevRouter 85.98%)
    participant ToolsRun as 工具执行阶段
    participant GateAfter as ReviewExecutionGate.after_agent (逆序先行)
    participant SafeGrader as SafeRubricMiddleware.after_agent

    BeforeHook->>BeforeHook: reset_grading() 清零上一轮状态并定位 turn_start
    BeforeHook->>RuleFast: 运行快筛 (纯只读短查 plain_lookup / 明显写操作)
    alt 规则命中
        RuleFast-->>BeforeHook: 直接返回 review / skip
    else 模糊请求 (最近6条消息 + 截断todo)
        BeforeHook->>RouterBackend: 调用结构化 ReviewRoute (timeout / 失败回 fallback="review")
        RouterBackend-->>BeforeHook: 返回 decision + task_type + checks
    end
    BeforeHook->>BeforeHook: 若 review 则 compose_rubric(BASELINE底线 + checks)

    BeforeHook->>ToolsRun: 进入主 Agent 与子 Agent 推理执行
    ToolsRun->>GateAfter: 进入逆序收尾钩子
    GateAfter->>GateAfter: 扫描 turn_start 之后 tool_calls & 失败结果
    alt 本轮原 skip 但发生了写操作/计算/工具报错
        GateAfter->>SafeGrader: 动态注入补救 rubric 开启审查
    end
    SafeGrader->>SafeGrader: max_iterations<=3 校验输出是否与工具一致，不一致打回返工
```

### `JevRouter` 与 DeepSeek 对比的核心工程规范
* [`jev_router.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/jev_router.py) 作为可插拔决策适配器，严格隔离外部 HTTP 调用风险：**禁用重定向 (`follow_redirects=False`)、禁用代理继承 (`trust_env=False`)**，并用 `parse_choice()` 严格校验返回概率和约等于 `1`、禁止使用自由文本替代受控路由原因；
* 冻结测试集对比结果显示：**DeepSeek 模糊集一致率 93.46%（100/107）优于 JEV 85.98%（92/107）**，因此生产默认保留 DeepSeek，`JevRouter` 保留开关可逆回退。

---

## 三、三层渐进式技能披露（`ProgressiveSkillsMiddleware`）

### 1. 为什么必须“目录 -> 正文 -> 资源”三层加载？
将 9 项本地采购技能正文全量灌入 System Prompt 占用庞大上下文（基础提示词激增且规则互搏）。[`progressive_skills.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/progressive_skills.py) 将加载拆成严格隔离的三级只读接口（系统提示词体积因此**缩减 86%**）：
1. **L1 目录占位符 (`SLOT = "<!-- LIVE_SKILL_CATALOG -->"`)**：启动时仅解析 YAML Frontmatter `name` 和 `description`（严格剥离正文！）；若超 `CATALOG_LIMIT = 8000` 字符自动截断并用 `list_skills(query, offset)` 翻页；
2. **L2 技能正文按需拉取 (`read_skill(skill_id)`)**：上限 `DOCUMENT_LIMIT = 65536` 字节，由模型确有业务需求时按需触发；
3. **L3 技能附件与引用 (`read_skill_resource(skill_id, path)`)**：限制扩展名白名单 `TEXT_SUFFIXES`（封锁 `credentials.json`/`secrets.json`），上限 `1 MiB`。

### 2. 安全边界（防路径穿越与符号链接逃逸）
* `safe_relative()` 与 `local_path()` 逐级校验每个路径分量，**严禁 `..`、`\`、`:`、隐藏文件及任何符号链接（哪怕 symlink 目标仍在技能目录内也一律拒绝）**，再用 `resolved.is_relative_to(base.resolve())` 验证真实物理归属。
* 支持跨存储融合：除了本地预置技能目录，自动聚合 `PostgresKVStore`（`("persisted-skills", user_id)`）中的用户动态安装技能，且经 `attach_to_subagents()` 同步共享目录视图但**不授予额外写权限或代码执行权**。

---

## 四、Langfuse Metadata-Only 可观测追踪（`observability.py`）

* 通过 `Trace` 与 `MetadataCallback(run_inline=True)` 实现完全零商业泄密追踪：
  - 使用 `hmac.new(ERP_TRACE_HASH_KEY, ..., sha256)[:32]` 生成不可逆用户和线程假名；
  - 彻底屏蔽 `inputs`、`outputs`、`prompts` 和异常堆栈明文，仅发送结构化 `usage_details` 整数、正则白名单校验后的模型名与耗时 `duration_ms`。

---

## 五、常见陷阱与面试提问点

- **陷阱**：如果把 `ReviewExecutionGate` 放在 `SafeRubricMiddleware` **前面**注册，在 `after_agent` 逆序阶段 `SafeRubricMiddleware` 先运行完后 `ReviewExecutionGate` 才事后追加 `rubric`，导致本轮根本审查不到！顺序必须是 `[SafeRubricMiddleware, ReviewExecutionGate]`。
- **高频面试题**：如果用户已经处于 `HarnessPhaseMiddleware` 注入的自动审查流中，同时又在测试/业务接口手工传了一个自定义 `rubric`，中间件怎么区分“用户的显式规则”与“上一轮系统自动塞进去的脏残留”？（靠隐藏私有字段 `_harness_rubric_source == "auto"` 标记精准识别，绝不误删外部显式传参。）
