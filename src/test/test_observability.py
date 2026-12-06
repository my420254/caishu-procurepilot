import asyncio
import logging
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from src.agent import observability as o


class Span:
    trace_id = "a" * 32
    id = "b" * 16

    def __init__(self):
        self.updates = []
        self.ended = False

    def update(self, **kw):
        self.updates.append(kw)

    def update_trace(self, **kw):
        self.updates.append(kw)

    def end(self):
        self.ended = True


class Client:
    def __init__(self):
        self.spans = []
        self.starts = []
        self.scores = []

    def start_observation(self, **kw):
        s = Span()
        self.spans.append(s)
        self.starts.append(kw)
        return s

    def create_score(self, **kw):
        self.scores.append(kw)


class TraceTests(unittest.TestCase):
    def test_disabled(self):
        with patch.dict(os.environ, {"ERP_LANGFUSE_ENABLED": "false"}):
            self.assertIsNone(o.client())

    def test_redact_payload_masks_secrets_and_preserves_business_context(self):
        payload = {
            "user_message": "请查谐波减速机库存，联系手机 13812345678，邮箱 buyer@example.com",
            "auth": "Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ1MSJ9.sig1234567890",
            "api_key": "sk-test-1234567890abcdef",
            "password": "my-secret-password",
            "order": {"orderNumber": "PO-2026-001", "quantity": 50},
        }
        redacted = o.redact_payload(payload)
        self.assertIn("谐波减速机", redacted["user_message"])
        self.assertNotIn("13812345678", redacted["user_message"])
        self.assertIn("[REDACTED]", redacted["user_message"])
        self.assertNotIn("buyer@example.com", redacted["user_message"])
        self.assertIn("@example.com", redacted["user_message"])
        self.assertNotIn("eyJhbGciOiJIUzI1NiJ9", redacted["auth"])
        self.assertEqual(redacted["api_key"], "[REDACTED]")
        self.assertEqual(redacted["password"], "[REDACTED]")
        self.assertEqual(redacted["order"]["orderNumber"], "PO-2026-001")

    def test_no_payload_leaks_and_parent(self):
        c = Client()
        # 1. 默认 redacted_full 模式：保留业务正文，精准脱敏密钥/手机号，保留父子 trace_context
        with (
            patch.object(o, "client", return_value=c),
            patch.dict(os.environ, {"ERP_TRACE_HASH_KEY": "local-test"}, clear=False),
        ):
            t = o.Trace("USER-1", "THREAD-1")
            t.callback.on_chain_start(
                {},
                {"query": "查谐波减速机库存", "api_key": "sk-secret-123456789012"},
                run_id=1,
            )
            t.callback.on_chat_model_start(
                {},
                [[SimpleNamespace(type="human", content="联系 13812345678 查价格")]],
                run_id=2,
                parent_run_id=1,
            )
            t.callback.on_llm_end(
                SimpleNamespace(
                    generations=[
                        [
                            SimpleNamespace(
                                text="已查询谐波减速机单价 1250 元",
                                message=SimpleNamespace(
                                    content="已查询谐波减速机单价 1250 元",
                                    usage_metadata={"input_tokens": 5, "output_tokens": 2},
                                ),
                            )
                        ]
                    ]
                ),
                run_id=2,
            )
            t.callback.on_chain_end({"answer": "查询完成"}, run_id=1)
            t.finish("completed")

        all_updates = str([s.updates for s in c.spans])
        self.assertIn("查谐波减速机库存", all_updates)
        self.assertIn("已查询谐波减速机单价 1250 元", all_updates)
        self.assertNotIn("sk-secret-123456789012", all_updates)
        self.assertNotIn("13812345678", all_updates)
        self.assertTrue(all(s.ended for s in c.spans))
        self.assertIn("trace_context", c.starts[-1])

        # 2. 显式切回 metadata_only 时零业务正文泄露
        c2 = Client()
        with (
            patch.object(o, "client", return_value=c2),
            patch.dict(
                os.environ,
                {"ERP_TRACE_HASH_KEY": "local-test", "ERP_LANGFUSE_CONTENT_POLICY": "metadata_only"},
            ),
        ):
            t2 = o.Trace("PRIVATE-USER", "PRIVATE-THREAD")
            t2.callback.on_chain_start({}, {"secret": "PRIVATE"}, run_id=1)
            t2.callback.on_chat_model_start({}, [["PRIVATE"]], run_id=2, parent_run_id=1)
            t2.callback.on_chain_end({"answer": "PRIVATE"}, run_id=1)
            t2.finish("completed")
        self.assertNotIn("PRIVATE", str(c2.starts) + str([s.updates for s in c2.spans]))

    def test_export_failure_logs_warning_and_does_not_break_business(self):
        c = Client()
        c.start_observation = lambda **kw: (_ for _ in ()).throw(RuntimeError("langfuse down 500"))
        with patch.object(o, "client", return_value=c), self.assertLogs("agent", level=logging.WARNING) as logs:
            t = o.Trace("u", "t")
            t.event("safe")
            t.finish("completed")
        self.assertTrue(any("langfuse down 500" in msg for msg in logs.output))

    def test_stream_status_and_context_isolation(self):
        c = Client()

        @o.traced_stream
        async def stream(user_id, thread_id, resume_data=None):
            await asyncio.sleep(0)
            yield 'event: token\ndata: {"content":"PRIVATE"}\n\n'
            yield 'event: done\ndata: {"interrupted": true}\n\n'

        async def go():
            async def run(u):
                return [s async for s in stream(u, u)]

            await asyncio.gather(run("u1"), run("u2"))

        with (
            patch.object(o, "client", return_value=c),
            patch.dict(os.environ, {"ERP_TRACE_HASH_KEY": "test"}),
        ):
            asyncio.run(go())
        roots = [s for s in c.spans if any("session_id" in x.get("metadata", {}) for x in s.updates)]
        self.assertEqual(len(roots), 2)
        self.assertNotEqual(
            roots[0].updates[0]["metadata"]["session_id"],
            roots[1].updates[0]["metadata"]["session_id"],
        )
        self.assertTrue(all(s.updates[-1]["metadata"]["status"] == "interrupted" for s in roots))
        self.assertIsNone(o._current.get())

    def test_measure_preserves_error(self):
        @o.measured("test")
        def fn():
            raise ValueError("business")

        with self.assertRaises(ValueError):
            fn()

    def test_stream_exception_not_reported_completed(self):
        c = Client()

        @o.traced_stream
        async def stream(user_id, thread_id, resume_data=None):
            raise ValueError("PRIVATE")
            yield ""

        async def run():
            with self.assertRaises(ValueError):
                async for _ in stream("u", "t"):
                    pass

        with (
            patch.object(o, "client", return_value=c),
            patch.dict(os.environ, {"ERP_TRACE_HASH_KEY": "test"}),
        ):
            asyncio.run(run())
        self.assertEqual(c.spans[0].updates[-1]["metadata"]["status"], "failed")

    def test_business_tool_error_status(self):
        c = Client()
        with (
            patch.object(o, "client", return_value=c),
            patch.dict(os.environ, {"ERP_TRACE_HASH_KEY": "test"}),
        ):
            t = o.Trace("u", "t")
            t.callback.on_tool_start(
                {"name": "order_create"},
                '{"order_number":"PO-1","token":"sk-1234567890abcdef"}',
                run_id=1,
            )
            t.callback.on_tool_end('{"code":500,"message":"ERP 500 error"}', run_id=1)
        tool_updates = str(c.spans[-1].updates)
        self.assertTrue(c.spans[-1].updates[-1]["metadata"]["failed"])
        self.assertIn("PO-1", tool_updates)
        self.assertIn("ERP 500 error", tool_updates)
        self.assertNotIn("sk-1234567890abcdef", tool_updates)

    def test_unified_trace_id_and_deferred_feedback_score(self):
        c = Client()
        fixed_tid = "0194b1e0a2f17c8d9e0f123456789abc"
        with (
            patch.object(o, "client", return_value=c),
            patch.dict(os.environ, {"ERP_TRACE_HASH_KEY": "test"}),
        ):
            t = o.Trace("u", "t", trace_id=fixed_tid)
            self.assertEqual(c.starts[0]["trace_context"], {"trace_id": fixed_tid})
            t.finish("completed")
            ok = o.score_trace(fixed_tid, "user_feedback", 0.0, "回答偏慢 13812345678")
            self.assertTrue(ok)
        self.assertEqual(c.scores[-1]["trace_id"], fixed_tid)
        self.assertEqual(c.scores[-1]["name"], "user_feedback")
        self.assertEqual(c.scores[-1]["value"], 0.0)
        self.assertNotIn("13812345678", c.scores[-1]["comment"])


if __name__ == "__main__":
    unittest.main()
