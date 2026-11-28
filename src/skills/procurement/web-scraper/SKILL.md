---
name: web-scraper
description: 结构化HTML/表格提取技能 - 在断网沙箱内将 HTML 清洗提取为结构化 JSON（标题、选择器正文、二维表格、链接）
when_to_use: 当需要从已获取的 HTML 报价页面中提取结构化表格与链接 JSON 时使用；公网检索与页面拉取请先调用宿主机 web_search / web_fetch 工具。
scope: procurement
version: 1.0.0
---

# 结构化网页解析技能

## 概述
在断网沙箱环境中解析已落盘的 HTML 页面，提取页面标题、CSS 选择器文本、所有二维表格（`tables`）与超链接列表，输出标准 JSON 供后续 `pandas` 比价计算。

## 使用方式
```bash
python /skills/procurement/web-scraper/scraper.py --input /workspace/page.html --output /workspace/output/scraped.json
```

## 参数说明
| 参数 | 必填 | 说明 |
|------|------|------|
| `--input` | 是 | 沙箱内待解析 HTML 文件路径 |
| `--output` | 否 | 输出 JSON 路径，默认 `/workspace/output/scraped.json` |
| `--selector` | 否 | CSS 选择器，默认 `body` |

## 依赖
- 仅使用沙箱预装 `beautifulsoup4`（`html.parser`）与 Python 标准库，零外网访问、零运行时安装。
