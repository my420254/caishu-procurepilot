"""可选开启的仅元数据（Metadata-Only）Langfuse 链路追踪模块。

核心隐私与安全约定：
- 仅记录脱敏的用户/线程假名（HMAC-SHA256）、模型名、耗时与 Token 计数；
- 绝不透传对话正文、输入提示词、工具参数或原始异常堆栈。
"""
import asyncio
import functools
import hashlib
import hmac
import os
import re
import threading
import time
from contextvars import ContextVar
from langchain_core.callbacks import BaseCallbackHandler

_current = ContextVar('erp_trace', default=None)
_client = None
_client_lock = threading.Lock()


def client():
    """懒加载线程安全的 Langfuse 客户端单例；关键开关或密钥缺失时返回 None 降级关闭。"""
    global _client
    if os.getenv('ERP_LANGFUSE_ENABLED', 'false').lower() != 'true': return None
    if not all(os.getenv(k) for k in ('LANGFUSE_SECRET_KEY', 'LANGFUSE_PUBLIC_KEY', 'LANGFUSE_BASE_URL', 'ERP_TRACE_HASH_KEY')): return None
    with _client_lock:
        if _client is None:
            try:
                from langfuse import Langfuse
                if os.getenv('ERP_LANGFUSE_DIRECT','false').lower()=='true':
                    from urllib.parse import urlparse
                    host=urlparse(os.environ['LANGFUSE_BASE_URL']).hostname
                    if host: os.environ['NO_PROXY']=','.join(filter(None,[os.getenv('NO_PROXY',''),host]))
                _client = Langfuse(timeout=10, flush_at=20, flush_interval=5,
                    environment=os.getenv('ERP_TRACE_ENVIRONMENT','development'),
                    release=os.getenv('ERP_TRACE_RELEASE','unversioned'))
            except Exception: return None
    return _client


def pseudonym(value):
    """使用服务端密钥做 HMAC-SHA256 单向假名摘要（截取前 32 位），防止明文身份标识外泄。"""
    return hmac.new(os.environ['ERP_TRACE_HASH_KEY'].encode(), str(value).encode(), hashlib.sha256).hexdigest()[:32]


class Trace:
    """单次 HTTP 请求级别的轻量脱敏追踪上下文管理器。"""

    def __init__(self, user, thread, resume=False):
        self.client = client()
        self.root = None
        self.started = time.perf_counter()
        self.first_token = False
        if self.client:
            try:
                from langfuse import propagate_attributes
                identity={'user_id':pseudonym(user),'session_id':pseudonym(thread)}
                with propagate_attributes(**identity):
                    self.root = self.client.start_observation(name='erp.request', as_type='span')
                self.root.update(metadata={**identity,'resume': bool(resume), 'content_policy': 'metadata_only'})
            except Exception: self.root = None
        self.callback = MetadataCallback(self)

    def start(self, name, parent=None, generation=False):
        """开启子 Span 或 LLM Generation 观测节点。"""
        if not self.root: return None
        try:
            return self.client.start_observation(name=name, as_type='generation' if generation else 'span',
                trace_context={'trace_id': self.root.trace_id, 'parent_span_id': (parent or self.root).id})
        except Exception: return None

    def event(self, name, **numbers):
        """记录仅包含数值与布尔字段的离散遥测事件（自动过滤非数值字段）。"""
        span = self.start(name)
        if span:
            try:
                span.update(metadata={k:v for k,v in numbers.items() if isinstance(v,(int,float,bool))})
                span.end()
            except Exception: pass

    def finish(self, status):
        """结束根追踪 Span，闭合未关闭的子节点并写入总状态与耗时。"""
        self.callback.close()
        if self.root:
            try:
                self.root.update(metadata={'status': status, 'duration_ms': (time.perf_counter()-self.started)*1000})
                self.root.end()
            except Exception: pass


def event(name, **numbers):
    """向当前协程绑定的追踪上下文发送离散数值事件。"""
    trace = _current.get()
    if trace: trace.event(name, **numbers)


def measured(name):
    """内部耗时打点装饰器：仅上报成功与否及毫秒耗时，绝不记录入参或异常明文。"""
    def decorate(fn):
        @functools.wraps(fn)
        def wrapped(*args, **kwargs):
            start=time.perf_counter()
            try:
                result=fn(*args, **kwargs)
            except BaseException:
                event(name, success=False, duration_ms=(time.perf_counter()-start)*1000)
                raise
            event(name, success=True, duration_ms=(time.perf_counter()-start)*1000)
            return result
        return wrapped
    return decorate


class MetadataCallback(BaseCallbackHandler):
    """仅采集结构化元数据的 LangChain 回调处理器：刻意丢弃消息文本、工具参数与原始错误堆栈。"""
    run_inline = True
    def __init__(self, trace): self.trace=trace; self.spans={}; self.lock=threading.RLock()
    def begin(self, run_id, parent_run_id, name, generation=False):
        with self.lock:
            self.spans[run_id]=self.trace.start(name, self.spans.get(parent_run_id), generation)
    def end(self, run_id, failed=False, usage=None, model=None):
        with self.lock: span=self.spans.pop(run_id,None)
        if span:
            try:
                values={'metadata':{'failed':failed}}
                if usage:
                    values['usage_details']={dest:int(usage[k]) for k,dest in [('input_tokens','input'),('output_tokens','output'),('total_tokens','total')] if isinstance(usage.get(k),int)}
                if model and re.fullmatch(r'[a-zA-Z0-9._:/-]{1,80}',model): values['model']=model
                span.update(**values);span.end()
            except Exception: pass
    def on_chain_start(self, serialized, inputs, *, run_id, parent_run_id=None, **kw):
        self.begin(run_id,parent_run_id,'agent.step')
    def on_chain_end(self, outputs, *, run_id, **kw): self.end(run_id)
    def on_chain_error(self, error, *, run_id, **kw): self.end(run_id,True)
    def on_chat_model_start(self, serialized, messages, *, run_id, parent_run_id=None, tags=None, **kw):
        self.begin(run_id,parent_run_id,'model.router' if 'review_router' in (tags or []) else 'model.call',True)
    def on_llm_start(self, serialized, prompts, *, run_id, parent_run_id=None, **kw): self.begin(run_id,parent_run_id,'model.call',True)
    def on_llm_end(self, response, *, run_id, **kw):
        usage=None;model=None
        for row in response.generations:
            for g in row:
                usage=getattr(getattr(g,'message',None),'usage_metadata',None) or usage
                model=(getattr(getattr(g,'message',None),'response_metadata',{}) or {}).get('model_name') or model
        self.end(run_id,usage=usage,model=model)
    def on_llm_error(self, error, *, run_id, **kw): self.end(run_id,True)
    def on_tool_start(self, serialized, input_str, *, run_id, parent_run_id=None, **kw):
        # 工具名均受本工程代码白名单约束，禁止输出外部任意未知插件名到远端遥测平台。
        name=(serialized or {}).get('name','')
        allowed={'task','read_memory','remember','list_skills','read_skill','read_skill_resource','request_order_info'}
        if name not in allowed and not (name.startswith(('part_','supplier_','inventory_','order_')) and name.replace('_','').isascii() and name.replace('_','').isalnum()): name='other'
        self.begin(run_id,parent_run_id,'tool.'+name)
    def on_tool_end(self, output, *, run_id, **kw):
        import json
        failed=getattr(output,'status',None)=='error'
        try:
            data=json.loads(getattr(output,'content',output))
            if isinstance(data,dict) and isinstance(data.get('code'),int):failed |= data['code']>=400
        except (ValueError,TypeError):pass
        self.end(run_id, failed)
    def on_tool_error(self, error, *, run_id, **kw): self.end(run_id,True)
    def close(self):
        for run_id in list(self.spans): self.end(run_id,True)


def traced_stream(fn):
    """装饰器：包装异步 SSE 流式响应函数并自动追踪首字延迟、中断/完成终态。"""
    @functools.wraps(fn)
    async def wrapped(*args, **kwargs):
        import inspect
        bound=inspect.signature(fn).bind(*args,**kwargs);bound.apply_defaults()
        trace=Trace(bound.arguments['user_id'],bound.arguments['thread_id'],bound.arguments.get('resume_data') is not None)
        token=_current.set(trace);status='cancelled'
        try:
            async for chunk in fn(*args,**kwargs):
                # 仅解析 SSE 事件名与关键终态标志，绝不外泄任意对话内容载荷。
                if 'event: error\n' in chunk: status='failed'
                if 'event: interrupt\n' in chunk or 'event: interrupted\n' in chunk: status='interrupted'
                if 'event: interrupt\n' in chunk: trace.event('hitl.interrupt')
                if 'event: token\n' in chunk and not trace.first_token:
                    trace.first_token=True;trace.event('request.first_token',duration_ms=(time.perf_counter()-trace.started)*1000)
                if 'event: done\n' in chunk and status not in ('failed','interrupted'):
                    status='interrupted' if '"interrupted": true' in chunk else 'completed'
                yield chunk
        except (asyncio.CancelledError, GeneratorExit):
            status='cancelled'
            raise
        except BaseException:
            status='failed'
            raise
        finally:
            trace.finish(status);_current.reset(token)
    return wrapped


def current_trace_headers():
    """为出站 HTTP/MCP 调用构造 X-Trace-Id 与 W3C traceparent 全链路透传请求头。"""
    import uuid
    trace = _current.get()
    trace_id = ''
    span_id = ''
    if trace and getattr(trace, 'root', None):
        trace_id = str(getattr(trace.root, 'trace_id', '') or '').strip().lower()
        span_id = str(getattr(trace.root, 'id', '') or '').strip().lower()
    if not trace_id:
        return {}
    if len(span_id) != 16 or any(c not in '0123456789abcdef' for c in span_id):
        span_id = uuid.uuid4().hex[:16]
    headers = {'X-Trace-Id': trace_id}
    if len(trace_id) == 32 and all(c in '0123456789abcdef' for c in trace_id):
        headers['traceparent'] = f'00-{trace_id}-{span_id}-01'
    return headers


def traced_config(config):
    trace=_current.get()
    if not trace or not trace.root: return config
    return {**config,'callbacks':[*config.get('callbacks',[]),trace.callback]}


async def shutdown():
    if _client:
        try: await asyncio.wait_for(asyncio.to_thread(_client.flush),3)
        except Exception: pass
