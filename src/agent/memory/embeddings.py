"""可选的文本向量化与余弦相似度计算（支持同步与原生异步双通道，支持 BM25 + Embedding 双路 RRF 召回）。"""
from __future__ import annotations

import logging
import math
import os
from typing import Any, List, Optional, Protocol, Sequence

import httpx

logger = logging.getLogger(__name__)


class EmbeddingProvider(Protocol):
    model_name: str

    def embed_one(self, text: str) -> Optional[List[float]]:
        ...


def cosine_similarity(vec_a: Sequence[float], vec_b: Sequence[float]) -> float:
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0
    dot = 0.0
    norm_a = 0.0
    norm_b = 0.0
    for a, b in zip(vec_a, vec_b):
        fa = float(a)
        fb = float(b)
        dot += fa * fb
        norm_a += fa * fa
        norm_b += fb * fb
    if norm_a <= 0.0 or norm_b <= 0.0:
        return 0.0
    return dot / (math.sqrt(norm_a) * math.sqrt(norm_b))


def _parse_embedding_json(payload: Any, model_name: str) -> Optional[List[float]]:
    data = (payload or {}).get("data") or []
    if not data or not isinstance(data[0], dict):
        logger.warning("Embedding API returned empty data for model=%s", model_name)
        return None
    vec = data[0].get("embedding")
    if not isinstance(vec, list) or not vec:
        return None
    return [float(x) for x in vec]


class OpenAICompatibleEmbeddingProvider:
    """标准 OpenAI Embeddings 协议客户端（同时提供同步 embed_one 与异步非阻塞 aembed_one）。"""

    def __init__(
        self,
        *,
        api_base: str,
        api_key: str,
        model_name: str,
        timeout_seconds: float = 5.0,
        transport: Any = None,
    ) -> None:
        self.api_base = api_base.rstrip("/")
        self.api_key = api_key.strip()
        self.model_name = model_name.strip()
        self.timeout_seconds = max(0.5, float(timeout_seconds))
        self.transport = transport

    def embed_one(self, text: str) -> Optional[List[float]]:
        clean = (text or "").strip()
        if not clean or not self.api_key or not self.api_base:
            return None
        try:
            with httpx.Client(timeout=self.timeout_seconds, transport=self.transport) as client:
                resp = client.post(
                    f"{self.api_base}/embeddings",
                    headers={
                        "Authorization": f"Bearer {self.api_key}",
                        "Content-Type": "application/json",
                    },
                    json={"model": self.model_name, "input": clean},
                )
                resp.raise_for_status()
                return _parse_embedding_json(resp.json(), self.model_name)
        except Exception as exc:
            logger.warning("Embedding API failed (%s); falling back to BM25", exc)
            return None

    async def aembed_one(self, text: str) -> Optional[List[float]]:
        clean = (text or "").strip()
        if not clean or not self.api_key or not self.api_base:
            return None
        try:
            async with httpx.AsyncClient(timeout=self.timeout_seconds, transport=self.transport) as client:
                resp = await client.post(
                    f"{self.api_base}/embeddings",
                    headers={
                        "Authorization": f"Bearer {self.api_key}",
                        "Content-Type": "application/json",
                    },
                    json={"model": self.model_name, "input": clean},
                )
                resp.raise_for_status()
                return _parse_embedding_json(resp.json(), self.model_name)
        except Exception as exc:
            logger.warning("Async Embedding API failed (%s); falling back to BM25", exc)
            return None


def get_default_embedder() -> Optional[OpenAICompatibleEmbeddingProvider]:
    enabled = str(os.getenv("MEMORY_HYBRID_ENABLED", "true") or "true").strip().lower()
    if enabled in {"0", "false", "no", "off"}:
        return None
    api_key = str(os.getenv("EMBEDDING_API_KEY", "") or "").strip()
    if not api_key:
        return None
    api_base = str(os.getenv("EMBEDDING_API_BASE", "https://api.siliconflow.cn/v1") or "").strip()
    model_name = str(os.getenv("EMBEDDING_MODEL", "BAAI/bge-m3") or "").strip()
    try:
        timeout = float(os.getenv("EMBEDDING_TIMEOUT_SECONDS", "5.0") or "5.0")
    except ValueError:
        timeout = 5.0
    return OpenAICompatibleEmbeddingProvider(
        api_base=api_base,
        api_key=api_key,
        model_name=model_name,
        timeout_seconds=timeout,
    )
