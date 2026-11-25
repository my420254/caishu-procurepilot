#!/usr/bin/env python3
import json
import urllib.request

def get(url):
    with urllib.request.urlopen(url, timeout=20) as resp:
        body = resp.read(400).decode("utf-8", "replace")
        print(url, resp.status, body.replace("\n", " ")[:240])

get("http://127.0.0.1:8010/health")
get("http://127.0.0.1:8010/api/history?user_id=default_user")
get("http://127.0.0.1:3000/")

req = urllib.request.Request(
    "http://127.0.0.1:8010/api/chat/stream",
    data=json.dumps({
        "message": "只查询不要下单。谐波减速机现在库存是多少？用一句话回答。",
        "user_id": "default_user",
        "username": "联调",
    }).encode(),
    headers={"Content-Type": "application/json"},
)
print("--- stream ---")
with urllib.request.urlopen(req, timeout=180) as resp:
    print("stream", resp.status)
    got = []
    while len(got) < 12:
        line = resp.readline()
        if not line:
            break
        text = line.decode("utf-8", "replace").rstrip()
        if text:
            got.append(text[:300])
            print(text[:300])
            if text.startswith("event: done") or '"interrupted"' in text:
                break
