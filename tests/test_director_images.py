"""Offline checks for cast registration and attachment-bound edits."""
from pathlib import Path
import hashlib
from types import SimpleNamespace
import json
import shutil
import pytest

from little_crew.api.server import ApiServer
from little_crew.runtime import director_batch, director_dialogue
from little_crew.runtime.engine_canvas import build_engine_plan, engine_workflow


@pytest.fixture
def studio(tmp_path, monkeypatch):
    for key in ("CONFIG_DIR", "RUNS_DIR", "OUT_ROOT"):
        monkeypatch.setenv("LITTLE_CREW_" + key, str(tmp_path / key))
    monkeypatch.setenv("LC_SECRETS_FILE", str(tmp_path/"secrets.env"))
    monkeypatch.setattr(director_dialogue, "select_client", lambda *_: pytest.fail("unexpected model call"))
    root = tmp_path / "OUT_ROOT" / "_workflow_media"
    root.mkdir(parents=True)
    name = "a" * 32 + ".png"
    shutil.copyfile(Path(__file__).parents[1]/"frontend/src/app/settings/icons/jianying.png", root/name)
    attachment = {"kind": "image", "name": "photo.png", "url": "/v1/workflow-media/" + name}
    context = {"seriesKey": "53ab651d-6dec-47e2-8a0b-aa03dff85e17", "boardId": "board1", "edits": {},
               "request": {"episodeId": "E01", "manual": True, "additions": []}}
    api = ApiServer()
    yield api, context, attachment
    assert not api.runs.all()


def test_direct_image_to_character_requires_confirmation(studio):
    api, canvas, image = studio
    code, session = api.route("POST", "/v1/director/session", dict(
        mode="propose", projectId=canvas["seriesKey"], episodeId="E01", context=canvas))
    assert code in (200, 201)
    path = "/v1/director/" + session["id"]
    def send(key, attachments):
        return api.route("POST", path + "/message", dict(
            message="这个作为本系列女主", expectedPlanVersion=session["planVersion"],
            idempotencyKey=key, workflowVersion=2, preferModel=True, automation="authorized",
            attachments=attachments))
    assert send("two", [image,image])[1]["kind"] == "clarification"
    code, card = send("one", [image])
    assert code == 200 and card["op"] == "register-asset"
    assert card["risk"] == "confirm" and not card["autoRun"] and card["assetPreview"] == image["url"]
    assert send("one", [image])[1]["id"] == card["id"]
    assert not api.director_sessions.state(session["id"])["running"]
    code, change = api.route("POST", path + "/confirm", dict(
        actionId=card["id"], decision="approve", expectedPlanVersion=card["expectedPlanVersion"], idempotencyKey="ok"))
    assert code == 200 and change["request"] == canvas["request"]
    assert (change["assetKind"], change["name"], change["url"]) == ("character","女主",image["url"])
    code, asset = api.route("POST", "/v1/series-characters", dict(
        seriesKey=canvas["seriesKey"], image=change["url"], episode="E01",
        label=change["name"], sheet=dict(name=change["name"], aliases=[], promptFragment="")))
    assert code == 201, asset
    saved = asset["asset"]
    assert saved["originImage"] == image["url"] and saved["sheet"]["name"] == "女主"
    assert saved["imageHash"] == hashlib.sha256((Path(__file__).parents[1]/"frontend/src/app/settings/icons/jianying.png").read_bytes()).hexdigest()
    assert api.route("GET", "/v1/series-characters/" + canvas["seriesKey"], {})[1]["assets"][0]["id"] == saved["id"]


@pytest.mark.parametrize("new", [True,False])
def test_adopt_image_on_added_or_existing_node(studio, new):
    api, canvas, image = studio
    patch = {"prompt": "采用原图", "adoptReference": True}
    if new:
        step = {"op":"add","artifact":"character.anchor_set","ref":"heroine","label":"女主","patch":patch}
    else:
        canvas["request"]["additions"].append(dict(id="empty",artifact="character.anchor_set",position=dict(x=0,y=0)))
        step = {"op":"edit","nodeId":"character.anchor_set:manual-empty","patch":patch}
    card = director_batch.propose_batch_changes(api.director, canvas, [step], attachments=[image])
    code, value = api.director.apply({"id":card["id"],"context":canvas,"confirmed":True})
    assert code == 200
    node = value["target"]
    assert value["edits"][node] == {**patch,"referenceImage":image["url"].split("/")[-1]}
    plan=build_engine_plan(value["request"])
    _,workflow=engine_workflow(dict(plan=value["request"], confirmedHash=plan["hash"], edits=value["edits"],target=node))
    assert workflow["nodes"][0]["adoptReference"] is True


def test_must_use_supplied_asset(studio):
    api, canvas, image = studio
    action = {"op":"register_asset","assetKind":"character","name":"女主"}
    other = "/v1/workflow-media/" + "b"*32 + ".png"
    for patch in ({"url":other},{"attachmentIndex":5},{"attachmentIndex":False},{"attachmentIndex":0,"url":other}):
        with pytest.raises(ValueError):
            director_batch.propose_batch_changes(api.director,canvas,[{**action,**patch}],attachments=[image])
    for patch in ({"referenceImage":other},{"adoptReference":"true"}):
        with pytest.raises(ValueError):
            director_batch.propose_batch_changes(api.director,canvas,
                [{"op":"add","artifact":"character.anchor_set","patch":patch}],attachments=[image])
    assert not canvas["edits"] and not canvas["request"]["additions"]


def test_failed_edit_followed_by_reads_never_claims_completion(monkeypatch):
    events = []
    client = SimpleNamespace(director_workflow=True, api_key="private-fixture")
    def stream(_client, _messages, **kwargs):
        first = not any(e["kind"] == "tool" for e in events)
        tool = "edit_canvas" if first else "read_canvas"
        args = {"operations":[{"op":"add","artifact":"character.anchor_set"}]} if first else {"view":"status"}
        yield {"tool_calls":[{"id":"one","function":{"name":tool,"arguments":json.dumps(args)}}]}
    def fail(**_):
        raise ValueError("未绑定本轮图片 private-fixture")
    monkeypatch.setattr(director_dialogue, "_stream", stream)
    with pytest.raises(ValueError, match="未绑定本轮图片"):
        director_dialogue.run_dialogue(client, "登记图片", lambda *_: {}, "",
            {"edit_canvas":fail, "read_canvas":lambda **_: {"nodeCount":1}}, events.append, mode="orchestration")
    errors = [e for e in events if e["kind"]=="tool-result" and not e["ok"]]
    assert errors and "private-fixture" not in errors[0]["reason"]
    assert not any(e["kind"]=="answer" for e in events)
