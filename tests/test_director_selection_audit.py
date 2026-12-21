"""Isolated director confirmation tests. No providers, media generation or real projects."""
from copy import deepcopy

import pytest

from little_crew.api.server import ApiServer
from little_crew.runtime import director_batch
from little_crew.runtime.engine_canvas import build_engine_plan


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    for key, folder in (("CONFIG_DIR", "config"), ("RUNS_DIR", "runs"), ("OUT_ROOT", "out")):
        monkeypatch.setenv("LITTLE_CREW_" + key, str(tmp_path / folder))
    monkeypatch.setenv("LC_SECRETS_FILE", str(tmp_path / "secrets.env"))
    api = ApiServer()
    yield api
    assert not api.runs.all()


def canvas(artifact="script.draft"):
    additions = [
        {"id": name, "artifact": artifact, "position": {"x": index * 400, "y": 0},
         **({"shotNumber": index + 1} if artifact == "shot.image" else {})}
        for index, name in enumerate("abc")
    ]
    return {
        "request": {"episodeId": "E01", "manual": True, "additions": additions},
        "editingBackend": "none", "boardId": "audit-board",
        "edits": {artifact + ":manual-c": {"prompt": "不属于本次改动"}},
    }


def stage(api, context, operations):
    before = deepcopy(context)
    code, session = api.route("POST", "/v1/director/session", {
        "mode": "propose", "context": context, "episodeId": "E01", "projectId": "audit-board",
    })
    assert code in (200, 201), session
    card = director_batch.propose_batch_changes(api.director, context, operations)
    sessions = api.director_sessions
    with sessions.journal.connect(write=True) as db:
        card = sessions._save_card(db, sessions._session(db, session["id"]), context, card,
                                   workflow_automation="suggest")
    assert context == before
    assert not card["autoRun"]

    def confirm(selected=None):
        return api.route("POST", f"/v1/director/{session['id']}/confirm", {
            "actionId": card["id"], "decision": "approve", "expectedPlanVersion": session["planVersion"],
            "idempotencyKey": card["id"], **({"selectedNodeIds": selected} if selected is not None else {}),
        })

    return card, confirm


@pytest.mark.parametrize("artifact", ["script.draft", "shot.image"])
@pytest.mark.parametrize("legacy", [False, True])
def test_batch_edit_does_not_remove_unrelated_same_type_nodes(sandbox, artifact, legacy):
    context = canvas(artifact)
    original = [node["id"] for node in build_engine_plan(context["request"])["nodes"]]
    operations = [{"op": "edit", "nodeIds": original[:2], "patch": {"prompt": "仅修改前两个"}}]
    card, confirm = stage(sandbox, context, operations)
    assert card["op"] == "batch" and card["previewNodes"] == []
    selection = [item["id"] for item in card["affected"] if item.get("defaultSelected")]
    assert selection == original[:2]
    code, change = confirm(selection if legacy else None)
    assert code == 200, change
    assert [node["id"] for node in build_engine_plan(change["request"])["nodes"]] == original
    assert change["edits"][original[2]] == context["edits"][original[2]]
    assert all(change["edits"][node]["prompt"] == "仅修改前两个" for node in original[:2])


def test_unsupported_partial_edit_cannot_drop_nodes_or_apply_omitted_edits(sandbox):
    context = canvas()
    original = [node["id"] for node in build_engine_plan(context["request"])["nodes"]]
    _, confirm = stage(sandbox, context, [
        {"op": "edit", "nodeIds": original[:2], "patch": {"prompt": "新提示词"}},
    ])
    code, change = confirm(original[:1])
    if code == 200:
        assert [n["id"] for n in build_engine_plan(change["request"])["nodes"]] == original
        assert change["edits"].get(original[1]) == context["edits"].get(original[1])
        assert change["edits"][original[2]] == context["edits"][original[2]]
    else:
        assert code in (400, 409) and change.get("error")


def test_partial_free_nodes_keep_existing_nodes_and_explicit_dependencies(sandbox):
    context = canvas()
    original = {node["id"] for node in build_engine_plan(context["request"])["nodes"]}
    card, confirm = stage(sandbox, context, [
        {"op": "add", "ref": "brief", "artifact": "script.draft", "freeCreation": True},
        {"op": "add", "ref": "image", "artifact": "shot.image", "freeCreation": True},
        {"op": "link", "sourceId": "$brief", "targetId": "$image"},
        {"op": "add", "ref": "other", "artifact": "script.draft", "freeCreation": True},
    ])
    preview = {node["id"] for node in card["previewNodes"]}
    assert len(preview) == 3 and not preview & original
    image = next(item for item in card["affected"] if item["id"].startswith("shot.image:"))
    assert len(image["requires"]) == 1
    code, change = confirm([image["id"]])
    assert code == 200, change
    result = build_engine_plan(change["request"])
    assert {node["id"] for node in result["nodes"]} == original | {image["id"], image["requires"][0]}
    assert any(e["from"] == image["requires"][0] and e["to"] == image["id"] for e in result["edges"])
    assert change["edits"]["script.draft:manual-c"] == context["edits"]["script.draft:manual-c"]


@pytest.mark.parametrize("selected", [[], ["script.draft:manual-a"]])
def test_legacy_partial_delete_cannot_authorize_the_entire_removal(sandbox, selected):
    context = canvas()
    original = [node["id"] for node in build_engine_plan(context["request"])["nodes"]]
    card, confirm = stage(sandbox, context, [{"op": "remove", "nodeIds": original[:2]}])
    assert card["highRisk"] and not card["supportsSelection"]
    code, change = confirm(selected)
    assert code in (400, 409) and change.get("error")
