---
name: skill-management
description: 技能管理操作手册 - 安装外部技能、离线校验技能包结构与查看用户已持久化技能
scope: main
version: 1.0.0
---

# 技能管理操作手册

## 概述
本技能定义了采枢（CaiShu）技能库的标准管理流程。由于 Docker 沙箱运行在 `network_mode=none` 物理断网隔离环境中，**所有外网下载动作必须通过宿主机受控工具完成，沙箱脚本仅负责离线校验**。

## 标准操作流程

### 1. 从外部 URL 安全安装技能
直接调用宿主机受控工具 `install_skill(url, skill_name)`：
1. 工具自动执行公网 SSRF 校验（拦截内网/回环地址）并下载归档包；
2. 推送至沙箱 `/tmp/_skill_install_*` 进行 `SKILL.md` YAML frontmatter 校验与 Python 危险调用静态扫描；
3. 验证通过后持久化到用户隔离 Store 命名空间 `("persisted-skills", user_id)`（在对话文件系统挂载路径为 `/persisted-skills/{skill_name}/`）。

### 2. 查看当前用户已安装技能
调用 `list_user_skills()` 列出当前用户在 Store 中的持久化技能，或调用 `list_skills()` 浏览含内置与用户技能在内的完整目录。

### 3. 沙箱内离线校验本地技能目录或归档包
在断网沙箱内使用 `download_skill.py` 执行结构校验（零网络依赖）：
```bash
python /skills/main/skill-management/download_skill.py --validate-dir /workspace/my-skill
python /skills/main/skill-management/download_skill.py --archive /workspace/my-skill.zip --target /workspace/unpacked
```
校验项包括：
- `SKILL.md` 存在且以 `---` YAML frontmatter 开头；
- `frontmatter` 必须包含 `name`、`description` 字段（自定义技能建议补充 `scope`、`version`）。
