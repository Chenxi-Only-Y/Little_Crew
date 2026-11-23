"""兼容导入路径。当前位置为 `little_crew.agent.roles.director`。"""
from little_crew.agent.roles.director import *  # noqa: F403
from little_crew.agent.roles import director as _implementation


def __getattr__(name):
    return getattr(_implementation, name)
