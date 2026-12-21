"""Metadata remains readable for archived workflows even without the extension."""
from little_crew.agent.crew_spec import AgentSpec, Department, ExecutionKind, Stage
from little_crew.agent.blender_plugin import implementation

SPEC = AgentSpec(
    agent_id="previs",
    crew_title="白模预演师",
    crew_title_en="Previs Artist",
    department=Department.CAMERA,
    stage=Stage.SCRIPT,
    execution=ExecutionKind.TEXT_LLM,
    capabilities=("previs.layouts",),
    produces=("previs.layouts",),
    requires=("shot.list", "script.final"),
)

def _llm(**options):
    return implementation("agent").PrevisAgentLlm(**options)


def _reconstruct(**options):
    return implementation("agent").PrevisReconstructionAgent(**options)


IMPLEMENTATIONS = {"llm": _llm, "reconstruct": _reconstruct}
