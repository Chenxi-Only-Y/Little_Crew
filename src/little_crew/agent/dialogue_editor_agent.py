"""兼容导入路径。当前位置为 `little_crew.agent.roles.dialogue_editor`。"""
from little_crew.agent.roles.dialogue_editor import *  # noqa: F403
from little_crew.agent.roles import dialogue_editor as _implementation


def __getattr__(name):
    return getattr(_implementation, name)
