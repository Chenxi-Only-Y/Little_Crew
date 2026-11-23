"""兼容导入路径。当前位置为 `little_crew.agent.roles.cover_designer`。"""
from little_crew.agent.roles.cover_designer import *  # noqa: F403
from little_crew.agent.roles import cover_designer as _implementation


def __getattr__(name):
    return getattr(_implementation, name)
