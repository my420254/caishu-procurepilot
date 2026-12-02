"""
采购订单管理 MCP 工具
order_create / order_update / order_page / order_get / order_search / order_statistics / order_update_status
"""
from __future__ import annotations

from typing import Optional

from fastmcp import FastMCP
from pydantic import BaseModel, Field, ValidationError

from ..http_base import compact_json, current_mcp_request_context, erp_client


class OrderItemInput(BaseModel):
    """强类型采购订单明细行模型。"""

    part_id: int = Field(..., gt=0, description="零部件数字 ID（>0）")
    quantity: int = Field(..., ge=1, description="采购数量（>=1）")
    unit_price: float = Field(..., gt=0, description="采购单价（>0）")
    remark: Optional[str] = Field(default=None, description="明细行备注")


def _build_order_payload(
    *,
    order_number: str | None,
    items: list[OrderItemInput | dict],
    total_amount: float | None = None,
    status: int | None = None,
    remark: str | None = None,
    created_by: str | None = None,
    require_order_number: bool = True,
) -> tuple[dict | None, dict | None]:
    """校验结构化订单入参并映射为标准 ERP RESTful JSON。"""
    num = str(order_number or "").strip()
    if require_order_number and not num:
        return None, {"code": 400, "message": "order_number 不能为空", "data": None}
    if not items:
        return None, {"code": 400, "message": "items 订单明细不能为空", "data": None}

    validated: list[OrderItemInput] = []
    for raw in items:
        try:
            validated.append(
                raw if isinstance(raw, OrderItemInput) else OrderItemInput.model_validate(raw)
            )
        except ValidationError as exc:
            return None, {"code": 400, "message": f"订单明细参数校验失败: {exc}", "data": None}

    computed_total = round(sum(i.quantity * i.unit_price for i in validated), 2)
    final_total = round(float(total_amount), 2) if total_amount is not None else computed_total

    payload: dict = {
        "totalAmount": final_total,
        "orderDetail": [
            {
                "partId": i.part_id,
                "quantity": i.quantity,
                "unitPrice": i.unit_price,
                **({"remark": i.remark} if i.remark is not None else {}),
            }
            for i in validated
        ],
    }
    if num:
        payload["orderNumber"] = num
    if status is not None:
        payload["status"] = status
    if remark is not None:
        payload["remark"] = remark
    if created_by:
        payload["createdBy"] = str(created_by).strip()
    return payload, None


def register_order_tools(mcp: FastMCP):
    """注册采购订单管理工具到 MCP Server"""

    @mcp.tool()
    async def order_create(
        order_number: str,
        items: list[OrderItemInput],
        total_amount: float | None = None,
        status: int = 0,
        remark: str | None = None,
    ) -> str:
        """创建采购订单（强类型结构化入参，自动汇总金额；制单人与幂等键由运行时请求头隐式注入）。

        Args:
            order_number: 订单编号（必填，如 PO20261125001）
            items: 订单明细列表（非空），每项含 part_id、quantity(>=1)、unit_price(>0)、remark(可选)
            total_amount: 订单总金额（可选，未传时自动按明细数量*单价汇总）
            status: 初始状态，默认 0（待审核）
            remark: 订单备注（可选）

        Returns:
            创建结果紧凑 JSON，包含订单 ID 和完整订单信息
        """
        req_user_id, req_idem_key, _ = current_mcp_request_context()
        payload, err = _build_order_payload(
            order_number=order_number,
            items=items,
            total_amount=total_amount,
            status=status,
            remark=remark,
            created_by=req_user_id,
            require_order_number=True,
        )
        if err is not None:
            return compact_json(err)
        result = await erp_client.post(
            "/api/orders/create",
            json_data=payload,
            idempotency_key=req_idem_key or order_number,
            user_id=req_user_id,
        )
        return compact_json(result)

    @mcp.tool()
    async def order_update(
        id: int,
        items: list[OrderItemInput],
        order_number: str | None = None,
        total_amount: float | None = None,
        remark: str | None = None,
    ) -> str:
        """更新待审核采购订单（强类型结构化入参）。

        Args:
            id: 订单数字 ID
            items: 更新后的订单明细列表（非空）
            order_number: 订单编号（可选）
            total_amount: 订单总金额（可选，未传时自动汇总）
            remark: 订单备注（可选）

        Returns:
            更新结果紧凑 JSON
        """
        if id <= 0:
            return compact_json({"code": 400, "message": "id 必须大于 0", "data": None})
        req_user_id, req_idem_key, _ = current_mcp_request_context()
        payload, err = _build_order_payload(
            order_number=order_number,
            items=items,
            total_amount=total_amount,
            remark=remark,
            require_order_number=False,
        )
        if err is not None:
            return compact_json(err)
        result = await erp_client.put(
            f"/api/orders/update/{id}",
            json_data=payload,
            idempotency_key=req_idem_key,
            user_id=req_user_id,
        )
        return compact_json(result)

    @mcp.tool()
    async def order_page(
        current: int = 1,
        size: int = 10,
        order_number: str = None,
        status: int = None,
        start_date: str = None,
        end_date: str = None,
    ) -> str:
        """分页查询采购订单列表。

        Args:
            current: 当前页码，默认1
            size: 每页大小，默认10
            order_number: 订单编号（可选，模糊匹配）
            status: 订单状态（可选）：0=待审核,1=已审核,2=已发货,3=已收货,4=已完成
            start_date: 开始日期（可选），格式 yyyy-MM-dd
            end_date: 结束日期（可选），格式 yyyy-MM-dd

        Returns:
            分页订单数据紧凑 JSON
        """
        params = {
            "current": current,
            "size": size,
            "orderNumber": order_number,
            "status": status,
            "startDate": start_date,
            "endDate": end_date,
        }
        result = await erp_client.get("/api/orders/page", params=params)
        return compact_json(result)

    @mcp.tool()
    async def order_get(id: int | None = None, order_number: str | None = None) -> str:
        """获取单个采购订单的详细信息（含订单明细，支持按数字 ID 或业务订单号 order_number 查询）。

        Args:
            id: 订单数字 ID（与 order_number 二选一）
            order_number: 订单编号（如 PO20260101001，与 id 二选一）

        Returns:
            订单详细信息紧凑 JSON，包含 orderNumber, totalAmount, status, orderTime, orderDetail[]
        """
        if id is not None:
            result = await erp_client.get(f"/api/orders/get/{id}")
            return compact_json(result)
        num = str(order_number or "").strip()
        if not num:
            return compact_json({"code": 400, "message": "id 或 order_number 至少提供一个", "data": None})
        page_res = await erp_client.get(
            "/api/orders/page",
            params={"current": 1, "size": 50, "orderNumber": num},
        )
        if page_res.get("code") != 200:
            return compact_json(page_res)
        records = (page_res.get("data") or {}).get("records") or []
        matched = next((r for r in records if str(r.get("orderNumber") or "").strip() == num), None)
        if matched is None:
            return compact_json({"code": 404, "message": f"order_number {num!r} not found", "data": None})
        return compact_json({"code": 200, "message": "success", "data": matched})

    @mcp.tool()
    async def order_search(
        part_name: str = None,
        start_date: str = None,
        end_date: str = None,
    ) -> str:
        """搜索订单明细，支持按零部件名称和时间范围过滤。

        Args:
            part_name: 零部件名称（可选，模糊匹配）
            start_date: 开始时间（可选），支持 yyyy-MM-dd 或 yyyy-MM-dd HH:mm:ss
            end_date: 结束时间（可选），支持 yyyy-MM-dd 或 yyyy-MM-dd HH:mm:ss

        Returns:
            订单明细列表紧凑 JSON，每条包含零部件信息和供应商信息
        """
        params = {
            "partName": part_name,
            "startDate": start_date,
            "endDate": end_date,
        }
        result = await erp_client.get("/api/orders/search-details", params=params)
        return compact_json(result)

    @mcp.tool()
    async def order_statistics(
        start_date: str = None,
        end_date: str = None,
    ) -> str:
        """获取采购统计数据。

        Args:
            start_date: 开始日期（可选），格式 yyyy-MM-dd
            end_date: 结束日期（可选），格式 yyyy-MM-dd

        Returns:
            采购统计紧凑 JSON，包含订单总数、总金额、各状态数量等
        """
        params = {
            "startDate": start_date,
            "endDate": end_date,
        }
        result = await erp_client.get("/api/orders/statistics", params=params)
        return compact_json(result)

    @mcp.tool()
    async def order_update_status(
        id: int,
        status: int,
    ) -> str:
        """更新订单状态（审批人身份由运行时请求头隐式透传以执行 SoD 防自审自批校验）。

        Args:
            id: 订单ID
            status: 新状态：0=待审核,1=已审核,2=已发货,3=已收货,4=已完成

        Returns:
            操作结果紧凑 JSON
        """
        req_user_id, req_idem_key, _ = current_mcp_request_context()
        result = await erp_client.patch(
            f"/api/orders/update-status/{id}",
            params={"status": status},
            idempotency_key=req_idem_key,
            user_id=req_user_id,
        )
        return compact_json(result)
