"""兼容导入路径。当前位置为 `little_crew.agent.roles.producer_schedule`。"""
from little_crew.agent.roles.producer_schedule import *  # noqa: F403
from little_crew.agent.roles import producer_schedule as _implementation


def __getattr__(name):
    return getattr(_implementation, name)
