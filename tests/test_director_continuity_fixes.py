"""Regression cases from the station dialogue, plus physical cut-state checks."""
from copy import deepcopy

import pytest

from little_crew.agent.shot_direction import normalize_direction
from little_crew.runtime.director_output import check_storyboard, cite_reply, source_map
from little_crew.runtime.episode_continuity import ledger
from little_crew.runtime.engine_node_cache import shot_signature
from little_crew.runtime.frame_constraints import constraints
from little_crew.runtime.frame_space import placements
from little_crew.runtime.generation_intent import ShotIntent
from little_crew.runtime.series_continuity import shot_look
from little_crew.runtime.shot_handoff import resolve_opening, state_facts
from little_crew.runtime.workflow_text_artifacts import apply_text_edit, editable_fields
from test_director_creation_eval import board, connected, stream_steps, run_turn, create
from test_episode_continuity import shot


@pytest.mark.parametrize("prompt",[
    "只给镜头表节点加一句要求「让钟声先于人物入画」。其他节点和连线保持原样，先给我预览。",
    "先给我预览。只给镜头表节点加一句要求「让钟声先于人物入画」。其他节点和连线保持原样。",
    "给镜头表节点追加一句“让钟声先于人物入画”。先预览。",
    "先预览，给镜头表节点追加一句“让钟声先于人物入画”。",
    "请先预览一下：给镜头表节点补充一句「让钟声先于人物入画」。",
])
def test_order_does_not_change_preview(board,monkeypatch,prompt):
    api,ctx=connected(board)
    target="shot.list:manual-board"
    ctx["edits"][target]={"prompt":"车站"}
    session=create(api,ctx)
    stream_steps(monkeypatch,"文本预览，仅追加一句。")
    state=run_turn(api,session,prompt)
    card,=state["pending"]
    assert card["planOnly"] and not card["autoApply"] and not card["autoRun"]
    assert card["diff"]==[dict(nodeId=target,label="附加提示词",before="车站",after="车站\n让钟声先于人物入画")]


@pytest.mark.parametrize("prompt",[
    "先预览，给镜头表节点追加一句“准备”。再删除终稿。",
    "先预览，别给镜头表节点追加一句“准备”。",
    "先预览，给镜头表节点追加一句“准备”。给终稿节点追加一句“结束”。",
])
def test_prose_not_authority_for_other_changes(board,monkeypatch,prompt):
    api,ctx=connected(board)
    stream_steps(monkeypatch,"文本预览")
    assert not run_turn(api,create(api,ctx),prompt)["pending"]


SOURCES=source_map([dict(id="S2",title="雾港设定集.md",documentId="doc",location="作品总纲 · v1 · 航道 · 第3行")])
def test_citation_uses_real_file_and_line():
    reply=cite_reply("出处：迷雾港设定集》v1 ·「航道」第 8 行（【S2】）。另见【S9】。",SOURCES)
    assert "《雾港设定集.md》" in reply and "第3行" in reply and "迷雾港" not in reply and "S9" not in reply
    assert "来源未核实" in reply
    assert cite_reply("故事名《回程票》【S2】",SOURCES)=="故事名《回程票》【S2】"


def test_correction_precedes_tokens(board,monkeypatch):
    from experiments.director_creation_eval import setup, CASES
    api,_=board
    session,_=setup(api,"library")
    stream_steps(monkeypatch,"三短一长，间隔七息。\n出处：迷雾港设定集》v2 · 航道第8行（【S2】）。")
    state=run_turn(api,session,CASES[7][2])
    answer=state["recent"][-1]["reply"]
    events=api.director_sessions.journal.events(session["id"],0)
    tokens="".join(e["text"] for e in events if e["kind"]=="token")
    assert "迷雾港" not in tokens and "《雾港设定集.md》" in answer and "第3行" in answer and tokens==answer


DRAFT="""【声音】汽笛。【画面】他转身离开，隔着车窗玻璃，她画的圈没有散。
【声音】列车门关闭。【画面】车窗上只剩下圈和站台的灯。玻璃这边的座位已经空了。
【声音】车轮声。【画面】玻璃恢复透亮，窗里映出她自己。"""


def test_chat_storyboard_keeps_structure(board,monkeypatch):
    api,ctx=connected(board)
    session=create(api,ctx)
    stream_steps(monkeypatch,DRAFT)
    state=run_turn(api,session,"直接写三行小分镜")
    expected=DRAFT.replace("玻璃这边的座位已经空了。","")
    assert state["recent"][-1]["reply"]==expected
    assert not state["pending"]


@pytest.mark.parametrize("change",["她起身，","她离座，","闪回，","换座，","片刻后，"])
def test_motivated_change_not_removed(change):
    draft=DRAFT.replace("车窗上只剩",change+"车窗上只剩")
    assert check_storyboard(draft,"分镜")[0]==draft


def test_physical_positions_reach_image_video_ledger_and_manual_edit():
    fact=dict(character="林",position="车窗内侧")
    a=shot(1,endFacts=[fact])
    b=shot(2)
    baseline=deepcopy([a,b])
    resolved=resolve_opening({},b,a)
    assert resolved["handoff"]["startFacts"]==[fact]
    assert "林位置：车窗内侧" in shot_look({},resolved)
    assert "林位置：车窗内侧" in ShotIntent(resolved,5,()).video("抬头",duration=5,audio=False)
    assert constraints(resolved)[0]["category"]=="action"
    assert placements(resolved)[0]["kind"]=="actor"
    assert ledger([a,b])[1]["facts"][0]["inherited"]
    assert [a,b]==baseline
    source={"shots":[a,b]}
    field=next(x for x in editable_fields("shot.list",source) if x["value"]=="车窗内侧")
    assert "人物位置" in field["label"]
    changed=apply_text_edit("shot.list",source,{field["id"]:"车窗外侧"})
    assert shot_signature(b,a)!=shot_signature(b,changed["shots"][0])
    assert [a,b]==baseline


def test_actor_and_prop_do_not_overwrite_each_other():
    ref={"propId":"Lin","prop":"信"}
    direction=normalize_direction(dict(startFacts=[dict(character="Lin",position="窗内"),dict(**ref,position="椅上")],
                                    propRefs=[ref]),5,["Lin"])
    assert len(direction["startFacts"])==2


@pytest.mark.parametrize("gap",[False,True])
def test_unsupported_move_is_advisory(gap):
    first=shot(1,endFacts=[dict(character="林",position="车厢内",pose="坐着")])
    last=shot(3,startFacts=[dict(character="林",position="站台",pose="站着")])
    seq=[first,*([dict(shot(2),characters=[],shotSize="insert")] if gap else []),last]
    issues=ledger(seq)[-1]["issues"]
    assert len(issues)==2 and all(i["level"]=="check" and i["previous"]==1 for i in issues)
    assert "林位置：站台" in state_facts(resolve_opening({},last,first))
    if not gap:
        assert any("站台" in note for note in resolve_opening({},last,first)["stagingWarnings"])


@pytest.mark.parametrize("mode",["jump","scene","declared","offscreen","manual","absent","explicit"])
def test_boundary_has_no_spurious_inheritance(mode):
    left=shot(1,endFacts=[dict(character="林",position="车窗内侧")])
    right=shot(2)
    node={}
    if mode=="jump":
        left["transition"]="jump_cut"
    if mode=="scene":
        right["sceneId"]="S2"
    if mode=="declared":
        right["direction"]["continuityChange"]="林已下车"
    if mode=="offscreen":
        left["direction"]["endFacts"][0]["position"]="画面右侧"
    if mode=="manual":
        node["inputMode"]="manual"
    if mode=="absent":
        right["characters"]=[]
    if mode=="explicit":
        right["direction"]["startState"]="林站在站台。"
    result=resolve_opening(node,right,left)
    assert not result.get("handoff",{}).get("startFacts")
    if mode!="explicit":
        assert not result.get("stagingWarnings")

def test_visual_comparison_includes_cut_contact_and_viewpoint():
    from little_crew.runtime.visual_continuity import comparison_prompt
    a=dict(shot(1,startState="长椅正面",endContact=["甲","乙","靠着","右肩"]),characters=["甲","乙"])
    b=dict(shot(2,startContact=["甲","乙","靠着","左肩"]),characters=["甲","乙"])
    pair=comparison_prompt(a,b,"clips")
    assert all(v in pair for v in ("右肩","左肩","长椅正面","eye_level","反打"))
    assert "右肩" not in comparison_prompt(a,b,"frames")


@pytest.mark.parametrize("text",[DRAFT.replace("他转身离开","她转身离开"),
                                 DRAFT.replace("玻璃这边的座位","他的座位")])
def test_other_person_empty_seat_or_actor_exit(text):
    assert check_storyboard(text,"分镜")[0]==text


def test_axis_change_and_motion_are_not_unmotivated_teleports():
    from little_crew.runtime.shot_handoff import location_conflict
    assert not location_conflict("画面左侧","画面右侧")
    assert not location_conflict("车窗内侧","走到站台")
    assert location_conflict("车窗内侧","车窗外侧")
    assert location_conflict("长椅左侧","长椅右侧")
    assert not location_conflict("窗内","窗户里面")
