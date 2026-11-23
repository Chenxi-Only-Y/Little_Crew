"""剧本策划的职责和交付契约。"""

from typing import Any, Mapping

from little_crew.agent.crew_spec import AgentSpec, Department, ExecutionKind, Stage
from little_crew.agent.protocol import CallResult

SPEC = AgentSpec(
    agent_id="script_planner", crew_title="剧本策划", crew_title_en="Script Planner",
    department=Department.SCREENPLAY, stage=Stage.GATE, execution=ExecutionKind.TEXT_LLM,
    capabilities=("script.planning",), requires=("script.draft",), produces=("script.planning",),
    task_profile="script.structured", real_world_duty="检查剧情结构和对白文风，汇总成一份剧本策划意见。",
)

REVIEW_CAPABILITIES = {"dramaturge": "script.critique", "story_editor": "style.guard"}


def merge_feedback(*checks: Mapping[str, Any]) -> dict[str, list]:
    return {key: [item for check in checks for item in (check.get(key) or ())]
            for key in ("issues", "repairHints")}


def planning_report(structure: Mapping[str, Any], style: Mapping[str, Any]) -> dict[str, Any]:
    def section(title: str, feedback: Mapping[str, Any]) -> dict[str, Any]:
        return {"title": title, "verdict": str(feedback.get("effectiveVerdict") or feedback.get("verdict", "")).lower(),
                **merge_feedback(feedback), "score": feedback.get("score")}

    sections = [section("剧情结构", structure), section("文风", style)]
    verdicts = {check["verdict"] for check in sections}
    verdict = next((label for label in ("escalate", "reject") if label in verdicts),
                   "pass" if verdicts == {"pass"} else "revise")
    return {
        "verdict": verdict,
        "sections": sections,
        **merge_feedback(structure, style),
    }


class ScriptPlanner:
    def __call__(self, *, envelope, runtime) -> CallResult:
        checks = [envelope.payload.get(key) for key in REVIEW_CAPABILITIES.values()]
        if any(check is None for check in checks):
            return CallResult.fail("F-INPUT", "剧本策划需要剧情结构和文风两项审读结果")
        structure, style = (check.as_dict() if hasattr(check, "as_dict") else check for check in checks)
        report = planning_report(structure, style)
        report.update(envelope.payload.get("decision", {}))
        return CallResult.success({"script.planning": report})


IMPLEMENTATIONS = {"report": ScriptPlanner}
