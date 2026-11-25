#!/usr/bin/env python3
"""Score the frozen routing test split with the current rules only.

Ambiguous items need the model. This script does not call an API and does not
change dataset_v1.jsonl.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, "/home/yang/ERP-AGENT-open-source")

from langchain_core.messages import AIMessage, HumanMessage

from src.agent.harness import load_harness_config
from src.agent.review_policy import ReviewPolicy

ROOT = Path("/home/yang/ERP-AGENT-open-source")
DATA = ROOT / "evals/review_routing/dataset_v1.jsonl"


def state_of(row):
    state = dict(row["state"])
    state["messages"] = [
        (HumanMessage if m["role"] == "human" else AIMessage)(content=m["content"])
        for m in state["messages"]
    ]
    return state


def ratio(x, n):
    return None if not n else round(x / n, 5)


def f1(tp, fp, fn):
    p, r = ratio(tp, tp + fp), ratio(tp, tp + fn)
    if p is None or r is None or p + r == 0:
        return None
    return round(2 * p * r / (p + r), 5)


def main():
    policy = ReviewPolicy(load_harness_config())
    rows = [json.loads(line) for line in DATA.read_text().splitlines() if line.strip()]
    test = [r for r in rows if r["split"] == "test"]
    rule_rows = []
    needs_model = 0
    for row in test:
        route = policy.rule(state_of(row))
        if route is None:
            needs_model += 1
            continue
        rule_rows.append((row["label"], route.decision))
    tp = sum(y == p == "review" for y, p in rule_rows)
    tn = sum(y == p == "skip" for y, p in rule_rows)
    fp = sum(y == "skip" and p == "review" for y, p in rule_rows)
    fn = sum(y == "review" and p == "skip" for y, p in rule_rows)
    n = len(rule_rows)
    print(json.dumps({
        "frozen_test_n": len(test),
        "rule_decided_n": n,
        "needs_model_n": needs_model,
        "accuracy": ratio(tp + tn, n),
        "precision": ratio(tp, tp + fp),
        "recall": ratio(tp, tp + fn),
        "f1": f1(tp, fp, fn),
        "false_review_rate": ratio(fp, fp + tn),
        "tp": tp, "tn": tn, "fp": fp, "fn": fn,
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
