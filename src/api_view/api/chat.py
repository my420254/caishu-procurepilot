"""
核心 SSE 流式对话 + 中断检测 + 中断恢复 + 展示消息持久化

关键设计：
- 双模式流: stream_mode=["messages", "values"], subgraphs=True
- 输出格式: (namespace, mode, data) 三元组
- 中断检测在 messages 处理之前（values 流优先）
- display_messages 实时累积（用户消息 + 助手回复 + 工具调用）
- SSE 事件协议: token / tool_start / tool_args / tool_result / tool_end / interrupt / done
"""
import asyncio
import hashlib
import json
import uuid
from typing import AsyncGenerator, Literal, Optional
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from langgraph.types import Command
from pydantic import BaseModel, Field

from ..agent_loader import agent_loader
from ..auth import (
    UserIdentity,
    assert_resume_permission,
    assert_thread_access,
    get_current_user,
)
from ...agent.schema import ChatRequest, ResumeRequest
from ...agent.log_utils import web_logger

router = APIRouter(prefix="/api/chat", tags=["chat"])


def sse_event(event: str, data: dict) -> str:
    """格式化 SSE 事件（严格遵循 event:/data: 协议）"""
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


# Harness 阶段 → 前端展示文案
PHASE_LABELS = {
    "planning": "📝 规划中",
    "executing": "⚙️ 执行中",
    "reviewing": "🔍 审查中",
    "result": "📊 已完成",
    "thinking": "💭 思考中",
}


from ...agent.observability import traced_stream, traced_config, event


def _build_interrupt_event_payload(interrupt_value: object) -> dict | None:
    """将 LangGraph 中断值解包为前后端统一的 interrupt 载荷。"""
    if hasattr(interrupt_value, "value"):
        interrupt_value = interrupt_value.value
    if not isinstance(interrupt_value, dict):
        return None

    if interrupt_value.get("type") == "order_info_request":
        return {
            "interrupt_type": "order_info_supplement",
            "missing_fields": interrupt_value.get("missing_fields", []),
            "message": interrupt_value.get("message", ""),
            "extracted_data": interrupt_value.get("current_data", {}),
        }

    if "action_requests" in interrupt_value:
        actions = interrupt_value.get("action_requests") or []
        review_configs = interrupt_value.get("review_configs") or []
        first_action = actions[0] if actions and isinstance(actions[0], dict) else {}
        first_cfg = review_configs[0] if review_configs and isinstance(review_configs[0], dict) else {}
        tool_name = first_action.get("name") or interrupt_value.get("tool_name", "")
        tool_args = first_action.get("args") if isinstance(first_action.get("args"), dict) else {}
        allowed_decisions = first_cfg.get("allowed_decisions") or ["approve", "edit", "reject"]
        return {
            "interrupt_type": "hitl_approval",
            "tool_name": tool_name,
            "tool_args": tool_args,
            "action_requests": actions,
            "review_configs": review_configs,
            "allowed_decisions": allowed_decisions,
            "description": first_action.get("description", ""),
            # 保留 order_data 指向 action_requests，兼容既有单测契约
            "order_data": actions,
        }

    return {
        "interrupt_type": "hitl_approval",
        "tool_name": interrupt_value.get("tool_name", ""),
        "tool_args": interrupt_value.get("tool_args", interrupt_value),
        "order_data": interrupt_value.get("tool_args", interrupt_value),
    }


def _extract_interrupt_from_state(state: object) -> dict | None:
    """从 LangGraph StateSnapshot 的 tasks / 嵌套子图 state / values 中递归提取首条未决中断。"""
    if not state:
        return None
    for task in getattr(state, "tasks", None) or ():
        for intr in getattr(task, "interrupts", None) or ():
            payload = _build_interrupt_event_payload(intr)
            if payload is not None:
                return payload
        nested_state = getattr(task, "state", None)
        if nested_state is not None:
            nested_payload = _extract_interrupt_from_state(nested_state)
            if nested_payload is not None:
                return nested_payload
    values = getattr(state, "values", None)
    if isinstance(values, dict):
        raw_list = values.get("__interrupt__") or values.get("interrupts") or ()
        for intr in raw_list:
            payload = _build_interrupt_event_payload(intr)
            if payload is not None:
                return payload
    return None


@traced_stream
async def stream_chat_response(
    message: str,
    thread_id: str,
    user_id: str = "default_user",
    username: str = "用户",
    role: str = "buyer",
    resume_data: dict = None,
) -> AsyncGenerator[str, None]:
    """
    核心流式响应生成器

    双流模式（subgraphs=True 时输出为 3-tuple）：
    - (namespace, "values", data): 检测中断（interrupts 字段）
    - (namespace, "messages", data): 逐 token 输出 + 工具调用事件

    消息累积：
    - 实时将 assistant 回复追加到 display_messages
    - 流结束后持久化到 PostgreSQL
    """
    # 每个用户按 (user_id, role) 拥有独立 Agent（含权限裁剪、Proxy、中间件缓存和 SandboxManager 映射）。
    from ...agent.ops_flags import assign_ab_variant, ops_flags_manager
    ab_info = assign_ab_variant(user_id=user_id, thread_id=thread_id)
    ab_variant = ab_info["variant"]
    ops_flags = ops_flags_manager.get_flags()

    if ab_variant == "control_v1":
        session = await agent_loader.get_session(user_id, username, role=role)
    else:
        session = await agent_loader.get_session(user_id, username, role=role, variant=ab_variant)
    config = traced_config(agent_loader.create_config(thread_id, user_id))
    if resume_data is not None:
        decisions = resume_data.get('decisions', []) if isinstance(resume_data, dict) else []
        event('hitl.resume', approved=any(d.get('type')=='approve' for d in decisions if isinstance(d,dict)),
              rejected=any(d.get('type')=='reject' for d in decisions if isinstance(d,dict)))

    # 加载已有消息（恢复场景）或初始化
    if resume_data is not None:
        display_messages = await agent_loader.get_display_messages(thread_id)
        current_input = Command(resume=resume_data)
    else:
        display_messages = await agent_loader.get_display_messages(thread_id)
        display_messages.append({
            "id": str(uuid.uuid4()),
            "role": "user",
            "content": message,
            "timestamp": datetime.now().isoformat(),
        })
        current_input = {"messages": [{"role": "user", "content": message}]}

    # 当前助手消息累积缓冲
    assistant_content = ""
    tool_calls_buffer = []
    thinking_emitted = False
    phase = "thinking"  # 当前阶段: thinking → planning → executing → reviewing → result
    last_phase = "thinking"  # 上次已发射的阶段（去重）
    last_todos_sig = None  # 上次已发射的 todo 列表签名（去重）
    last_review_sig = None
    seen_interrupt_sigs: set[str] = set()
    had_interrupt = False
    harness_trace: list = []  # Harness 阶段流转 trace（P3 可观测）

    # 同一用户的整个流串行运行，避免两个会话同时覆盖 /tmp、/workspace 中的文件。
    # ContextVar 让图表、文档、Skill 工具在并发用户之间取到正确的稳定 Proxy。
    from ...agent.backends.sandbox_holder import bind_sandbox, reset_sandbox
    from ...agent.backends.sandbox_manager import sandbox_manager
    from ...agent.runtime_context import bind_runtime, reset_runtime

    import time
    lock_started = time.perf_counter()
    await session.run_lock.acquire()
    event('request.lock_wait', duration_ms=(time.perf_counter()-lock_started)*1000)
    lease_acquired = sandbox_manager.acquire_lease(user_id)
    sandbox_token = bind_sandbox(user_id)
    runtime_tokens = bind_runtime(user_id, agent_loader.store)

    try:
        # 发射“深度思考”事件（前端展示思考动画）
        yield sse_event("thinking", {"status": "start"})
        stream_started = time.perf_counter()
        ttft_ms: float | None = None

        async for namespace, chunk_type, chunk in session.agent.astream(
            input=current_input,
            config=config,
            stream_mode=["messages", "values", "custom"],
            subgraphs=True,
        ):
            # ===== 中断检测 + 结构化 Harness 状态读取（必须在 messages 处理之前）=====
            if chunk_type == "values":
                if isinstance(chunk, dict):
                    if not namespace and chunk.get("review_decision"):
                        decision = chunk["review_decision"]
                        event('review.decision', review=decision.get('decision')=='review')
                        signature = json.dumps(decision, ensure_ascii=False, sort_keys=True)
                        if signature != last_review_sig:
                            last_review_sig = signature
                            harness_trace.append({"type": "review_decision", **decision,
                                                  "timestamp": datetime.now().isoformat()})
                    # --- 结构化阶段流转（来自 HarnessPhaseMiddleware 写入的 state.phase）---
                    new_phase = chunk.get("phase")
                    if new_phase and new_phase != last_phase:
                        last_phase = new_phase
                        phase = new_phase
                        label = PHASE_LABELS.get(new_phase, new_phase)
                        harness_trace.append({
                            "type": "phase",
                            "phase": new_phase,
                            "label": label,
                            "timestamp": datetime.now().isoformat(),
                        })
                        yield sse_event("phase", {
                            "phase": new_phase,
                            "label": label,
                        })

                    # --- 结构化 todo 列表（来自 TodoListMiddleware 的 write_todos 状态）---
                    todos = chunk.get("todos")
                    if todos is not None:
                        todos_sig = json.dumps(todos, ensure_ascii=False, sort_keys=True)
                        if todos_sig != last_todos_sig:
                            last_todos_sig = todos_sig
                            plan_items = [
                                {
                                    "id": f"todo-{i}",
                                    "content": t.get("content", ""),
                                    "status": t.get("status", "pending"),
                                }
                                for i, t in enumerate(todos)
                            ]
                            if plan_items:
                                yield sse_event("todo_update", {
                                    "phase": "planning",
                                    "todos": plan_items,
                                })

                    # --- 中断检测 ---
                    # LangGraph 新版通过 __interrupt__ 发射断点；同时保留对旧版 interrupts 字段的兼容回退。
                    # 注意：子图触发中断时先发子图 values 再发父图 values 并提交 Checkpoint，
                    # 绝不能在第一条子图 interrupt 时提前 return 强行关闭 astream，否则父图 Checkpoint 不会持久化！
                    interrupts = chunk.get("__interrupt__") or chunk.get("interrupts")
                    if interrupts:
                        had_interrupt = True
                        for interrupt_item in interrupts:
                            payload = _build_interrupt_event_payload(interrupt_item)
                            if payload is not None:
                                sig = json.dumps(payload, ensure_ascii=False, sort_keys=True)
                                if sig not in seen_interrupt_sigs:
                                    seen_interrupt_sigs.add(sig)
                                    yield sse_event("interrupt", payload)
                continue

            # ===== Custom 流处理（评审器等中间件的结构化事件）=====
            if chunk_type == "custom":
                if isinstance(chunk, dict):
                    ev_type = chunk.get("type", "")
                    if ev_type == "rubric_evaluation_start":
                        event('grader.start')
                        # 评审器开始 grading → 进入审查阶段
                        if phase != "reviewing":
                            phase = "reviewing"
                            last_phase = "reviewing"
                            yield sse_event("phase", {"phase": "reviewing", "label": "🔍 审查中"})
                    elif ev_type == "rubric_evaluation_end":
                        event('grader.end', satisfied=chunk.get('result')=='satisfied', iteration=chunk.get('iteration',0))
                        # 评审器产出结构化判定 → 发射 review_result 事件
                        review_data = {
                            "verdict": chunk.get("result", ""),
                            "explanation": chunk.get("explanation", ""),
                            "criteria": chunk.get("criteria", []),
                            "iteration": chunk.get("iteration", 0),
                        }
                        harness_trace.append({
                            "type": "review",
                            **review_data,
                            "timestamp": datetime.now().isoformat(),
                        })
                        yield sse_event("review_result", review_data)
                continue

            # ===== Messages 流处理 =====
            if chunk_type == "messages":
                # 审查路由模型的内部判定输出属于控制信号，绝不能当作助手正文或用户可见工具流推给前端。
                metadata = chunk[1] if isinstance(chunk, (tuple, list)) and len(chunk) > 1 else {}
                if isinstance(metadata, dict) and "review_router" in (metadata.get("tags") or []):
                    continue
                # chunk 格式: (message_chunk, metadata_dict)
                if isinstance(chunk, (list, tuple)) and len(chunk) >= 1:
                    token = chunk[0]
                else:
                    token = chunk

                if token is None:
                    continue

                token_type = getattr(token, "type", "")
                content = getattr(token, "content", "")
                tool_call_chunks = getattr(token, "tool_call_chunks", None)
                full_tool_calls = getattr(token, "tool_calls", None)

                # 当模型消息携带工具调用分片 tool_call_chunks 时，向下游发射 tool_start / tool_args 事件
                if tool_call_chunks:
                    # 首次收到工具调用时结束 thinking 状态
                    if not thinking_emitted:
                        if ttft_ms is None:
                            ttft_ms = round(max(0.01, (time.perf_counter() - stream_started) * 1000), 2)
                        yield sse_event("thinking", {"status": "end"})
                        thinking_emitted = True
                    for tc in tool_call_chunks:
                        if isinstance(tc, dict):
                            if tc.get("name"):
                                tool_calls_buffer.append({
                                    "id": tc.get("id", str(uuid.uuid4())),
                                    "name": tc["name"],
                                    "args": "",
                                    "status": "running",
                                })
                                yield sse_event("tool_start", {
                                    "name": tc["name"],
                                    "id": tc.get("id", ""),
                                })
                            if tc.get("args"):
                                # 追加到最近的 tool_call
                                if tool_calls_buffer:
                                    tool_calls_buffer[-1]["args"] += tc["args"]
                                yield sse_event("tool_args", {"args": tc["args"]})
                    continue

                # 兼容非流式 AIMessage.tool_calls（如部分子图或 FakeModel）
                if full_tool_calls and token_type != "tool":
                    if not thinking_emitted:
                        if ttft_ms is None:
                            ttft_ms = round(max(0.01, (time.perf_counter() - stream_started) * 1000), 2)
                        yield sse_event("thinking", {"status": "end"})
                        thinking_emitted = True
                    existing_ids = {item["id"] for item in tool_calls_buffer}
                    for tc in full_tool_calls:
                        if not isinstance(tc, dict) or not tc.get("name"):
                            continue
                        tc_id = tc.get("id") or str(uuid.uuid4())
                        if tc_id in existing_ids:
                            continue
                        existing_ids.add(tc_id)
                        args_str = json.dumps(tc.get("args") or {}, ensure_ascii=False)
                        tool_calls_buffer.append({
                            "id": tc_id,
                            "name": tc["name"],
                            "args": args_str,
                            "status": "running",
                        })
                        yield sse_event("tool_start", {"name": tc["name"], "id": tc_id})
                        yield sse_event("tool_args", {"args": args_str})
                    continue

                # 当收到工具返回结果 ToolMessage 时，更新缓冲状态并发射 tool_result / tool_end 事件
                if token_type == "tool":
                    tool_name = getattr(token, "name", "unknown")
                    tool_content = content if isinstance(content, str) else str(content)
                    # 更新 buffer 中对应工具的状态
                    for tc in tool_calls_buffer:
                        if tc["name"] == tool_name and tc["status"] == "running":
                            tc["result"] = tool_content[:1000]
                            tc["status"] = "done"
                            break

                    yield sse_event("tool_result", {
                        "name": tool_name,
                        "content": tool_content[:2000],
                    })
                    yield sse_event("tool_end", {
                        "id": getattr(token, "tool_call_id", ""),
                    })
                    continue

                # AIMessage 纯文本 → token 事件
                if content and isinstance(content, str) and content.strip():
                    # 首次收到 token 时结束 thinking
                    if not thinking_emitted:
                        if ttft_ms is None:
                            ttft_ms = round(max(0.01, (time.perf_counter() - stream_started) * 1000), 2)
                        yield sse_event("thinking", {"status": "end"})
                        thinking_emitted = True
                    assistant_content += content

                    # 判断来源（通过 namespace 元组）
                    source = "main"
                    if namespace:
                        ns_str = str(namespace)
                        if "analyst" in ns_str:
                            source = "analyst"
                        elif "order" in ns_str:
                            source = "order"
                    yield sse_event("token", {"content": content, "source": source})

        # ===== 流正常结束（含子图/父图中断后自然落盘）=====
        assistant_turn_id = str(uuid.uuid4())
        if assistant_content or tool_calls_buffer:
            display_messages.append({
                "id": assistant_turn_id,
                "role": "assistant",
                "content": assistant_content,
                "toolCalls": tool_calls_buffer if tool_calls_buffer else None,
                "timestamp": datetime.now().isoformat(),
            })

        await agent_loader.save_display_messages(thread_id, display_messages)
        await agent_loader.save_harness_trace(thread_id, harness_trace)

        if resume_data is None:
            from ...agent.telemetry import estimate_tokens, record_turn_telemetry
            latency_ms = round((time.perf_counter() - lock_started) * 1000, 2)
            tool_err_cnt = sum(
                1 for tc in tool_calls_buffer
                if isinstance(tc, dict) and (
                    str(tc.get("result") or "").lstrip().lower().startswith(("error", "错误", "失败"))
                    or '"success": false' in str(tc.get("result") or "").lower()
                )
            )
            await asyncio.to_thread(
                record_turn_telemetry,
                getattr(agent_loader, "_sync_pool", None),
                turn_id=assistant_turn_id,
                thread_id=thread_id,
                user_id=user_id,
                role=role,
                ab_variant=ab_variant,
                user_query=message,
                assistant_preview=assistant_content,
                ttft_ms=ttft_ms,
                latency_ms=latency_ms,
                token_estimate=estimate_tokens(f"{message}\n{assistant_content}"),
                tool_calls=tool_calls_buffer,
                tool_error_count=tool_err_cnt,
                loop_guard_tripped=any("ToolLoopGuard" in str(tc.get("result") or "") for tc in tool_calls_buffer if isinstance(tc, dict)),
                status="completed",
                hitl_interrupted=had_interrupt,
                is_shadow=False,
            )

            # 异步旁路影子模式调度（零阻塞主 SSE 流、100% 物理写屏蔽）
            if ops_flags.shadow_mode_enabled and ops_flags.shadow_sample_rate > 0.0:
                sample_hash = int(
                    hashlib.sha256(f"shadow:{thread_id}:{assistant_turn_id}".encode("utf-8")).hexdigest()[:8],
                    16,
                ) % 10000
                if sample_hash < int(ops_flags.shadow_sample_rate * 10000):
                    shadow_variant = (
                        ops_flags.candidate_variant
                        if ab_variant == ops_flags.baseline_variant
                        else ops_flags.baseline_variant
                    )
                    asyncio.create_task(
                        _run_shadow_turn(
                            message=message,
                            primary_thread_id=thread_id,
                            primary_turn_id=assistant_turn_id,
                            user_id=user_id,
                            username=username,
                            role=role,
                            shadow_variant=shadow_variant,
                        )
                    )

        yield sse_event("done", {"thread_id": thread_id, "interrupted": had_interrupt, "ab_variant": ab_variant})

    except Exception as e:
        web_logger.error(f"Stream error for thread {thread_id}: {e}", exc_info=True)
        if resume_data is None:
            try:
                from ...agent.telemetry import estimate_tokens, record_turn_telemetry
                fail_latency_ms = round((time.perf_counter() - lock_started) * 1000, 2)
                await asyncio.to_thread(
                    record_turn_telemetry,
                    getattr(agent_loader, "_sync_pool", None),
                    turn_id=str(uuid.uuid4()),
                    thread_id=thread_id,
                    user_id=user_id,
                    role=role,
                    ab_variant=ab_variant,
                    user_query=message,
                    assistant_preview=f"ERROR: {str(e)[:300]}",
                    ttft_ms=ttft_ms if "ttft_ms" in locals() else None,
                    latency_ms=fail_latency_ms,
                    token_estimate=estimate_tokens(message),
                    tool_calls=tool_calls_buffer,
                    tool_error_count=max(1, len(tool_calls_buffer)),
                    loop_guard_tripped=False,
                    status="failed",
                    hitl_interrupted=False,
                    is_shadow=False,
                )
            except Exception as tel_exc:
                web_logger.warning(f"Failed-turn telemetry write skipped: {tel_exc}")
        yield sse_event("error", {"message": f"服务内部错误: {str(e)[:200]}"})
        yield sse_event("done", {"thread_id": thread_id, "interrupted": False, "ab_variant": ab_variant})
    finally:
        reset_runtime(runtime_tokens)
        reset_sandbox(sandbox_token)
        if lease_acquired:
            sandbox_manager.release_lease(user_id)
        session.run_lock.release()


@router.post("/stream")
async def chat_stream(
    request: ChatRequest,
    user: UserIdentity = Depends(get_current_user),
):
    """SSE 流式对话端点（身份取自服务端验签 JWT，忽略请求体伪造的 user_id）。"""
    await agent_loader.initialize()

    thread_id = request.thread_id or agent_loader.generate_thread_id()
    existing_owner = await agent_loader.get_conversation_user_id(thread_id)
    if existing_owner and existing_owner != user.user_id and user.role != "admin":
        raise HTTPException(status_code=403, detail="该会话不属于当前用户")

    owner_user_id = existing_owner or user.user_id
    # 在流开始时就记录归属，确保在中断后 resume 能找到同一个用户沙箱。
    title = request.message[:20] + "..." if len(request.message) > 20 else request.message
    await agent_loader.save_conversation(thread_id, owner_user_id, title)

    return StreamingResponse(
        stream_chat_response(
            message=request.message,
            thread_id=thread_id,
            user_id=owner_user_id,
            username=user.username,
            role=user.role,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Thread-Id": thread_id,
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/{thread_id}/resume")
async def chat_resume(
    thread_id: str,
    request: ResumeRequest,
    user: UserIdentity = Depends(get_current_user),
):
    """中断恢复端点（校验会话归属与 RBAC 审批职责分离）。"""
    await agent_loader.initialize()
    owner_user_id = await agent_loader.get_conversation_user_id(thread_id)
    assert_resume_permission(user, owner_user_id, request.resume)

    from ...agent.telemetry import mark_hitl_resolved
    await asyncio.to_thread(mark_hitl_resolved, getattr(agent_loader, "_sync_pool", None), thread_id)

    return StreamingResponse(
        stream_chat_response(
            message="",
            thread_id=thread_id,
            user_id=owner_user_id,
            username=user.username,
            role=user.role,
            resume_data=request.resume,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Thread-Id": thread_id,
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/{thread_id}/state")
async def chat_state(
    thread_id: str,
    user: UserIdentity = Depends(get_current_user),
):
    """获取 Agent 状态（是否处于中断中，以及当前挂起的审批/补全中断载荷）"""
    await agent_loader.initialize()
    owner_user_id = await agent_loader.get_conversation_user_id(thread_id)
    assert_thread_access(user, owner_user_id)
    session = await agent_loader.get_session(owner_user_id, role=user.role)
    config = agent_loader.create_config(thread_id, owner_user_id)
    try:
        try:
            state = await session.agent.aget_state(config, subgraphs=True)
        except TypeError:
            state = await session.agent.aget_state(config)
        pending_interrupt = _extract_interrupt_from_state(state)
        is_interrupted = bool((state and state.next) or pending_interrupt)
        return {
            "thread_id": thread_id,
            "interrupted": is_interrupted,
            "interrupt": pending_interrupt,
        }
    except Exception as exc:
        web_logger.warning(f"Failed to read chat state for {thread_id}: {exc}")
        return {"thread_id": thread_id, "interrupted": False, "interrupt": None}


class FeedbackRequest(BaseModel):
    message_id: Optional[str] = None
    rating: Literal["up", "down"]
    comment: str = Field(default="", max_length=500)


def _save_feedback_sync(
    *,
    thread_id: str,
    user_id: str,
    rating: Literal["up", "down"],
    message_id: Optional[str] = None,
    comment: str = "",
) -> dict:
    from ..web_config import ensure_agent_tables, get_pg_pool
    from ...agent.telemetry import record_turn_feedback

    pool = getattr(agent_loader, "_sync_pool", None) or get_pg_pool()
    ensure_agent_tables(pool)
    return record_turn_feedback(
        pool,
        thread_id=thread_id,
        user_id=user_id,
        rating=rating,
        message_id=message_id,
        comment=comment,
    )


async def _run_shadow_turn(
    *,
    message: str,
    primary_thread_id: str,
    primary_turn_id: str,
    user_id: str,
    username: str,
    role: str,
    shadow_variant: str,
) -> None:
    """后台异步执行候选版本影子流量对比（ContextVar 强制写屏蔽，独立 shadow_thread_id 零污染）。"""
    import time
    from ...agent.backends.sandbox_holder import bind_sandbox, reset_sandbox
    from ...agent.middlewares.shadow_write_shield import shadow_execution_context
    from ...agent.runtime_context import bind_runtime, reset_runtime
    from ...agent.telemetry import estimate_tokens, record_turn_telemetry

    shadow_thread_id = f"shadow:{primary_thread_id}:{primary_turn_id[:8]}"
    shadow_turn_id = f"shd-{uuid.uuid4()}"
    t0 = time.perf_counter()
    shadow_ttft: float | None = None
    shadow_text = ""
    shadow_tools: list[dict] = []
    shadow_status = "completed"
    shadow_interrupted = False

    try:
        if shadow_variant == "control_v1":
            shd_session = await agent_loader.get_session(user_id, username, role=role)
        else:
            shd_session = await agent_loader.get_session(user_id, username, role=role, variant=shadow_variant)

        cfg = traced_config(agent_loader.create_config(shadow_thread_id, user_id))
        async with shd_session.run_lock:
            sb_tok = bind_sandbox(user_id)
            rt_tok = bind_runtime(user_id, agent_loader.store)
            try:
                with shadow_execution_context() as intercepted:
                    stream_t0 = time.perf_counter()
                    async for _ns, ctype, chunk in shd_session.agent.astream(
                        input={"messages": [{"role": "user", "content": message}]},
                        config=cfg,
                        stream_mode=["messages", "values"],
                        subgraphs=True,
                    ):
                        if ctype == "values" and isinstance(chunk, dict):
                            if chunk.get("__interrupt__") or chunk.get("interrupts"):
                                # 若子图/主图在写前触发 HITL 中断，记录为影子写拦截，绝不自动 approve 落库！
                                shadow_interrupted = True
                                intercepted.append({"tool": "hitl_interrupt_shielded", "args": {}})
                        elif ctype == "messages":
                            tok = chunk[0] if isinstance(chunk, (list, tuple)) and chunk else chunk
                            if tok is None:
                                continue
                            c_txt = getattr(tok, "content", "")
                            t_calls = getattr(tok, "tool_calls", None) or getattr(tok, "tool_call_chunks", None)
                            if t_calls:
                                if shadow_ttft is None:
                                    shadow_ttft = round(max(0.01, (time.perf_counter() - stream_t0) * 1000), 2)
                                for tc in t_calls:
                                    if isinstance(tc, dict) and tc.get("name"):
                                        shadow_tools.append({"name": tc["name"], "status": "shadow"})
                            elif isinstance(c_txt, str) and c_txt.strip() and getattr(tok, "type", "") != "tool":
                                if shadow_ttft is None:
                                    shadow_ttft = round(max(0.01, (time.perf_counter() - stream_t0) * 1000), 2)
                                shadow_text += c_txt
                    for ic in intercepted:
                        shadow_tools.append({"name": ic["tool"], "shadow_mock": True})
            finally:
                reset_runtime(rt_tok)
                reset_sandbox(sb_tok)
    except Exception as exc:
        shadow_status = "failed"
        shadow_text = f"SHADOW_ERROR: {str(exc)[:240]}"
        web_logger.warning(f"Background shadow run failed for {shadow_thread_id}: {exc}")

    try:
        await asyncio.to_thread(
            record_turn_telemetry,
            getattr(agent_loader, "_sync_pool", None),
            turn_id=shadow_turn_id,
            thread_id=primary_thread_id,
            user_id=user_id,
            role=role,
            ab_variant=shadow_variant,
            user_query=message,
            assistant_preview=shadow_text[:800],
            ttft_ms=shadow_ttft,
            latency_ms=round((time.perf_counter() - t0) * 1000, 2),
            token_estimate=estimate_tokens(f"{message}\n{shadow_text}"),
            tool_calls=shadow_tools,
            tool_error_count=1 if shadow_status == "failed" else 0,
            loop_guard_tripped=False,
            status=shadow_status,
            hitl_interrupted=shadow_interrupted,
            is_shadow=True,
        )
    except Exception as exc:
        web_logger.warning(f"Shadow telemetry persist failed: {exc}")


@router.post("/{thread_id}/feedback")
async def chat_feedback(
    thread_id: str,
    payload: FeedbackRequest,
    user: UserIdentity = Depends(get_current_user),
):
    """提交助手回复 👍/👎 显式反馈（严格校验会话归属权，并同步持久化进展示消息供刷新回显）。"""
    from ...agent.observability import redact_payload

    await agent_loader.initialize()
    owner_user_id = await agent_loader.get_conversation_user_id(thread_id)
    assert_thread_access(user, owner_user_id)
    res = await asyncio.to_thread(
        _save_feedback_sync,
        thread_id=thread_id,
        user_id=owner_user_id,
        rating=payload.rating,
        message_id=payload.message_id,
        comment=payload.comment,
    )
    try:
        safe_comment = str(redact_payload(payload.comment or ""))[:500]
        messages = await agent_loader.get_display_messages(thread_id)
        if messages:
            updated = False
            if payload.message_id:
                for m in messages:
                    if isinstance(m, dict) and m.get("id") == payload.message_id:
                        m["feedback"] = payload.rating
                        m["feedbackComment"] = safe_comment
                        updated = True
                        break
            if not updated:
                for m in reversed(messages):
                    if isinstance(m, dict) and m.get("role") == "assistant":
                        m["feedback"] = payload.rating
                        m["feedbackComment"] = safe_comment
                        updated = True
                        break
            if updated:
                await agent_loader.save_display_messages(thread_id, messages)
    except Exception as exc:
        web_logger.warning(f"Display messages feedback sync skipped for {thread_id}: {exc}")
    return {"status": "ok", "thread_id": thread_id, **res}
