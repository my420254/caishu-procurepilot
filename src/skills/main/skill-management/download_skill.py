"""
离线技能结构校验与本地归档解压工具（适配 network_mode=none 断网沙箱，仅使用 Python 标准库）。
外网 URL 安装请使用宿主机受控工具 install_skill(url, skill_name)。

用法:
  python download_skill.py --validate-dir <skill_dir>
  python download_skill.py --archive <local_zip_path> --target <target_dir>
"""
import argparse
import os
import sys
import zipfile


def validate_skill_dir(skill_dir: str) -> str:
    """离线校验技能目录中的 SKILL.md 与 YAML frontmatter 完整性。"""
    if not os.path.isdir(skill_dir):
        raise FileNotFoundError(f"技能目录不存在: {skill_dir}")

    skill_md_path = None
    for root, _, files in os.walk(skill_dir):
        if "SKILL.md" in files:
            skill_md_path = os.path.join(root, "SKILL.md")
            break

    if not skill_md_path:
        raise ValueError("技能包中未找到 SKILL.md 文件")

    with open(skill_md_path, "r", encoding="utf-8") as f:
        content = f.read()

    if not content.startswith("---"):
        raise ValueError("SKILL.md 缺少 YAML frontmatter")

    parts = content.split("---", 2)
    if len(parts) < 3:
        raise ValueError("SKILL.md YAML frontmatter 未正确闭合")

    frontmatter = parts[1]
    for field in ("name", "description"):
        if f"{field}:" not in frontmatter:
            raise ValueError(f"frontmatter 缺少必填字段: {field}")

    return os.path.dirname(skill_md_path)


def extract_and_validate_archive(archive_path: str, target_dir: str) -> str:
    """安全解压本地 ZIP 技能包（防 Zip Slip 路径穿越）并校验结构。"""
    if not os.path.isfile(archive_path):
        raise FileNotFoundError(f"归档文件不存在: {archive_path}")

    os.makedirs(target_dir, exist_ok=True)
    base_real = os.path.realpath(target_dir)
    with zipfile.ZipFile(archive_path, "r") as zf:
        for member in zf.infolist():
            member_real = os.path.realpath(os.path.join(base_real, member.filename))
            if not (member_real == base_real or member_real.startswith(base_real + os.sep)):
                raise ValueError(f"检测到非法路径穿越条目: {member.filename}")
        zf.extractall(base_real)

    return validate_skill_dir(base_real)


def main():
    parser = argparse.ArgumentParser(description="离线校验或解压本地技能包")
    parser.add_argument("--validate-dir", help="待校验的本地技能目录路径")
    parser.add_argument("--archive", help="本地 ZIP 归档路径")
    parser.add_argument("--target", default="/workspace/unpacked_skill", help="本地解压目标目录")
    parser.add_argument("--url", help="已废弃：断网沙箱禁止联网，请改用宿主机 install_skill 工具")
    args = parser.parse_args()

    try:
        if args.url:
            raise RuntimeError("沙箱运行在 network_mode=none 断网模式，禁止联网下载；请改用宿主机受控工具 install_skill(url)。")
        if args.validate_dir:
            verified = validate_skill_dir(args.validate_dir)
            print(f"✓ 技能校验通过: {verified}")
        elif args.archive:
            verified = extract_and_validate_archive(args.archive, args.target)
            print(f"✓ 技能解压并校验通过: {verified}")
        else:
            parser.print_help(sys.stderr)
            sys.exit(2)
    except Exception as e:
        print(f"✗ 校验失败: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
