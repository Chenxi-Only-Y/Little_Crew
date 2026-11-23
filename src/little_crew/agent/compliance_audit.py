"""兼容导入路径。当前位置为 `little_crew.agent.roles.compliance_officer`。"""
from little_crew.agent.roles.compliance_officer import *  # noqa: F403
from little_crew.agent.roles import compliance_officer as _implementation


def __getattr__(name):
    return getattr(_implementation, name)
