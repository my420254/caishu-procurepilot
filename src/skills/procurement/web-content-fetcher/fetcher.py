"""
离线 HTML 转 Markdown 脚本（在 network_mode=none 断网沙箱内运行，仅依赖预装 beautifulsoup4 与标准库）。
用法: python fetcher.py --input /workspace/raw.html [--output /workspace/output/content.md] [--max-length 8000]
"""
import argparse
import os
import re
import sys

from bs4 import BeautifulSoup, Tag


def _table_to_markdown(table: Tag) -> str:
    rows: list[list[str]] = []
    for tr in table.find_all("tr"):
        cells = [re.sub(r"\s+", " ", td.get_text(" ", strip=True)) for td in tr.find_all(["th", "td"])]
        if cells:
            rows.append(cells)
    if not rows:
        return ""
    col_cnt = max(len(r) for r in rows)
    norm_rows = [r + [""] * (col_cnt - len(r)) for r in rows]
    lines = [
        "| " + " | ".join(norm_rows[0]) + " |",
        "| " + " | ".join(["---"] * col_cnt) + " |",
    ]
    for row in norm_rows[1:]:
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def html_to_markdown(html: str, max_length: int = 8000) -> str:
    """将 HTML 清洗并转换为保留标题与 GFM 表格的 Markdown。"""
    soup = BeautifulSoup(html, "html.parser")

    for tag in soup.find_all(["script", "style", "noscript", "nav", "footer", "aside", "iframe"]):
        tag.decompose()

    for tag in soup.find_all(class_=lambda c: c and any(kw in str(c).lower() for kw in ("ad", "banner", "sponsor", "popup"))):
        tag.decompose()

    root = soup.find("main") or soup.find("article") or soup.find("body") or soup
    blocks: list[str] = []

    for elem in root.find_all(["h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "pre", "table"], recursive=True):
        # Skip elements nested inside a table (already serialized by table handler)
        if elem.name != "table" and elem.find_parent("table") is not None:
            continue
        if elem.name in ("h1", "h2", "h3", "h4", "h5", "h6"):
            level = int(elem.name[1])
            text = re.sub(r"\s+", " ", elem.get_text(" ", strip=True))
            if text:
                blocks.append(f"{'#' * level} {text}")
        elif elem.name == "table":
            md_tbl = _table_to_markdown(elem)
            if md_tbl:
                blocks.append(md_tbl)
        elif elem.name == "li":
            text = re.sub(r"\s+", " ", elem.get_text(" ", strip=True))
            if text:
                blocks.append(f"- {text}")
        elif elem.name == "pre":
            code = elem.get_text("\n", strip=True)
            if code:
                blocks.append(f"```\n{code}\n```")
        else:
            text = re.sub(r"\s+", " ", elem.get_text(" ", strip=True))
            if text:
                blocks.append(text)

    result = "\n\n".join(blocks).strip()
    if not result:
        result = re.sub(r"\s+", " ", root.get_text(" ", strip=True)).strip()

    if len(result) > max_length:
        result = result[:max_length] + "\n\n... (内容已截断)"
    return result


def main():
    parser = argparse.ArgumentParser(description="离线 HTML 转 Markdown 工具")
    parser.add_argument("--input", required=True, help="沙箱内 HTML 文件路径")
    parser.add_argument("--output", default="/workspace/output/content.md", help="输出 Markdown 路径")
    parser.add_argument("--max-length", type=int, default=8000, help="最大字符数")
    args = parser.parse_args()

    try:
        with open(args.input, "r", encoding="utf-8") as f:
            raw_html = f.read()
        content = html_to_markdown(raw_html, args.max_length)
        out_dir = os.path.dirname(args.output)
        if out_dir:
            os.makedirs(out_dir, exist_ok=True)
        with open(args.output, "w", encoding="utf-8") as f:
            f.write(content)
        print(f"✓ 转换成功: {args.output} ({len(content)} 字符)")
    except Exception as e:
        print(f"✗ 转换失败: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
