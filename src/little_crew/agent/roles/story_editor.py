"""剧组职位声明与执行入口。"""

from functools import partial

from little_crew.agent.crew_spec import AgentSpec, Department, ExecutionKind, Stage

from .critic import CriticLlm
from .script_rules import StoryEditorRules


SPEC = AgentSpec(
    agent_id="story_editor",
    crew_title="文学策划",
    crew_title_en="Story Editor",
    department=Department.SCREENPLAY,
    stage=Stage.GATE,
    execution=ExecutionKind.TEXT_LLM,
    capabilities=("style.guard",),
    produces=("style.guard",),
    requires=("script.draft",),
    task_profile="script.structured",
    prompt_template="crew.story_editor.v1",
    max_reasoning_steps=3,
    real_world_duty="把关基调一致性、语言风格、命名规范",
    notes="与剧本顾问并行；两者意见由导演合并。",
)

IMPLEMENTATIONS = {"default": StoryEditorRules, "llm": partial(CriticLlm, "story_editor")}
