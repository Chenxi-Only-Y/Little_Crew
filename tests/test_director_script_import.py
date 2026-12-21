"""Binding an episode manuscript to an existing manual final node never rebuilds the graph."""
from copy import deepcopy
import json
from uuid import uuid4

import pytest

from little_crew.runtime import director_dialogue, director_knowledge, workflow_text_artifacts as artifacts
from little_crew.runtime.engine_canvas import build_engine_plan, engine_workflow
from test_director_creation_eval import board, connected, stream_steps, run_turn, create
from test_director_sessions import message, approval, path


TEXT = """# 雾灯
## 第 002 集　渡口
### 01　外景·候船室　夜　｜　00–02 秒
汽笛响起。
**阿青**（压低声音）　你听见了吗？
**笃。**
### 02　内景·钟楼　夜　｜　02–10 秒
**阿照**　听见了。
**阿照**　听见了。
"""
FILE = dict(name="05_第一季_第002集_渡口.md",kind="text",text=TEXT)
FINAL = "script.final:manual-final"


def test_direct_upload_card_and_confirm(board,monkeypatch,tmp_path):
    api,ctx=connected(board)
    session=create(api,ctx)
    original=deepcopy(ctx)
    monkeypatch.setattr(director_dialogue,"select_client",lambda *_:pytest.fail("unexpected model selection"))
    args=dict(attachments=[FILE],preferModel=True,workflowVersion=2,automation="authorized")
    status,card=message(api,session,"第二集剧本",**args)
    assert status==200 and card["scriptImport"] and not card["autoRun"] and not card["autoApply"]
    assert "2 场" in card["diff"][0]["after"] and "3 句" in card["diff"][0]["after"]
    assert not list(tmp_path.rglob("text_revisions/*.json"))
    assert message(api,session,"第二集剧本",**args)[1]["id"]==card["id"]
    assert approval(api,session,card,automatic=True)[0]==403
    status,change=approval(api,session,card)
    assert status==200 and change["op"]=="edit" and change["request"]==ctx["request"]
    assert approval(api,session,card)[1]["scriptArtifact"]==change["scriptArtifact"]
    revision=change["scriptArtifact"]["revisionId"]
    assert len(list(tmp_path.rglob("text_revisions/*.json")))==1
    assert change["edits"][FINAL]=={**original["edits"][FINAL],"textRevision":revision}
    assert approval(api,session,card,"applied",context=ctx)[0]==409
    current={**ctx,"edits":change["edits"]}
    assert approval(api,session,card,"applied",context=current)[0]==200
    assert ctx==original and not api.runs.all()
    plan=build_engine_plan(ctx["request"])
    _,flow=engine_workflow(dict(plan=ctx["request"],edits=current["edits"],seriesKey=ctx["seriesKey"],
        boardId=ctx["boardId"],confirmedHash=plan["hash"]),validate_dispatch=False)
    assert next(n for n in flow["nodes"] if n["id"]==FINAL)["textRevision"]==revision


@pytest.mark.parametrize("target,expected",[(FINAL,True),("shot.list:manual-board",False)])
def test_model_target_is_not_a_user_mention(board,monkeypatch,target,expected):
    api,ctx=connected(board)
    session=create(api,ctx)
    stream_steps(monkeypatch,("edit_canvas",dict(decision=dict(action="plan",scope="episode",
        goal="将上传原文绑定为终稿",confidence=92,targets=[target]),
        operations=[dict(op="plan",useUploadedScript=True,scriptMode="direct")])))
    state=run_turn(api,session,"帮我把附件原样放到已有终稿，不要改编。",[FILE])
    if expected:
        card,=state["pending"]
        assert card["scriptImport"] and not card["autoRun"]
    else:
        assert not state["pending"]
        assert "解除引用" not in state["recent"][-1]["reply"]


@pytest.mark.parametrize("msg,file",[
    ("第一集剧本",FILE),
    ("第二集剧本",dict(FILE,name="第一季_第003集.md")),
    ("第二集剧本",dict(FILE,name="第二季_第002集.md")),
    ("第二集剧本",dict(FILE,text=TEXT.replace("002","005"))),
])
def test_wrong_destination_is_blocked(board,msg,file):
    api,ctx=connected(board)
    session=create(api,ctx)
    code,result=message(api,session,msg,attachments=[file],workflowVersion=2)
    assert code==200 and result["kind"]=="clarification" and "不一致" in result["reply"]
    assert not api.director_sessions.state(session["id"])["pending"]


def test_reuses_same_version_attachment_after_old_error(board):
    api,ctx=connected(board)
    session=create(api,ctx)
    api.director_sessions.journal.emit(session["id"],dict(kind="user",messageId=uuid4().hex,
        message="第二集剧本",attachments=[FILE],planVersion=session["planVersion"]))
    api.director_sessions.journal.emit(session["id"],dict(kind="result",value=dict(kind="clarification",reply="旧错误")))
    code,card=message(api,session,"直接作为终稿",workflowVersion=2)
    assert code==200 and card["scriptImport"] and FILE["name"] in card["reply"]
    assert approval(api,session,card,"reject")[0]==200
    assert not api.runs.all()


def test_no_cross_target_or_unclear_attachment(board):
    api,ctx=connected(board)
    ctx.update(directorScope="node",selected="shot.list:manual-board")
    s=create(api,ctx)
    result=message(api,s,"本集剧本",workflowVersion=2,attachments=[FILE])[1]
    assert result["kind"]=="clarification"
    ctx.update(directorScope="auto")
    s=create(api,ctx)
    code,result=message(api,s,"本集剧本",workflowVersion=2,attachments=[FILE,dict(FILE,name="other.md")])
    assert code==200 and result["kind"]=="clarification" and not api.director_sessions.state(s["id"])["pending"]


def test_timed_markdown_and_speech():
    assert director_knowledge.describe(FILE)["category"]=="script"
    scenes=artifacts.script_for_edit(TEXT,"E02")["scenes"]
    assert len(scenes)==2 and "雾灯" in scenes[0]["text"] and "00–02 秒" in scenes[0]["heading"]
    assert scenes[0]["dialogue"]==[{"character":"阿青","line":"你听见了吗？"}]
    assert scenes[1]["dialogue"]==[dict(character="阿照",line="听见了。")]*2
    assert director_knowledge.describe(dict(FILE,text="### 01　城市地图\n北门",name="说明.md"))["category"]!="script"


def _library_fixture(board):
    from little_crew.runtime.story_bible import project_path
    api,ctx=connected(board)
    ctx["edits"][FINAL]={"prompt":"保留对白，突出渡口的雾","model":"mock-text"}
    return api,ctx,project_path(ctx["seriesKey"])


@pytest.mark.parametrize("text",["这个是第二集剧本","从资料库采用本集剧本","直接作为终稿"])
def test_archived_original_does_not_need_reattaching(board,monkeypatch,text):
    api,ctx,series=_library_fixture(board)
    session=create(api,ctx)
    director_knowledge.store(series,[FILE,dict(FILE,name="本季故事线.md",text="第二集 另一份简报")],ctx)
    monkeypatch.setattr(director_dialogue,"select_client",lambda *_:pytest.fail("paid call"))
    status,card=message(api,session,text,workflowVersion=2,preferModel=True,automation="authorized")
    assert status==200 and card["scriptImport"] and FILE["name"] in card["reply"]
    assert not card["autoRun"] and card["planOnly"]
    assert approval(api,session,card,automatic=True)[0]==403
    status,change=approval(api,session,card)
    assert status==200 and change["request"]==ctx["request"]
    assert change["edits"][FINAL]==dict(ctx["edits"][FINAL],textRevision=change["scriptArtifact"]["revisionId"])
    assert len(change["scriptArtifact"]["value"]["scenes"])==2
    assert not api.runs.all()


def test_choose_version_and_expire_old_library_card(board):
    api,ctx,series=_library_fixture(board)
    session=create(api,ctx)
    director_knowledge.store(series,[FILE,dict(FILE,name="另一版E02.md",text=TEXT.replace("渡口","老桥"))],ctx)
    _,result=message(api,session,"从资料库采用本集剧本",workflowVersion=2)
    assert result["kind"]=="clarification" and len(result["choices"])==2
    choice=result["choices"][0]["message"]
    code,card=message(api,session,choice,workflowVersion=2,key="choice")
    assert code==200 and card["scriptImport"]
    director_knowledge.store(series,[dict(FILE,text=TEXT+"\n新内容")],ctx)
    assert approval(api,session,card)[0]==409
    _,reply=message(api,session,choice,workflowVersion=2,key="expired")
    assert reply["kind"]=="clarification" and "变化" in reply["reply"]


@pytest.mark.parametrize("other",[
    dict(FILE,name="第一季_第001集.md"),dict(FILE,name="第二季_第002集.md"),
    dict(FILE,name="第002集 · 1-2.md"),dict(FILE,name="故事总纲.md",text="第二集大纲"),
    dict(FILE,name="未注明集号的剧本.md",text="[场1] 渡口\n今晚有雾。"),
])
def test_never_adopt_unrelated_script_or_partial_document(board,other):
    api,ctx,series=_library_fixture(board)
    director_knowledge.store(series,[other],ctx)
    session=create(api,ctx)
    code,reply=message(api,session,"从资料库采用本集剧本",workflowVersion=2)
    assert code==200 and reply["kind"]=="clarification" and not api.director_sessions.state(session["id"])["pending"]


def test_prompt_is_not_a_manuscript(board):
    from little_crew.runtime.director_script_import import require_final_source
    api,ctx=connected(board)
    ctx["edits"][FINAL]={"model":"mock-text","prompt":"写成一集"}
    plan=build_engine_plan(ctx["request"])
    request=dict(plan=ctx["request"],seriesKey=ctx["seriesKey"],boardId=ctx["boardId"],
                 edits=ctx["edits"],confirmedHash=plan["hash"],target=FINAL)
    _,flow=engine_workflow(request,validate_dispatch=False)
    with pytest.raises(ValueError,match="缺少原文"):
        require_final_source(flow,[FINAL])
    require_final_source(flow,["shot.list:manual-board"])
    node=next(n for n in flow["nodes"] if n["id"]==FINAL)
    require_final_source({"nodes":[dict(node,sourceText="一座渡口")],"edges":[]},[FINAL])
    require_final_source({"nodes":[dict(node,textRevision="123")],"edges":[]},[FINAL])
    require_final_source({"nodes":[node],"edges":[dict(to=FINAL,label="script.draft")]},[FINAL])
    assert not api.runs.all()
