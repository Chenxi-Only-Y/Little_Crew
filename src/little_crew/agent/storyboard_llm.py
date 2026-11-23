"""兼容导入路径。当前位置为 `little_crew.agent.roles.storyboard_artist`。"""
from little_crew.agent.roles.storyboard_artist import *  # noqa: F403
from little_crew.agent.roles import storyboard_artist as _implementation


def __getattr__(name):
    return getattr(_implementation, name)
