"""
离线结构化 HTML 提取脚本（在 network_mode=none 断网沙箱内运行，仅依赖预装 beautifulsoup4 html.parser）。
用法: python scraper.py --input /workspace/page.html [--output /workspace/output/scraped.json] [--selector body]
"""
import argparse
import json
import os
import sys
from datetime import datetime

from bs4 import BeautifulSoup


def scrape_html(html_text: str, selector: str = "body", source_label: str = "") -> dict:
    """从 HTML 文本中提取标题、选择器正文、二维表格与链接列表。"""
    soup = BeautifulSoup(html_text, "html.parser")
    title = soup.title.string.strip() if soup.title and soup.title.string else ""

    target = soup.select_one(selector) or soup.find("body") or soup
    content = target.get_text(separator="\n", strip=True) if target else ""

    tables = []
    for table in soup.find_all("table"):
        rows = []
        for tr in table.find_all("tr"):
            cells = [td.get_text(strip=True) for td in tr.find_all(["td", "th"])]
            if cells:
                rows.append(cells)
        if rows:
            tables.append(rows)

    links = []
    for a in soup.find_all("a", href=True)[:50]:
        text = a.get_text(strip=True)
        if text:
            links.append({"text": text, "href": a["href"]})

    return {
        "source": source_label,
        "title": title,
        "content": content[:10000],
        "tables": tables[:10],
        "links": links,
        "scraped_at": datetime.now().isoformat(),
    }


def main():
    parser = argparse.ArgumentParser(description="离线结构化网页解析工具")
    parser.add_argument("--input", required=True, help="沙箱内 HTML 文件路径")
    parser.add_argument("--output", default="/workspace/output/scraped.json", help="输出 JSON 路径")
    parser.add_argument("--selector", default="body", help="CSS 选择器")
    args = parser.parse_args()

    try:
        with open(args.input, "r", encoding="utf-8") as f:
            html_text = f.read()
        result = scrape_html(html_text, selector=args.selector, source_label=args.input)
        out_dir = os.path.dirname(args.output)
        if out_dir:
            os.makedirs(out_dir, exist_ok=True)
        with open(args.output, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
        print(f"✓ 提取成功: {args.output} (tables={len(result['tables'])}, links={len(result['links'])})")
    except Exception as e:
        print(f"✗ 提取失败: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
