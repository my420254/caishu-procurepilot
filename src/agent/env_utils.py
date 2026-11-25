"""
环境变量加载工具模块。

模块职责：
- 在服务启动或模块首次被导入时，自动从项目根目录的 `.env` 文件加载环境变量到 `os.environ`；
- 提供字符串与整数类型的环境变量读取封装。
"""
import os
from pathlib import Path
from dotenv import load_dotenv


def load_env():
    """加载项目根目录的 `.env` 配置文件到进程环境变量（存在时覆盖同名已有变量）。"""
    # 项目根目录：当前文件位于 src/agent/env_utils.py，向上三级即仓库根目录
    project_root = Path(__file__).parent.parent.parent
    env_file = project_root / ".env"
    if env_file.exists():
        load_dotenv(env_file, override=True)
    else:
        print(f"⚠️ .env file not found at {env_file}")


def get_env(key: str, default: str = None) -> str:
    """读取字符串环境变量，未设置时返回 `default`。"""
    return os.getenv(key, default)


def get_env_int(key: str, default: int = 0) -> int:
    """读取整数类型环境变量，未设置时返回 `default`。"""
    return int(os.getenv(key, str(default)))


# 模块首次导入时即完成 .env 注入，确保后续 config.py 等配置读取到最新环境参数
load_env()
