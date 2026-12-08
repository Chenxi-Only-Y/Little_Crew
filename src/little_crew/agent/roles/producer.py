"""**制片主任**：单集拍摄方案（`episode.plan`）+ 拍摄排期（`production.schedule`）。

2026-11-23 合并：原「制片主任」（`director`）与「制片主任」（`line_producer`）两个职位
合成一个 —— 它们在同一条链上前后紧挨着，都是"看剧本/镜头表 → 给出一份结构化计划"，
分开只是多一次模型调用和一处同步点。

## 为什么一个职位、两个产物

| 能力 | 什么时候用 | 产物 |
|---|---|---|
| `episode.direct` | 剧本定稿后，排期之前 | `episode.plan`（基调/节奏/每场镜头预算） |
| `production.schedule` | 镜头表产出后 | `production.schedule`（顺序/耗时/费用） |

两者**输入不同**（终稿 vs 镜头表），所以不能合成一次调用；
`workflow_contracts.json` 里用 `variants` 分别声明各自的必需输入，
画布上一个职业出两个节点（一个节点只出一个产物）。

## 边界

不改剧本、不出分镜、不排具体机位 —— 那是编剧/分镜师/摄影的事。
"""
from __future__ import annotations

from typing import Any

from little_crew.agent.crew_spec import AgentSpec, Department, ExecutionKind, Stage
from little_crew.agent.protocol import CallResult

from .producer_plan import DirectorLlm, normalize_plan
from .producer_schedule import LineProducerLlm, normalize_schedule

__all__ = [
    "SPEC", "ProducerLlm", "IMPLEMENTATIONS",
    "normalize_plan", "normalize_schedule",
]

SPEC = AgentSpec(
    agent_id="producer",
    crew_title="制片主任",
    crew_title_en="Production Manager",
    department=Department.PRODUCTION,
    stage=Stage.SCRIPT,
    execution=ExecutionKind.TEXT_LLM,
    capabilities=("episode.direct", "production.schedule"),
    produces=("episode.plan", "production.schedule"),
    # 拍摄方案要终稿剧本；排期要镜头表（那条依赖由契约的 variants 声明，
    # 这里用 consumes 表达"弱依赖"，避免名册依赖图把两个阶段串成一条）。
    requires=("script.final",),
    # L1 决策职位"读全链"：这串能力标签同时承担"这些产物已被消费"的声明，
    # 少了它名册会报一批"孤儿产出"（原 director 就是这么声明的）。
    consumes=("script.draft", "script.revise", "script.planning", "character.design",
              "scene.design", "prop.design", "continuity.check", "shot.list", "shot.first_frame",
              "production.schedule", "shot.video", "shot.voice", "shot.music",
              "review.board", "compliance.check", "lighting.plan"),
    task_profile="script.structured",
    prompt_template="crew.producer.v1",
    max_reasoning_steps=4,
    mandatory=False,
    #: **唯一的 L1 决策职位**（原导演组的那一层）。部门已并入制片组。
    decision=True,
    real_world_duty="定本集拍摄方案（基调/节奏/每场镜头预算）与拍摄排期、耗时与费用。",
    notes=("合并自 制片主任 + 制片主任。画布上仍按「一个职业一个产物」出两个节点："
           "「制片主任 · 拍摄方案」与「制片主任 · 排期」。"),
)


class ProducerLlm:
    """按 `capability` 分派到"拍摄方案"或"排期"两个子实现。

    两段代码原本各是一个职位（`producer_plan` / `producer_schedule`），
    合并后仍各自独立成模块 —— 职责没混，只是名册里合成一个人。
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        # **懒构造**：两个子实现的构造参数不同（拍摄方案收 total_shots，
        # 排期收 seconds_per_shot 等），提前 new 出来会把一方的参数喂给另一方。
        self._args = args
        self._kwargs = kwargs

    def __call__(self, *, envelope: Any, runtime: Any = None) -> CallResult:
        impl = (LineProducerLlm if envelope.capability == "production.schedule"
                else DirectorLlm)
        return impl(*self._args, **self._kwargs)(envelope=envelope, runtime=runtime)


IMPLEMENTATIONS = {"llm": ProducerLlm}
