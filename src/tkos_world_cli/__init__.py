"""tkos-world：tkos.world 业务世界的命令行（0.1、0.2 与 0.3 的 Agent 面），HTTP 面的薄封装。"""

from importlib.metadata import version


def user_agent(tool: str) -> str:
    """服务端凭证采样用的工具名与包版本；这是自报诊断信息。"""
    return f"{tool}/{version('tkos-memory-service')}"
