"""Real project ledger and model wire tests. Never submit user materials."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from threading import Thread

import pytest

from little_crew.runtime import director_cognition as cog, director_retrieval as rag
from little_crew.runtime import director_semantic as semantic, story_bible as story, story_graph
from little_crew.runtime.director_turn import Turn

KEY="11111111-1111-2222-3333-111111111111"


def edge(key,mode="事实",start="a",parent="",holder="",text="蓝船票在邮差手里",**kwargs):
    return dict(id=key,mode=mode,subject="车站",relation="事件",object=text,holder=holder,
                start=start,causes=[parent] if parent else [],**kwargs)


@pytest.fixture
def work(tmp_path,monkeypatch):
    monkeypatch.setenv("LITTLE_CREW_SERIES_ROOT",str(tmp_path))
    monkeypatch.setattr(semantic,"_providers",lambda:{})
    rows=[dict(id=k,code="E0"+str(i+1),season="S02" if i==2 else "S01",script="一封信") for i,k in enumerate("abc")]
    graph=[edge("one",end="a"),edge("two","知情","b","one","小青"),edge("three","误信","b","one","阿蓝","船票已丢"),
           edge("four","观众已知","a",text="船票未用"),edge("five","事实","c","two",text="船票被烧"),
           edge("six","计划",text="船票重印"),edge("seven","废弃",text="船票作废")]
    def req(action,**kw):
        return story.request(dict(seriesKey=KEY,action=action,**kw))
    book=req("save",version=0,sources=rows,patch={"graph":graph})["book"]
    return req,book,story.project_path(KEY)


@pytest.mark.parametrize("args,expected",[
    ({"actor":"小青"},["two"]),({"actor":"阿蓝"},["three"]),({"actor":"陌生人"},[]),
    ({"audience":True},["four"]),({},["two","three","four"]),({"whole":True},["one","two","three","four","five"])])
def test_visibility(work,args,expected):
    _,book,_=work
    found=story_graph.visible(book,"b",**args)
    assert [e["id"] for e in found]==expected
    assert all(set(e["causes"])<=set(expected) for e in found)


@pytest.mark.parametrize("edges",[
    [edge("x"),edge("x")],[edge("x",parent="z")],[edge("x",parent="y"),edge("y",parent="x")],
    [edge("x",start="b"),edge("y",parent="x")],[edge("x","知情")],[edge("x",start="z")],
    [edge("x","误信")],[edge("x",start="b",end="a")],[edge("x",mode="未定义")]])
def test_invalid_does_not_commit(work,edges):
    req,book,_=work
    with pytest.raises(ValueError):
        req("save",version=1,patch={"graph":edges})
    assert req("read")["book"]==book


def test_change_cascade(work):
    req,book,_=work
    book["graph"][0]["object"]="红船票"
    preview=req("preview",version=1,patch={"graph":book["graph"]})
    assert [r["id"] for r in preview["impact"]]==list("abc")
    assert "script.final" in preview["impact"][-1]["products"]
    assert req("read")["book"]["graph"][0]["object"].startswith("蓝")
    req("sync",sources=[dict(id="a",season="S01",code="E01",script="原文改动")])
    assert not story_graph.visible(req("read")["book"],"c")


def test_no_spoilers(work):
    req,book,series=work
    ctx={"boardId":"b","request":{}}
    def unsafe():
        raise AssertionError("actor queries must never read whole-library text")
        yield {}
    hits=rag.retrieve("船票",unsafe(),series,ctx,actor="阿蓝")
    assert hits["sources"]==req("search",query="船票",boardId="b",actor="阿蓝")["sources"]
    assert len(hits["sources"])==1 and "误信" in hits["sources"][0]["excerpt"]
    assert not story.subset(story.context(book,book["episodes"][1]),"shot.image").get("graph")


def test_cause_and_rewrite(work):
    _,book,_=work
    result=semantic.hybrid(None,"被烧",story_graph.evidence(book,"c"),variants=["邮差"])
    assert {s["edgeId"] for s in result["sources"]}=={"two","five"}


@pytest.mark.parametrize("base",["http://localhost:8100","http://127.0.0.1:80","https://a.example","http://127.0.0.1:8000/other"])
def test_local_only(work,base):
    req,_,_=work
    with pytest.raises(ValueError):
        req("save-retrieval",config={"provider":"local","base":base,"embedding":"e"},confirmed=True)


@pytest.mark.parametrize("protocol",["dashscope","standard"])
def test_local_wire_and_cache(work,protocol):
    req,book,series=work
    log=[]
    class Service(BaseHTTPRequestHandler):
        def do_POST(self):
            body=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            log.append((self.path,body))
            if self.path.endswith("embeddings"):
                data={"data":[dict(index=i,embedding=[1,0] if "未用" in t or "余票" in t else [0,1])
                              for i,t in reversed(list(enumerate(body["input"])))]}
            else:
                docs=body.get("input",body)["documents"]
                data={"results":[dict(index=i,relevance_score=i) for i in range(len(docs))]}
                if self.path.startswith("/api/v1/services/"):
                    data={"output":data}
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(data).encode())
    with HTTPServer(("127.0.0.1",0),Service) as http:
        thread=Thread(target=http.serve_forever,daemon=True)
        thread.start()
        try:
            config=dict(provider="local",base=f"http://127.0.0.1:{http.server_port}/v1",
                        embedding="embed",rerank="rank",format=protocol)
            with pytest.raises(ValueError):
                req("save-retrieval",config=config)
            req("save-retrieval",config=config,confirmed=True)
            for _ in range(2):
                data=req("search",query="余票")
                assert data["methods"]==["关键词","图谱","向量","重排"],data
                assert data["sources"][0]["edgeId"]=="four"
            assert sum(path.endswith("embeddings") for path,_ in log)==1
            assert log[-1][0]==("/v1/rerank" if protocol=="standard" else "/api/v1/services/rerank/text-rerank/text-rerank")
            req("search",query="新查询",actor="阿蓝",boardId="b")
            assert "邮差" not in json.dumps(log[-1],ensure_ascii=False)
        finally:
            http.shutdown()
            thread.join()


def test_fallback(work,monkeypatch):
    req,_,_=work
    req("save-retrieval",config=dict(provider="local",base="http://127.0.0.1:8100",embedding="x"),confirmed=True)
    monkeypatch.setattr(semantic.Client,"post",lambda *a:dict(data=[]))
    result=req("search",query="邮差")
    assert result["warning"] and result["sources"] and "向量" not in result["methods"]


def test_decision_limits():
    turn=Turn.resolve({"request":{}},{"episodeId":"E01"},"只读，不要运行",[],{"a"})
    goal=cog.decide("接着做",[],"auto")
    decision=dict(goal="修改说明",action="edit",confidence=90,scope="node",targets=["a"])
    with pytest.raises(ValueError):
        cog.interpret(goal,{**decision,"targets":["b"]},turn,{"a","b"})
    assert cog.interpret(goal,decision,turn,{"a"}).read_only
    assert cog.decision_conflict(goal,"run_nodes",{})
    with pytest.raises(ValueError):
        cog.interpret(goal,{**decision,"action":"produce"},turn,{"a"})
    assert cog.decision_conflict({"decision":{**decision,"confidence":45}},"edit_canvas",{})


def test_old_editor_cannot_reconfirm_changed_source(work):
    req,book,_=work
    req("save",version=1,sources=[dict(id="a",code="E01",script="变更")],patch={"graph":book["graph"]})
    assert not story_graph.visible(req("read")["book"],"c")


def test_provider_address_change_pauses_integration(work,monkeypatch):
    req,_,_=work
    row=dict(baseUrl="https://vendor.example/v1",keyEnv="TEST_ENV",id="p",displayName="test")
    monkeypatch.setattr(semantic,"_providers",lambda:{"p":row})
    settings=req("save-retrieval",config={"provider":"p","embedding":"embed"},confirmed=True)
    assert "TEST_ENV" not in json.dumps(settings)
    row.update(baseUrl="https://other.example/v1")
    result=req("search",query="蓝船票")
    assert result["warning"] and "向量" not in result["methods"]
