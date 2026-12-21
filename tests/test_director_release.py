"""Regression for mixed documents, mistaken uploads, real composer mentions and revocation."""
from copy import deepcopy
from uuid import uuid4

import pytest

from little_crew.runtime import director_dialogue, director_knowledge, story_bible
from test_director_creation_eval import board, connected, create
from test_director_script_import import FILE, FINAL, TEXT
from test_director_sessions import approval, message


SHOT="shot.list:manual-board"
F=dict(kind="node",name="终稿剧本",mention="终稿剧本",nodeId=FINAL)
B=dict(kind="node",name="镜头表",mention="镜头表",nodeId=SHOT)


@pytest.fixture
def session(board,monkeypatch):
    api,ctx=connected(board)
    s=create(api,ctx)
    monkeypatch.setattr(director_dialogue,"select_client",lambda *a,**kw:pytest.fail("unexpected billing"))
    def send(text,files=(),**options):
        status,reply=message(api,s,text,key=uuid4().hex,attachments=list(files),
                             workflowVersion=2,automation="authorized",preferModel=True,**options)
        assert status==200 and not api.runs.all(),reply
        return reply
    return api,s,ctx,send


@pytest.mark.parametrize("heading",["第一集 错稿","第2季 第2集","S02_E02","S02E02","S02-E02","E001",
                                    "   ## 第一集","【第一集】","第二季","第一季_第1集","第 1 集 · 一","**第一集**"])
@pytest.mark.parametrize("ext",["txt","docx","pdf","md"])
def test_wrong_heading_anywhere(session,heading,ext):
    api,s,ctx,send=session
    bad=dict(FILE,name="原稿."+ext,text=TEXT+"\n"*12+heading+"\n另一集正文。")
    r=send("@终稿剧本 本集剧本",[bad,F])
    assert r["kind"]=="clarification" and "不一致" in r["reply"]
    assert not api.director_sessions.state(s["id"])["pending"]


@pytest.mark.parametrize("line",["阿宁：第一集的事你还记得吗？","**她**：第二季再说。","【甲】说起第三集。"])
def test_lines_not_headings(session,line):
    api,s,ctx,send=session
    assert send("本集剧本",[dict(FILE,text=TEXT+line)])["scriptImport"]


@pytest.mark.parametrize("where",["从资料库采用本集剧本","把资料库里的本集剧本直接作为终稿","采用资料库中的剧本"])
@pytest.mark.parametrize("prefix",["","@终稿剧本 "])
def test_reference_is_target_not_input(session,where,prefix):
    api,s,ctx,send=session
    short=dict(FILE,text="## 第二集 渡口\n### 01 外景 渡口 夜\n林乔拿起雨伞。\n林乔：雨停了。")
    director_knowledge.store(story_bible.project_path(ctx["seriesKey"]),[short],ctx)
    card=send(prefix+where,[F] if prefix else [])
    assert card["scriptImport"] and card["planOnly"] and not card["autoRun"]
    assert approval(api,s,card,automatic=True)[0]==403
    status,r=approval(api,s,card)
    assert status==200 and r["edits"][FINAL]["textRevision"]==r["scriptArtifact"]["revisionId"]
    assert r["edits"][FINAL]["prompt"]==ctx["edits"][FINAL]["prompt"]
    assert r["request"]==ctx["request"] and "雨停了" in str(r["scriptArtifact"]["value"])
    assert approval(api,s,card,"applied",context=ctx)[0]==409
    assert approval(api,s,card,"applied",context=dict(ctx,edits=r["edits"]))[0]==200


@pytest.mark.parametrize("command",["刚刚那份剧本我传错了，取消这张待确认卡，别再用它。",
                                    "撤回方案","取消刚才的计划","拒绝这张卡片","手动拒绝"])
def test_withdrawal_preserves_history_not_permission(session,command):
    api,s,ctx,send=session
    card=send("第二集剧本",[FILE])
    if command=="手动拒绝":
        assert approval(api,s,card,"reject")[0]==200
    else:
        assert send(command)["discardedIds"]==[card["id"]]
    assert approval(api,s,card)[0]==409
    assert not send("直接作为终稿").get("scriptImport")
    assert "没有" in send("现在还有哪些待确认的操作？")["reply"]
    assert send("本集剧本",[FILE])["id"]!=card["id"]


def test_latest_preview_only(session):
    api,s,ctx,send=session
    old=send("本集剧本",[FILE])
    repeat=send("本集剧本",[FILE])
    new=send("本集剧本",[dict(FILE,name="第2集新稿.txt",text=TEXT.replace("渡口","夜航"))])
    for prev in (old,repeat):
        assert approval(api,s,prev)[0]==409
    assert [x["id"] for x in api.director_sessions.state(s["id"])["pending"]]==[new["id"]]
    assert approval(api,s,new)[0]==200


def test_targets_do_not_supersede_each_other(session):
    api,s,ctx,send=session
    card=send("本集剧本",[FILE])
    local=send("@镜头表 只在这个节点加一句「远处传来脚步声」，预览一下。",[B])
    assert local["kind"]=="proposal" and local["planOnly"] and not local["autoRun"]
    assert "2 张" in send("取消这张卡")["reply"]
    assert len(api.director_sessions.state(s["id"])["pending"])==2
    assert approval(api,s,card,"reject")[0]==200
    code,r=approval(api,s,local)
    assert code==200 and r["edits"][SHOT]["prompt"]=="远处传来脚步声"
    assert r["request"]==ctx["request"] and r["edits"][FINAL]==ctx["edits"][FINAL]


def test_preflight_local_actions(session):
    api,s,ctx,send=session
    original=deepcopy(ctx)
    assert "引用" in send("@镜头表 你顺手把终稿剧本的描述改成大雨吧。",[B])["reply"]
    assert "正文" in send("把终稿剧本跑起来吧。")["reply"]
    assert "费用" in send("刚才视频生成成功了吗？花了多少钱？")["reply"]
    assert "同时" in send("从资料库采用本集剧本",[FILE])["reply"]
    assert not api.director_sessions.state(s["id"])["pending"] and original==ctx


@pytest.mark.parametrize("msg",["我没看到任何视频结果，是不是已经扣了费用？","刚才视频生成成功了吗？花了多少钱？"])
def test_missing_invoice_not_zero(session,msg):
    api,s,ctx,send=session
    result=send(msg)
    assert "账单" in result["reply"] and "无法确认" in result["reply"]


def test_replaced_message_replay_no_live_card(session):
    api,s,ctx,send=session
    def repeat():
        return message(api,s,"本集剧本",key="same",attachments=[FILE],workflowVersion=2)[1]
    old=repeat()
    assert old["scriptImport"] and repeat()["id"]==old["id"]
    new=send("本集剧本",[dict(FILE,text=TEXT+"车停了。")])
    assert "失效" in repeat()["reply"]
    assert approval(api,s,old)[0]==409
    assert approval(api,s,new)[0]==200
    assert "回执" in send("本集剧本",[FILE])["reply"]


def test_wrong_upload_cancels_only_script(session):
    api,s,ctx,send=session
    c=send("本集剧本",[FILE])
    preview=send("@镜头表 只在这个节点加一句「雨声」，预览一下。",[B])
    assert send("稿子传错了，撤回上一个")["discardedIds"]==[c["id"]]
    assert [x["id"] for x in api.director_sessions.state(s["id"])["pending"]]==[preview["id"]]


def test_expression_placeholder_not_visible(board,monkeypatch):
    from test_director_creation_eval import run_turn,stream_steps
    api,ctx=connected(board)
    s=create(api,ctx)
    stream_steps(monkeypatch,"[[aora:状态]] 还没有镜头。")
    state=run_turn(api,s,"本集有什么镜头？")
    assert state["recent"][-1]["reply"]=="还没有镜头。"


def test_no_history_pause(session):
    api,s,ctx,send=session
    assert "未暂停" in send("帮我暂停刚才那个任务。")["reply"]


def test_literal_adoption_with_mention(session):
    api,s,ctx,send=session
    assert send("@终稿剧本 这是本集终稿，原文直接用，不改写。",[F,FILE])["scriptImport"]


def test_audio_visual_pairs():
    from little_crew.runtime.director_output import check_storyboard
    text="【声音】风\n【画面】落叶\n\n【声音】雨\n【画面】雨伞"
    assert check_storyboard(text,"两行分镜")[0].splitlines()==["【声音】风 【画面】落叶","【声音】雨 【画面】雨伞"]
    assert check_storyboard(text,"逐字保留原文分镜")[0]==text


def test_existing_manuscript_help(session):
    api,s,ctx,send=session
    r=send("不是让你编。我要用已经写好的稿子，怎么放进去？")
    assert "采用为终稿" in r["reply"] and "不会自动合并" in r["reply"]
    assert not api.director_sessions.state(s["id"])["pending"]
