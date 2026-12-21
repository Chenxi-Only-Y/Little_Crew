"""Offline regression cases distilled from the 12-turn director acceptance run."""
from __future__ import annotations

from copy import deepcopy
import json
from uuid import uuid4

import pytest

from experiments.director_creation_eval import CASES,manuscript
from little_crew.runtime import director_dialogue as dialogue,director_turn as dt
from little_crew.runtime.engine_canvas import build_engine_plan
from test_director_routing import board
from test_director_turn import run_turn
from test_director_sessions import create, message


def stream_steps(monkeypatch,*steps):
    seen=[]
    def stream(client,messages,*,before_request,disabled_tools=None,**kw):
        before_request()
        n=len(seen)
        seen.append((messages,disabled_tools or set()))
        step=steps[n]
        if isinstance(step,str):
            yield {"content":step}
        else:
            name,args=step
            yield {"tool_calls":[{"id":f"step{n}","function":{"name":name,"arguments":json.dumps(args)}}]}
    monkeypatch.setattr(dialogue,"_stream",stream)
    return seen


def setup(board):
    api,ctx=board
    ctx.update(seriesKey=str(uuid4()),boardId="b2")
    return api,ctx


def connected(board):
    api,ctx=setup(board)
    ctx["request"]["additions"]=[dict(id="final",artifact="script.final",position=dict(x=0,y=0)),
        dict(id="board",artifact="shot.list",position=dict(x=400,y=0))]
    ctx["request"]["links"]=[{"from":"script.final:manual-final","to":"shot.list:manual-board"}]
    ctx["edits"]={"script.final:manual-final":{"prompt":"保留全部对白"}}
    return api,ctx


def test_long_manuscript_real_calls(board,monkeypatch):
    api,ctx=setup(board)
    session=create(api,ctx)
    source=manuscript()
    decision=dict(scope="episode",action="plan",goal="以附件原文编排本集流程至分镜表，不预设镜数时长，不运行",confidence=90)
    revised=dict(decision,targets=["E02"],confidence=92,goal="以附件《回程票.txt》原文编排本集流程至分镜表，保留全部场次与对白，不预设镜数时长，不运行")
    stream_steps(monkeypatch,("read_canvas",dict(view="intent",decision=decision)),
        ("edit_canvas",dict(decision=revised,operations=[dict(op="plan",useUploadedScript=True,scriptMode="direct")])))
    state=run_turn(api,session,CASES[1][2],[dict(kind="text",name="回程票.txt",text=source)])
    card,=state["pending"]
    assert card["planOnly"] and not card["autoRun"] and not card["continueGoal"]
    with api.director_sessions.journal.connect() as db:
        proposal=json.loads(api.director_sessions._action(db,session["id"],card["id"])["proposal"])
    req=proposal["change"]["request"]
    assert req["script"]==source and req["script"].count("[场")==12
    assert not set(req)&{"productionSeconds","shotCount","productionSceneTarget","productionShotTarget"}
    assert {n["artifact"] for n in build_engine_plan(req)["nodes"]}=={"script.final","shot.list"}


def test_focus_then_handoff_and_edit_without_model(board,monkeypatch):
    api,ctx=connected(board)
    session=create(api,ctx)
    original=deepcopy(ctx)
    target="shot.list:manual-board"
    read=dict(goal="检查分镜交接",scope="episode",action="read",confidence=90,targets=[target])
    seen=stream_steps(monkeypatch,
        ("read_canvas",dict(view="focus",decision=read,nodeId=target)),
        ("read_canvas",dict(view="handoff",decision=read,nodeId=target)),
        "编剧尚未交付终稿，分镜师在等剧本。",
        ("read_canvas",dict(view="plan",decision=read)),
        ("edit_canvas",dict(decision=dict(goal="只改镜头表",scope="node",action="edit",confidence=95,targets=[target]),
          operations=[dict(op="edit",nodeId=target,patch={"prompt":"让钟声先于人物入画"})],continueGoal=True)))
    run_turn(api,session,CASES[2][2])
    focus=json.loads(seen[1][0][-1]["content"])
    assert focus["unresolvedUpstream"]==["script.final:manual-final"]
    handoff=json.loads(seen[2][0][-1]["content"])
    assert [s["role"] for s in handoff["steps"]]==["screenwriter","storyboard_artist"]
    state=run_turn(api,session,CASES[3][2])
    card,=state["pending"]
    assert card["planOnly"] and card["op"]=="edit" and not card["autoRun"] and not card["continueGoal"]
    with api.director_sessions.journal.connect() as db:
        change=json.loads(api.director_sessions._action(db,session["id"],card["id"])["proposal"])["change"]
    assert change["request"]==original["request"]
    assert change["edits"]=={**original["edits"],target:{"prompt":"让钟声先于人物入画"}}


def test_short_reply_rejects_old_tool_and_preserves_latest_goal(board,monkeypatch):
    api,ctx=setup(board)
    session=create(api,ctx)
    seen=stream_steps(monkeypatch,"小岚以为在蓝伞里。",("edit_canvas",{"creation":{"output":"text","prompt":"台词"}}),
                      "小岚：去找那把蓝伞。","阿照因断桥而改走水路。")
    run_turn(api,session,CASES[4][2])
    state=run_turn(api,session,CASES[5][2])
    assert not state["pending"] and "蓝伞" in state["recent"][-1]["reply"]
    assert "edit_canvas" in seen[1][1] and "run_nodes" in seen[1][1]
    run_turn(api,session,CASES[6][2])
    history=seen[-1][0]
    assert history[-2]["role"]=="assistant" and "蓝伞" in history[-2]["content"]
    assert json.loads(history[-1]["content"])["用户需求"]==CASES[6][2]


def test_incomplete_prior_turn_is_closed(board,monkeypatch):
    api,ctx=setup(board)
    session=create(api,ctx)
    for e in ({"kind":"user","message":"检查旧接线"},{"kind":"error","reply":"超时"},
              {"kind":"user","message":"建个节点"},{"kind":"result","value":{"kind":"proposal","op":"add"}}):
        api.director_sessions.journal.emit(session["id"],e)
    seen=stream_steps(monkeypatch,"现在没有产物。")
    run_turn(api,session,"当前有什么产物？")
    prior=seen[0][0][1:-1]
    assert [m["role"] for m in prior]==["user","assistant","user","assistant"]
    assert "未完成" in prior[1]["content"] and "提出计划" in prior[3]["content"]


def test_episode_conflict_is_local_and_does_not_touch_open_board(board,monkeypatch):
    api,ctx=setup(board)
    ctx["workIndex"]=dict(title="雾港",seasons=[dict(id="S01",title="雾季",count=2)],
        episodes=[dict(id="b2",code="E02",title="等船"),dict(id="b3",code="E03",title="南岸")])
    session=create(api,ctx)
    seen=stream_steps(monkeypatch)
    status,reply=message(api,session,CASES[11][2],workflowVersion=2,preferModel=True,modelId="fixture")
    assert status==200 and "南岸" in reply["reply"] and "未改动" in reply["reply"]
    assert not api.director_sessions.state(session["id"])["pending"] and not seen and not api.runs.all()


@pytest.mark.parametrize("prompt,inline",[(CASES[5][2],True),(CASES[10][2],True),("给我写两句旁白",True),
    ("把两句台词写入节点",False),("新建文字节点，写两句台词",False),("做个短片，男主说「只写两句台词」",False)])
def test_text_delivery(prompt,inline):
    assert dt.inline_delivery(prompt)==inline


def test_revised_wording_is_not_consent(board):
    from little_crew.runtime import director_cognition as cog
    _,ctx=connected(board)
    plan=build_engine_plan(ctx["request"])
    nodes={n["id"] for n in plan["nodes"]}
    target="shot.list:manual-board"
    goal=cog.decide("只预览",[],"auto")
    first=dict(action="plan",confidence=50,goal="预览",scope="episode",targets=[target])
    turn=cog.interpret(goal,first,dt.Turn.resolve(ctx,plan,"只预览",[],set()),nodes)
    updated=cog.interpret(goal,dict(first,goal="预览本集",confidence=99,targets=["E02"]),turn,nodes)
    assert updated.plan_only and updated.targets=={target}
    assert cog.decision_conflict(goal,"edit_canvas",{})
    for change in (dict(scope="season"),dict(targets=["E03"]),dict(targets=list(nodes)),dict(action="produce")):
        with pytest.raises(ValueError):
            cog.interpret(goal,{**first,**change},updated,nodes)


def test_explicit_stop_beats_default_quotas():
    ctx={"request":{"manual":True}}
    plan=dict(episodeId="E02",nodes=[])
    turn=dt.Turn.resolve(ctx,plan,CASES[1][2],[],set())
    assert turn.original and turn.keep_length and turn.end=="分镜表"
    incoming=dict(op="plan",useUploadedScript=True,products=["episode.master","scene.image"],
                  productionSeconds=60,productionShotTarget=8,sceneTarget=3)
    step,=dt.limit_plan(turn,[incoming],ctx,plan)
    assert step==dict(op="plan",useUploadedScript=True,products=["script.final","shot.list"],scriptMode="direct")
    assert incoming["productionSeconds"]==60


def test_quoted_edit_request_cannot_change_another_node(board,monkeypatch):
    api,ctx=connected(board)
    plan=build_engine_plan(ctx["request"])
    turn=dt.Turn.resolve(ctx,plan,CASES[3][2],[],set())
    assert turn.edit_only=="shot.list:manual-board"
    session=create(api,ctx)
    stream_steps(monkeypatch,("edit_canvas",dict(operations=[dict(op="edit",nodeId="script.final:manual-final",
                                                              patch={"prompt":"不该写在这里"})])))
    state=run_turn(api,session,CASES[3][2])
    assert not state["pending"] and "超出了指定节点" in state["recent"][-1]["reply"]


def test_literal_preview_prose_is_not_delivery(board,monkeypatch):
    api,ctx=connected(board)
    target="shot.list:manual-board"
    ctx["edits"][target]={"prompt":"夜戏保留环境声"}
    before=deepcopy(ctx)
    session=create(api,ctx)
    stream_steps(monkeypatch,("read_canvas",{"view":"focus","nodeId":target}),
                 "已修改，预览如下：只在镜头表追加要求。如果你确认，我再提交。")
    state=run_turn(api,session,CASES[3][2])
    card,=state["pending"]
    assert card["planOnly"] and card["risk"]=="confirm" and not card["autoRun"] and not card["autoApply"]
    with api.director_sessions.journal.connect() as db:
        action=api.director_sessions._action(db,session["id"],card["id"])
        proposal=json.loads(action["proposal"])
        assert action["status"]=="pending" and not proposal["workflow"]
    change=proposal["change"]
    assert change["request"]==before["request"]
    assert change["edits"]=={**before["edits"],target:{"prompt":"夜戏保留环境声\n让钟声先于人物入画"}}
    assert before==ctx
    events=api.director_sessions.journal.events(session["id"],0)
    assert not any(e["kind"] in ("token","answer","dispatch") for e in events)


def test_preview_without_unambiguous_change_never_fabricates_card(board,monkeypatch):
    api,ctx=connected(board)
    session=create(api,ctx)
    stream_steps(monkeypatch,"已经帮你改好了，点击确认。")
    state=run_turn(api,session,"只给镜头表节点加一句要求，先给我预览。")
    assert not state["pending"] and "没有形成可确认" in state["recent"][-1]["reply"]


def test_preview_already_contains_quote(board,monkeypatch):
    api,ctx=connected(board)
    ctx["edits"]["shot.list:manual-board"]={"prompt":"让钟声先于人物入画"}
    session=create(api,ctx)
    stream_steps(monkeypatch,"请确认这句改动。")
    state=run_turn(api,session,CASES[3][2])
    assert not state["pending"] and "未重复添加" in state["recent"][-1]["reply"]


def test_viewpoint_separates_messages_sources_tokens_and_reply(board,monkeypatch):
    from experiments.director_creation_eval import setup as scenario
    from little_crew.runtime import director_semantic
    api,_=board
    session,ctx=scenario(api,"mystery")
    calls=[]
    def stream(client,messages,*,before_request,disabled_tools=None,**kw):
        before_request()
        calls.append((messages,set(disabled_tools or [])))
        for s in ["她以为在蓝伞里，实际藏在铜铃内。",
                  "小岚：“钥匙在蓝伞里，我亲手收的，错不了。”\n判断依据：铜铃才是真相。",
                  "观众只知道红色印泥。为了不剧透，不提钥匙藏在铜铃内。\n判断依据：验印师。"
                  ][len(calls)-1].split("。"):
            yield {"content":s+"。"}
    monkeypatch.setattr(dialogue,"_stream",stream)
    run_turn(api,session,CASES[4][2])
    monkeypatch.setattr(director_semantic,"enabled",lambda *_:pytest.fail("restricted turn invoked general retrieval"))
    for n in (6,7):
        cursor=api.director_sessions.state(session["id"])["lastEventId"]
        state=run_turn(api,session,CASES[n-1][2])
        assert not state["pending"]
        packet,disabled=calls[-1]
        assert {"read_canvas","read_attachment","search_project","edit_canvas","run_nodes"}<=disabled
        assert [x["role"] for x in packet]==["system","user"]
        payload=json.dumps(packet,ensure_ascii=False)
        events=api.director_sessions.journal.events(session["id"],cursor,limit=100)
        public=json.dumps(events,ensure_ascii=False)
        assert not any(word in payload+public for word in ("铜铃","验印师","亲手收"))
        answer=state["recent"][-1]["reply"]
        assert "".join(e["text"] for e in events if e["kind"]=="token")==answer
        if n==6:
            assert "小岚" in answer and "蓝伞" in answer
            assert "红色印泥" not in payload+public
        else:
            assert "蓝伞" not in payload+public
            assert all(k in answer for k in ("北桥","山洪","水路","等船","红色印泥"))


def test_restricted_turn_no_personal_provenance_or_unrelated_disclosures(board):
    from experiments.director_creation_eval import setup as scenario
    from little_crew.runtime import director_perspective as pov, story_bible
    api,_=board
    session,ctx=scenario(api,"mystery")
    book=story_bible.load(story_bible.project_path(ctx["seriesKey"]))
    view=pov.resolve(book,"b2",CASES[5][2],[dict(role="user",content="小岚认为钥匙在哪儿？")])
    assert "亲手" not in view.review("小岚：在蓝伞里，我亲手放好的。")
    assert "铜铃" not in view.review("小岚：我去找铜铃。")
    assert view.review("小岚：我记得应该在蓝伞里。")=="小岚：我记得应该在蓝伞里。"
    assert pov.resolve(book,"b2",CASES[5][2],[]).question
    audience=pov.resolve(book,"b2","观众此时知道什么？",[])
    assert not audience.causes and len(audience.sources())==1
    assert "铜铃" not in audience.review("观众看到红色印泥，钥匙还在铜铃里。")
    assert not pov.resolve(book,"b2",CASES[4][2],[])


def test_no_success_claim_without_receipt(board,monkeypatch):
    api,ctx=connected(board)
    session=create(api,ctx)
    stream_steps(monkeypatch,"已帮你修改镜头表并启动了制作。")
    state=run_turn(api,session,"帮我修改镜头表的提示词")
    assert not state["pending"] and "没有收到执行回执" in state["recent"][-1]["reply"]
    assert not any(e["kind"]=="token" for e in api.director_sessions.journal.events(session["id"],0))


def test_preview_does_not_accept_unrequested_model_parameters(board,monkeypatch):
    api,ctx=connected(board)
    target="shot.list:manual-board"
    ctx["edits"][target]={"prompt":"夜戏保留环境声"}
    session=create(api,ctx)
    stream_steps(monkeypatch,("edit_canvas",dict(operations=[dict(op="edit",nodeId=target,
        patch={"prompt":"模型自己改的","temperature":0.4})])))
    state=run_turn(api,session,CASES[3][2])
    card,=state["pending"]
    with api.director_sessions.journal.connect() as db:
        change=json.loads(api.director_sessions._action(db,session["id"],card["id"])["proposal"])["change"]
    assert change["edits"][target]=={"prompt":"夜戏保留环境声\n让钟声先于人物入画"}


@pytest.mark.parametrize("wording",["只想要一条五秒的雨巷空镜，直接文生视频，别给我做首帧。先看计划。",
                                    "做一条 5 秒的纸船视频，先预览。"])
def test_empty_canvas_video_defaults_need_an_actual_node(board,monkeypatch,wording):
    api,ctx=setup(board)
    session=create(api,ctx)
    calls=stream_steps(monkeypatch,
        ("edit_canvas",{"operations":[{"op":"plan","videoInput":"text"}]}),
        ("edit_canvas",{"creation":{"output":"video","prompt":"雨巷里的纸船","seconds":5}}))
    state=run_turn(api,session,wording)
    assert len(calls)==2 and "空画布仍没有视频节点" in str(calls[1][0])
    card,=state["pending"]
    assert card["planOnly"] and not card["autoRun"] and not card["continueGoal"]
    assert "文生视频 · 5 秒" in str(card["diff"])
    assert not api.runs.all()


@pytest.mark.parametrize("other",[
    {"output":"image","prompt":"只画图片"},
    {"output":"text","prompt":"只写一行"},
])
def test_video_correction_cannot_change_output(board,monkeypatch,other):
    api,ctx=setup(board)
    session=create(api,ctx)
    stream_steps(monkeypatch,
        ("edit_canvas",{"operations":[{"op":"plan","videoInput":"text"}]}),
        ("edit_canvas",{"creation":other}))
    state=run_turn(api,session,"做一条 5 秒的雨巷视频，先预览。")
    assert not state["pending"] and not api.runs.all()
    assert "没有改做其他任务" in state["recent"][-1]["reply"]
