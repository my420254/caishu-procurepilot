"""Live check: Go :8081 contract, then FastMCP tools calling that Go service.

This does not start the model, FastAPI, MongoDB, or the Next.js UI.
"""
import asyncio
import json
import os
import sys

import httpx

BASE = os.environ.get("ERP_BASE_URL", "http://127.0.0.1:8081")
MCP = os.environ.get("MCP_URL", "http://127.0.0.1:9000/sse")


def need(cond, msg):
    if not cond:
        raise SystemExit(msg)


def main_http():
    c = httpx.Client(base_url=BASE, timeout=10)
    steps = []

    def rec(name, resp, expect=200):
        body = resp.json()
        steps.append((name, body.get("code"), body.get("message")))
        need(resp.status_code == 200, f"{name} http {resp.status_code}")
        need(body.get("code") == expect, f"{name} => {body}")
        return body

    body = rec("part_search", c.get("/api/parts/search", params={"name": "谐波减速机"}))
    rows = body["data"]
    need(len(rows) == 2, rows)
    part_id = next(r["id"] for r in rows if r["partCode"] == "LCS-25-100")
    supplier_id = rows[0]["supplierId"]
    rec("part_get", c.get(f"/api/parts/get/{part_id}"))
    rec("part_missing", c.get("/api/parts/get/99999"), 404)
    rec("part_by_supplier", c.get(f"/api/parts/supplier/{supplier_id}"))
    rec("part_page", c.get("/api/parts/page", params={"current": 1, "size": 10, "name": "伺服"}))
    created = rec("part_create", c.post("/api/parts/create", json={
        "partCode": "CHAIN-ENC-1", "name": "联调编码器", "purchasePrice": 12.5,
        "unit": "个", "supplierId": supplier_id, "category": "传感", "stockWarningValue": 3,
    }))
    new_id = created["data"]["id"]
    rec("supplier_search", c.get("/api/suppliers/search", params={"name": "汇川"}))
    rec("supplier_page", c.get("/api/suppliers/page", params={"creditRating": "A", "current": 1, "size": 10}))
    rec("supplier_get", c.get(f"/api/suppliers/get/{supplier_id}"))
    sup = rec("supplier_create", c.post("/api/suppliers/create", json={
        "supplierCode": "CHAIN-SUP-1", "name": "联调供应商", "creditRating": "B", "status": 1,
    }))
    rec("supplier_status", c.patch(f"/api/suppliers/update-status/{sup['data']['id']}", params={"status": 0}))
    rec("inbound", c.post("/api/inventory/inbound", params={"partId": new_id, "quantity": 2, "warehouseLocation": "试验台库-A"}))
    rec("warning", c.get("/api/inventory/warning"))
    rec("inv_page", c.get("/api/inventory/page", params={"current": 1, "size": 10, "partName": "联调编码器"}))
    rec("inv_check", c.get("/api/inventory/check"))
    page = rec("inv_page_all", c.get("/api/inventory/page", params={"current": 1, "size": 20}))
    inv_id = next(r["id"] for r in page["data"]["records"] if r["partId"] == new_id)
    rec("inv_get", c.get(f"/api/inventory/get/{inv_id}"))
    out = rec("outbound", c.post("/api/inventory/outbound", params={"partId": new_id, "quantity": 2, "requestId": "chain-out-1"}))
    need(out["data"]["currentQuantity"] == 0, out)
    again = rec("outbound_replay", c.post("/api/inventory/outbound", params={"partId": new_id, "quantity": 2, "requestId": "chain-out-1"}))
    need(again["data"]["currentQuantity"] == 0, again)
    servo = rec("servo", c.get("/api/parts/search", params={"name": "伺服电机"}))
    sid = servo["data"][0]["id"]
    price = servo["data"][0]["purchasePrice"]
    order = rec("order_create", c.post("/api/orders/create", json={
        "orderNumber": "PO-CHAIN-1", "totalAmount": price, "status": 4,
        "orderDetail": [{"partId": sid, "quantity": 1, "unitPrice": price}],
    }))
    need(order["data"]["status"] == 0, order)
    oid = order["data"]["id"]
    dup = rec("order_dup", c.post("/api/orders/create", json={
        "orderNumber": "PO-CHAIN-1", "totalAmount": price,
        "orderDetail": [{"partId": sid, "quantity": 1, "unitPrice": price}],
    }))
    need(dup["message"] == "order already exists" and dup["data"]["id"] == oid, dup)
    rec("order_update", c.put(f"/api/orders/update/{oid}", json={
        "remark": "联调", "orderDetail": [{"partId": sid, "quantity": 1, "unitPrice": price, "remark": "一行"}],
    }))
    rec("order_jump", c.patch(f"/api/orders/update-status/{oid}", params={"status": 4}), 409)
    rec("order_step", c.patch(f"/api/orders/update-status/{oid}", params={"status": 1}))
    rec("order_get", c.get(f"/api/orders/get/{oid}"))
    rec("order_page", c.get("/api/orders/page", params={"orderNumber": "PO-CHAIN-1", "current": 1, "size": 10}))
    rec("order_details", c.get("/api/orders/search-details", params={"partName": "伺服电机"}))
    rec("order_stats", c.get("/api/orders/statistics"))
    print(f"HTTP {len(steps)} calls ok")
    for name, code, message in steps:
        print(f"  {name}: {code} {message}")
    return sid, price


async def main_mcp(sid, price):
    from fastmcp import Client

    async with Client(MCP) as client:
        tools = await client.list_tools()
        names = sorted(t.name for t in tools)
        need(len(names) == 23, names)
        found = await client.call_tool("part_search", {"name": "谐波减速机"})
        text = found.content[0].text if hasattr(found, "content") else str(found)
        payload = json.loads(text)
        need(payload["code"] == 200 and len(payload["data"]) == 2, payload)
        made = await client.call_tool("order_create", {"order_data": json.dumps({
            "orderNumber": "PO-MCP-1",
            "totalAmount": price,
            "orderDetail": [{"partId": sid, "quantity": 1, "unitPrice": price}],
        }, ensure_ascii=False)})
        text = made.content[0].text if hasattr(made, "content") else str(made)
        order = json.loads(text)
        need(order["code"] == 200 and order["data"]["status"] == 0, order)
        print(f"MCP tools {len(names)} registered, part_search + order_create reached Go")
        print(" ", ", ".join(names))


if __name__ == "__main__":
    sid, price = main_http()
    if "--http-only" in sys.argv:
        raise SystemExit(0)
    asyncio.run(main_mcp(sid, price))
