"""剧组职位声明与执行入口。"""

from functools import partial

from little_crew.agent.crew_spec import AgentSpec, Department, ExecutionKind, Stage

from .critic import CriticLlm
from .script_rules import ReviewBoardRules


SPEC = AgentSpec(
    agent_id="review_board",
    crew_title="审片",
    crew_title_en="Review Board",
    department=Department.REVIEW,
    stage=Stage.GATE,
    execution=ExecutionKind.TEXT_LLM,
    capabilities=("review.board",),
    produces=("review.verdict",),
    requires=("shot.image", "shot.video"),
    task_profile="review.vlm_blind",
    prompt_template="crew.review_board.v1",
    max_reasoning_steps=3,
    real_world_duty="成片审查：艺术质量与观众感受（审文本镜头表；看图由质检员承担）",
    notes=("QC-5 五维品控：完整性 25 / 一致性 40 / 品质感 25 / "
           "可执行性 / 合规性。**跨模型族盲读**，且不得由生成方自任。"),
)

IMPLEMENTATIONS = {"default": ReviewBoardRules, "llm": partial(CriticLlm, "review_board")}
