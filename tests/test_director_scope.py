"""Offline isolation tests for work, season, board and node scopes."""
import json
from time import monotonic, sleep
from types import SimpleNamespace as NS
import pytest
from little_crew.api.server import ApiServer
from little_crew.runtime import director_scope, director_context, production_chain
from little_crew.runtime.engine_canvas import build_engine_plan
from little_crew.runtime.director_harness import Proposal


WORK = "53ab651d-6dec-47e2-8a0b-aa03dff85e17"


@pytest.fixture
def sessions(tmp_path, monkeypatch):
    for key in ("CONFIG_DIR", "RUNS_DIR", "OUT_ROOT", "SERIES_ROOT"):
        monkeypatch.setenv("LITTLE_CREW_" + key, str(tmp_path / key))
    monkeypatch.setenv("LC_SECRETS_FILE", str(tmp_path/"secrets.env"))
    api = ApiServer()
    yield api.director_sessions
    assert not api.runs.all()


def board(name="one", scope="auto"):
    season = "S02" if name == "three" else "S01"
    episodes = [{"id": i, "code": c, "title": i} for i, c in (
        [("three", "S02-E01")] if season == "S02" else [("one","E01"), ("two","E02")])]
    code = next(e["code"] for e in episodes if e["id"] == name)
    return dict(boardId=name, seriesKey=WORK, request=dict(manual=True,episodeId=code,additions=[]),
                seasonId=season, directorScope=scope, edits={}, workIndex=dict(
                    title="夜航", seasons=[dict(id="S01", title="出发", count=2), dict(id="S02", title="归来", count=1)],
                    episodes=episodes))


def create(s, context):
    return s.create(dict(mode="propose", projectId=context["seriesKey"],
                         episodeId=context["request"]["episodeId"], context=context))


def test_season_timeline_only_merges_read_only_prose(sessions):
    s = sessions
    first = board()
    legacy = {k: v for k, v in first.items() if k not in ("seasonId","directorScope","workIndex")}
    assert director_context.plan_version(legacy) == director_context.plan_version(first)
    a = create(s, legacy)
    b = create(s, board("two"))
    c = create(s, board("three"))
    other = create(s, {**board("two"), "seriesKey":"d24b161a-6215-4167-96bb-35f6c1eeff45"})
    with s.journal.connect(write=True) as db:
        for turn in [dict(kind="user", message="记得那条船", attachments=[{"kind":"image","url":"secret"}]),
                     dict(kind="answer", reply="船停在北岸",editorTask="t", choices=[{"message":"run"}]),
                     dict(kind="proposal", actionId="write-action")]:
            s.journal.append(db, a["id"], turn)
    state = s.state(b["id"])
    assert [item["originEpisode"] for item in state["recent"]] == ["E01","E01"]
    assert all(not (set(item) & {"attachments", "choices", "editorTask", "actionId"}) for item in state["recent"])
    assert not state["pending"] and not state["running"]
    assert not s.state(c["id"])["recent"] and not s.state(other["id"])["recent"]
    with s.journal.connect() as db:
        info = director_scope.model_scope(db, s._session(db, b["id"]), board("two"))
        assert info["seasonHistory"][-1]["text"] == "船停在北岸"
        assert info["seasonId"] == "S01" and info["work"] == "夜航"
        assert "seasonHistory" not in director_scope.model_scope(db, s._session(db,b["id"]),board("two","episode"))


def test_work_season_and_episode_notes_use_separate_stores(sessions):
    s = sessions
    for scope, text in (("work","夜景"), ("season","第一季下雨"), ("episode","本集进站")):
        record = create(s, board("one",scope))
        s.update_notes(record["id"], {"action":"add","text":text})
    for name, wanted in (("one",["夜景","第一季下雨","本集进站"]),("two",["夜景","第一季下雨"]),("three",["夜景"])):
        ctx = board(name)
        record = create(s,ctx)
        with s.journal.connect() as db:
            notes = s._note_layers(s._session(db,record["id"]),ctx)
        assert [n["text"] for n in notes] == wanted


def test_season_panel_and_chain_reject_other_season_even_with_same_work(sessions):
    from little_crew.runtime.director_season import season_action
    session = create(sessions, board())
    def payload(name):
        data = {k:v for k,v in board(name).items() if k not in ("workIndex","directorScope")}
        return {"context":data, "confirmedHash":build_engine_plan(data["request"])["hash"]}
    assert season_action(sessions,session["id"],dict(op="inspect",**payload("two")),media_root=None)["episodeId"]=="E02"
    attack = payload("three")
    for season in ("S02","S01"):
        attack["context"]["seasonId"] = season
        with pytest.raises(ValueError,match="季"):
            season_action(sessions,session["id"],dict(op="inspect",**attack),media_root=None)
        with pytest.raises(ValueError,match="季"):
            production_chain._snapshot(sessions,session["id"],[attack],None)


@pytest.mark.parametrize("scope,op", [("work","edit"),("episode","production"),("season","run"),("node","add"),("node","remove")])
def test_scope_cannot_widen_a_change(scope, op):
    with pytest.raises(ValueError):
        director_scope.guard(board("one",scope), Proposal("",0,dict(op=op)))


def test_node_guard_requires_target_and_scope(sessions):
    ctx = {**board("one","node"), "selected":"a"}
    director_scope.guard(ctx, Proposal("",0,dict(op="edit",target="a")))
    for target,steps in (("b",("b",)),("a",("a","other"))):
        with pytest.raises(ValueError):
            director_scope.guard(ctx,Proposal("",0,dict(op="run",target=target),{"target":target},steps))
    with pytest.raises(ValueError):
        create(sessions,dict(board(),seasonId="S02"))
    assert director_context.plan_version(ctx)!=director_context.plan_version({**ctx,"selected":"b"})


@pytest.mark.parametrize("scope", ["auto", "season"])
def test_season_routing_includes_other_turns_but_no_job(sessions, monkeypatch, scope):
    from little_crew.runtime import director_dialogue
    other = create(sessions, board("two"))
    with sessions.journal.connect(write=True) as db:
        sessions.journal.append(db, other["id"], dict(kind="user", message="第二集先留在江边"))
    session = create(sessions, board("one", scope))
    inputs = []
    def respond(client, messages, *, before_request, **kwargs):
        before_request()
        inputs.append(messages)
        yield {"tool_calls": [{"id":"one","function":{"name":"edit_canvas",
            "arguments":json.dumps({"seasonGoal":"storyboard"})}}]}
    monkeypatch.setattr(director_dialogue, "select_client", lambda *_: NS(model_id="offline", spec=NS(display_name="Fixture")))
    monkeypatch.setattr(director_dialogue, "provider_hash", lambda _: "fixture")
    monkeypatch.setattr(director_dialogue, "_stream", respond)
    code, _ = sessions.message(session["id"], dict(
        message="全季都推进到分镜", idempotencyKey="season", expectedPlanVersion=session["planVersion"],
        workflowVersion=2, modelId="offline", preferModel=True, automation="authorized"))
    assert code == 200
    deadline = monotonic()+6
    while (state := sessions.state(session["id"]))["running"]:
        assert monotonic()<deadline
        sleep(.01)
    assert len(inputs)==1 and "第二集先留在江边" in json.dumps(inputs[0], ensure_ascii=False)
    assert not state["pending"]
    assert state["recent"][-1]["choices"][0]["message"] == "/整季 storyboard"


def test_season_two_keeps_qualified_codes(sessions, monkeypatch):
    from little_crew.runtime import director_creation
    canvas = {**board("three","season"), "nextEpisodeId":"S02-E02"}
    plan = build_engine_plan(canvas["request"])
    card = director_creation.propose_creation(
        sessions.harness, canvas, plan, {"output":"series","prompt":"两人出海","episodes":["出海前","到达小岛"]},
        attachments=[], targets=set(), user_message="分为两集")
    proposal = sessions.harness.detach(card["id"])
    assert [p["request"]["episodeId"] for p in proposal.change["episodePlans"]] == ["S02-E01","S02-E02"]
    assert not card["autoRun"]


def test_episode_rename_keeps_existing_plan_identity_and_progress(sessions):
    ctx = board("three")
    entry = ctx["workIndex"]["episodes"][0]
    entry.update(planId="S02-E01", code="S02-E08", title="新的集名", progress=dict(total=2, ready=1, failed=0))
    session = create(sessions,ctx)
    with sessions.journal.connect() as db:
        scope = director_scope.model_scope(db, sessions._session(db, session["id"]), ctx)
        assert scope["episodes"][0]["savedProgress"]["ready"] == 1
    ctx["workIndex"]["seasons"][1]["title"] = "新的季名"
    assert sessions.create(dict(projectId=WORK,episodeId="S02-E01",sessionId=session["id"],context=ctx))["id"] == session["id"]
    entry["progress"]["ready"] = 3
    with pytest.raises(ValueError, match="进度摘要"):
        create(sessions,ctx)


def test_episode_scope_cannot_submit_season_work(sessions):
    from little_crew.runtime.director_season import season_action
    sid = create(sessions,board("one","episode"))["id"]
    for op in ["chain-start","dispatch","preview"]:
        with pytest.raises(ValueError, match="操作范围"):
            season_action(sessions,sid,{"op":op},media_root=None)
