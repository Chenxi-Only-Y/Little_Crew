"""兼容导入路径。当前位置为 `little_crew.agent.roles.post_production`。"""
from little_crew.agent.roles.post_production import *  # noqa: F403
from little_crew.agent.roles import post_production as _implementation


def __getattr__(name):
    return getattr(_implementation, name)
