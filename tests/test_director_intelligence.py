"""Offline director acceptance corpus. Fixtures use fictional material and no paid endpoints."""
from types import SimpleNamespace
import json
import uuid

import pytest

from little_crew.api.server import ApiServer
from little_crew.models.token_budget import request_tokens
from little_crew.runtime import director_cognition as skills, director_knowledge as kb, director_policy as policy
from little_crew.runtime import story_bible, director_retrieval as rag, director_dialogue


def attachment(name="创作总纲.md",text="## 01 城市\n禁止在月亮升起前开启城门。"):
    return {"kind":"text","name":name,"text":text}


def session(api,project,scope="auto",board="e1"):
    context={"request":{"episodeId":"E01","manual":True},"edits":{},"boardId":board,
             "directorScope":scope,"seriesKey":project}
    status,record=api.route("POST","/v1/director/session",dict(projectId=project,episodeId="E01",context=context))
    assert status in (200,201),record
    def send(text,files=(),key=None):
        body=dict(message=text,attachments=list(files),workflowVersion=2,preferModel=True,
                  expectedPlanVersion=record["planVersion"],idempotencyKey=key or uuid.uuid4().hex)
        status,value=api.route("POST","/v1/director/"+record["id"]+"/message",body)
        assert status==200,value
        return value
    send.id=record["id"]
    send.version=record["planVersion"]
    return send


@pytest.fixture
def studio(tmp_path,monkeypatch):
    for key,name in (("OUT_ROOT","outputs"),("RUNS_DIR","runs"),("SERIES_ROOT","series"),("CONFIG_DIR","config")):
        monkeypatch.setenv("LITTLE_CREW_"+key,str(tmp_path/name))
    def forbid(*a,**kw):
        pytest.fail("An offline import must not invoke a model")
    monkeypatch.setattr(director_dialogue,"select_client",forbid)
    api=ApiServer()
    key=str(uuid.uuid4())
    return api,key,story_bible.project_path(key),session(api,key)


@pytest.mark.parametrize(("category","label"), [
    ("cast","角色小传"),("cast","人物关系"),("cast","五人角色与结盟逻辑"),("cast","主角团"),
    ("world","创作总纲"),("world","世界观"),("world","世界规则"),("world","创作边界"),
    ("arc","分集梗概"),("arc","三季500集故事线"),("arc","分卷结构"),("arc","季纲"),
    ("visual","美术概念"),("visual","场景设定"),("visual","服装造型"),("visual","灯光与色调"),
    ("thread","伏笔回收表"),("thread","暗线"),("thread","线索表"),("thread","揭晓顺序"),
    ("script","剧本终稿"),("script","对白台本"),("novel","小说原文"),("novel","原著章节"),
    ("camera","动作设计"),("camera","分镜表"),("sound","音色"),("review","审片报告"),
])
@pytest.mark.parametrize("source",["filename","heading"])
def test_document_semantics(category,label,source):
    item=attachment(label+".md" if source=="filename" else "资料.txt",
                    "# "+(label if source=="heading" else "概览")+"\n## 01 约定\n一封信。\n## 02 冬天")
    assert kb.describe(item)["category"]==category


@pytest.mark.parametrize("message",[
    "吸收","先读完","学习","请消化这些资料","帮我吸收附件","把这批文档归档","先熟悉这些材料",
    "收入资料库，记住","纳入项目资料","整理成作品圣经","保存为资料并入库","通读所有文档",
    "把这些设定存入资料库","作为后续项目资料","只吸收，不要生成","先吸收，禁止创建节点",
    "读一下","把这个作为背景资料","把上传资料归档","把这些收录起来","把这几个文件记到作品圣经",
    "仅学习，先不要跑","先建立项目知识库","消化一下世界观","重新吸收上次资料",
])
def test_material_request_has_no_canvas_or_paid_side_effect(studio,message):
    api,key,root,send=studio
    rows=[attachment(),attachment("角色设定.md","## 01 外形\n白外套"),attachment("伏笔回收表.md")]
    info=send(message,rows)
    assert "确认吸收" in str(info) and "3 份" in info["reply"]
    assert not kb.records(root) and not api.runs.all()
    assert not api.route("GET",f"/v1/director/{send.id}/state",{})[1]["pending"]


@pytest.mark.parametrize("name,topics",[
    ("project-understanding",("主题","世界观","整部","全剧")),
    ("material-intake",("资料","附件","上传","学习")),
    ("story-bible",("长期设定","作品圣经","项目知识","创作规范")),
    ("narrative-planning",("分集","剧本","续写","大纲")),
    ("character-management",("角色","外貌","人设","换装")),
    ("visual-direction",("画风","配色","构图","灯光")),
    ("continuity",("上集","知情","回收","穿帮")),
    ("cinematography",("机位","分镜","推拉运镜","特写")),
    ("performance",("表演","情绪","打斗","动作")),
    ("workflow-design",("接线","编排","画布","工作流")),
    ("model-routing",("模型","图生视频","通道","参考图")),
    ("crew-delegation",("剧组","派活","协作","岗位")),
    ("editing",("声音","剪辑","配音","字幕")),
    ("quality-control",("重拍","返修","审片","穿模")),
    ("recovery",("取回","恢复","中断","重新下载")),
])
@pytest.mark.parametrize("index",range(4))
def test_skills_are_selected_by_subject(name,topics,index):
    goal=skills.decide(f"帮我看看{topics[index]}的问题")
    assert name in goal["skills"] and goal["guidance"] and goal["roles"]


@pytest.mark.parametrize("text",["你好","你好呀","您好","你是谁","你能做什么","谢谢","在吗","嗯","Hi","hello","当前画布有什么","查看任务状态","看看运行进度","查看当前进度","画布上多少节点"])
def test_no_retrieval_for_live_or_casual(text):
    assert not rag.relevant(text)


@pytest.mark.parametrize("query,title",[
    ("人物","角色"),("角色","人设"),("结盟","同盟"),("关系","羁绊"),
    ("地点","场景"),("场地","空间"),("画风","美术"),("色调","色调"),
    ("视觉","风格"),("世界观","世界规则"),("造型","服装"),("穿着","服饰"),
    ("伏笔","暗线"),("揭晓","回收"),("铺垫","暗线"),("摄影","机位"),
    ("运镜","镜头"),("台词","对白"),("声线","音色"),("故事线","分集"),
    ("主线","集纲"),("配音","声线"),("声音","音色"),("设定集","设定集"),
])
def test_related_terms_keep_citations(query,title):
    sources=[dict(kind="knowledge",title=s,location="第3行",excerpt=s+"相关内容") for s in ["无关信息",title]]
    hit=rag.search(query,sources)[0]
    assert hit["title"]==title and hit["id"]=="S1" and hit["location"]=="第3行"


@pytest.mark.parametrize("n",range(1,31))
def test_episode_knowledge_boundary(n):
    doc={**attachment("故事线.md","## 第20集\n第20集　揭晓身世。"),"revision":1,"id":"a",
         "scope":"work","category":"arc"}
    sources=list(kb.chunks([doc],{"request":{"episodeId":f"E{n:02d}"}}))
    assert bool(sources)==(n>=20)


def test_multi_document_success_replay_recovery_and_search(studio):
    api,key,root,send=studio
    sources=[attachment(),attachment("人物小传.md","## 01 一起出发\n白塔使者留下了蓝色船票。")]
    first=send("吸收",sources,key="original")
    assert first==send("吸收",sources,key="original")
    assert "未更改" in send("暂不保存这批资料")["reply"]
    assert not kb.records(root)
    assert "确认吸收" in str(send("重新吸收上次资料"))
    assert "已保存并核对" in send("确认吸收这批资料",key="approve")["reply"]
    assert "已保存并核对" in send("确认吸收这批资料",key="approve")["reply"]
    assert len(kb.records(root))==2
    found=send("/检索 蓝色船票")
    assert found["sources"][0]["title"]=="人物小传.md"
    assert "第2行" in found["sources"][0]["location"]
    assert not session(api,str(uuid.uuid4()))("/检索 蓝色船票")["sources"]
    send("吸收",sources)
    send("确认吸收这批资料")
    assert all(row["revision"]==1 for row in kb.records(root))
    assert not api.runs.all()


def test_preference_requires_scope_and_user_confirmation(studio):
    api,key,root,send=studio
    send("以后都用低饱和水墨风格")
    assert not api.director_sessions.notes(send.id)["notes"]
    send("确认保存本项目偏好")
    assert len(api.director_sessions.notes(send.id)["notes"])==1
    other=session(api,str(uuid.uuid4()))
    assert not api.director_sessions.notes(other.id)["notes"]
    send("我的偏好是每集保持留白")
    send("确认保存全局偏好")
    notes=api.director_sessions.notes(other.id)["notes"]
    assert notes[0]["scope"]=="global" and "留白" in notes[0]["text"]
    api.director_sessions.update_notes(send.id,{"action":"remove","noteId":notes[0]["id"],"scope":"global"})
    assert not api.director_sessions.notes(other.id)["notes"]


def test_saved_sources_are_passive_and_reach_correct_roles(studio):
    _,key,root,send=studio
    files=[attachment("场景设计.md","## 蓝色船票\n白塔以浮石为基底，冷色逆光。"),
           attachment("人物设定.md","白塔的守卫小青穿银色战甲。")]
    send("吸收",files)
    send("确认吸收这批资料")
    req={"episodeId":"E01","script":"白塔的守卫小青"}
    plan={"episodeId":"E01","characters":["小青"],"nodes":[dict(artifact=a) for a in ("character.sheet","shot.video","shot.music")]}
    state=story_bible.prepare(dict(seriesKey=key,boardId="e1",plan=req),plan)
    for product, expected in [("character.sheet","银色战甲"),("shot.video","冷色逆光"),("shot.music","")]:
        node={"role":"fixture","output":product,"params":{}}
        story_bible.attach(state,node,{})
        if expected:
            assert expected in str(node["storyFacts"]["documents"])
        else:
            assert "storyFacts" not in node


def test_context_estimate_reserves_tools_and_model_output():
    model=SimpleNamespace(spec=SimpleNamespace(capability=SimpleNamespace(
        context_tokens=16000,max_input_tokens=14000,max_output_tokens=2500)))
    budget=policy.limits("orchestration",model)
    assert budget.input_tokens+budget.output_tokens+512<=16000
    assert budget.output_tokens==2500
    assert request_tokens("中文"*100)<len(("中文"*100).encode())


def test_changed_goal_after_tool_failure_is_refused(monkeypatch):
    events=[]
    calls=[]
    def stream(*_,**kwargs):
        if not calls:
            args={"operations":[{"op":"plan","useUploadedScript":True}]}
        else:
            args={"creation":{"output":"text","prompt":"临时改做别的内容"}}
        yield {"tool_calls":[{"index":0,"id":"a","function":{"name":"edit_canvas","arguments":json.dumps(args)}}]}
    def always_fail(**args):
        calls.append(args)
        raise ValueError("原文格式不符")
    monkeypatch.setattr(director_dialogue,"_stream",stream)
    director_dialogue.run_dialogue(SimpleNamespace(director_workflow=True),"根据剧本编排",
        lambda _,fit:fit({}),"",{"edit_canvas":always_fail},events.append,mode="orchestration")
    assert len(calls)==1 and "原目标" in events[-1]["value"]["reply"]
