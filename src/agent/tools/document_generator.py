"""文档生成工具（沙箱内结构化文档输出，严格 Fail-Closed，禁止宿主机落盘）。"""
from __future__ import annotations

import csv
import io
import json
from datetime import datetime

from langchain_core.tools import tool

from ..backends import get_sandbox
from ..log_utils import agent_logger

SANDBOX_OUTPUT_DIR = "/workspace/output"

_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="UTF-8"><title>{title}</title>
<style>body{{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;max-width:900px;margin:0 auto;padding:36px 20px;color:#1e293b;line-height:1.6}}
h1{{border-bottom:2px solid #2563EB;padding-bottom:8px}}.meta{{color:#64748b;font-size:.9em;margin-bottom:24px}}
table{{width:100%;border-collapse:collapse;margin:16px 0}}th,td{{padding:10px 14px;text-align:left;border:1px solid #cbd5e1}}
th{{background:#f1f5f9;font-weight:600}}tr:nth-child(even){{background:#f8fafc}}</style></head>
<body><h1>{title}</h1><div class="meta">生成时间: {ts}</div><div>{content}</div></body></html>"""


def _safe_stem(title: str, filename: str) -> str:
    if filename:
        return filename
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in title[:30])
    return f"{safe}_{datetime.now().strftime('%Y%m%d_%H%M%S')}"


def _format_payload(fmt: str, title: str, content: str) -> tuple[str, str, str]:
    """返回 (扩展名, 展示格式名, 渲染后正文)。"""
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if fmt in ("markdown", "md"):
        return "md", "Markdown", f"# {title}\n\n*生成时间: {ts}*\n\n---\n\n{content}"
    if fmt == "html":
        return "html", "HTML", _HTML_TEMPLATE.format(title=title, ts=ts, content=content)
    if fmt == "csv":
        try:
            data = json.loads(content) if content.strip().startswith("[") else None
            if isinstance(data, list) and data:
                buf = io.StringIO()
                writer = csv.DictWriter(buf, fieldnames=data[0].keys())
                writer.writeheader()
                writer.writerows(data)
                return "csv", "CSV", buf.getvalue()
        except (json.JSONDecodeError, AttributeError):
            pass
        return "csv", "CSV", f"# {title}\n{content}"
    if fmt == "json":
        try:
            data = json.loads(content)
        except json.JSONDecodeError:
            data = {"title": title, "content": content, "generated_at": datetime.now().isoformat()}
        wrapper = {"title": title, "generated_at": datetime.now().isoformat(), "data": data}
        return "json", "JSON", json.dumps(wrapper, ensure_ascii=False, indent=2)
    if fmt in ("text", "txt"):
        bar = "=" * 60
        return "txt", "纯文本", f"{bar}\n  {title}\n{bar}\n生成时间: {ts}\n{bar}\n\n{content}"
    raise ValueError(f"不支持的格式: {fmt}。支持: markdown, html, csv, json, text")


def _write_sandbox_doc(filename: str, content: str, title: str, format_name: str) -> str:
    sandbox = get_sandbox()
    if sandbox is None:
        return json.dumps(
            {"success": False, "error": "沙箱环境未就绪，禁止回退写入宿主机磁盘，请确认 Docker 沙箱已启动。"},
            ensure_ascii=False,
        )
    try:
        sandbox_path = f"{SANDBOX_OUTPUT_DIR}/{filename}"
        sandbox.execute(f"mkdir -p {SANDBOX_OUTPUT_DIR}")
        sandbox.write_file(sandbox_path, content)
        file_size = len(content.encode("utf-8"))
        agent_logger.info(f"Document generated in sandbox: {sandbox_path} ({file_size} bytes)")
        return (
            f"✅ 文档已在沙箱中生成!\n标题: {title}\n格式: {format_name}\n"
            f"文件大小: {file_size / 1024:.1f} KB\n沙箱路径: {sandbox_path}\n\n"
            f"💡 如需导出给用户下载，请调用 download_sandbox_file 工具传入沙箱路径 {sandbox_path}。"
        )
    except Exception as exc:
        agent_logger.error(f"Sandbox document write failed (Fail-Closed): {exc}")
        return json.dumps(
            {"success": False, "error": f"沙箱写入文档失败（Fail-Closed 已阻断宿主机落盘）: {exc}"},
            ensure_ascii=False,
        )


@tool
def generate_document(title: str, content: str, format: str = "markdown", filename: str = "") -> str:
    """在断网沙箱生成结构化文档文件（markdown/html/csv/json/text）。"""
    fmt = format.lower().strip()
    stem = _safe_stem(title, filename)
    try:
        ext, label, body = _format_payload(fmt, title, content)
    except ValueError as exc:
        return str(exc)
    except Exception as exc:
        agent_logger.error(f"Document generation error: {exc}")
        return f"文档生成失败: {exc}"
    return _write_sandbox_doc(f"{stem}.{ext}", body, title, label)


@tool
def generate_table_report(title: str, headers: str, rows: str, format: str = "markdown") -> str:
    """在断网沙箱生成结构化表格报告（支持 markdown / html / csv）。"""
    try:
        header_list = json.loads(headers) if isinstance(headers, str) else headers
        row_list = json.loads(rows) if isinstance(rows, str) else rows
    except json.JSONDecodeError as exc:
        return f"数据格式错误: {exc}。headers 和 rows 必须是有效的 JSON 数组。"

    if not isinstance(header_list, list) or not isinstance(row_list, list):
        return "错误: headers 必须是一维数组，rows 必须是二维数组"

    stem = _safe_stem(title, "")
    fmt = format.lower().strip()
    if fmt in ("markdown", "md"):
        lines = [
            "| " + " | ".join(str(h) for h in header_list) + " |",
            "| " + " | ".join("---" for _ in header_list) + " |",
        ]
        for row in row_list:
            cells = [str(c) for c in row] + [""] * max(0, len(header_list) - len(row))
            lines.append("| " + " | ".join(cells[: len(header_list)]) + " |")
        content, out_fmt = "\n".join(lines), "markdown"
    elif fmt == "html":
        ths = "".join(f"<th>{h}</th>" for h in header_list)
        trs = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>" for row in row_list)
        content, out_fmt = f"<table><thead><tr>{ths}</tr></thead><tbody>{trs}</tbody></table>", "html"
    elif fmt == "csv":
        content, out_fmt = json.dumps([dict(zip(header_list, row)) for row in row_list], ensure_ascii=False), "csv"
    else:
        return f"不支持的格式: {fmt}。支持: markdown, html, csv"

    return generate_document.invoke({"title": title, "content": content, "format": out_fmt, "filename": stem})
