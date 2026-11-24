"""兼容导入路径。当前位置为 `little_crew.agent.roles.audio_voice`。"""
from little_crew.agent.roles.audio_voice import *  # noqa: F403
from little_crew.agent.roles import audio_voice as _implementation


def __getattr__(name):
    return getattr(_implementation, name)
