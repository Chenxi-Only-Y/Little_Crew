"""剧组职位声明与执行入口。"""

from little_crew.agent.crew_spec import AgentSpec, Department, ExecutionKind, Stage
from .script_llm import DramaturgeLlm
from .script_rules import DramaturgeRules


SPEC = AgentSpec(
    agent_id="dramaturge",
    crew_title="剧本顾问",
    crew_title_en="Dramaturge",
    department=Department.SCREENPLAY,
    stage=Stage.GATE,
    execution=ExecutionKind.TEXT_LLM,
    capabilities=("script.critique",),
    produces=("script.critique",),
    requires=("script.draft",),
    task_profile="script.structured",
    prompt_template="crew.dramaturge.v1",
    max_reasoning_steps=3,
    real_world_duty="审查剧本的戏剧结构、冲突强度、人物弧光",
    notes=("真实剧组里叫 dramaturge（戏剧顾问）。**与文学策划并行审查**，"
           "二者互不阻塞 —— 这是「并行双维审查」的实现。"),
)

IMPLEMENTATIONS = {"default": DramaturgeRules, "llm": DramaturgeLlm}
