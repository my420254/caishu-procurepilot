"""
HITL 人工介入工具
request_order_info - 当订单必填字段缺失时，向用户请求补充信息
"""
import json
import re
from langchain_core.tools import tool
from langgraph.types import interrupt

from ..log_utils import agent_logger

# 订单必填字段
# 定义订单必填字段列表
# 这些字段在创建或更新订单时必须提供，否则数据不完整
# orderNumber: 订单编号（唯一标识）
# orderDetail: 订单明细列表（包含具体商品信息）
ORDER_REQUIRED_FIELDS = ["orderNumber", "orderDetail"]

# 定义订单明细必填字段列表
# 每个订单明细项必须包含以下三个字段
# partId: 商品/零件ID（标识具体商品）
# quantity: 订购数量（必须是正数）
# unitPrice: 商品单价（必须是正数）
ORDER_DETAIL_REQUIRED_FIELDS = ["partId", "quantity", "unitPrice"]


def normalize_order_data(data: dict) -> dict:
    """双向兼容 order_create 强类型下划线字段与旧版驼峰字段（不破坏既有调用方）。"""
    if not isinstance(data, dict):
        return {}
    norm = dict(data)
    if "orderNumber" not in norm and norm.get("order_number"):
        norm["orderNumber"] = norm["order_number"]
    if "orderDetail" not in norm and isinstance(norm.get("items"), list):
        norm["orderDetail"] = norm["items"]

    raw_details = norm.get("orderDetail")
    if isinstance(raw_details, list):
        fixed_details = []
        for item in raw_details:
            if not isinstance(item, dict):
                continue
            d = dict(item)
            if "partId" not in d and "part_id" in d:
                d["partId"] = d["part_id"]
            if "unitPrice" not in d and "unit_price" in d:
                d["unitPrice"] = d["unit_price"]
            fixed_details.append(d)
        norm["orderDetail"] = fixed_details
    return norm


def validate_order_data(data: dict) -> list:
    """校验订单数据（兼容驼峰与下划线命名），返回缺失字段列表"""
    norm = normalize_order_data(data)
    missing = []
    for field in ORDER_REQUIRED_FIELDS:
        if field not in norm or norm[field] is None:
            missing.append(field)

    if "orderDetail" in norm and norm["orderDetail"]:
        for i, detail in enumerate(norm["orderDetail"]):
            for field in ORDER_DETAIL_REQUIRED_FIELDS:
                if field not in detail or detail[field] is None:
                    missing.append(f"orderDetail[{i}].{field}")
    elif "orderDetail" not in missing:
        missing.append("orderDetail (至少需要一条明细)")

    return missing

def parse_supplement_text(text: str, current_data: dict) -> dict:
    """解析用户补充的自由文本，提取结构化数据
    
    支持两种格式：
    1. JSON 格式：直接解析合并
    2. 自由文本：用正则提取关键字段
       例如 "零件ID=5 数量100 单价25.5" → {"orderDetail": [{"partId": 5, ...}]}
    """
    
    # ============ 第1步：复制当前数据（避免修改原始数据） ============
    # 将 current_data 复制一份，作为返回结果的基础
    # 这样既保留了已有数据，又不会影响外部传入的字典 current_data是原有的数据
    result = normalize_order_data(current_data)
    
    # ============ 第2步：尝试 JSON 格式解析 ============
    # 先尝试把输入文本当作 JSON 字符串解析
    # 因为用户可能直接粘贴 JSON 格式的数据
    try:
        # 将 JSON 字符串解析为 Python 字典
        # 例如: '{"orderNumber": "ORD001", "quantity": 100}' → {"orderNumber": "ORD001", "quantity": 100}
        parsed = json.loads(text)
        
        # 检查解析结果是否为字典类型
        # 只有字典才能和当前数据合并
        if isinstance(parsed, dict):
            # 将解析出的数据更新到结果中
            # 如果字段已存在则覆盖，不存在则新增
            # 例如: result 有 "orderNumber"，parsed 有 "quantity" → 两者合并
            result.update(parsed)
            # JSON 解析成功，直接返回合并后的结果
            return result
            
    # 捕获 JSON 解析错误（非 JSON 格式或格式错误）
    except (json.JSONDecodeError, TypeError):
        # 解析失败则继续往下执行，尝试自由文本解析
        pass
    
    # ============ 第3步：自由文本正则解析 ============
    # 如果 JSON 解析失败，尝试从自然语言中提取关键信息
    
    # ----- 3.1 提取 partId（物料/零件 ID） -----
    # 正则表达式: r'(?:partId|物料\s*ID|零件\s*ID)[=:\s]*(\d+)'
    # 解释:
    #   (?:partId|物料\s*ID|零件\s*ID)  - 匹配关键词（不捕获分组）
    #     - partId: 英文字段名
    #     - 物料\s*ID: 中文"物料ID"或"物料 ID"
    #     - 零件\s*ID: 中文"零件ID"或"零件 ID"
    #   [=:\s]*  - 匹配分隔符：等号、冒号或空格（0个或多个）
    #   (\d+)    - 捕获组：匹配1个或多个数字（零件ID的值）
    # 
    # 匹配示例:
    #   "partId=123"      → 匹配 "123"
    #   "物料ID: 456"     → 匹配 "456"
    #   "零件 ID 789"     → 匹配 "789"
    # 3. 支持多物料行解析（按换行 / 分号 / 多个 partId 区块拆分），同时兼容单条补充
    segments = [seg.strip() for seg in re.split(r"[\n;；]+", text) if seg.strip()]
    if len(segments) <= 1:
        # 检查单行里是否出现多个 partId / 物料(ID) / 零件(ID)
        part_matches = list(re.finditer(r"(?:partId|物料(?:\s*ID)?|零件(?:\s*ID)?)[=:\s]*(\d+)", text, re.IGNORECASE))
        if len(part_matches) > 1:
            segments = [
                text[m.start() : (part_matches[idx + 1].start() if idx + 1 < len(part_matches) else len(text))].strip()
                for idx, m in enumerate(part_matches)
            ]

    details = list(result.get("orderDetail") or [])
    if not segments:
        segments = [text]

    for idx, seg in enumerate(segments):
        part_id_match = re.search(r"(?:partId|part_id|物料\s*ID|零件\s*ID)[=:\s]*(\d+)", seg, re.IGNORECASE)
        qty_match = re.search(r"(?:quantity|数量)[=:\s]*(\d+)", seg, re.IGNORECASE)
        price_match = re.search(r"(?:unitPrice|unit_price|单价)[=:\s]*([\d.]+)", seg, re.IGNORECASE)
        if not (part_id_match or qty_match or price_match):
            continue
        target_idx = idx if (len(segments) > 1 or not details) else 0
        while len(details) <= target_idx:
            details.append({})
        if part_id_match:
            details[target_idx]["partId"] = int(part_id_match.group(1))
        if qty_match:
            details[target_idx]["quantity"] = int(qty_match.group(1))
        if price_match:
            details[target_idx]["unitPrice"] = float(price_match.group(1))

    if details:
        result["orderDetail"] = details
    
    # ============ 第4步：返回处理后的结果 ============
    # 将合并了提取数据的字典返回给调用者
    return result

@tool
def request_order_info(extracted_data: str, missing_fields: str) -> str:
    """当订单必填字段缺失时，向用户请求补充信息。此工具会暂停执行等待用户输入。

    Args:
        extracted_data: 当前已提取的订单数据JSON字符串
        missing_fields: 缺失字段列表JSON字符串，例如 ["partId", "quantity"]

    Returns:
        完整的订单数据JSON（所有必填字段已填充）
    """
    try:
        data = json.loads(extracted_data) if isinstance(extracted_data, str) else extracted_data
    except json.JSONDecodeError:
        data = {}

    try:
        missing = json.loads(missing_fields) if isinstance(missing_fields, str) else missing_fields
    except json.JSONDecodeError:
        missing = []

    agent_logger.info(f"Requesting order info supplement. Missing: {missing}")

    # 循环：校验 → 中断等待补充 → 解析 → 校验 ... 直到完整
    max_rounds = 5
    for round_num in range(max_rounds):
        if not missing:
            return json.dumps(data, ensure_ascii=False, indent=2)

        # 触发中断，等待用户补充
        supplement = interrupt({
            "type": "order_info_request",
            "missing_fields": missing,
            "current_data": data,
            "message": f"请补充以下订单信息: {', '.join(missing)}",
        })

        # 解析用户补充内容
        supplement_text = ""
        if isinstance(supplement, dict):
            supplement_text = supplement.get("supplement", "")
        elif isinstance(supplement, str):
            supplement_text = supplement

        # 合并数据
        data = parse_supplement_text(supplement_text, data)

        # 重新校验
        missing = validate_order_data(data)
        agent_logger.info(f"Round {round_num + 1}: still missing {missing}")

    # 超过最大轮次
    if missing:
        return json.dumps({
            "error": f"经过{max_rounds}轮补充仍有字段缺失: {missing}",
            "current_data": data,
        }, ensure_ascii=False)

    return json.dumps(data, ensure_ascii=False, indent=2)
