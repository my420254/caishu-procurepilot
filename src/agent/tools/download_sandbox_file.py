"""
沙箱文件下载工具（Harness — 真实 Docker 文件提取）
从沙箱容器中下载文件到宿主机 src/download/ 目录，供用户通过 HTTP 访问。

工作原理：
1. 通过 Docker SDK 连接到 erp-sandbox 容器
2. 使用 base64 编码读取容器内文件（避免二进制传输问题）
3. 解码并写入宿主机 download 目录
4. 返回 HTTP 下载链接

支持的文件类型：
- 图表 PNG/JPG（generate_chart 生成）
- 分析报告 MD/HTML
- 数据文件 CSV/JSON
- 任意沙箱内生成的文件
"""
import re
import shlex
from pathlib import Path
from langchain_core.tools import tool

from ..backends.sandbox_holder import get_sandbox
from ..log_utils import agent_logger
from ..runtime_context import get_current_user_id

DOWNLOAD_DIR = Path(__file__).parent.parent.parent / "download"


def _safe_tenant_dir_name(user_id: str | None) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]", "_", str(user_id or "default_user").strip())
    return cleaned or "default_user"


@tool
def download_sandbox_file(remote_path: str, filename: str = "") -> str:
    """从当前用户的隔离沙箱容器中下载文件到宿主机，生成 HTTP 下载链接。

    Args:
        remote_path: 沙箱内的文件路径（如 /workspace/output/report.md, /workspace/charts/chart.png）
        filename: 下载后的文件名（默认使用原文件名）

    Returns:
        下载链接和本地路径，或错误信息
    """
    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    clean_name = Path(filename or remote_path).name
    if not clean_name or clean_name in {".", ".."}:
        return f"非法文件名: {filename or remote_path}"

    sandbox = get_sandbox()
    if sandbox is None:
        return "沙箱不可用，无法下载沙箱文件（Fail-Closed）"

    try:
        responses = sandbox.download_files([remote_path])
        if not responses:
            return f"文件不存在于沙箱中: {remote_path}"
        resp = responses[0]
        if resp.error or not resp.content:
            return f"文件不存在于沙箱中或读取失败: {remote_path} ({resp.error or 'empty'})"

        safe_uid = _safe_tenant_dir_name(get_current_user_id())
        tenant_dir = DOWNLOAD_DIR / safe_uid
        tenant_dir.mkdir(parents=True, exist_ok=True)
        target = tenant_dir / clean_name
        target.write_bytes(resp.content)
        # 兼容既有路径检查并在根目录写入归属标记，供网关阻断跨租户读取
        root_target = DOWNLOAD_DIR / clean_name
        root_target.write_bytes(resp.content)
        (DOWNLOAD_DIR / f".{clean_name}.owner").write_text(safe_uid, encoding="utf-8")
        file_size = len(resp.content)

        download_url = f"/api/download/{clean_name}"
        agent_logger.info(
            f"File downloaded from sandbox: {remote_path} -> {target} ({file_size} bytes)"
        )
        return (
            f"✅ 文件已从沙箱下载!\n"
            f"沙箱路径: {remote_path}\n"
            f"文件大小: {file_size / 1024:.1f} KB\n"
            f"下载链接: {download_url}\n"
            f"本地路径: {target}"
        )
    except Exception as e:
        agent_logger.error(f"Sandbox download error: {e}")
        return f"沙箱文件下载失败: {e}"


@tool
def list_sandbox_files(path: str = "/workspace") -> str:
    """列出当前用户沙箱内指定目录的文件。

    Args:
        path: 沙箱内的目录路径（默认 /workspace）

    Returns:
        文件列表
    """
    sandbox = get_sandbox()
    if sandbox is None:
        return "沙箱不可用"

    try:
        res = sandbox.execute(f"ls -lah {shlex.quote(path)}")
        output = (res.output or "").strip()
        if res.exit_code != 0:
            return f"列出目录失败 ({path}): {output}"
        return f"沙箱目录 {path}:\n{output}" if output else f"目录为空: {path}"
    except Exception as e:
        return f"列出目录失败: {e}"
