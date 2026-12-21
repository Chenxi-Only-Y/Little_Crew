"""Offline tool-level and persistent session regressions for the director's turn."""
from copy import deepcopy
import json
from time import monotonic, sleep
from uuid import uuid4

import pytest

from little_crew.runtime import director_dialogue, director_turn
from test_director_routing import board, replay, apply, DRAFT, add_source, ready
from test_director_sessions import approval, create, message, path
from test_director_scope import board as indexed

ADD = {"operations": [{"op": "add", "artifact": "character.sheet"}], "continueGoal": True}
VIDEO = {"creation": {"output": "video", "prompt": "雨夜车站"}, "continueGoal": True}
RUN = {"action": "run", "scope": "all", "continueGoal": True}


@pytest.mark.parametrize("phrase", ["只分析一下现在的计划", "先不要改画布，给我建议", "只看进度", "只给我建议"])
@pytest.mark.parametrize("args, tool", [(ADD, "edit_canvas"), (RUN, "run_nodes")])
def test_read_only_cannot_stage_or_submit(board, monkeypatch, phrase, args, tool):
    result = replay(board, monkeypatch, phrase, args, name=tool)
    assert result["kind"] == "clarification" and "0 个节点" in result["reply"]
    assert not board[0].director._pending


@pytest.mark.parametrize("phrase", ["只编排，别运行", "先加个角色设定，先不运行", "加个角色设定，不要自动执行"])
def test_do_not_run_never_becomes_continuous(board, monkeypatch, phrase):
    result = replay(board, monkeypatch, phrase, ADD)
    assert result["planOnly"] and not result["continueGoal"] and not result["autoRun"]
    plan, _ = apply(board, result)
    assert [n["artifact"] for n in plan["nodes"]] == ["character.sheet"]
    blocked = replay(board, monkeypatch, phrase, RUN, name="run_nodes")
    assert blocked["kind"] == "clarification" and not board[0].director._pending


@pytest.mark.parametrize("msg, args", [
    ("只到分镜，别生成视频", {"operations": [{"op": "add", "artifact": "shot.video", "freeCreation": True}]}),
    ("只做终稿剧本", ADD),
    ("暂时不要生成视频", VIDEO),
    ("只要分镜表", {"operations": [{"op": "add", "artifact": "scene.image"}]}),
])
def test_actual_graph_preflight_discards_wrong_tools(board, monkeypatch, msg, args):
    result = replay(board, monkeypatch, msg, {**args, "summary": "只做剧本"})
    assert result["kind"] == "clarification" and not board[0].director._pending


@pytest.mark.parametrize("phrase", ["这次只做第一集", "给S02-E01搭建流程", "处理E03", "给第二季第二集搭建流程"])
def test_wrong_episode_never_applied(board, monkeypatch, phrase):
    result = replay(board, monkeypatch, phrase, ADD)
    assert result["kind"] == "clarification" and not board[0].director._pending


def test_authoritative_code_from_work_index(board, monkeypatch):
    board[1].update(indexed("three"))
    row = board[1]["workIndex"]["episodes"][0]
    row.update(code="S02-E08", planId="S02-E01")
    assert replay(board, monkeypatch, "先做第一集", ADD)["kind"] == "clarification"
    assert replay(board, monkeypatch, "先做第八集", ADD)["kind"] == "proposal"


def test_quoted_dialogue_is_not_an_order(board, monkeypatch):
    result = replay(board, monkeypatch, "拍一个人说「只看进度，不要生成视频」的短片", VIDEO)
    assert result["kind"] == "proposal" and result["continueGoal"]


def test_original_wins_over_idea_and_cannot_be_invented(board, monkeypatch):
    msg = "根据原文编排到镜头表"
    source = "[场1] 岸边\n@林夏 拾起信封，回到灯塔。"
    args = {"creation": {"output": "storyboard", "script": "idea", "prompt": "安排镜头"}}
    result = replay(board, monkeypatch, msg, args)
    assert result["kind"] == "clarification" and not board[0].director._pending
    result = replay(board, monkeypatch, msg, args, attachments=[{"kind": "text", "name": "正文", "text": source}])
    _, change = apply(board, result)
    assert change["request"]["script"] == source


def test_mention_is_not_a_batch_grant(board, monkeypatch):
    add_source(board[1], DRAFT)
    result = replay(board, monkeypatch, "跑一下", {"action": "run", "scope": "downstream", "nodeId": DRAFT},
                    "run_nodes", attachments=[{"kind": "node", "nodeId": DRAFT, "mention": "文案"}])
    assert result["kind"] == "clarification" and not board[0].director._pending


@pytest.mark.parametrize("explicit", [True, False])
def test_stale_dependency_is_not_a_usable_source(board, monkeypatch, explicit):
    add_source(board[1], DRAFT)
    ready(board, monkeypatch, {DRAFT: {"status": "ready", "staleInputs": ["changed"]}})
    args = {"creation": {"output": "image", "prompt": "按原文做图", "sourceKind": "text"}}
    files = [{"kind": "node", "mention": "文案", "nodeId": DRAFT}] if explicit else []
    result = replay(board, monkeypatch, "把这份文案画出来", args, attachments=files)
    assert result["kind"] == "clarification" and not board[0].director._pending


def run_turn(api, session, text, files=()):
    code, response = message(api, session, text, key=uuid4().hex, workflowVersion=2, preferModel=True,
                             modelId="fixture", automation="authorized", attachments=list(files))
    assert code == 200 and response["kind"] == "model-running"
    end = monotonic() + 6
    while (state := api.director_sessions.state(session["id"]))["running"]:
        assert monotonic() < end
        sleep(.01)
    assert not api.runs.all()
    return state


@pytest.mark.parametrize("phrase,shots,seconds", [
    ("三个镜头，每镜五秒", 3, 15),
    ("拍一条十二秒的短片", None, 12),
    ("做个一分钟的短片", None, 60),
    ("他停顿三秒后回头", None, None),
    ("在第3秒推近", None, None),
    ("角色说「五秒后三个镜头」", None, None),
])
def test_missing_planner_fields(phrase, shots, seconds):
    from little_crew.runtime.director_creation import grounded_limits
    value = grounded_limits({"output": "video"}, director_turn.instruction(phrase))
    assert value.get("shots") == shots and value.get("seconds") == seconds


def test_plan_only_suffix_still_builds_nodes(board, monkeypatch):
    card = replay(board, monkeypatch, "帮我构建工作流，先不要运行", VIDEO)
    assert card["workflowOnly"] and card["planOnly"] and not card["continueGoal"]
    plan, _ = apply(board, card)
    assert len(plan["nodes"]) == 4 and not any(n["engine"] == "video" for n in plan["nodes"])


def test_stop_at_frames_prevents_video_rollout(board, monkeypatch):
    card = replay(board, monkeypatch, "车站重逢，先做到首帧为止", VIDEO)
    _, change = apply(board, card)
    assert "shot.image" in change["request"]["products"]
    assert "shot.video" not in change["request"]["products"]


def replay_client(monkeypatch, steps):
    inputs = []

    def stream(client, messages, *, before_request, **kwargs):
        before_request()
        inputs.append(json.loads(messages[-1]["content"])["项目快照"])
        action = steps[len(inputs) - 1]
        if isinstance(action, str):
            yield {"content": action}
        else:
            tool, args = action
            yield {"tool_calls": [{"id": "turn", "function": {"name": tool, "arguments": json.dumps(args)}}]}

    monkeypatch.setattr(director_dialogue, "_stream", stream)
    return inputs


def test_fresh_turn_ignores_old_text_and_keeps_the_actual_goal(board, monkeypatch):
    api, ctx = board
    ctx.update(seriesKey=str(uuid4()))
    session = create(api, ctx)
    inputs = replay_client(monkeypatch, ["已阅读", "好的", "继续处理", "找到原文"])
    run_turn(api, session, "读一下资料", [{"name": "稿子", "kind": "text", "text": "旧稿不自动复用"}])
    run_turn(api, session, "另做一张宣传图")
    run_turn(api, session, "继续")
    run_turn(api, session, "接着用上次的附件")
    assert inputs[1]["L3"]["summary"]["goal"] == "另做一张宣传图"
    assert not inputs[1]["L2"]["attachments"] and not inputs[2]["L2"]["attachments"]
    assert inputs[3]["L2"]["attachments"][0]["origin"] == "priorTurn"


def test_clarification_preserves_limits_and_manual_confirmation(board, monkeypatch):
    api, ctx = board
    ctx.update(seriesKey=str(uuid4()))
    session = create(api, ctx)
    inputs = replay_client(monkeypatch, [
        ("ask_user", {"question": "准备哪些设定？", "options": ["场景", "角色"]}),
        ("edit_canvas", ADD),
    ])
    run_turn(api, session, "先不运行，帮我搭设定节点")
    state = run_turn(api, session, "第二个")
    assert inputs[1]["L2"]["turnGoal"]["clarificationReply"]["option"] == "角色"
    card, = state["pending"]
    assert card["planOnly"] and not card["continueGoal"] and card["risk"] == "confirm" and not card["autoRun"]
    assert approval(api, session, card, automatic=True)[0] == 403
    assert approval(api, session, card)[0] == 200 and not api.runs.all()


def test_changed_display_episode_blocks_old_confirmation(board, monkeypatch):
    api, ctx = board
    ctx.update(indexed("three"))
    session = create(api, ctx)
    replay_client(monkeypatch, [("edit_canvas", ADD)])
    state = run_turn(api, session, "先不执行，新增角色设定")
    card, = state["pending"]
    changed = deepcopy(ctx)
    changed["workIndex"]["episodes"][0].update(code="S02-E08", planId="S02-E01")
    later = create(api, changed, sessionId=session["id"], expectedPlanVersion=session["planVersion"])
    assert approval(api, later, card)[0] == 409
    assert not api.runs.all()


@pytest.mark.parametrize("intent,confidence,allowed",[
    ("read",99,False),("clarify",92,False),("plan",42,False),("plan",93,True)])
def test_decision_applies_to_real_action(board,monkeypatch,intent,confidence,allowed):
    args={**ADD,"decision":{"action":intent,"scope":"episode","goal":"核对人物工作流","confidence":confidence}}
    result=replay(board,monkeypatch,"帮我处理角色节点",args)
    if allowed:
        assert result["kind"]=="proposal" and result["planOnly"] and not result["continueGoal"]
    else:
        assert result["kind"]=="clarification" and not board[0].director._pending


def test_model_decision_persists_across_tools(board, monkeypatch):
    api,ctx=board
    decision=dict(goal="先看看人物安排",scope="episode",action="read",confidence=95)
    calls=[("read_canvas",{"view":"intent","decision":decision}),("edit_canvas",ADD)]
    def stream(client,messages,*,before_request,**kwargs):
        before_request()
        name,args=calls.pop(0)
        yield {"tool_calls":[{"id":name,"function":{"name":name,"arguments":json.dumps(args)}}]}
    monkeypatch.setattr(director_dialogue,"_stream",stream)
    from little_crew.runtime.engine_canvas import build_engine_plan
    token=api.director._offer_model(ctx,build_engine_plan(ctx["request"])["hash"],model="fixture",
        message="人物安排呢",history="",provider_hash="fixture",brief=None,effort="none",references=[],
        mode="orchestration",local_hint="",workflow_version=2)
    events=[]
    api.director.model_reply({"id":token,"context":ctx,"confirmed":True},events.append)
    assert not calls and events[-1]["value"]["kind"]=="clarification" and not api.director._pending


def test_model_retrieval_once_per_relevant_turn(board, monkeypatch):
    from little_crew.runtime import director_semantic, story_bible
    api,ctx=board
    ctx.update(seriesKey=str(uuid4()),boardId=str(uuid4()))
    monkeypatch.setattr(director_semantic,"_providers",lambda:{})
    story_bible.request(dict(seriesKey=ctx["seriesKey"],action="save",version=0,
        sources=[dict(id=ctx["boardId"],code="E02",season="S01",script="车站")],
        patch={"graph":[dict(id="g1",mode="事实",subject="车站",relation="事件",object="邮差失踪",start=ctx["boardId"])]}))
    story_bible.request(dict(seriesKey=ctx["seriesKey"],action="save-retrieval",confirmed=True,
        config=dict(provider="local",base="http://127.0.0.1:8100",embedding="test")))
    calls=[]
    def post(client,path,body):
        calls.append(path)
        return dict(data=[dict(index=i,embedding=[1,1]) for i,_ in enumerate(body["input"])])
    monkeypatch.setattr(director_semantic.Client,"post",post)
    session=create(api,ctx)
    snapshots=replay_client(monkeypatch,["你好","邮差失踪了"])
    run_turn(api,session,"你好")
    assert not calls
    run_turn(api,session,"故事中邮差的设定是什么？")
    assert calls==["/embeddings"]
    assert "向量" in snapshots[-1]["L3"]["summary"]["retrieval"]["methods"]
    assert any(s.get("edgeId")=="g1" for s in snapshots[-1]["L4"])


def test_explicit_feedback_scope_replacement_and_withdrawal(board,monkeypatch):
    api,ctx=board
    ctx.update(seriesKey=str(uuid4()))
    session=create(api,ctx)
    snapshots=replay_client(monkeypatch,["答复"]*6)
    goal=run_turn(api,session,"讨论剧本节奏")["goals"][0]
    def vote(target=session,**kw):
        return api.route("POST",path(target,"notes"),dict(action="feedback",goalId=goal["id"],**kw))
    other=create(api,ctx)
    assert vote(other,vote="helpful")[0] in (400,422)
    assert vote(vote="correct",text="跳过审片")[0] in (400,403,422)
    assert vote(vote="correct",text="留足对白停顿")[0]==200
    run_turn(api,session,"说说下场戏")
    assert snapshots[-1]["L1"]["userCorrections"]==[dict(scope="session",text="留足对白停顿")]
    run_turn(api,other,"写作建议")
    assert not snapshots[-1]["L1"].get("userCorrections")
    assert vote(vote="correct",text="保留对白",scope="work")[1]["evaluation"]["corrections"]==1
    run_turn(api,other,"讨论风格")
    assert snapshots[-1]["L1"]["userCorrections"]==[dict(scope="work",text="保留对白")]
    isolated=create(api,{**ctx,"seriesKey":str(uuid4())})
    run_turn(api,isolated,"讨论风格")
    assert not snapshots[-1]["L1"].get("userCorrections")
    assert vote(vote="helpful")[1]["evaluation"]["corrections"]==0
    assert vote(vote="helpful")[1]["evaluation"]["helpful"]==1
    assert vote(vote="clear")[1]["evaluation"]["helpful"]==0
    run_turn(api,session,"再看剧本")
    assert not snapshots[-1]["L1"].get("userCorrections")


@pytest.mark.parametrize("value",[None,{},[],"","  "])
def test_no_false_delivery_for_empty_results(value):
    from types import SimpleNamespace
    from little_crew.runtime.director_task import task_snapshot
    run=SimpleNamespace(run_id="run",director_task=dict(steps=[dict(id="a",title="剧本",artifact="script.final")],
        planHash="hash",proposalId="draft"),stage="done",state="succeeded",error=None,created_at=0,finished_at=1,
        events=[],result=dict(planHash="hash",nodes=dict(a=dict(type="script.final",status="ready",value=value))))
    assert task_snapshot(run,None)["state"]=="unverified"


def test_mission_parallel_and_upstream_handoffs():
    from little_crew.runtime import director_mission as mission
    nodes=[dict(id=i,title=i,artifact="script.final") for i in "abcd"]
    plan=dict(nodes=nodes,edges=[{"from":a,"to":b} for a,b in ["ab","ac","bd","cd"]])
    assignment=mission.breakdown({},plan,["d"],expand=True,layout=True)
    assert [s["level"] for s in assignment["steps"]]==[1,2,2,3]
    assert {i["nodeId"] for i in assignment["steps"][-1]["inputs"]}=={"b","c"}
    plan["edges"].append({"from":"d","to":"a"})
    with pytest.raises(ValueError,match="循环"):
        mission.breakdown({},plan,["d"],expand=True,layout=True)


def test_original_run_has_priority_over_retry():
    from little_crew.runtime.director_mission import recovery
    task=dict(runId="run",checkOriginal=True,state="failed",
              steps=[dict(id="a",status="failed",artifact="shot.video")])
    assert recovery(task,dict(transition="blocked"))["kind"]=="original"
    task.pop("checkOriginal")
    assert recovery(task,dict(transition="missing"))["kind"]=="original"
    assert recovery(task,dict(transition="blocked"))["kind"]=="retry"
    task["steps"][0]["artifact"]="review.verdict"
    assert recovery(task,dict(transition="blocked"))["kind"]=="inspect"
