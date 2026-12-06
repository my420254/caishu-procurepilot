"""Langfuse 全景脱敏可观测模块（默认 redacted_full，支持 metadata_only 降级）。

核心设计原则：
1. 精准脱敏凭证与个人联系信息（密码、Secret、Token、API Key、Bearer/JWT、sk-* 密钥、手机号、邮箱局部），
   100% 保留系统/子智能体提示词、Skill 披露、记忆上下文、MCP 工具完整入参/回执、沙箱脚本、Rubric 理由与报错堆栈。
2. 零静默吞错：Langfuse 上报异常时通过 ``agent_logger.warning`` 明确告警，绝不阻断业务主链路。
"""
from __future__ import annotations

import asyncio
import functools
import hashlib
import hmac
import json
import os
import re
import threading
import time
import traceback
from contextvars import ContextVar
from typing import Any

from langchain_core.callbacks import BaseCallbackHandler

from .log_utils import agent_logger

_current = ContextVar("erp_trace", default=None)
_client = None
_client_lock = threading.Lock()

_SENSITIVE_KEY_TOKENS = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "authorization",
    "cookie",
    "private_key",
)
_RE_BEARER = re.compile(r"(Bearer\s+)[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE)
_RE_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{6,}\b")
_RE_SK = re.compile(r"\bsk-[A-Za-z0-9_-]{12,}\b")
_RE_MOBILE = re.compile(r"(?<!\d)(1[3-9]\d{9})(?!\d)")
_RE_EMAIL = re.compile(r"\b([A-Za-z0-9._%+-]+)@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")

_ALLOWED_TOOL_NAMES = {
    "task",
    "read_memory",
    "remember",
    "list_skills",
    "read_skill",
    "read_skill_resource",
    "request_order_info",
    "generate_chart",
    "web_search",
    "web_fetch",
    "download_sandbox_file",
    "list_sandbox_files",
    "generate_document",
    "generate_table_report",
    "execute",
    "ls",
    "read_file",
    "write_file",
    "edit_file",
    "glob",
    "grep",
    "write_todos",
}


def content_policy() -> str:
    """读取上报内容策略：默认 ``redacted_full``，可显式设为 ``metadata_only``。"""
    raw = str(os.getenv("ERP_LANGFUSE_CONTENT_POLICY", "redacted_full") or "redacted_full").strip().lower()
    return "metadata_only" if raw == "metadata_only" else "redacted_full"


def _truncate_text(text: str, max_str_len: int) -> str:
    if max_str_len > 0 and len(text) > max_str_len:
        half = max(64, max_str_len // 2)
        omitted = len(text) - half * 2
        return f"{text[:half]}...[truncated {omitted} chars]...{text[-half:]}"
    return text


def redact_text(text: str, max_str_len: int = 16000) -> str:
    """对文本中的 Bearer/JWT/sk-* 密钥、11 位手机号与邮箱局部进行精准脱敏。"""
    out = _RE_BEARER.sub(r"\1[REDACTED]", text)
    out = _RE_JWT.sub("[REDACTED]", out)
    out = _RE_SK.sub("[REDACTED]", out)
    out = _RE_MOBILE.sub("[REDACTED]", out)
    out = _RE_EMAIL.sub(r"[REDACTED]@\2", out)
    return _truncate_text(out, max_str_len)


def _is_sensitive_key(key: Any) -> bool:
    low = str(key or "").strip().lower()
    return any(tok in low for tok in _SENSITIVE_KEY_TOKENS)


def redact_payload(obj: Any, max_str_len: int = 16000, _depth: int = 0) -> Any:
    """递归脱敏 dict / list / str / LangChain BaseMessage，保留业务诊断正文。"""
    if _depth > 12:
        return "[max-depth]"
    if obj is None or isinstance(obj, (bool, int, float)):
        return obj
    if isinstance(obj, str):
        # 若是 JSON 字符串，尽量解析后按键名递归脱敏再序列化
        stripped = obj.strip()
        if stripped.startswith(("{", "[")) and len(stripped) <= max_str_len * 2:
            try:
                parsed = json.loads(obj)
                redacted = redact_payload(parsed, max_str_len=max_str_len, _depth=_depth + 1)
                return _truncate_text(
                    json.dumps(redacted, ensure_ascii=False, separators=(",", ":")),
                    max_str_len,
                )
            except (ValueError, TypeError):
                pass
        return redact_text(obj, max_str_len=max_str_len)
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            key_str = str(k)
            if _is_sensitive_key(key_str):
                out[key_str] = "[REDACTED]"
            else:
                out[key_str] = redact_payload(v, max_str_len=max_str_len, _depth=_depth + 1)
        return out
    if isinstance(obj, (list, tuple)):
        return [redact_payload(item, max_str_len=max_str_len, _depth=_depth + 1) for item in obj]
    # LangChain BaseMessage 或带 content/type 的消息对象
    if hasattr(obj, "content"):
        msg_dict: dict[str, Any] = {
            "role": getattr(obj, "type", obj.__class__.__name__),
            "content": redact_payload(getattr(obj, "content", ""), max_str_len=max_str_len, _depth=_depth + 1),
        }
        tool_calls = getattr(obj, "tool_calls", None)
        if tool_calls:
            msg_dict["tool_calls"] = redact_payload(tool_calls, max_str_len=max_str_len, _depth=_depth + 1)
        return msg_dict
    return redact_text(str(obj), max_str_len=max_str_len)


def client():
    """懒加载线程安全的 Langfuse 客户端单例；关键开关或密钥缺失时返回 None 降级关闭。"""
    global _client
    if os.getenv("ERP_LANGFUSE_ENABLED", "false").lower() != "true":
        return None
    if not all(
        os.getenv(k)
        for k in ("LANGFUSE_SECRET_KEY", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_BASE_URL", "ERP_TRACE_HASH_KEY")
    ):
        return None
    with _client_lock:
        if _client is None:
            try:
                from langfuse import Langfuse

                if os.getenv("ERP_LANGFUSE_DIRECT", "false").lower() == "true":
                    from urllib.parse import urlparse

                    host = urlparse(os.environ["LANGFUSE_BASE_URL"]).hostname
                    if host:
                        os.environ["NO_PROXY"] = ",".join(filter(None, [os.getenv("NO_PROXY", ""), host]))
                _client = Langfuse(
                    timeout=10,
                    flush_at=20,
                    flush_interval=5,
                    environment=os.getenv("ERP_TRACE_ENVIRONMENT", "development"),
                    release=os.getenv("ERP_TRACE_RELEASE", "unversioned"),
                )
            except Exception as exc:
                agent_logger.warning("Langfuse observability error (client init): %s", exc)
                return None
    return _client


def pseudonym(value):
    """使用服务端密钥做 HMAC-SHA256 单向假名摘要（截取前 32 位），防止明文身份标识外泄。"""
    hash_key = os.getenv("ERP_TRACE_HASH_KEY", "") or "erp-local-default"
    return hmac.new(hash_key.encode(), str(value).encode(), hashlib.sha256).hexdigest()[:32]


class Trace:
    """单次 HTTP 请求级别的脱敏全景追踪上下文管理器（单一权威 32 位 hex trace_id）。"""

    def __init__(self, user, thread, resume=False, trace_id: str | None = None):
        import uuid

        self.client = client()
        self.root = None
        cleaned = str(trace_id or "").strip().lower().replace("-", "")
        self.trace_id = cleaned if len(cleaned) == 32 and all(c in "0123456789abcdef" for c in cleaned) else uuid.uuid4().hex
        self.started = time.perf_counter()
        self.first_token = False
        self.policy = content_policy()
        if self.client:
            try:
                from langfuse import propagate_attributes

                identity = {"user_id": pseudonym(user), "session_id": pseudonym(thread)}
                with propagate_attributes(**identity):
                    self.root = self.client.start_observation(
                        name="erp.request",
                        as_type="span",
                        trace_context={"trace_id": self.trace_id},
                    )
                if getattr(self.root, "trace_id", None):
                    self.trace_id = str(self.root.trace_id).strip().lower()
                self.root.update(metadata={**identity, "resume": bool(resume), "content_policy": self.policy})
            except Exception as exc:
                agent_logger.warning("Langfuse observability error (root span): %s", exc)
                self.root = None
        self.callback = LangfuseObservabilityCallback(self)

    def start(self, name, parent=None, generation=False):
        """开启子 Span 或 LLM Generation 观测节点。"""
        if not self.root:
            return None
        try:
            return self.client.start_observation(
                name=name,
                as_type="generation" if generation else "span",
                trace_context={"trace_id": self.root.trace_id, "parent_span_id": (parent or self.root).id},
            )
        except Exception as exc:
            agent_logger.warning("Langfuse observability error (start %s): %s", name, exc)
            return None

    def event(self, name, **numbers):
        """记录离散遥测事件（如首字延迟、HITL 中断/恢复、Rubric 判定）。"""
        span = self.start(name)
        if span:
            try:
                meta = {
                    k: (v if isinstance(v, (int, float, bool)) else redact_payload(v))
                    for k, v in numbers.items()
                }
                span.update(metadata=meta)
                span.end()
            except Exception as exc:
                agent_logger.warning("Langfuse observability error (event %s): %s", name, exc)

    def score(self, name: str, value: float, comment: str | None = None) -> None:
        """向当前 Trace 上报结构化评分（如 Rubric 打分与扣分理由）。"""
        if not self.client or not self.root:
            return
        try:
            if hasattr(self.client, "create_score"):
                self.client.create_score(
                    trace_id=self.root.trace_id,
                    name=name,
                    value=float(value),
                    comment=redact_text(comment) if comment else None,
                )
        except Exception as exc:
            agent_logger.warning("Langfuse observability error (score %s): %s", name, exc)

    def finish(self, status):
        """结束根追踪 Span，闭合未关闭的子节点并写入总状态与耗时。"""
        self.callback.close()
        if self.root:
            try:
                self.root.update(
                    metadata={"status": status, "duration_ms": (time.perf_counter() - self.started) * 1000}
                )
                self.root.end()
            except Exception as exc:
                agent_logger.warning("Langfuse observability error (finish): %s", exc)


def event(name, **numbers):
    """向当前协程绑定的追踪上下文发送事件。"""
    trace = _current.get()
    if trace:
        trace.event(name, **numbers)


def measured(name):
    """内部耗时打点装饰器。"""

    def decorate(fn):
        @functools.wraps(fn)
        def wrapped(*args, **kwargs):
            start = time.perf_counter()
            try:
                result = fn(*args, **kwargs)
            except BaseException:
                event(name, success=False, duration_ms=(time.perf_counter() - start) * 1000)
                raise
            event(name, success=True, duration_ms=(time.perf_counter() - start) * 1000)
            return result

        return wrapped

    return decorate


class LangfuseObservabilityCallback(BaseCallbackHandler):
    """全景脱敏 LangChain 回调处理器：在 redacted_full 模式下完整上报脱敏后入参/输出/堆栈。"""

    run_inline = True

    def __init__(self, trace: Trace):
        self.trace = trace
        self.spans: dict[Any, Any] = {}
        self.lock = threading.RLock()

    def _is_full(self) -> bool:
        return getattr(self.trace, "policy", content_policy()) == "redacted_full"

    def begin(self, run_id, parent_run_id, name, generation=False, input_payload=None):
        with self.lock:
            span = self.trace.start(name, self.spans.get(parent_run_id), generation)
            self.spans[run_id] = span
        if span and self._is_full() and input_payload is not None:
            try:
                span.update(input=redact_payload(input_payload))
            except Exception as exc:
                agent_logger.warning("Langfuse observability error (update input %s): %s", name, exc)

    def end(self, run_id, failed=False, usage=None, model=None, output_payload=None, error=None):
        with self.lock:
            span = self.spans.pop(run_id, None)
        if not span:
            return
        try:
            values: dict[str, Any] = {"metadata": {"failed": failed}}
            if usage:
                values["usage_details"] = {
                    dest: int(usage[k])
                    for k, dest in [("input_tokens", "input"), ("output_tokens", "output"), ("total_tokens", "total")]
                    if isinstance(usage.get(k), int)
                }
            if model and re.fullmatch(r"[a-zA-Z0-9._:/-]{1,80}", model):
                values["model"] = model
            if self._is_full():
                if output_payload is not None:
                    values["output"] = redact_payload(output_payload)
                if error is not None:
                    stack = "".join(traceback.format_exception(type(error), error, error.__traceback__))
                    values["metadata"]["error_type"] = type(error).__name__
                    values["metadata"]["error_stack"] = redact_text(stack, max_str_len=4000)
            span.update(**values)
            span.end()
        except Exception as exc:
            agent_logger.warning("Langfuse observability error (end span): %s", exc)

    def on_chain_start(self, serialized, inputs, *, run_id, parent_run_id=None, **kw):
        del serialized, kw
        self.begin(run_id, parent_run_id, "agent.step", input_payload=inputs)

    def on_chain_end(self, outputs, *, run_id, **kw):
        del kw
        self.end(run_id, output_payload=outputs)

    def on_chain_error(self, error, *, run_id, **kw):
        del kw
        self.end(run_id, failed=True, error=error)

    def on_chat_model_start(self, serialized, messages, *, run_id, parent_run_id=None, tags=None, **kw):
        del serialized, kw
        name = "model.router" if "review_router" in (tags or []) else "model.call"
        self.begin(run_id, parent_run_id, name, generation=True, input_payload=messages)

    def on_llm_start(self, serialized, prompts, *, run_id, parent_run_id=None, **kw):
        del serialized, kw
        self.begin(run_id, parent_run_id, "model.call", generation=True, input_payload=prompts)

    def on_llm_end(self, response, *, run_id, **kw):
        del kw
        usage = None
        model = None
        outputs = []
        for row in getattr(response, "generations", []) or []:
            for g in row:
                msg = getattr(g, "message", None)
                usage = getattr(msg, "usage_metadata", None) or usage
                model = (getattr(msg, "response_metadata", {}) or {}).get("model_name") or model
                if msg is not None:
                    outputs.append(msg)
                elif getattr(g, "text", None):
                    outputs.append(g.text)
        self.end(run_id, usage=usage, model=model, output_payload=outputs if outputs else None)

    def on_llm_error(self, error, *, run_id, **kw):
        del kw
        self.end(run_id, failed=True, error=error)

    def on_tool_start(self, serialized, input_str, *, run_id, parent_run_id=None, **kw):
        del kw
        name = str((serialized or {}).get("name", "") or "")
        is_erp_tool = (
            name.startswith(("part_", "supplier_", "inventory_", "order_"))
            and name.replace("_", "").isascii()
            and name.replace("_", "").isalnum()
        )
        if name not in _ALLOWED_TOOL_NAMES and not is_erp_tool:
            name = "other"
        self.begin(run_id, parent_run_id, "tool." + name, input_payload=input_str)

    def on_tool_end(self, output, *, run_id, **kw):
        del kw
        failed = getattr(output, "status", None) == "error"
        raw_content = getattr(output, "content", output)
        try:
            data = json.loads(raw_content)
            if isinstance(data, dict) and isinstance(data.get("code"), int):
                failed |= data["code"] >= 400
        except (ValueError, TypeError) as exc:
            agent_logger.debug("Langfuse tool output JSON check skipped: %s", exc)
        self.end(run_id, failed=failed, output_payload=raw_content)

    def on_tool_error(self, error, *, run_id, **kw):
        del kw
        self.end(run_id, failed=True, error=error)

    def close(self):
        for run_id in list(self.spans):
            self.end(run_id, failed=True)


# 向后兼容旧符号
MetadataCallback = LangfuseObservabilityCallback


def traced_stream(fn):
    """装饰器：包装异步 SSE 流式响应函数并自动追踪首字延迟、中断/完成终态。"""

    @functools.wraps(fn)
    async def wrapped(*args, **kwargs):
        import inspect

        bound = inspect.signature(fn).bind(*args, **kwargs)
        bound.apply_defaults()
        trace = Trace(
            bound.arguments["user_id"],
            bound.arguments["thread_id"],
            bound.arguments.get("resume_data") is not None,
        )
        token = _current.set(trace)
        status = "cancelled"
        try:
            async for chunk in fn(*args, **kwargs):
                if "event: error\n" in chunk:
                    status = "failed"
                if "event: interrupt\n" in chunk or "event: interrupted\n" in chunk:
                    status = "interrupted"
                if "event: interrupt\n" in chunk:
                    trace.event("hitl.interrupt")
                if "event: token\n" in chunk and not trace.first_token:
                    trace.first_token = True
                    trace.event("request.first_token", duration_ms=(time.perf_counter() - trace.started) * 1000)
                if "event: done\n" in chunk and status not in ("failed", "interrupted"):
                    status = "interrupted" if '"interrupted": true' in chunk else "completed"
                yield chunk
        except (asyncio.CancelledError, GeneratorExit):
            status = "cancelled"
            raise
        except BaseException:
            status = "failed"
            raise
        finally:
            trace.finish(status)
            _current.reset(token)

    return wrapped


def current_trace_id() -> str:
    """返回当前活跃请求的权威 32 位 hex trace_id（即使 Langfuse 关闭亦稳定可用）。"""
    trace = _current.get()
    if trace is None:
        return ""
    if getattr(trace, "root", None) and getattr(trace.root, "trace_id", None):
        return str(trace.root.trace_id).strip().lower()
    return str(getattr(trace, "trace_id", "") or "").strip().lower()


def score_trace(trace_id: str, name: str, value: float, comment: str | None = None) -> bool:
    """跨请求按 trace_id 回写 Langfuse 评分（如 5 分钟后用户点踩闭环）。"""
    c = client()
    cleaned = str(trace_id or "").strip().lower().replace("-", "")
    if not c or not cleaned or not hasattr(c, "create_score"):
        return False
    try:
        c.create_score(
            trace_id=cleaned,
            name=name,
            value=float(value),
            comment=redact_text(comment) if comment else None,
        )
        return True
    except Exception as exc:
        agent_logger.warning("Langfuse observability error (score_trace %s): %s", name, exc)
        return False


def current_trace_headers():
    """为出站 HTTP/MCP 调用构造 X-Trace-Id 与 W3C traceparent 全链路透传请求头。"""
    import uuid

    trace = _current.get()
    trace_id = current_trace_id()
    span_id = ""
    if trace and getattr(trace, "root", None):
        span_id = str(getattr(trace.root, "id", "") or "").strip().lower()
    if not trace_id:
        return {}
    if len(span_id) != 16 or any(c not in "0123456789abcdef" for c in span_id):
        span_id = uuid.uuid4().hex[:16]
    headers = {"X-Trace-Id": trace_id}
    if len(trace_id) == 32 and all(c in "0123456789abcdef" for c in trace_id):
        headers["traceparent"] = f"00-{trace_id}-{span_id}-01"
    return headers


def traced_config(config):
    trace = _current.get()
    if not trace or not trace.root:
        return config
    return {**config, "callbacks": [*config.get("callbacks", []), trace.callback]}


async def shutdown():
    if _client:
        try:
            await asyncio.wait_for(asyncio.to_thread(_client.flush), 3)
        except Exception as exc:
            agent_logger.warning("Langfuse observability error (shutdown flush): %s", exc)
