"""
日志工具模块。

模块职责：
- 提供统一的结构化 JSON 日志格式器（`JSONFormatter`），输出时间戳、级别、模块名、消息及异常栈；
- 按业务域预定义专用 logger（`agent` / `mcp` / `sandbox` / `web` / `middleware`），便于检索与隔离排障。
"""
import json
import logging
import sys
from datetime import datetime


class JSONFormatter(logging.Formatter):
    """将标准 `LogRecord` 序列化为单行 JSON 字符串的日志格式器。"""

    def format(self, record):
        """组装 JSON 日志条目；当存在 `exc_info` 时附带格式化后的异常堆栈。"""
        log_entry = {
            "timestamp": datetime.now().isoformat(),
            "level": record.levelname,
            "module": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            log_entry["exception"] = self.formatException(record.exc_info)
        return json.dumps(log_entry, ensure_ascii=False, default=str)


def get_logger(name: str) -> logging.Logger:
    """获取或初始化指定名称的模块级 logger（绑定标准输出与 JSON 格式器，幂等防重复挂载 handler）。"""
    logger = logging.getLogger(name)
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(JSONFormatter())
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
    return logger


# 预定义各子系统专用 logger
agent_logger = get_logger("agent")
mcp_logger = get_logger("mcp")
sandbox_logger = get_logger("sandbox")
web_logger = get_logger("web")
middleware_logger = get_logger("middleware")
