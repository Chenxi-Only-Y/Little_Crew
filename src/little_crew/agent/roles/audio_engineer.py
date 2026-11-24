"""**音频师**：对白配音（`shot.voice`）+ 配乐（`shot.music`）。

2026-11-23 合并：原「对白剪辑」（`dialogue_editor`）与「作曲」（`composer`）
合成一个职位 —— 同部门（录音组）、同阶段（渲染）、同执行方式（音频生成），
产物都直接进合成，分开只是让名册和画布多一个节点。

## 为什么一个职位、两个产物

| 能力 | 产物 | 引擎 |
|---|---|---|
| `shot.voice` | `shot.voice`（含内部对白计划） | TTS（本地 Breeze / 云） |
| `shot.music` | `shot.music` | 音乐/配乐通道 |

两者的**输入不同**（终稿剧本 vs 镜头表），所以仍分开调用；
`workflow_contracts.json` 用 `variants` 声明各自的必需输入，
画布上按「一个职业一个产物」出两个节点：「音频师 · 配音」「音频师 · 配乐」。
"""
from __future__ import annotations

from typing import Any

from little_crew.agent.crew_spec import AgentSpec, Department, ExecutionKind, Stage
from little_crew.agent.protocol import CallResult

from .audio_music import ComposerAgent
from .audio_voice import DialogueEditorAgent

__all__ = ["SPEC", "AudioEngineerAgent", "IMPLEMENTATIONS"]

SPEC = AgentSpec(
    agent_id="audio_engineer",
    crew_title="音频师",
    crew_title_en="Audio Engineer",
    department=Department.SOUND,
    stage=Stage.RENDER,
    execution=ExecutionKind.AUDIO_GEN,
    capabilities=("shot.voice", "shot.music"),
    produces=("shot.voice", "shot.music"),
    requires=("script.final",),
    consumes=("shot.list",),
    task_profile="audio.rules",
    real_world_duty="整理台词与配音时间，并按剧情情绪与镜头节奏配乐。",
    notes=("合并自 对白剪辑 + 作曲；对白计划是配音的内部中间产物，不作为画布产物。"
           "画布按「一个职业一个产物」出两个节点；"
           "配音与配乐走不同引擎，失败语义各自独立。"),
)


class AudioEngineerAgent:
    """按 `capability` 分派到配音或配乐子实现。"""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        # **懒构造**：配音与配乐的构造参数不同（配乐收 resolve_music/ffmpeg），
        # 提前 new 出来会把配乐的参数喂给配音实现。
        self._args = args
        self._kwargs = kwargs

    def __call__(self, *, envelope: Any, runtime: Any = None) -> CallResult:
        impl = ComposerAgent if envelope.capability == "shot.music" else DialogueEditorAgent
        return impl(*self._args, **self._kwargs)(envelope=envelope, runtime=runtime)


IMPLEMENTATIONS = {"rules": AudioEngineerAgent}
