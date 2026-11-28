"""ERP 记忆检索（COLD 层 read_memory / BM25）离线基准评测脚本（支持 dev / test 盲测分集汇报）。"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

from langgraph.store.memory import InMemoryStore

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.agent.memory.config import DEFAULT_MEMORY_CONFIG
from src.agent.memory.keeper import MemoryKeeper
from src.agent.memory.types import MemoryItem

CORPUS_PATH = Path(__file__).parent / "corpus.jsonl"
CASES_PATH = Path(__file__).parent / "cases.jsonl"


def evaluate_split(split_name: str, cases: list[dict], keepers: dict[str, MemoryKeeper], now: datetime) -> None:
    by_cat = defaultdict(list)
    failures = []

    for c in cases:
        cat = c["category"]
        uid = c["user_id"]
        top_k = c.get("top_k", 3)
        hits = keepers[uid].search(c["query"], k=top_k, now=now, touch=False)
        hit_ids = [item.id for item, _ in hits]
        hit_scores = [(item.id, round(score, 4)) for item, score in hits]

        if cat == "negative_isolation":
            forbidden = set(c.get("forbidden_ids", []))
            leaked = [hid for hid in hit_ids if hid in forbidden]
            passed = (len(hit_ids) == 0) and (len(leaked) == 0)
            by_cat[cat].append({"passed": passed, "rr": 1.0 if passed else 0.0, "leaked": leaked})
            if not passed:
                failures.append((c["id"], cat, c["query"], hit_scores, "expected empty / no leakage"))
            continue

        expected = set(c["expected_ids"])
        recall_at_1 = bool(hit_ids and hit_ids[0] in expected)
        recall_at_3 = any(hid in expected for hid in hit_ids[:3])
        rr = 0.0
        for rank, hid in enumerate(hit_ids[:3], start=1):
            if hid in expected:
                rr = 1.0 / rank
                break

        beat_ok = True
        if c.get("must_beat"):
            old_id = c["must_beat"]
            new_id = c["expected_ids"][0]
            if new_id not in hit_ids:
                beat_ok = False
            elif old_id in hit_ids and hit_ids.index(new_id) > hit_ids.index(old_id):
                beat_ok = False

        passed = recall_at_3 and beat_ok
        by_cat[cat].append({"passed": passed, "r1": recall_at_1, "r3": recall_at_3, "rr": rr})
        if not passed:
            failures.append((c["id"], cat, c["query"], hit_scores, f"expected={c['expected_ids']}"))

    print(f"\n=== [{split_name.upper()}] Split ({len(cases)} cases) ===")
    total_pass = 0
    for cat, rows in by_cat.items():
        p = sum(1 for r in rows if r["passed"])
        total_pass += p
        if cat == "negative_isolation":
            leak_cnt = sum(len(r["leaked"]) for r in rows)
            print(f"  [{cat:18s}] pass={p}/{len(rows)} ({p/len(rows)*100:5.1f}%), cross_user_leak={leak_cnt}")
        else:
            r1 = sum(1 for r in rows if r["r1"]) / len(rows) * 100
            r3 = sum(1 for r in rows if r["r3"]) / len(rows) * 100
            mrr = sum(r["rr"] for r in rows) / len(rows)
            print(f"  [{cat:18s}] pass={p}/{len(rows)} | Recall@1={r1:5.1f}% | Recall@3={r3:5.1f}% | MRR@3={mrr:.3f}")
    print(f"  [{split_name.upper():18s}] {total_pass}/{len(cases)} ({total_pass/len(cases)*100:.1f}%)")
    if failures:
        for fid, cat, q, hits, exp in failures:
            print(f"    FAIL {fid} ({cat}): q={q!r} -> got={hits} ({exp})")


def main() -> None:
    store = InMemoryStore()
    now = datetime(2026, 11, 26, 22, 0, 0)

    corpus = [json.loads(l) for l in CORPUS_PATH.read_text(encoding="utf-8").splitlines() if l.strip()]
    keepers: dict[str, MemoryKeeper] = {}

    for doc in corpus:
        uid = doc["user_id"]
        if uid not in keepers:
            keepers[uid] = MemoryKeeper(store, uid, DEFAULT_MEMORY_CONFIG)
        ts = (now - timedelta(days=int(doc.get("days_ago", 1)))).isoformat(timespec="seconds")
        item = MemoryItem(
            id=doc["id"],
            type=doc["type"],
            content=doc["content"],
            key=doc.get("key", ""),
            tags=doc.get("tags", []),
            confidence=float(doc.get("confidence", 0.8)),
            created_at=ts,
            updated_at=ts,
            last_accessed_at=ts,
            valid_from=ts,
        )
        keepers[uid].put(item)

    all_cases = [json.loads(l) for l in CASES_PATH.read_text(encoding="utf-8").splitlines() if l.strip()]
    print(f"Corpus loaded: {len(corpus)} docs | Total cases: {len(all_cases)}")
    for split_name in ("dev", "test"):
        sub = [c for c in all_cases if c.get("split", "dev") == split_name]
        if sub:
            evaluate_split(split_name, sub, keepers, now)


if __name__ == "__main__":
    main()
