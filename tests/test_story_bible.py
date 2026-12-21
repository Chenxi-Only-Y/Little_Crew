"""Offline whole-work fixtures, including the ordinary (non-showrunner) import route."""
from types import SimpleNamespace
import json

import pytest

from little_crew.api.server import ApiServer
from little_crew.runtime import story_bible as story, series_profiles, crew_fit
from little_crew.runtime.engine_canvas import build_engine_plan, engine_workflow, workflow_input_versions


KEY = "12345678-1111-2222-3333-123456789abc"


def source(i, season="S01", text=""):
    return {"id": f"{season}-{i}", "season":season, "code":f"E{i:02d}", "title":f"站台{i}",
            "script":text or f"[场1] 外景·车站·夜\n@小青 看见第{i}趟车。"}


@pytest.fixture
def work(tmp_path,monkeypatch):
    monkeypatch.setenv("LITTLE_CREW_SERIES_ROOT",str(tmp_path/"series"))
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR",str(tmp_path/"runs"))
    monkeypatch.setenv("LITTLE_CREW_CONFIG_DIR",str(tmp_path/"config"))
    api = ApiServer()
    def request(action="read", **body):
        status, reply = api.route("POST","/v1/story-bible",dict(seriesKey=KEY,action=action,**body))
        assert status==200,reply
        return reply
    request("sync",sources=[source(1),source(2),source(3),source(1,"S02")])
    return request


def test_indexed_text_is_covered_and_reopening_does_not_change_revision(work):
    text = "[场1] 候车厅\n@阿澄 推开门。" + "她留下了一封信。" * 5000 + "母亲收到了信件。"
    work("sync",sources=[source(2,text=text)])
    row=work()["book"]["episodes"][1]
    assert "阿澄" in row["index"]["cast"]
    spans=row["index"]["segments"]
    assert "".join(text[s["start"]:s["end"]] for s in spans)==text
    assert "母亲收到了信件。" in spans[-1]["excerpt"]
    assert work("sync",sources=[source(2,text=text)])["version"]==2
    assert story.load(story.project_path(KEY))["version"]==2


def planned(i,season="S01"):
    entry=source(i,season)
    req=dict(episodeId=entry["code"],script=entry["script"],shotMode="storyboard",
             products=["script.final","character.sheet","scene.library","shot.list"])
    return dict(plan=req,boardId=entry["id"],seriesKey=KEY,confirmedHash=build_engine_plan(req)["hash"])


def test_boundary_and_season_roles(work):
    request=planned(2)
    initial=workflow_input_versions(request)
    result=work("save",version=1,patch={
        "globalInfo":{"theme":"寻找失踪的邮差","ending":"邮差是哥哥","visual":"黑白水墨"},
        "seasons":{"S01":"追查来信","S02":"归乡"},
        "details":{"S01-1":{"endingState":"右臂受伤","goal":"第一次来信"}},
        "events":[{"kind":"知情","actor":"小青","fact":"知道代号","start":"S01-2"},
                  {"kind":"伏笔","fact":"神秘的信封","start":"S01-1","end":"S01-3","payoff":"邮差是哥哥"},
                  {"kind":"持物","actor":"小青","fact":"拿着钥匙","start":"S01-1","end":"S01-2"}]})
    book=result["book"]
    first,second,third,next_season=[story.context(book,e) for e in book["episodes"]]
    assert "知道代号" not in str(first) and "知道代号" in str(second)
    assert "邮差是哥哥" not in str(second) and "邮差是哥哥" in str(third)
    assert "邮差是哥哥" not in str(next_season)
    assert next_season["season"]=="归乡" and "拿着钥匙" not in str(next_season)
    assert second["confirmedOpening"]=="右臂受伤" and "previousScript" not in second
    _,workflow=engine_workflow(request,validate_dispatch=False)
    nodes={n["output"]:n for n in workflow["nodes"]}
    assert "storyFacts" not in nodes["script.final"]
    assert "右臂受伤" in crew_fit.planning_context(nodes["shot.list"],{})
    assert "知道代号" not in str(nodes["character.sheet"])
    current=workflow_input_versions(request)
    assert current["shot.list:E02"]!=initial["shot.list:E02"]
    assert current["script.final:E02"]==initial["script.final:E02"]
    with pytest.raises(ValueError,match="已更新"):
        engine_workflow(dict(request,storyRevision=1))
    whole=story.director_view(story.project_path(KEY),dict(boardId="S01-1",directorScope="work"),"E01")
    assert "邮差是哥哥" in str(whole) and len(whole["facts"]["outline"])==4


def test_impact_preview_and_source_change_withhold_outdated_claims(work):
    work("save",version=1,patch={"details":{"S01-1":{"endingState":"衣服湿透"}},
        "events":[{"kind":"状态","fact":"湿衣","start":"S01-1"}]})
    response=work("preview",version=2,sources=[source(1,text="[场1] 房间\n@小青 没出门。")])
    assert response["book"]["events"][0]["pending"]
    assert "湿衣" not in str(story.context(response["book"],response["book"]["episodes"][1]))
    assert "衣服湿透" not in str(story.context(response["book"],response["book"]["episodes"][1]))
    assert "S01-2" in {item["id"] for item in response["impact"]}
    assert work()["book"]["version"]==2
    with pytest.raises(ValueError,match="已更新"):
        story.request(dict(action="save",seriesKey=KEY,version=1,patch={}))
    with pytest.raises(ValueError):
        story.request(dict(action="save",seriesKey=KEY,version=2,
                     patch={"events":[dict(kind="持物",start="S01-2",end="S01-1",fact="伞")]}))


def test_style_voice_and_explicit_overrides(work):
    folder=story.project_path(KEY)
    style=series_profiles.save(folder,dict(kind="style",name="海边",values={"stylePreset":"hk_film"}))
    voice=series_profiles.save(folder,dict(kind="voice",name="小青",values={"voice":"qing","voiceModel":"sapi"}))
    work("save",version=1,patch={"styleId":style["id"],"voiceIds":[voice["id"]]})
    req=planned(1)
    state=story.prepare(req,build_engine_plan(req["plan"]))
    node=dict(role="camera_operator",output="shot.video",params={})
    story.attach(state,node,{})
    assert node["styleBinding"]==style
    manual=dict(role="camera_operator",output="shot.video",params={},inputMode="manual")
    story.attach(state,manual,{})
    assert "styleBinding" not in manual
    locked=dict(role="camera_operator",output="shot.video",params={})
    story.attach(state,locked,{"stylePreset":"oil_painting"})
    assert "styleBinding" not in locked
    spoken=dict(role="dialogue_editor",output="shot.voice",params={"voiceModel":"sapi"})
    story.attach(state,spoken,{})
    assert spoken["voiceBindings"]==[voice]
    other=dict(role="dialogue_editor",output="shot.voice",params={"voiceModel":"tts-http"})
    story.attach(state,other,{})
    assert "voiceBindings" not in other and "storyWarning" in other


def test_planned_ending_stays_unverified(work):
    req=planned(1)
    plan=build_engine_plan(req["plan"])
    output={"script.final":{"scenes":[{"text":"末班车到了"}]},
            "shot.list":{"shots":[{"description":"手里拿着蓝伞"}]}}
    results={node["id"]:dict(type=node["artifact"],value=output[node["artifact"]],status="ready")
             for node in plan["nodes"] if node["artifact"] in output}
    story.report(story.project_path(KEY),req,plan,results)
    book=work()["book"]
    assert book["proposals"]["S01-1"]["end"]=="手里拿着蓝伞"
    assert "手里拿着蓝伞" not in str(story.context(book,book["episodes"][1]))


def test_analysis_requires_confirmation_and_never_writes(work,monkeypatch):
    calls=[]
    def chat(text,**opts):
        calls.append((text,opts))
        return SimpleNamespace(text=json.dumps({"summary":"片段摘要"}))
    monkeypatch.setattr("little_crew.runtime.director_dialogue.select_client",lambda _: SimpleNamespace(chat=chat))
    body=dict(seriesKey=KEY,action="analyze",unit="passage",source="原文",model="fixture")
    with pytest.raises(ValueError,match="确认"):
        story.request(body)
    assert not calls
    assert story.request(dict(body,confirmModelUse=True))=={"summary":"片段摘要"}
    assert len(calls)==1 and work()["book"]["version"]==1
    with pytest.raises(ValueError):
        story.request({"action":"read","seriesKey":"../escape"})


def test_review_detects_overlapping_wardrobe_and_open_threads(work):
    preview=work("preview",version=1,patch={"events":[
        dict(kind="造型", actor="小青", fact="蓝外套", start="S01-1", end="S01-2"),
        dict(kind="造型", actor="小青", fact="白外套", start="S01-2", end="S01-3"),
        dict(kind="伏笔", fact="蓝信封", start="S01-2")]})
    assert len(preview["warnings"])==2
    assert "E02" in str(preview["warnings"]) and "蓝信封" in str(preview["warnings"])
    assert work()["book"]["version"]==1


def test_prior_and_future_scope_versions(work):
    ctx={"request":{"episodeId":"E01"},"seriesKey":KEY,"boardId":"S01-1"}
    old=story.basis(ctx)
    work("save",version=1,patch={"events":[dict(kind="知情", actor="小青", fact="收到密信",start="S01-2")]})
    assert old==story.basis(ctx)
    work("save",version=2,patch={"globalInfo":dict(theme="寻亲")})
    assert old!=story.basis(ctx)


def test_no_story_facts_for_free_or_pinned_nodes(work):
    work("save",version=1,patch={"globalInfo":{"theme":"山海","visual":"水墨"}})
    req=planned(2)
    state=story.prepare(req,build_engine_plan(req["plan"]))
    for key in ["freeCreation","mediaRevision","adoptReference","seriesAssetId","textRevision"]:
        node=dict(role="artist", output="shot.image", params={}, **{key:True})
        story.attach(state,node,{})
        assert not node.get("storyFacts") and not node.get("projectStyle")
    actual=dict(role="artist", output="shot.image", params={})
    story.attach(state,actual,{})
    assert "水墨" in story.media_brief(actual)


def test_thirty_episode_chronology(tmp_path,monkeypatch):
    monkeypatch.setenv("LITTLE_CREW_SERIES_ROOT",str(tmp_path))
    sentences = "他走过长廊，回到车站。" * 890
    rows = [source(i,text=f"[场1] 驿站\n@林夏 第{i}天。\n{sentences}放下第{i}封信。") for i in range(1,31)]
    assert 280_000 < sum(len(s["script"]) for s in rows) <= 300_000
    story.request(dict(action="sync",seriesKey=KEY,sources=rows))
    response=story.request(dict(action="save",seriesKey=KEY,version=1,patch={
        "events":[dict(kind="伏笔",fact="信纸上的蓝墨水",start="S01-3",end="S01-20",payoff="寄信人是姐姐")]}))
    book=response["book"]
    assert len(book["episodes"])==30
    for i,row in enumerate(book["episodes"],1):
        facts=story.subset(story.context(book,row),"shot.list")
        assert ("寄信人是姐姐" in str(facts)) == (i==20)
        assert ("信纸上的蓝墨水" in str(facts)) == (3<=i<=20)
        assert row["index"]["segments"][-1]["end"]==len(rows[i-1]["script"])


def test_real_director_snapshot_and_role_receipt(work):
    from little_crew.runtime.crew_handoff import describe
    work("save",version=1,patch={"globalInfo":{"theme":"寻找灯塔","ending":"守塔人是父亲"},
        "details":{"S01-1":{"endingState":"已经登船"}},
        "events":[dict(kind="伏笔",fact="旧船票",start="S01-1",end="S01-3",payoff="守塔人是父亲")]})
    b=planned(2)
    api=ApiServer()
    status,session=api.route("POST","/v1/director/session",dict(
        projectId=KEY,episodeId="E02",context=dict(request=b["plan"],seriesKey=KEY,boardId="S01-2",edits={})))
    assert status in (200,201)
    snapshot=api.director_sessions._context_layers(session["id"],session["planVersion"],session["snapshot"],
        "准备第二集分镜",[],mode="chat",credential=None,fit=lambda data:data)
    facts=snapshot["L1"]["storyBibleUntrusted"]["facts"]
    assert facts["confirmedOpening"]=="已经登船" and "旧船票" in str(facts)
    assert "守塔人是父亲" not in str(snapshot)
    _,flow=engine_workflow(b,validate_dispatch=False)
    shot=next(n for n in flow["nodes"] if n["output"]=="shot.list")
    trace=describe(shot,{"status":"ready","value":{"shots":[]}},[],{},workflow_input_versions(b),{},"run")
    assert "confirmedOpening" in trace["story"]["fields"]
    assert "旧船票" not in str(trace["story"])
