"""兼容导入路径。当前位置为 `little_crew.agent.roles.script_llm`。"""
from little_crew.agent.roles.script_llm import *  # noqa: F403
from little_crew.agent.roles import script_llm as _implementation


def __getattr__(name):
    return getattr(_implementation, name)
