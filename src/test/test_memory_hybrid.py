"""BM25 + Embedding 双路 RRF 召回与降级单测（零外部网络依赖）。"""
from __future__ import annotations

from datetime import datetime, timedelta

from langgraph.store.memory import InMemoryStore

from src.agent.memory.config import MemoryConfig
from src.agent.memory.embeddings import cosine_similarity
from src.agent.memory.keeper import MemoryKeeper
from src.agent.memory.types import EPISODIC, MemoryItem


class _ConceptEmbedder:
    """确定性语义概念向量桩：模拟真实 Embedding 对同义语义的聚簇能力。"""

    model_name = "stub-semantic-v1"

    def embed_one(self, text: str):
        t = (text or "").lower()
        # 4 维正交语义空间：[交期风险, 库房防潮, 资质准入, 域外无关]
        v0 = 1.0 if any(k in t for k in ("交期", "延误", "拖延", "发货")) else 0.0
        v1 = 1.0 if any(k in t for k in ("潮湿", "除湿", "湿度")) else 0.0
        v2 = 1.0 if any(k in t for k in ("准入", "资质", "名录", "iso9001")) else 0.0
        v3 = 1.0 if any(k in t for k in ("午餐", "食堂", "菜单")) else 0.0
        vec = [v0, v1, v2, v3]
        if sum(vec) == 0.0:
            return [0.05, 0.05, 0.05, 0.05]
        return vec


class _FailingEmbedder:
    model_name = "failing-v1"

    def embed_one(self, text: str):
        del text
        return None


def test_cosine_similarity_edge_cases():
    assert cosine_similarity([1.0, 0.0], [1.0, 0.0]) == 1.0
    assert cosine_similarity([1.0, 0.0], [0.0, 1.0]) == 0.0
    assert cosine_similarity([], [1.0]) == 0.0
    assert cosine_similarity([1.0, 2.0], [1.0]) == 0.0
    assert cosine_similarity([0.0, 0.0], [1.0, 0.0]) == 0.0


def test_hybrid_rrf_recovers_zero_overlap_semantic_paraphrase():
    store = InMemoryStore()
    now = datetime(2026, 11, 27, 12, 0, 0)
    ts = (now - timedelta(days=5)).isoformat(timespec="seconds")

    # 纯 BM25 组（无向量）："发货老是拖延" 与 "交期延误" 零二元组重叠
    bm25_keeper = MemoryKeeper(store, "u_bm25", MemoryConfig())
    # 双路 RRF 组（注入向量）：能通过向量路召回并经 RRF 融合胜出
    hybrid_keeper = MemoryKeeper(store, "u_hybrid", MemoryConfig(), embedder=_ConceptEmbedder())

    docs = [
        MemoryItem(id="m_delay", type=EPISODIC, content="华工线缆上月多次交期延误5天，急单慎选。", created_at=ts, updated_at=ts, valid_from=ts),
        MemoryItem(id="m_humid", type=EPISODIC, content="B区电驱库湿度偏高，已加装工业除湿机。", created_at=ts, updated_at=ts, valid_from=ts),
        MemoryItem(id="m_iso", type=EPISODIC, content="新供应商准入需提供近三年财报与ISO9001认证。", created_at=ts, updated_at=ts, valid_from=ts),
    ]
    for d in docs:
        bm25_keeper.put(MemoryItem.from_dict(d.to_dict()))
        hybrid_keeper.put(MemoryItem.from_dict(d.to_dict()))

    q = "太潮湿了库房怎么处理过"
    assert bm25_keeper.search(q, k=3, now=now, touch=False) == []

    hybrid_hits = hybrid_keeper.search(q, k=3, now=now, touch=False)
    assert hybrid_hits and hybrid_hits[0][0].id == "m_humid"

    # 域外无关查询（低向量相似度 + 无 BM25 命中）仍应拒答
    assert hybrid_keeper.search("公司食堂午餐菜单", k=3, now=now, touch=False) == []


def test_hybrid_gracefully_falls_back_to_bm25_when_embedder_fails():
    store = InMemoryStore()
    now = datetime(2026, 11, 27, 12, 0, 0)
    ts = (now - timedelta(days=3)).isoformat(timespec="seconds")

    keeper = MemoryKeeper(store, "u_fallback", MemoryConfig(), embedder=_FailingEmbedder())
    item = MemoryItem(
        id="m_code",
        type=EPISODIC,
        content="谐波减速机 CSF-17-80 绿的谐波报价 2680 元。",
        created_at=ts,
        updated_at=ts,
        valid_from=ts,
    )
    keeper.put(item)
    assert item.embedding is None

    hits = keeper.search("csf1780 报价", k=3, now=now, touch=False)
    assert hits and hits[0][0].id == "m_code"
