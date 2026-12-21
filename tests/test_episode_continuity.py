"""Whole-episode continuity. Replays only recorded inputs and local engine paths."""
from copy import deepcopy

import pytest

from little_crew.agent.shot_direction import normalize_direction
from little_crew.api.server import ApiServer
from little_crew.runtime import crew_handoff, crew_lineage, engine_canvas
from little_crew.runtime.episode_continuity import hashes, ledger, snapshot
from little_crew.runtime.shot_handoff import resolve_opening
from little_crew.runtime.workflow_text_artifacts import apply_text_edit, editable_fields

PROP = {"propId": "key", "prop": "铜钥匙"}
LEFT = {**PROP, "character": "林", "hand": "left"}
RIGHT = dict(LEFT, hand="right")


def shot(n, **direction):
    return dict(shotId=f"B{n}",sceneId="S1",description=f"第 {n} 镜",characters=["林"],
                cameraAngle="eye_level",shotSize="medium",cameraMovement="static",action="stand",
                durationSec=5,direction=dict(continuesPrevious=n>1,**direction))


def episode():
    prior = shot(1,endHoldings=[LEFT],endFacts=[dict(character="林",hair="湿发",wardrobe="外套",injury="伤口"),
        dict(**PROP,propState="完好")],endLight=dict(source="门灯",state="on"))
    insert = dict(shot(2),characters=[],shotSize="insert")
    after = shot(3,startHoldings=[RIGHT],startFacts=[dict(character="林",hair="干发")],
                 openingLight=dict(source="门灯",state="off"))
    return [prior,insert,after]


def expanded(rows):
    request=dict(episodeId="E01",script="[场1] 走廊\n@林 等车。",products=["shot.image","shot.video"],
                 shotMode="storyboard",productionScenes=[dict(id="S1",index=1,heading="走廊",characters=["林"],text="等车。")])
    start=engine_canvas.build_engine_plan(request)
    update=engine_canvas.reconcile_storyboard(request,start,dict(value=dict(shots=rows)))
    return dict(plan=update["request"],confirmedHash=update["plan"]["hash"],shots=rows),update["plan"]


def test_gap_facts_keep_provenance_without_fabricating_media_or_prompts():
    rows = episode()
    before = deepcopy(rows)
    report = ledger(rows)
    assert rows == before
    assert {f["field"] for f in report[1]["facts"]} == {"light"}
    assert report[1]["facts"][0]["inherited"] is True
    assert not resolve_opening({},rows[2],rows[1]).get("handoff")
    assert len(report[2]["issues"]) == 3
    assert all(i["previous"]==1 and i["level"]=="check" for i in report[2]["issues"])
    assert any(f.get("last")=="湿发" and f["start"]=="干发" for f in report[2]["facts"])
    assert any(f.get("last")=="林 · 左手" and f["start"]=="林 · 右手" for f in report[2]["facts"])
    assert not any(f.get("start")=="伤口" for f in report[2]["facts"])
    trace=crew_handoff.describe(dict(id="board",output="shot.list",role="storyboard_artist"),
        dict(status="ready",value=dict(shots=rows)),[],{},{"board":"v"},{},"r")
    route=trace["coordination"][0]
    assert route["reviewer"]=="场记" and route["shotId"]=="B3" and not route["needsDecision"]


@pytest.mark.parametrize("mode", ["time","jump","new_scene","planned","clear"])
def test_break_and_deliberate_change(mode):
    rows=episode()
    if mode=="time":
        rows[1]["direction"]["continuesPrevious"]=False
    elif mode=="jump":
        rows[0]["transition"]="jump_cut"
    elif mode=="new_scene":
        rows[2]["sceneId"]="S2"
    elif mode=="planned":
        rows[2]["direction"]["continuityChange"]="雨后吹干头发，主动换手并关灯"
    else:
        rows[1]=shot(2,startHoldings=[LEFT],endHoldings=[])
        rows[2]=shot(3,startHoldings=[RIGHT])
    record=ledger(rows)[2]
    assert not record["issues"]
    assert record["at"] == 10


def test_authored_emotion_is_not_inherited_as_a_permanent_pose():
    props = dict(appearance="短发",hair="雨水打湿",emotion="犹豫",relationship="还不认识")
    d=normalize_direction(dict(endFacts=[dict(character="林",**props),dict(**PROP,propState="断裂")],
        propRefs=[PROP],endHoldings=[],continuityChange="回忆结束"), 5, ["林"])
    assert d["endHoldings"]==[] and d["continuityChange"]=="回忆结束"
    a=shot(1,**d)
    b=shot(2,propRefs=[PROP])
    record=ledger([a,b])[1]
    assert any(f["field"]=="relationship" and f.get("last")=="还不认识" and not f.get("start") for f in record["facts"])
    assert any(f["field"]=="propState" and f.get("start")=="断裂" for f in record["facts"])


def test_adding_an_explanation_only_updates_log_and_not_media_identity():
    rows = episode()
    fields = editable_fields("shot.list", {"shots":rows})
    index = [f for f in fields if f["label"].endswith("切点变化依据")][-1]["id"]
    assert "continuityChange" not in rows[2]["direction"]
    changed = apply_text_edit("shot.list", {"shots":rows}, {index:"林在空镜期间换手、吹干头发并关灯。"})
    assert hashes(changed["shots"]) == hashes(rows)
    assert not ledger(changed["shots"])[2]["issues"]
    cleared = apply_text_edit("shot.list", changed, {index:""})
    assert ledger(cleared["shots"])[2]["issues"]


def test_only_consumers_of_changed_shots_and_whole_list_go_stale():
    rows=episode()
    changed=deepcopy(rows)
    changed[2]["description"]="更近一点"
    stamps, current = hashes(rows), hashes(changed)
    source=dict(id="board",output="shot.list",role="storyboard_artist")
    board=dict(type="shot.list",status="ready",value=dict(shots=rows),shotHashes=stamps,contentHash="old")
    records={}
    for node_id,ids in [("first",["B1"]),("third",["B3"]),("pair",["B2","B3"]),("review",[])]:
        node=dict(id=node_id,role="camera_operator",output="shot.video" if ids else "continuity.report")
        if ids:
            node["shotIdentity"]={"id":ids[0]}
        if len(ids)>1:
            node["pairedShot"]={"id":ids[1]}
        result=dict(status="ready",value={})
        result["handoff"]=crew_handoff.describe(node,result,[source],{"board":board},{node_id:"v"},{},"run")
        records[node_id]=result
    records["board"]=dict(board,contentHash="new",shotHashes=current,value=dict(shots=changed))
    assert crew_lineage.stale_inputs(records)=={key:["board"] for key in ("third","pair","review")}
    records["board"]["status"]="failed"
    assert "first" in crew_lineage.stale_inputs(records)


def test_read_only_preview_and_snapshot_reject_stale_input(monkeypatch,tmp_path):
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path/"runs"))
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path/"outputs"))
    api=ApiServer()
    shots=[shot(1,endHoldings=[LEFT]),shot(2,propRefs=[PROP]),shot(3)]
    body,plan=expanded(shots)
    status,report=api.route("POST","/v1/episode-continuity",body)
    assert status==200 and len(report["rows"])==3, report
    assert api.route("POST","/v1/episode-continuity",dict(body,confirmedHash="expired"))[0]==400
    mutated=deepcopy(shots)
    mutated[0]["description"]="另一份稿"
    with pytest.raises(ValueError,match="不一致"):
        snapshot(dict(body,shots=mutated))
    key=next(n["id"] for n in plan["nodes"] if n["artifact"]=="shot.list")
    data=dict(episodeId="E01",shots=shots,totalSeconds=15,shotCount=3)
    field=next(f for f in editable_fields("shot.list",data) if f["value"]=="第 3 镜")
    edit=dict(plan=body["plan"],confirmedHash=plan["hash"],nodeId=key,boardId="log-test",base=data,
              changes={field["id"]:"回到车站"})
    status,preview=api.route("POST","/v1/engine-text-artifact",dict(edit,previewOnly=True))
    assert status==200 and preview["changed"]==["B3"] and "revisionId" not in preview, preview
    assert not list(tmp_path.rglob("text_revisions/**/*.json"))
    status,saved=api.route("POST","/v1/engine-text-artifact",edit)
    assert status==200 and saved["shotHashes"]==preview["shotHashes"] and len(saved["executionPlans"])==3
    before=engine_canvas.workflow_input_versions(body)
    after=engine_canvas.workflow_input_versions(dict(plan=saved["replan"]["request"],confirmedHash=saved["replan"]["plan"]["hash"],
        edits={key:dict(textRevision=saved["revisionId"])}))
    for n in plan["nodes"]:
        if n["artifact"] in ("shot.image","shot.video"):
            assert (before[n["id"]] == after[n["id"]]) == (n["shotIdentity"]["id"] != "B3")


def test_preflight_blocks_even_planned_contradiction():
    broken=shot(1,startState="林左手空着。",startHoldings=[LEFT],continuityChange="剧情变化")
    issue,=ledger([broken])[0]["issues"]
    assert issue["level"]=="block" and "空手" in issue["reason"]
    with pytest.raises(ValueError,match="重复"):
        hashes([broken,broken])


def test_block_before_render_does_not_block_other_shots(tmp_path):
    from PIL import Image
    from little_crew.runtime.node_workflow import execute_node_workflow
    from little_crew.runtime.engine_node_cache import _restore
    from little_crew.runtime.generation_preview import generation_preview
    broken = shot(1, startState="林左手空着。", startHoldings=[LEFT])
    listing = _restore("shot.list", dict(episodeId="E01", shots=[broken, shot(2)], totalSeconds=10))
    rows = listing.as_dict()["shots"]
    body, plan = expanded(rows)
    board = next(n["id"] for n in plan["nodes"] if n["artifact"] == "shot.list")
    first, second = [n["id"] for n in plan["nodes"] if n["artifact"] == "shot.image"]
    body.update(edits={board: {"textRevision": "a"*32}})
    with pytest.raises(ValueError, match="空手"):
        generation_preview(dict(body, target=first, shot=rows[0]))
    picture = tmp_path / "frame.png"
    Image.new("RGB", (96,64), "blue").save(picture)
    calls = []
    def render(payload):
        calls.append(payload["prompt"])
        return picture
    for key in (first, second):
        _, flow = engine_canvas.engine_workflow(dict(body, target=key), validate_dispatch=False)
        result = execute_node_workflow(flow, media_root=tmp_path/"media", cache_dir=tmp_path/"cache",
            render_image=render, text_revisions={board: listing})["nodes"][key]
        if key == first:
            assert result["status"] == "blocked" and "空手" in result["error"] and not calls
        else:
            assert result["status"] == "ready" and len(calls) == 1, result
