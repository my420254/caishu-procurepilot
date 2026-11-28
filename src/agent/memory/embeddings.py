"""可选的文本向量化与余弦相似度计算（支持 BM25 + Embedding 双路 RRF 召回）。

设计原则：
1. 纯标准库实现余弦相似度，保证离线核心单测零外部依赖。
2. 仅当配置了 ``EMBEDDING_API_KEY``（及可选 ``EMBEDDING_API_BASE`` / ``EMBEDDING_MODEL``）时
   才发起 HTTP 请求；未配置时返回 ``None``，由调用方自动使用 BM25 单路。
3. 外部向量接口异常时显式记录 WARNING 并降级为 BM25，绝不伪造随机或零向量充数。
"""
from __future__ import annotations

import logging
import math
import os
from typing import List, Optional, Protocol, Sequence

logger = logging.getLogger(__name__)


class EmbeddingProvider(Protocol):
    """向量化提供方协议（便于生产对接 OpenAI/兼容接口与测试注入确定性桩）。"""

    model_name: str

    def embed_one(self, text: str) -> Optional[List[float]]:
        ...


def cosine_similarity(vec_a: Sequence[float], vec_b: Sequence[float]) -> float:
    """计算两个同维向量的余弦相似度（维度不匹配或零向量返回 0.0）。"""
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


class OpenAICompatibleEmbeddingProvider:
    """基于标准 OpenAI Embeddings 协议（/embeddings）的向量化客户端。"""

    def __init__(
        self,
        *,
        api_base: str,
        api_key: str,
        model_name: str,
        timeout_seconds: float = 5.0,
    ) -> None:
        self.api_base = api_base.rstrip("/")
        self.api_key = api_key.strip()
        self.model_name = model_name.strip()
        self.timeout_seconds = max(0.5, float(timeout_seconds))

    def embed_one(self, text: str) -> Optional[List[float]]:
        clean = (text or "").strip()
        if not clean or not self.api_key or not self.api_base:
            return None
        try:
            import httpx

            resp = httpx.post(
                f"{self.api_base}/embeddings",
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                json={"model": self.model_name, "input": clean},
                timeout=self.timeout_seconds,
            )
            resp.raise_for_status()
            data = resp.json().get("data") or []
            if not data or not isinstance(data[0], dict):
                logger.warning("Embedding API returned empty data for model=%s", self.model_name)
                return None
            vec = data[0].get("embedding")
            if not isinstance(vec, list) or not vec:
                return None
            return [float(x) for x in vec]
        except Exception as exc:
            logger.warning("Embedding API failed (%s); falling back to BM25", exc)
            return None


def get_default_embedder() -> Optional[OpenAICompatibleEmbeddingProvider]:
    """根据环境变量构建默认向量化器；未配置密钥时返回 None。"""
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
