"""兼容导入路径。当前位置为 `little_crew.agent.roles.producer_plan`。"""
from little_crew.agent.roles.producer_plan import *  # noqa: F403
from little_crew.agent.roles import producer_plan as _implementation


def __getattr__(name):
    return getattr(_implementation, name)
