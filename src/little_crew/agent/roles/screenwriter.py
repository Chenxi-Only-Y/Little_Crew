"""剧组职位声明与执行入口。"""

from little_crew.agent.crew_spec import AgentSpec, Department, ExecutionKind, Stage
from .script_llm import ScreenwriterLlm
from .script_rules import ScreenwriterRules


SPEC = AgentSpec(
    agent_id="screenwriter",
    crew_title="编剧",
    crew_title_en="Screenwriter",
    department=Department.SCREENPLAY,
    stage=Stage.SCRIPT,
    execution=ExecutionKind.TEXT_LLM,
    capabilities=("script.draft", "script.revise"),
    produces=("script.draft", "script.final"),
    requires=("source.novel",),
    consumes=("script.critique", "style.guard"),
    task_profile="script.long_context",
    prompt_template="crew.screenwriter.v1",
    max_reasoning_steps=4,
    mandatory=True,
    real_world_duty="创作与修订剧本；根据剧评意见返工",
    notes=("**同时声明 draft 与 revise 两个能力** —— 因为它既要出初稿，"
           "也要按审查意见改稿。这两件事的提示词模板不同。"),
)

IMPLEMENTATIONS = {"default": ScreenwriterRules, "llm": ScreenwriterLlm}
