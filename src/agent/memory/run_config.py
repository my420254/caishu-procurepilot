"""从正在运行的 LangGraph 上下文中安全读取配置（不直接读取无 config 属性的 Runtime 对象）。"""
def current_thread_id(runtime=None) -> str:
    """获取当前会话线程 ID；若脱离完整图上下文运行则优雅兼容回退至 runtime.config。"""
    from langgraph.config import get_config

    try:
        config = get_config()
    except RuntimeError:
        # 兼容脱离 LangGraph 直接单测中间件或旧版调用方的兜底读取。
        config = getattr(runtime, "config", {})
    value = config.get("configurable", {}).get("thread_id") if isinstance(config, dict) else None
    return str(value) if value is not None else ""
