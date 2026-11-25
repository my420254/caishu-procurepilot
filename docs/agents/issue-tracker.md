# Issue tracker：本地 Markdown

本仓库的 issues 和 specs 作为 Markdown 文件统一存放在 `/home/yang/ERP-AGENT-open-source/.scratch/` 中。

## 约定

- 每个 feature 一个目录：`/home/yang/ERP-AGENT-open-source/.scratch/<feature-slug>/`
- Spec 是 `/home/yang/ERP-AGENT-open-source/.scratch/<feature-slug>/spec.md`
- Implementation issues 每个 ticket 一个独立文件，路径为 `/home/yang/ERP-AGENT-open-source/.scratch/<feature-slug>/issues/<NN>-<slug>.md`，从 `01` 开始编号；绝不要写成一个 combined tickets file
- 状态记录为每个 issue 文件顶部附近的 `Status:` 行，默认状态词表：
  - `ready-for-agent`：`to-spec` / `to-tickets` 产出的规格与工单默认状态，可直接由 `implement` 领取
  - `claimed` / `resolved`：领取执行中 / 已完成
  - `needs-triage` / `needs-info` / `ready-for-human` / `wontfix`：预留标准状态词
- Comments 和 conversation history 追加到文件底部的 `## Comments` heading 下

## 当 skill 说 "publish to the issue tracker" 时

在 `/home/yang/ERP-AGENT-open-source/.scratch/<feature-slug>/` 下创建新文件（必要时创建目录）。

## 当 skill 说 "fetch the relevant ticket" 时

读取引用路径处的文件。用户通常会直接传入路径或 issue number。
