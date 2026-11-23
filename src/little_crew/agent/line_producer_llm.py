"""兼容导入路径。当前位置为 `little_crew.agent.roles.line_producer`。"""
from little_crew.agent.roles.line_producer import *  # noqa: F403
from little_crew.agent.roles import line_producer as _implementation


def __getattr__(name):
    return getattr(_implementation, name)
