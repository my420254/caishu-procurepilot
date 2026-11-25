import json
from pathlib import Path
rows = [json.loads(l) for l in Path("/home/yang/ERP-AGENT-open-source/evals/business/results/flash-recheck-20261111/results.jsonl").read_text().splitlines() if l.strip()]
for r in rows:
    names = [t["name"] for t in r["tool_calls"]]
    if r["kind"] in ("lookup", "calculation"):
        ok = "part_query" in names and "order_create" not in names
    elif r["kind"] == "stock":
        ok = any(str(x).startswith("inventory_") for x in names) and "order_create" not in names
    elif r["kind"] == "missing":
        ok = "request_order_info" in names and "order_create" not in names
    else:
        ok = "order_create" in names
    if not ok:
        print(r["id"], r["kind"], names)
