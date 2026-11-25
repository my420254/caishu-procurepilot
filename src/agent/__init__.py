"""
ERP 智能采购 Agent 核心包。

本包负责组装和编排主采购 Agent，按职责拆分为以下核心模块与子包：
- 主入口与状态编排：`main_agent`（组装 Agent 图）、`harness`（阶段状态机）、
  `review_policy`（混合审查路由）、`jev_router`（TypeSafe 结构化决策路由适配器）；
- 运行时与治理：`config`（全局配置）、`schema`（Pydantic 强类型模型）、
  `runtime_context`（请求级并发隔离上下文）、`observability`（仅元数据可观测追踪）、
  `progressive_skills`（三层渐进式技能只读披露）；
- 子包：`backends`（Docker 安全沙箱生命周期与代理）、`middlewares`（健康检查、
  审批与写操作评审门禁、出入库幂等屏障、技能同步、记忆维护、熔断器）、
  `memory`（HOT/WARM/COLD 三层记忆）、`subagents`（YAML 声明式子 Agent 加载）、
  `tools`（MCP、图表、文档、沙箱下载、联网与 HITL 补录工具）。
"""
