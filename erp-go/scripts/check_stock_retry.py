"""Same request_id must change stock once; a new id changes it again."""
import asyncio
import json
import os

import httpx
from fastmcp import Client

MCP = os.environ.get("MCP_URL", "http://127.0.0.1:9000/sse")
ERP = os.environ.get("ERP_BASE_URL", "http://127.0.0.1:8081")
PART_ID = 1
QTY = 1


def quantity() -> int:
    page = httpx.get(f"{ERP}/api/inventory/page", params={"current": 1, "size": 20}, timeout=5).json()
    if page.get("code") != 200:
        raise SystemExit(page)
    for row in page["data"]["records"]:
        if row["partId"] == PART_ID:
            return row["currentQuantity"]
    raise SystemExit(f"part {PART_ID} missing")


async def call(client, name, args):
    result = await client.call_tool(name, args)
    body = json.loads(result.content[0].text)
    if body.get("code") != 200:
        raise SystemExit(body)
    return body["data"]["currentQuantity"]


async def main():
    before = quantity()
    if before < QTY * 2:
        raise SystemExit(f"part {PART_ID} stock {before} is too low")
    async with Client(MCP) as client:
        names = {t.name for t in await client.list_tools()}
        if "inventory_outbound" not in names:
            raise SystemExit("inventory_outbound missing")
        once = await call(client, "inventory_outbound", {
            "part_id": PART_ID, "quantity": QTY, "request_id": "fix1-same",
        })
        replay = await call(client, "inventory_outbound", {
            "part_id": PART_ID, "quantity": QTY, "request_id": "fix1-same",
        })
        other = await call(client, "inventory_outbound", {
            "part_id": PART_ID, "quantity": QTY, "request_id": "fix1-other",
        })
        restored = await call(client, "inventory_inbound", {
            "part_id": PART_ID, "quantity": QTY * 2, "request_id": "fix1-restore",
        })
    after = quantity()
    if once != before - QTY or replay != before - QTY:
        raise SystemExit(f"replay deducted twice: before={before} once={once} replay={replay}")
    if other != before - QTY * 2:
        raise SystemExit(f"second shipment did not deduct: before={before} other={other}")
    if restored != before or after != before:
        raise SystemExit(f"stock not restored: before={before} restored={restored} after={after}")
    print(f"part {PART_ID}: {before} -> replay stays {replay} -> second call {other} -> restored {after}")


if __name__ == "__main__":
    asyncio.run(main())
