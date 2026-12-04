---
name: report-generator
description: 高管采购简报与结构化表格文件导出规程，支持租户隔离下载交付。
when_to_use: 仅当用户明确要求生成、导出或下载报告文档（Markdown/HTML）或表格文件（CSV）时调用。
required_tools:
  - generate_document
  - download_sandbox_file
---

# 采购简报与文件导出规程

## 1. 触发边界
- 仅在用户明确要求「生成报告/导出表格/下载文件」时调用 `generate_document` 或 `generate_table_report`；普通问答直接输出 Markdown 文本即可。

## 2. 结构化高管简报模板
1. **结论先行（TL;DR）**：2～3 句话交代核心数字、异常项与结论边界。
2. **关键指标与明细表**：全量数据保留两位小数，标注统计口径与证据来源（`[ERP铁证]` / `[外部公开参考]`）。
3. **风险与待决事项**：客观列出缺口、停用供应商、单点依赖或待人工审批单据，不空泛凑字数。

## 3. 沙箱交付闭环
- 调用 `generate_document` / `generate_table_report` 将产物写入沙箱 `/workspace/output/`；
- 若用户需要下载或界面直接呈现文件链接，**必须紧接着调用 `download_sandbox_file(remote_path=...)`** 返回带当前租户路径校验的下载链接，禁止手编下载路径。
