---
name: web-content-fetcher
description: HTML转Markdown技能 - 配合宿主机 web_fetch，在断网沙箱内将 HTML 清洗为结构化 Markdown
when_to_use: 当需要把复杂 HTML 页面（含表格、标题、代码块）离线清洗为可读 Markdown 文档时使用；直接抓公网文本优先使用宿主机 web_fetch 工具。
scope: procurement
version: 1.0.0
---

# HTML转Markdown技能

## 概述
结合宿主机受控抓取与断网沙箱离线解析的两阶段流程：
1. 如需获取公网页面纯文本，优先调用宿主机 `@tool web_fetch(url)`（内置 SSRF 防护）；
2. 如需将保存至沙箱的原始 HTML 文档清洗为保留标题层级与 Markdown 表格的结构化文档，在沙箱执行 `fetcher.py`（仅依赖容器预装的 `beautifulsoup4` 与标准库，零外网请求）。

## 使用方式
```bash
python /skills/procurement/web-content-fetcher/fetcher.py --input /workspace/raw.html --output /workspace/output/content.md
```

## 参数说明
| 参数 | 必填 | 说明 |
|------|------|------|
| `--input` | 是 | 沙箱内待清洗的 HTML 文件路径 |
| `--output` | 否 | 输出 Markdown 路径，默认 `/workspace/output/content.md` |
| `--max-length` | 否 | 最大字符数，默认 8000 |
