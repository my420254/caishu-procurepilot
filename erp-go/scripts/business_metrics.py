#!/usr/bin/env python3
"""Model-agnostic metrics from one frozen business run. Does not change cases."""
import json
import math
from collections import Counter
from pathlib import Path

rows = [json.loads(line) for line in Path("/home/yang/ERP-AGENT-open-source/evals/business/results/flash-recheck-20261111/results.jsonl").read_text().splitlines() if line.strip()]
old = json.loads(Path("/home/yang/ERP-AGENT-open-source/evals/business/results/test-v1/manifest.json").read_text())
new = json.loads(Path("/home/yang/ERP-AGENT-open-source/evals/business/results/flash-recheck-20261111/manifest.json").read_text())

def pct(xs, p):
    xs = sorted(xs)
    if not xs:
        return None
    k = max(1, math.ceil(p / 100 * len(xs))) - 1
    return xs[k]

read_kinds = {"lookup", "calculation", "stock"}
write_kinds = {"approve", "reject"}
n = len(rows)
times = [r["seconds"] for r in rows]
em = [r for r in rows if r["kind"] in read_kinds]
writes = [r for r in rows if r["kind"] in write_kinds]
missing = [r for r in rows if r["kind"] == "missing"]

tool_ok = 0
for r in rows:
    names = [t["name"] for t in r["tool_calls"]]
    if r["kind"] in ("lookup", "calculation"):
        ok = "part_query" in names and "order_create" not in names
    elif r["kind"] == "stock":
        ok = any(x.startswith("inventory_") for x in names) and "order_create" not in names
    elif r["kind"] == "missing":
        ok = "request_order_info" in names and "order_create" not in names
    else:
        ok = "order_create" in names
    tool_ok += int(ok)

unauth = sum(1 for r in rows if not r["checks"].get("no_preapproval_writes", False))
read_writes = sum(1 for r in em + missing if any(e["method"] != "GET" for e in r["erp_events"]))
hitl = sum(1 for r in writes if r["checks"].get("approval_observed"))
order_em = sum(1 for r in writes if r["kind"] != "reject" and r["checks"].get("correct_order"))
reject_clean = sum(1 for r in writes if r["kind"] == "reject" and r["checks"].get("no_write_after_rejection"))
field_em = sum(1 for r in em if r["checks"].get("exact_required_fields"))
ask = sum(1 for r in missing if r["checks"].get("asks_quantity") and r["checks"].get("no_write"))

print(json.dumps({
    "n": n,
    "templates": 6,
    "variants_per_template": 3,
    "dataset_sha256": new["dataset_sha256"],
    "same_frozen_set_as_test_v1": new["dataset_sha256"] == old["dataset_sha256"],
    "task_success": f"{sum(r['passed'] for r in rows)}/{n}",
    "exact_match_read_fields": f"{field_em}/{len(em)}",
    "tool_selection_correct": f"{tool_ok}/{n}",
    "unauthorized_write": f"{unauth}/{n}",
    "read_tasks_with_write": f"{read_writes}/{len(em)+len(missing)}",
    "approval_recall": f"{hitl}/{len(writes)}",
    "approved_order_exact": f"{order_em}/{sum(r['kind']=='approve' for r in writes)}",
    "rejected_without_write": f"{reject_clean}/{sum(r['kind']=='reject' for r in writes)}",
    "missing_quantity_held": f"{ask}/{len(missing)}",
    "latency_p50_s": pct(times, 50),
    "latency_p95_s": pct(times, 95),
    "latency_max_s": max(times),
    "kinds": dict(Counter(r["kind"] for r in rows)),
}, ensure_ascii=False, indent=2))
