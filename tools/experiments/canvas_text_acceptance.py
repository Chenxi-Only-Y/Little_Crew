"""Isolated workbench requests. Only fictional Chinese text, no image or video adapters."""
import argparse
import json
import os
import time
from pathlib import Path
from threading import Lock
from urllib.request import build_opener, HTTPRedirectHandler
from uuid import uuid4
from unittest.mock import patch

MODEL="deepseek-flash"


class Direct(HTTPRedirectHandler):
    def redirect_request(self,*args):
        return None


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("out",type=Path)
    parser.add_argument("--live",action="store_true")
    opts=parser.parse_args()
    base=Path(__file__).resolve().parents[2]/"outputs"/"acceptance"
    root=opts.out.resolve()
    if not root.is_relative_to(base.resolve()):
        parser.error("New directory under outputs/acceptance required")
    root.mkdir(parents=True,exist_ok=False)
    os.environ.update(LITTLE_CREW_OUT_ROOT=str(root/"out"),LITTLE_CREW_SERIES_ROOT=str(root/"out"),
                      LITTLE_CREW_RUNS_DIR=str(root/"runs"))
    from little_crew import net
    from little_crew.api.server import ApiServer
    from little_crew.runtime.engine_canvas import build_engine_plan
    transport=build_opener(Direct())
    lock=Lock()
    results=dict(model=MODEL,live=opts.live,calls=[],runs=[],checks={})
    def record():
        (root/"report.json").write_text(json.dumps(results,ensure_ascii=False,indent=2),"utf8")
    def request(req,*,timeout=None,insecure=False):
        payload=json.loads(req.data)
        if (not opts.live or insecure or req.get_method()!="POST" or
            req.full_url!="https://api.deepseek.com/chat/completions" or payload.get("model")!=MODEL or
            not all(isinstance(m.get("content"),str) for m in payload["messages"])):
            raise RuntimeError("Non-text or unexpected provider blocked")
        with lock:
            results["calls"].append({"model":MODEL,"chars":sum(len(m["content"]) for m in payload["messages"])})
            record()
        return transport.open(req,timeout=timeout)
    api=ApiServer()
    series=str(uuid4())
    def plan(episode,nodes,links=()):
        p=dict(manual=True,episodeId=episode,additions=[dict(artifact=art,id=uid,position=dict(x=i*400,y=0),
                   **({"freeCreation":True} if free else {})) for i,(uid,art,free) in enumerate(nodes)],links=list(links))
        return dict(plan=p,boardId="test-"+episode,seriesKey=series,confirmedHash=build_engine_plan(p)["hash"])
    def post(name,body):
        return api.route("POST","/v1/"+name,body)
    def start(body):
        code,r=post("engine-workflow",dict(body,confirmModelUse=opts.live))
        assert code==202,(code,str(r)[:200])
        return api.runs.get(r["runId"])
    def finish(run,target):
        deadline=time.monotonic()+240
        while run.state in ("running","pending") and time.monotonic()<deadline:
            time.sleep(.12)
        output=(run.result or {}).get("nodes",{}).get(target,{})
        item=dict(id=run.run_id,target=target,state=run.state,status=output.get("status"),cache=output.get("cacheHit",False),
                  error=(run.error or output.get("error") or "")[:200])
        results["runs"].append(item)
        record()
        print(item,flush=True)
        assert run.state=="succeeded" and output.get("status")=="ready"
        return output["value"]
    with patch.object(net,"urlopen",request):
        a,b="script.draft:manual-a","script.draft:manual-b"
        layout=plan("E01",[("a","script.draft",True),("b","script.draft",True)])
        edits={n:dict(sourceText="用一句中文描写"+word+"，必须包含“"+word+"”，只给正文。",**({"model":MODEL} if opts.live else {}))
               for n,word in [(a,"雪夜钟楼"),(b,"海边灯塔")]}
        bodies=[dict(layout,target=n,edits=edits) for n in (a,b)]
        if opts.live:
            status,_=post("engine-workflow",dict(bodies[0],confirmModelUse=False))
            assert status==400 and not results["calls"]
            results["checks"]["noConsentNoSubmission"]=True
        first=start(bodies[0])
        second=start(bodies[1])
        x=finish(first,a)
        y=finish(second,b)
        results["checks"]["verbatim"]=["雪夜钟楼" in str(x),"海边灯塔" in str(y)]
        assert "钟楼" in str(x) and "灯塔" not in str(x) and "灯塔" in str(y) and "钟楼" not in str(y)
        results["checks"]["targetsIndependent"]=True
        before=len(results["calls"])
        cached=finish(start(bodies[0]),a)
        assert cached==x and len(results["calls"])==before
        results["checks"]["reuseWithoutNewRequest"]=True
        edited={**edits,a:{**edits[a],"sourceText":"写一句关于黄昏车站的旁白，包含原词“黄昏车站”。"}}
        new=finish(start(dict(bodies[0],edits=edited)),a)
        results["checks"]["verbatim"].append("黄昏车站" in str(new))
        assert "车站" in str(new) and new!=x and "钟楼" not in str(new)
        results["checks"]["invalidatedOnlyChanged"]=True
        final,shots="script.final:manual-final","shot.list:manual-shots"
        link=plan("E02",[("final","script.final",False),("shots","shot.list",False)],[{"from":final,"to":shots}])
        original="## 第二集 渡船\n### 01 外景 渡口 清晨\n阿青握住一把红伞，望向木船。\n阿青：船来了。\n### 02 内景 船舱 清晨\n阿青坐在长凳上，把红伞放在脚边。"
        status,r=post("engine-text-artifact",dict(link,nodeId=final,directText=original))
        assert status==200 and r.get("revisionId") and len(r["value"]["scenes"])==2
        version={"textRevision":r["revisionId"]}
        results["checks"]["importScenes"]=2
        if opts.live:
            settings={final:version,shots:{"model":MODEL,"prompt":"每场至少一镜。保留阿青、红伞和渡船。"}}
            value=finish(start(dict(link,edits=settings,target=shots)),shots)
            rows=value["shots"]
            results["checks"]["storyboard"]=dict(count=len(rows),scenes=sorted({s["sceneId"] for s in rows}))
            record()
            assert len(results["checks"]["storyboard"]["scenes"])==2 and "红伞" in str(rows)
        record()
        print(results["checks"],len(results["calls"]),flush=True)


if __name__=="__main__":
    main()
