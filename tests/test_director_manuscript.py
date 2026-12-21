"""Director manuscript handoff and screenwriter scene-count contracts."""
import pytest

from little_crew.api.server import ApiServer
from little_crew.runtime import director_dialogue, node_workflow_roles
from little_crew.runtime.engine_canvas import build_engine_plan, engine_workflow
from little_crew.runtime.workflow_engines.text import _screenwriter
from little_crew.runtime.node_workflow_roles import RoleRun
from little_crew.agent.messages import ScriptDraft
from little_crew.agent.orchestrator import CrewOrchestrator


def request():
    return {"episodeId": "E01", "script": "[场1] 车站\n@小雨 带着一只旧箱子走进车站。",
            "shotMode": "storyboard", "scriptMode": "revise", "productionSeconds": 60,
            "productionSceneTarget": 3, "products": ["script.final", "script.draft", "script.planning", "shot.list"]}


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path / "out"))
    monkeypatch.setattr(director_dialogue, "select_client", lambda *args: pytest.fail("unexpected model"))
    return ApiServer()


def direct(api, req):
    status, session = api.route("POST", "/v1/director/session", {
        "projectId": "p1", "episodeId": "E01", "context": {"request": req, "edits": {}, "boardId": "b"}})
    assert status == 201, session
    path = "/v1/director/" + session["id"]
    body = dict(expectedPlanVersion=session["planVersion"], workflowVersion=2, preferModel=True,
                message="直接作为终稿", idempotencyKey="direct_test")
    status, result = api.route("POST", path + "/message", body)
    assert status == 200, result
    return path, result


def test_direct_preserves_manuscript_and_downstream(api):
    req = request()
    path, card = direct(api, req)
    assert all(n["id"] != "script.final:E01" for n in card.get("needsRerun", []))
    assert card["op"] == "plan" and card["risk"] == "confirm" and not card["autoApply"]
    status, change = api.route("POST", path + "/confirm", {
        "actionId": card["id"], "decision": "approve", "idempotencyKey": card["id"],
        "expectedPlanVersion": card["expectedPlanVersion"],
        "selectedNodeIds": [node["id"] for node in card["affected"]]})
    assert status == 200
    after = change["request"]
    assert after["script"] == req["script"] and after["scriptMode"] == "direct"
    nodes = build_engine_plan(after)["nodes"]
    assert {n["artifact"] for n in nodes} == {"script.final", "shot.list"}
    assert "旧箱子" in nodes[0]["source"] and not api.runs.all()


def test_no_brief_as_final(api):
    _, card = direct(api, {**request(), "script": "短片制作简报\n主题：故事\n请编剧创作可拍摄的剧本。"})
    assert card["kind"] == "clarification" and "原文" in card["reply"]


@pytest.mark.parametrize("instruction,scenes,expected", [
    ("剧本可删减不用太多，压缩到一场戏", 1, 1),
    ("第 1 场用近景，安排 8 镜", 3, 3),
    ("压缩到1场", 8, 1),
])
def test_revision_uses_draft_and_actual_count(instruction, scenes, expected, monkeypatch):
    req = request()
    _, workflow = engine_workflow({"plan": req, "confirmedHash": build_engine_plan(req)["hash"],
        "edits": {"script.final:E01": {"model": "deepseek-flash", "sourceText": instruction}}},
        validate_dispatch=False)
    node = next(n for n in workflow["nodes"] if n["output"] == "script.final")
    assert node["sceneTarget"] == 3
    calls = []

    class Client:
        call_log = []
        def chat_json(self, prompt, **kwargs):
            calls.append(prompt)
            return {"title": "车站", "scenes": [{"heading": "站台", "text": "等车"} for _ in range(scenes)]}

    def client(role, settings):
        if expected == 1:
            assert "目标为 3 场" not in settings["prompt"]
        return Client()

    monkeypatch.setattr(node_workflow_roles, "workflow_role_client", client)
    draft = ScriptDraft(frm="screenwriter", to="dramaturge", stage="script", episode_id="E01",
                        title="车站", scenes=({"heading": "车站", "text": "旧箱子留在车站"},))
    run = RoleRun(CrewOrchestrator(), node, {"script.draft": draft, "source.novel": instruction}, None, None, None)
    if scenes != expected:
        with pytest.raises(ValueError, match="场次数不符"):
            _screenwriter(run)
    else:
        assert len(_screenwriter(run).scenes) == expected
    assert "旧箱子" in calls[0] and instruction in calls[0] and f"严格写成 {expected} 场" in calls[0]
