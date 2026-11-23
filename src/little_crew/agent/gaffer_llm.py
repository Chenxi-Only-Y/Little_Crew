"""兼容导入路径。当前位置为 `little_crew.agent.roles.gaffer`。"""
from little_crew.agent.roles.gaffer import *  # noqa: F403
from little_crew.agent.roles import gaffer as _implementation


def __getattr__(name):
    return getattr(_implementation, name)
