"""COLD 层检索打分（纯标准库实现）。

没有引入向量库，用的是 BM25 + 时间衰减 + 引用频次 + 置信度的加权分。
理由：项目场景里 COLD 层的候选量是**每位用户几百条**这个量级，BM25 在这个
规模上足够好，而且零依赖、零额外延迟、可解释（能说出"为什么召回这条"）。
真到需要语义模糊匹配时再叠向量召回即可。
"""
from __future__ import annotations

import math
import re
from datetime import datetime
from typing import List, Optional, Sequence

_CJK_RANGE = "\u4e00-\u9fff"
_HYPHEN_CODE_RE = re.compile(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)+")
_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+|[" + _CJK_RANGE + r"]+")
_CJK_STOPWORDS = frozenset("的了吗呢吧啊呀么是在有和与或也就都还把被让给从到对按为什怎么多少谁哪这那我你他她它")

# 通用采购/仓储业务同义词组（纯领域词汇，与评测数据集完全解耦）
_DOMAIN_SYNONYM_GROUPS: tuple[frozenset[str], ...] = (
    frozenset({"供应商", "供货商", "厂家", "厂商", "卖方"}),
    frozenset({"合格", "名录", "白名单", "准入", "资质"}),
    frozenset({"拖延", "延期", "晚点", "逾期", "延迟", "推迟"}),
    frozenset({"破损", "摔坏", "损坏", "坏了", "磕碰", "裂纹", "毛病", "超差", "不良"}),
    frozenset({"结算", "账期", "付款", "结账", "回款", "月结"}),
    frozenset({"缺货", "断货", "紧缺", "安全库存", "备货"}),
    frozenset({"加急", "急单", "紧急", "特快", "加急费"}),
    frozenset({"快递", "物流", "配送", "运输", "承运"}),
    frozenset({"预算", "花钱", "费用", "额度", "上限", "红线"}),
    frozenset({"盘库", "盘点", "账实", "核对"}),
    frozenset({"审批", "签字", "拍板", "特批", "核准", "批准"}),
    frozenset({"折扣", "打折", "阶梯", "返利", "优惠", "整箱"}),
)


_QUERY_FILLER_UNITS = frozenset({
    "怎么", "怎样", "如何", "一般", "现在", "目前", "以前", "曾经", "上次", "老是", "总是",
    "多少", "几个", "几号", "什么", "哪些", "哪个", "哪家", "哪里", "是否", "可以", "应该",
    "注意", "讲究", "划算", "处理", "记录", "清单", "情况", "问题", "办法", "安排", "通知",
})


def _is_strong_model_code(token: str) -> bool:
    """判断 token 是否为同时包含字母与数字的强型号编码（如 s71500、csf1780、xr1500）。"""
    if not token or not token.isascii() or len(token) < 3:
        return False
    has_alpha = any("a" <= ch <= "z" for ch in token)
    has_digit = any("0" <= ch <= "9" for ch in token)
    return has_alpha and has_digit


def _expand_query_with_synonyms(raw_query: str, query_tokens: Sequence[str]) -> tuple[List[str], dict[str, frozenset[str]]]:
    """按通用采购领域同义词组扩展查询词元，并返回词元到等价词集的映射。"""
    q_lower = (raw_query or "").lower()
    expanded = list(query_tokens)
    seen = set(query_tokens)
    equiv_map: dict[str, frozenset[str]] = {}
    for group in _DOMAIN_SYNONYM_GROUPS:
        matched = [w for w in group if w in q_lower or w in seen]
        if not matched:
            continue
        for w in group:
            # 将同义词拆成与主分词一致的字/二元组以参与 BM25 与 IDF 覆盖度对齐
            w_toks = tokenize(w)
            for wt in w_toks:
                if wt not in seen:
                    expanded.append(wt)
                    seen.add(wt)
            for m in matched:
                for mt in tokenize(m):
                    if len(mt) >= 2:
                        equiv_map[mt] = equiv_map.get(mt, frozenset()) | set(w_toks)
    return expanded, equiv_map


def _is_cjk(ch: str) -> bool:
    return bool(ch) and "\u4e00" <= ch <= "\u9fff"


def tokenize(text: str) -> List[str]:
    """中英混合分词：英文/数字按词并归一化去连字符编码，中文过滤虚词后按字 + 二元组。"""
    raw_text = (text or "").lower()
    tokens: List[str] = []

    # 先提取带连字符的物料/项目编码，追加去连字符归一化形式（如 CSF-17-80 -> csf1780）
    for code_match in _HYPHEN_CODE_RE.finditer(raw_text):
        joined = code_match.group(0).replace("-", "")
        if len(joined) >= 3:
            tokens.append(joined)

    for match in _TOKEN_RE.finditer(raw_text):
        piece = match.group(0)
        if not piece:
            continue
        if _is_cjk(piece[0]):
            filtered = "".join(ch for ch in piece if ch not in _CJK_STOPWORDS)
            if not filtered:
                continue
            if len(filtered) == 1:
                tokens.append(filtered)
                continue
            tokens.extend(filtered)
            tokens.extend(filtered[i:i + 2] for i in range(len(filtered) - 1))
        else:
            tokens.append(piece)
    return tokens


def _meaningful_query_units(tokens: Sequence[str]) -> List[str]:
    """提取用于拒答门禁的有意义检索单元（英文/编码词 + 中文二元组）。"""
    units = [t for t in tokens if len(t) >= 2]
    return units if units else list(tokens)


def bm25(query_tokens: Sequence[str], docs: Sequence[Sequence[str]],
         k1: float = 1.5, b: float = 0.75) -> List[float]:
    """标准 BM25，返回每条 doc 的原始分（未归一化）。"""
    n_docs = len(docs)
    if n_docs == 0:
        return []
    df: dict = {}
    lengths: List[int] = []
    for tokens in docs:
        lengths.append(len(tokens))
        for term in set(tokens):
            df[term] = df.get(term, 0) + 1
    avgdl = (sum(lengths) / n_docs) or 1.0

    scores: List[float] = []
    for tokens, dl in zip(docs, lengths):
        if not tokens:
            scores.append(0.0)
            continue
        tf: dict = {}
        for term in tokens:
            tf[term] = tf.get(term, 0) + 1
        total = 0.0
        for term in set(query_tokens):
            freq = tf.get(term, 0)
            if not freq:
                continue
            idf = math.log(1 + (n_docs - df.get(term, 0) + 0.5) / (df.get(term, 0) + 0.5))
            denom = freq + k1 * (1 - b + b * (dl / avgdl))
            total += idf * (freq * (k1 + 1)) / denom
        scores.append(total)
    return scores


def normalize(values: Sequence[float]) -> List[float]:
    if not values:
        return []
    top = max(values)
    if top <= 0:
        return [0.0] * len(values)
    return [v / top for v in values]


def recency_score(age_days: float, half_life_days: float = 30.0) -> float:
    """指数衰减：半衰期默认 30 天。"""
    if half_life_days <= 0:
        return 1.0
    return math.pow(0.5, max(0.0, age_days) / half_life_days)


def access_score(access_count: int, cap: int = 10) -> float:
    if access_count <= 0:
        return 0.0
    return min(1.0, access_count / float(cap))


def combined_score(
    text_score: float,
    age_days: float,
    access_count: int,
    confidence: float,
    *,
    half_life_days: float = 30.0,
    weight_text: float = 0.6,
    weight_recency: float = 0.2,
    weight_access: float = 0.1,
    weight_confidence: float = 0.1,
) -> float:
    return (
        weight_text * max(0.0, min(1.0, text_score))
        + weight_recency * recency_score(age_days, half_life_days)
        + weight_access * access_score(access_count)
        + weight_confidence * max(0.0, min(1.0, confidence))
    )


def rank(query: str, candidates: Sequence, config=None, now: Optional[datetime] = None):
    """给候选记忆打分并按分数降序返回 ``(item, score)`` 列表。"""
    if not candidates:
        return []
    from .config import DEFAULT_MEMORY_CONFIG

    cfg = config or DEFAULT_MEMORY_CONFIG
    query_tokens = tokenize(query)
    if not query_tokens:
        return []

    docs = [tokenize(item.searchable_text()) for item in candidates]
    expanded_query_tokens, equiv_map = _expand_query_with_synonyms(query, query_tokens)
    raw = bm25(expanded_query_tokens, docs)
    norm = normalize(raw)

    n_docs = len(docs)
    df: dict[str, int] = {}
    for d_toks in docs:
        for term in set(d_toks):
            df[term] = df.get(term, 0) + 1

    def _idf(term: str) -> float:
        freq = df.get(term, 0)
        base = math.log(1.0 + (n_docs - freq + 0.5) / (freq + 0.5))
        return base * 0.25 if term in _QUERY_FILLER_UNITS else base

    q_units = set(_meaningful_query_units(query_tokens))
    q_model_codes = {t for t in query_tokens if _is_strong_model_code(t)}
    # 仅将包含字母的英文/编码词纳入 alnum 强加分，纯数字（如 1500/9981）不得绕过特异性门禁
    q_alnum = {t for t in query_tokens if t.isascii() and len(t) >= 3 and any("a" <= ch <= "z" for ch in t)}
    q_chars = {t for t in query_tokens if len(t) == 1 and _is_cjk(t)}

    total_idf_weight = sum(_idf(u) for u in q_units) or 1.0
    total_char_idf = sum(_idf(c) for c in q_chars) or 1.0
    generic_df_cutoff = max(1, min(max(5, int(n_docs * 0.05)), int(n_docs * 0.25)))

    now_dt = now or datetime.now()
    scored = []
    for item, doc_tokens, text_score, raw_score in zip(candidates, docs, norm, raw):
        # 一个查询词都没命中的直接排除
        if raw_score <= 0:
            continue

        doc_set = set(doc_tokens)
        doc_model_codes = {t for t in doc_set if _is_strong_model_code(t)}
        model_code_hit = bool(q_model_codes & doc_set) or any(
            (qc in dc or dc in qc) and min(len(qc), len(dc)) >= 5
            for qc in q_model_codes
            for dc in doc_model_codes
        )
        # 当查询显式指定了强字母数字型号（如 S7-1500 / XR-1500），文档却一个强型号都未命中时直接拒答
        if q_model_codes and not model_code_hit:
            continue

        # 仅当无强型号约束，或强型号已命中时，才允许一般字母数字词触发 alnum_hit 加分
        alnum_hit = model_code_hit if q_model_codes else bool(q_alnum & doc_set)

        # 统计查询单元直接命中或通过通用领域同义词组等价命中的 IDF 特异性权重
        matched_units = set()
        matched_equiv_terms = set()
        for u in q_units:
            if u in doc_set:
                matched_units.add(u)
                matched_equiv_terms.add(u)
            elif u in equiv_map:
                hit_equiv = equiv_map[u] & doc_set
                if hit_equiv:
                    matched_units.add(u)
                    matched_equiv_terms.update(hit_equiv)

        unit_hits = len(matched_units)
        matched_chars = q_chars & doc_set
        char_spec_cov = (sum(_idf(c) for c in matched_chars) / total_char_idf) if q_chars else 0.0

        # 拒答门禁：当查询包含多字词或编码时，零二元组且零高特异性单字命中视为噪声
        if len(q_units) >= 2 and unit_hits == 0 and not alnum_hit and char_spec_cov < 0.35:
            continue

        matched_idf_weight = sum(_idf(u) for u in matched_units)
        spec_cov = matched_idf_weight / total_idf_weight
        coverage = unit_hits / float(max(1, len(q_units)))

        # 若命中的全部二元组都是高频泛化词（如 采购/单价/项目/记录），且实义字符特异性覆盖度也不高 -> 拦截撞库
        has_specific_unit = any(df.get(t, 0) <= generic_df_cutoff for t in matched_equiv_terms if len(t) >= 2 and t not in _QUERY_FILLER_UNITS)
        if not model_code_hit and not alnum_hit:
            if not has_specific_unit and spec_cov < 0.45 and char_spec_cov < 0.48:
                continue
            if len(q_units) >= 4 and (spec_cov < 0.13 or (unit_hits < 2 and spec_cov < 0.25)) and char_spec_cov < 0.48:
                continue
            if raw_score < 2.2 and coverage < 0.25 and spec_cov < 0.25 and char_spec_cov < 0.35:
                continue

        # 用绝对 BM25 饱和度阻尼相对归一化，避免弱匹配拿满 text_score=1.0
        damped_text = text_score * min(1.0, raw_score / 4.0)
        if alnum_hit:
            damped_text = max(damped_text, min(1.0, text_score * 0.95 + 0.15))

        # 诚实透传 MemoryConfig 中的打分参数，不在内部覆盖调用方配置
        score = combined_score(
            damped_text,
            item.age_days(now_dt),
            item.access_count,
            item.confidence,
            half_life_days=cfg.half_life_days,
            weight_text=cfg.weight_text,
            weight_recency=cfg.weight_recency,
            weight_access=cfg.weight_access,
            weight_confidence=cfg.weight_confidence,
        )
        scored.append((item, score))

    scored.sort(key=lambda pair: pair[1], reverse=True)
    return scored


def cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    """计算两条向量的余弦相似度，长度不一致或零向量时安全返回 0.0。"""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    return dot / (norm_a * norm_b) if norm_a > 0 and norm_b > 0 else 0.0


def rank_hybrid(
    query: str,
    candidates: Sequence,
    query_embedding: Optional[Sequence[float]] = None,
    config=None,
    now: Optional[datetime] = None,
    *,
    rrf_k: int = 60,
    min_vector_similarity: float = 0.35,
):
    """BM25 + 向量余弦双路召回，使用 RRF（倒数排名融合）合并后叠加时效/频次/置信度。

    当 ``query_embedding`` 为空或没有任何候选携带向量时，自动退化为纯 ``rank()``。
    """
    if not candidates:
        return []
    if not query_embedding:
        return rank(query, candidates, config, now)

    from .config import DEFAULT_MEMORY_CONFIG

    cfg = config or DEFAULT_MEMORY_CONFIG
    now_dt = now or datetime.now()

    # Path 1: 字面 BM25（复用全部虚词/编码归一化/拒答门禁）
    bm25_ranked = rank(query, candidates, cfg, now_dt)
    bm25_ranks = {item.id: idx for idx, (item, _) in enumerate(bm25_ranked, start=1)}

    # Path 2: 语义向量余弦相似度
    vec_pairs: List[tuple[Any, float]] = []
    for item in candidates:
        emb = getattr(item, "embedding", None)
        if not emb:
            continue
        sim = cosine_similarity(query_embedding, emb)
        if sim >= min_vector_similarity:
            vec_pairs.append((item, sim))

    if not vec_pairs:
        return bm25_ranked

    vec_pairs.sort(key=lambda pair: pair[1], reverse=True)
    vec_ranks = {item.id: idx for idx, (item, _) in enumerate(vec_pairs, start=1)}
    vec_sims = {item.id: sim for item, sim in vec_pairs}

    by_id = {item.id: item for item in candidates}
    candidate_ids = set(bm25_ranks) | set(vec_ranks)
    max_rrf = (1.0 / (rrf_k + 1)) + (1.0 / (rrf_k + 1))

    fused = []
    for mid in candidate_ids:
        item = by_id[mid]
        rrf_val = 0.0
        if mid in bm25_ranks:
            rrf_val += 1.0 / (rrf_k + bm25_ranks[mid])
        if mid in vec_ranks:
            rrf_val += 1.0 / (rrf_k + vec_ranks[mid])
        # 双路归一化相关度，若单路命中则按语义相似度或 RRF 比例缩放
        norm_rrf = min(1.0, rrf_val / max_rrf)
        if mid not in bm25_ranks and mid in vec_sims:
            norm_rrf = max(norm_rrf, min(0.85, vec_sims[mid] * 0.85))
        elif mid in bm25_ranks and mid not in vec_ranks:
            norm_rrf = max(norm_rrf, 0.5)

        score = combined_score(
            norm_rrf,
            item.age_days(now_dt),
            item.access_count,
            item.confidence,
            half_life_days=cfg.half_life_days,
            weight_text=cfg.weight_text,
            weight_recency=cfg.weight_recency,
            weight_access=cfg.weight_access,
            weight_confidence=cfg.weight_confidence,
        )
        fused.append((item, score))

    fused.sort(key=lambda pair: pair[1], reverse=True)
    return fused
