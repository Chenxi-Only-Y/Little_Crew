"""兼容导入路径。当前位置为 `little_crew.agent.roles.previs`。"""
from little_crew.agent.roles.previs import *  # noqa: F403
from little_crew.agent.roles import previs as _implementation


def __getattr__(name):
    return getattr(_implementation, name)
