"""兼容导入路径。当前位置为 `little_crew.agent.roles.character_designer`。"""
from little_crew.agent.roles.character_designer import *  # noqa: F403
from little_crew.agent.roles import character_designer as _implementation


def __getattr__(name):
    return getattr(_implementation, name)
