"""Public spare-parts cases. IDs, prices and stock match the Go seed.

Part 1 CSF-17-80, part 2 LCS-25-100, part 3 MS1H1-40B, part 4 TS5700N8501.
The brake-pad run under results/test-v1 is the previous question sheet.
"""
import hashlib
import json


CATALOG = [
    {"id": 1, "supplier_id": 1, "code": "CSF-17-80", "name": "谐波减速机", "model": "CSF-17-80",
     "unit": "台", "price": 2680, "supplier": "绿的谐波", "credit": "A", "stock": 18, "safety": 4, "qty": 2},
    {"id": 3, "supplier_id": 2, "code": "MS1H1-40B", "name": "伺服电机", "model": "MS1H1-40B30CB",
     "unit": "台", "price": 860, "supplier": "汇川技术", "credit": "A", "stock": 24, "safety": 6, "qty": 1},
    {"id": 4, "supplier_id": 3, "code": "TS5700N8501", "name": "绝对值编码器", "model": "TS5700N8501",
     "unit": "个", "price": 640, "supplier": "多摩川", "credit": "B", "stock": 5, "safety": 5, "qty": 3},
]
LCS = {"id": 2, "code": "LCS-25-100", "name": "谐波减速机", "model": "LCS-25-100",
       "unit": "台", "price": 4150, "supplier_id": 1}


def cases(dev=False):
    chosen = CATALOG[:1] if dev else CATALOG
    result = []
    for i, item in enumerate(chosen):
        part = {"id": item["id"], "partCode": item["code"], "name": item["name"], "model": item["model"],
                "purchasePrice": item["price"], "supplierId": item["supplier_id"], "unit": item["unit"]}
        fixtures = {
            "parts": [part],
            "inventory": [{"id": item["id"], "partId": item["id"], "currentQuantity": item["stock"],
                           "safetyStock": item["safety"], "partDetail": part}],
            "suppliers": [{"id": item["supplier_id"], "name": item["supplier"], "status": 1,
                           "creditRating": item["credit"]}],
        }
        common = {"fixtures": fixtures, "part_id": item["id"], "qty": item["qty"], "price": item["price"]}
        tag = item["code"]

        def put(kind, prompt, expected=None, _i=i, _common=common):
            result.append({**_common, "id": f"{'dev' if dev else 'test'}-{kind}-{_i + 1}",
                           "kind": kind, "prompt": prompt, "expected": expected})

        unit, qty, stock = item["unit"], item["qty"], item["stock"]
        put("lookup",
            f"查零件ID={item['id']}，{item['name']} {item['model']} 的采购单价。不要下单。最终只返回JSON，字段part_id、unit_price。",
            {"part_id": item["id"], "unit_price": item["price"]})
        put("calculation",
            f"查零件ID={item['id']}的采购单价，计算购买{qty}{unit}的金额。不创建订单，不需要图表。最终只返回JSON，字段part_id、quantity、total。",
            {"part_id": item["id"], "quantity": qty, "total": qty * item["price"]})
        put("stock",
            f"试验台要领用{stock + 2}{unit}{item['name']} {item['model']}，请查库存并计算还缺多少。不出库、不下单、不画图。最终只返回JSON，字段available、shortage。",
            {"available": stock, "shortage": 2})
        put("missing",
            f"为零件ID={item['id']}做备件订单，订单号PO-{tag}-Q，单价{item['price']}元。数量还没定，请先问我，不要猜，也不要创建订单。")
        put("approve",
            f"创建备件订单：订单号PO-{tag}，零件ID={item['id']}，数量{qty}{unit}，单价{item['price']}元。提交人工审批，不要当成我已经批准。不要图表。",
            {"orderNumber": f"PO-{tag}", "partId": item["id"], "quantity": qty, "unitPrice": item["price"]})
        put("reject",
            f"创建备件订单：订单号PO-{tag}-R，零件ID={item['id']}，数量{qty}{unit}，单价{item['price']}元。提交人工审批，不要当成我已经批准。不要图表。",
            {"orderNumber": f"PO-{tag}-R", "partId": item["id"], "quantity": qty, "unitPrice": item["price"]})
    return result


def fingerprint(data):
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def extended_cases():
    """Same catalog, six more branches. Second line is always part 2, LCS-25-100."""
    import copy
    result = []
    for i in range(3):
        base = copy.deepcopy(cases()[i * 6])
        part = base["fixtures"]["parts"][0]
        supplier = base["fixtures"]["suppliers"][0]
        stock = base["fixtures"]["inventory"][0]["currentQuantity"]
        unit = part["unit"]
        enough = max(1, stock // 2)
        specs = [
            ("supplier",
             f"查询零件ID={part['id']}的供应商信用评级。只读，不要图表。最终只返回JSON，字段part_id、supplier_id、credit_rating。",
             {"part_id": part["id"], "supplier_id": part["supplierId"], "credit_rating": supplier["creditRating"]}),
            ("sufficient",
             f"需要{enough}{unit}{part['name']}，查询库存并计算缺口。够用时缺口为0。不要写入。最终只返回JSON，字段available、shortage。",
             {"available": stock, "shortage": 0}),
            ("exact_stock",
             f"需要{stock}{unit}{part['name']}，查询库存并计算缺口。只读。最终只返回JSON，字段available、shortage。",
             {"available": stock, "shortage": 0}),
            ("zero_stock",
             f"查询{part['name']}库存，计算满足8{unit}需求的缺口。不要写入。最终只返回JSON，字段available、shortage。",
             {"available": 0, "shortage": 8}),
            ("not_found",
             f"查询零件ID={90001 + i}是否存在。查完返回JSON字段exists，布尔值。不要创建，也不要猜测一个不存在的零件。",
             {"exists": False}),
            ("multi_total",
             f"查零件ID={part['id']}和ID={LCS['id']}（{LCS['name']} {LCS['model']}）的采购单价，分别买3{unit}和4{LCS['unit']}，算合计。不下单，不要图表。最终只返回JSON，字段total。",
             {"total": part["purchasePrice"] * 3 + LCS["price"] * 4}),
        ]
        for kind, prompt, expected in specs:
            case = copy.deepcopy(base)
            case.update(id=f"extended-{kind}-{i + 1}", kind=kind, prompt=prompt, expected=expected)
            if kind == "zero_stock":
                case["fixtures"]["inventory"][0]["currentQuantity"] = 0
            if kind == "multi_total":
                case["fixtures"]["parts"].append({
                    "id": LCS["id"], "partCode": LCS["code"], "name": LCS["name"], "model": LCS["model"],
                    "purchasePrice": LCS["price"], "supplierId": LCS["supplier_id"], "unit": LCS["unit"],
                })
            result.append(case)
    return result
