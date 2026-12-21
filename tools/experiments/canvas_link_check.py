"""Check front-end link advice against the manual canvas compiler, without running a job."""
import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from itertools import product
from little_crew.runtime.engine_canvas import PRODUCTS, CATALOG, build_engine_plan


def check_links():
    root=Path(__file__).resolve().parents[2]
    kinds={k:(k,False) for k in PRODUCTS}
    kinds.update({"free."+k:(spec["artifact"],True) for k,spec in CATALOG["freeCreation"].items()})
    def entry(k,uid,shot=1):
        art,free=kinds[k]
        result=dict(artifact=art,id=uid,position=dict(x=0 if uid=="a" else 400,y=0))
        if free:result["freeCreation"]=True
        elif PRODUCTS[art]["scope"]=="shot":result["shotNumber"]=shot
        return result
    def plan(additions,links=()):
        return build_engine_plan(dict(manual=True,episodeId="E01",shotCount=2,additions=additions,links=list(links)))
    singles={(k,uid,n):plan([entry(k,uid,n)])["nodes"][0] for k in kinds for uid in ["a","b"] for n in [1,2]}
    rows=[]
    for p,q in product(kinds,repeat=2):
        for number in ([1,2] if p in ("shot.image","shot.video") and q in ("shot.image","shot.video") else [1]):
            a,b=singles[p,"a",1],singles[q,"b",number]
            if p==q and p in ("shot.list","script.final"):
                b=a
            additions=[entry(p,"a"),entry(q,"b",number)] if a!=b else [entry(p,"a")]
            link={"from":a["id"],"to":b["id"]}
            plan(additions)
            try:
                graph=plan(additions,[link])
                error="" if any(e["from"]==a["id"] and e["to"]==b["id"] for e in graph["edges"]) else "not connected"
            except ValueError as e:
                error=str(e)
            rows.append(dict(upstream=p,downstream=q,number=number,backend=error,nodes=[a,b]))
    with TemporaryDirectory() as folder:
        bundle=Path(folder)/"advice.cjs"
        src="import {linkError} from './src/features/canvas/engineDraft.ts';console.log(JSON.stringify(JSON.parse(require('fs').readFileSync(0,'utf8')).map(([a,b])=>linkError(a,b))))"
        subprocess.run(["node","node_modules/esbuild/bin/esbuild","--bundle","--loader=ts","--platform=node",
                        "--outfile="+str(bundle)],input=src.encode(),check=True,cwd=root/"frontend")
        answers=json.loads(subprocess.run(["node",str(bundle)],input=json.dumps([r.pop("nodes") for r in rows]).encode(),
                                           check=True,capture_output=True).stdout)
    for row,answer in zip(rows,answers,strict=True):
        row["frontend"]=answer
    return rows


if __name__=="__main__":
    rows=check_links()
    errors=[r for r in rows if bool(r["frontend"])!=bool(r["backend"])]
    print(len(rows),sum(not r["backend"] for r in rows),"mismatches",len(errors))
    for r in errors[:30]:print(r)
    assert not errors
