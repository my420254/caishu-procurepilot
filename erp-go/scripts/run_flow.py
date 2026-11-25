#!/usr/bin/env python3
"""Drive one read-only chat through FastAPI and summarize the SSE stream."""
import json
import time
import urllib.request

URL = "http://127.0.0.1:8010/api/chat/stream"
MESSAGE = "查一下库存预警"
body = json.dumps({
    "message": MESSAGE,
    "user_id": "flow_check",
    "username": "联调",
}, ensure_ascii=False).encode()
req = urllib.request.Request(URL, data=body, headers={"Content-Type": "application/json"})

started = time.time()
tools = []
phases = []
errors = []
text = []
raw_path = "/tmp/erp-flow.sse"
current = None
with urllib.request.urlopen(req, timeout=300) as resp, open(raw_path, "w", encoding="utf-8") as raw:
    print("http", resp.status, "thread", resp.headers.get("X-Thread-Id"))
    while True:
        line = resp.readline()
        if not line:
            break
        text_line = line.decode("utf-8", "replace")
        raw.write(text_line)
        stripped = text_line.strip()
        if stripped.startswith("event:"):
            current = stripped.split(":", 1)[1].strip()
            continue
        if not stripped.startswith("data:") or not current:
            continue
        data = json.loads(stripped.split(":", 1)[1].strip())
        if current == "token":
            text.append(data.get("content") or "")
        elif current in {"phase", "status"}:
            phases.append(data)
        elif current.startswith("tool"):
            tools.append((current, data.get("name") or data.get("tool") or data.get("toolName") or ""))
            if current in {"tool_end", "tool_result"}:
                snippet = json.dumps(data, ensure_ascii=False)
                print(f"{current} {snippet[:400]}")
        elif current == "error":
            errors.append(data.get("message", str(data))[:300])
            print("ERROR", errors[-1])
        elif current == "done":
            print("done", json.dumps(data, ensure_ascii=False))
            break
        elif current == "interrupt":
            print("interrupt", json.dumps(data, ensure_ascii=False)[:400])

elapsed = time.time() - started
answer = "".join(text).strip()
print("---")
print(f"elapsed {elapsed:.1f}s phases {len(phases)} tool_events {len(tools)} errors {len(errors)}")
print("answer:", answer[:800] or "(empty)")
if errors:
    raise SystemExit(1)
