"""FastAPI 入口租户令牌桶限流与全局流式并发控制（有界 LRU + Prometheus 指标）。

架构意图：
1. 保护长连接 SSE 接口：单次 Agent 对话涉及模型流式推理、Docker 沙箱与连接池占用，
   必须在 Web 入口层同时限制“单租户请求速率（令牌桶）”与“全局并发在途流上限（信号量计数）”。
2. 防止内存泄漏与 DoS：租户令牌桶使用有界 ``OrderedDict`` 实现 LRU 淘汰（默认上限 10000 桶），
   即使遭遇伪造来源 IP 洪泛也不会无限增长内存。
3. 使用单调时钟：令牌补充基于 ``time.monotonic()``，避免系统校时或 NTP 跳变导致负数耗时或桶状态异常。
"""
from __future__ import annotations

import asyncio
import os
import time
from collections import OrderedDict
from dataclasses import dataclass

from prometheus_client import Counter, Gauge

# Prometheus 请求与限流指标：与 Go 端指标命名风格保持一致，供统一监控面板采集
WEB_REQUESTS_TOTAL = Counter(
    "erp_web_requests_total",
    "Total HTTP requests served by ERP Agent Web API.",
    ["method", "path", "status"],
)
WEB_RATE_LIMITED_TOTAL = Counter(
    "erp_web_rate_limited_total",
    "Total requests rejected by ERP Agent Web rate limiter.",
    ["reason"],
)
WEB_INFLIGHT_STREAMS = Gauge(
    "erp_web_inflight_streams",
    "Current in-flight streaming requests on ERP Agent Web API.",
)


@dataclass
class _Bucket:
    """单个租户或来源 IP 的令牌桶状态。

    Attributes:
        tokens: 当前可用浮点令牌数，范围 ``[0.0, burst]``。
        last_updated: 上次结算令牌补充时的单调时钟时间戳（秒）。
    """

    tokens: float
    last_updated: float


def _env_float(name: str, default: float) -> float:
    """从环境变量解析正浮点数配置；空值、非法字符串或 ``<= 0`` 时回退默认值。"""
    raw = str(os.getenv(name, "") or "").strip()
    if not raw:
        return default
    try:
        val = float(raw)
        return val if val > 0 else default
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    """从环境变量解析正整数配置；空值、非法字符串或 ``<= 0`` 时回退默认值。"""
    raw = str(os.getenv(name, "") or "").strip()
    if not raw:
        return default
    try:
        val = int(raw)
        return val if val > 0 else default
    except ValueError:
        return default


class WebRateLimiter:
    """协程安全的入口限流器：有界 LRU 租户令牌桶 + 全局在途流并发上限。

    所有限流状态变更均受 ``asyncio.Lock`` 保护，保证同一事件循环内检查、扣减与 LRU 淘汰的原子性。
    """

    def __init__(
        self,
        *,
        rate_per_sec: float | None = None,
        burst: int | None = None,
        max_inflight: int | None = None,
        max_buckets: int | None = None,
    ) -> None:
        """初始化限流阈值与内部数据结构。

        Args:
            rate_per_sec: 每个租户每秒补充令牌速率，默认读取 ``WEB_TENANT_RATE_PER_SEC``（0.35 req/s）。
            burst: 令牌桶突发容量上限，默认读取 ``WEB_TENANT_BURST``（8）。
            max_inflight: 全局同时在途的 SSE 流上限，默认读取 ``WEB_MAX_INFLIGHT``（32）。
            max_buckets: 内存中保留的租户桶最大数量，默认读取 ``WEB_RATE_LIMIT_MAX_BUCKETS``（10000）。
        """
        self.rate_per_sec = (
            float(rate_per_sec)
            if rate_per_sec is not None
            else _env_float("WEB_TENANT_RATE_PER_SEC", 0.35)
        )
        self.burst = (
            int(burst) if burst is not None else _env_int("WEB_TENANT_BURST", 8)
        )
        self.max_inflight = (
            int(max_inflight)
            if max_inflight is not None
            else _env_int("WEB_MAX_INFLIGHT", 32)
        )
        self.max_buckets = (
            int(max_buckets)
            if max_buckets is not None
            else _env_int("WEB_RATE_LIMIT_MAX_BUCKETS", 10000)
        )
        self._buckets: OrderedDict[str, _Bucket] = OrderedDict()
        self._inflight: int = 0
        self._lock = asyncio.Lock()
        self.total_admitted: int = 0
        self.total_rejected: int = 0
        self.evicted_buckets: int = 0

    def reset(
        self,
        *,
        rate_per_sec: float | None = None,
        burst: int | None = None,
        max_inflight: int | None = None,
        max_buckets: int | None = None,
    ) -> None:
        """重置内部桶、在途计数与统计计数器，并重新加载配置（主要供测试隔离使用）。"""
        self.rate_per_sec = (
            float(rate_per_sec)
            if rate_per_sec is not None
            else _env_float("WEB_TENANT_RATE_PER_SEC", 0.35)
        )
        self.burst = (
            int(burst) if burst is not None else _env_int("WEB_TENANT_BURST", 8)
        )
        self.max_inflight = (
            int(max_inflight)
            if max_inflight is not None
            else _env_int("WEB_MAX_INFLIGHT", 32)
        )
        self.max_buckets = (
            int(max_buckets)
            if max_buckets is not None
            else _env_int("WEB_RATE_LIMIT_MAX_BUCKETS", 10000)
        )
        self._buckets.clear()
        self._inflight = 0
        self.total_admitted = 0
        self.total_rejected = 0
        self.evicted_buckets = 0
        WEB_INFLIGHT_STREAMS.set(0)

    async def acquire(self, key: str) -> tuple[bool, str]:
        """评估单次流式请求准入资格，通过则占用一个并发槽位并扣减 1 个令牌。

        判定顺序：
        1. 先检查全局在途并发上限（``_inflight >= max_inflight``），满载时直接返回
           ``(False, "global_concurrency_saturated")``（对应 HTTP 503），避免误扣正常租户的令牌；
        2. 查找或创建租户桶：若桶数量已达 ``max_buckets``，按 LRU 淘汰最久未活跃的桶；
           新桶初始授予满额 ``burst`` 令牌；
        3. 命中已有桶则移至队尾（MRU）并按经过时间线性补充令牌（上限为 ``burst``）；
        4. 若令牌不足 1.0，返回 ``(False, "tenant_rate_limit_exceeded")``（对应 HTTP 429）；
        5. 准入通过则扣减 1 令牌、递增 ``_inflight`` 与 Prometheus 指标。

        Args:
            key: 限流维度键（通常为 ``user:<user_id>`` 或未鉴权请求回退的 ``ip:<host>``）。

        Returns:
            ``(是否准入, 原因标识)`` 二元组。
        """
        bucket_key = str(key or "anonymous").strip() or "anonymous"
        now = time.monotonic()

        async with self._lock:
            # 先检全局并发上限：防止全局拥堵期间把单个用户的令牌桶白白扣光
            if self._inflight >= self.max_inflight:
                self.total_rejected += 1
                WEB_RATE_LIMITED_TOTAL.labels(reason="global_concurrency_saturated").inc()
                return False, "global_concurrency_saturated"

            bucket = self._buckets.get(bucket_key)
            if bucket is None:
                # 达到桶上限时淘汰队头最久未访问（LRU）的租户桶，确保内存占用有界
                if len(self._buckets) >= self.max_buckets:
                    self._buckets.popitem(last=False)
                    self.evicted_buckets += 1
                bucket = _Bucket(tokens=float(self.burst), last_updated=now)
                self._buckets[bucket_key] = bucket
            else:
                self._buckets.move_to_end(bucket_key)
                elapsed = max(0.0, now - bucket.last_updated)
                bucket.tokens = min(
                    float(self.burst),
                    bucket.tokens + elapsed * self.rate_per_sec,
                )
                bucket.last_updated = now

            if bucket.tokens < 1.0:
                self.total_rejected += 1
                WEB_RATE_LIMITED_TOTAL.labels(reason="tenant_rate_limit_exceeded").inc()
                return False, "tenant_rate_limit_exceeded"

            bucket.tokens -= 1.0
            self._inflight += 1
            self.total_admitted += 1
            WEB_INFLIGHT_STREAMS.set(self._inflight)
            return True, "admitted"

    async def release(self) -> None:
        """在流式响应结束、客户端断开或异常退出时归还一个全局并发槽位。

        内建 ``_inflight > 0`` 防护，避免重复释放导致在途计数变负。
        """
        async with self._lock:
            if self._inflight > 0:
                self._inflight -= 1
            WEB_INFLIGHT_STREAMS.set(self._inflight)

    def snapshot(self) -> dict[str, int | float]:
        """返回限流器当前运行时状态快照（用于诊断与测试断言）。"""
        return {
            "inflight": self._inflight,
            "max_inflight": self.max_inflight,
            "active_buckets": len(self._buckets),
            "max_buckets": self.max_buckets,
            "evicted_buckets": self.evicted_buckets,
            "total_admitted": self.total_admitted,
            "total_rejected": self.total_rejected,
            "rate_per_sec": self.rate_per_sec,
            "burst": self.burst,
        }


# 进程级全局限流器单例，由 web_main.py 中间件统一调用
web_rate_limiter = WebRateLimiter()
