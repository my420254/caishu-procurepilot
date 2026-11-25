"""Call the running FastMCP server and check it reached Go."""
import asyncio
import json
import os

from fastmcp import Client

MCP = os.environ.get("MCP_URL", "http://127.0.0.1:9000/sse")


async def main():
    async with Client(MCP) as client:
        tools = await client.list_tools()
        names = sorted(t.name for t in tools)
        if len(names) != 23:
            raise SystemExit(f"expected 23 tools, got {len(names)}: {names}")
        found = await client.call_tool("inventory_warning", {})
        text = found.content[0].text
        warning = json.loads(text)
        if warning.get("code") != 200:
            raise SystemExit(warning)
        codes = [row["partDetail"]["partCode"] for row in warning["data"]]
        made = await client.call_tool("order_create", {"order_data": json.dumps({
            "orderNumber": "PO-MCP-1",
            "totalAmount": 860,
            "orderDetail": [{"partId": 3, "quantity": 1, "unitPrice": 860}],
        }, ensure_ascii=False)})
        order = json.loads(made.content[0].text)
        if order.get("code") != 200 or order["data"]["status"] != 0:
            raise SystemExit(order)
        if order["data"]["orderNumber"] != "PO-MCP-1":
            raise SystemExit(order)
        print(f"MCP {len(names)} tools")
        print("warning parts:", ", ".join(codes))
        print("order", order["data"]["id"], order["data"]["orderNumber"], "status", order["data"]["status"])


if __name__ == "__main__":
    asyncio.run(main())
