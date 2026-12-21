"""Opt-in retrieval models. Only bounded, already visible excerpts enter these calls."""
from __future__ import annotations

import json
import math
import re
from hashlib import sha256
from urllib.parse import urlsplit
from urllib.request import Request

from little_crew.runtime import series_bible
from little_crew.runtime.director_policy import redact


def _directory(series):
    directory=series/"retrieval"
    if directory.resolve()!=directory.absolute() or (directory/"series.json").is_symlink():
        raise ValueError("检索设置目录无效")
    return directory


def _providers():
    from little_crew.models import custom_providers
    path=custom_providers.read_path()
    if not path.is_file():
        return {}
    try:
        items=json.loads(path.read_text(encoding="utf-8")).get("providers",[])
    except (ValueError,OSError,AttributeError):
        return {}
    offered={}
    for raw in items if isinstance(items,list) else []:
        try:
            row=custom_providers._provider_base(raw)
            url=urlsplit(row["baseUrl"])
            if (url.scheme!="https" or not url.hostname or url.username is not None or url.query or url.fragment
                    or row["insecureTls"] or not row["keyEnv"] or row["allowedAgents"]):
                continue
            if row["id"] not in {"off","local"}:
                offered[row["id"]]=row
        except (ValueError,TypeError,AttributeError):
            continue
    return offered


def _resolve(config):
    source=config.get("provider")
    if not isinstance(source,str):
        raise ValueError("无效的检索服务")
    if source=="local":
        base=config.get("base","")
        if not isinstance(base,str) or not re.fullmatch(r"http://127\.0\.0\.1:[1-9]\d{0,4}(?:/v1)?",base) or not 1024<=urlsplit(base).port<=65535:
            raise ValueError("本机服务请填写 http://127.0.0.1:端口，可加 /v1")
        return base,""
    row=_providers().get(source)
    if not row:
        raise ValueError("请从模型 API 选择已保存的 HTTPS 服务")
    return row["baseUrl"],row["keyEnv"]


def _stamp(base,env):
    return sha256((base+"\n"+env).encode()).hexdigest()


def settings(series,body):
    folder=_directory(series)
    if body["action"]=="save-retrieval":
        raw=body.get("config")
        if not isinstance(raw,dict) or not isinstance(raw.get("provider"),str):
            raise ValueError("请选择检索服务")
        config={"provider":raw["provider"]}
        if raw["provider"]!="off":
            base,env=_resolve(raw)
            if body.get("confirmed") is not True:
                raise ValueError("请确认检索请求的资料范围与费用")
            for field in ("embedding","rerank"):
                model=raw.get(field,"")
                if not isinstance(model,str) or model!=redact(model) or not re.fullmatch(r"[\w.:/-]{0,140}",model):
                    raise ValueError("请核对检索模型名")
                config[field]=model
            if not config["embedding"] and not config["rerank"]:
                raise ValueError("至少填写一种检索模型")
            config["base"]=base
            config["format"]="dashscope" if raw.get("format")=="dashscope" else "standard"
            config["stamp"]=_stamp(base,env)
        series_bible.locked_merge(folder,lambda data:data.update(config=config),strict=True)
    current=series_bible.load(folder,strict=True).get("config",{"provider":"off"})
    return dict(config={k:v for k,v in current.items() if k!="stamp"},
                providers=[dict(id=p["id"],name=p["displayName"],base=p["baseUrl"]) for p in _providers().values()])


class Client:
    def __init__(self, config):
        self.config=config
        self.base,env=_resolve(config)
        if config.get("stamp")!=_stamp(self.base,env):
            raise ValueError("检索服务地址已变化，请重新确认")
        self.headers={}
        if env:
            from little_crew.config import env_value
            token=env_value(env,"")
            if not token:
                raise ValueError("检索模型未配置密钥")
            self.headers={"Authorization":"Bearer "+token}

    def post(self,suffix,payload):
        from little_crew.runtime import native_http, probe_http
        base=self.base
        if suffix.startswith("/api/v1/services/"):
            base=base.removesuffix("/compatible-mode/v1").removesuffix("/v1")
        url=base+suffix
        cap=4*1024**2
        if self.headers:
            raw=native_http.transfer(url,self.headers,payload,limit=cap,timeout=8,redirects=0)
        else:
            request=Request(url,data=json.dumps(payload).encode(),headers={"Content-Type":"application/json"})
            with probe_http.opener().open(request,timeout=8) as response:
                raw=response.read(cap+1)
        if len(raw)>cap:
            raise ValueError("检索响应过大")
        result=json.loads(raw)
        if not isinstance(result,dict) or result.get("error"):
            raise ValueError("检索响应无效")
        return result

    def embeddings(self, texts):
        data=self.post("/embeddings",{"model":self.config["embedding"],"input":texts})["data"]
        rows=_ordered(data,len(texts))
        return [_unit(r["embedding"]) for r in rows]

    def rerank(self,query,docs):
        model=self.config["rerank"]
        if self.config["format"]=="dashscope":
            data=self.post("/api/v1/services/rerank/text-rerank/text-rerank",
                           dict(model=model,input=dict(query=query,documents=docs),
                                parameters=dict(top_n=len(docs),return_documents=False)))["output"]
        else:
            data=self.post("/rerank",dict(model=model,query=query,documents=docs,top_n=len(docs)))
        scores=[r["relevance_score"] for r in _ordered(data["results"],len(docs))]
        if any(type(s) not in (int,float) or not math.isfinite(s) for s in scores):
            raise ValueError("重排分值无效")
        return sorted(range(len(scores)),key=lambda i:-scores[i])


def _ordered(data,size):
    if not isinstance(data,list) or len(data)!=size or any(type(r["index"]) is not int for r in data):
        raise ValueError("检索结果不完整")
    rows=sorted(data,key=lambda r:r["index"])
    if any(r["index"]!=i for i,r in enumerate(rows)):
        raise ValueError("检索结果序号无效")
    return rows


def _unit(vec):
    if (not isinstance(vec,list) or not 1<=len(vec)<=8192
            or any(type(x) not in (int,float) or not math.isfinite(x) for x in vec)):
        raise ValueError("向量无效")
    norm=math.hypot(*vec)
    if not norm or not math.isfinite(norm):
        raise ValueError("向量无效")
    return [x/norm for x in vec]


def _vectors(client,series,texts):
    import sqlite3
    path=_directory(series)/"index.sqlite3"
    if path.is_symlink():
        raise ValueError("检索缓存无效")
    keys=[sha256(json.dumps([client.config["stamp"],client.config["embedding"],t]).encode()).hexdigest() for t in texts]
    db=sqlite3.connect(path,timeout=1)
    try:
        db.execute("CREATE TABLE IF NOT EXISTS vectors(k TEXT PRIMARY KEY,v TEXT NOT NULL)")
        hits={}
        for key in keys:
            row=db.execute("SELECT v FROM vectors WHERE k=?",(key,)).fetchone()
            if row:
                hits[key]=_unit(json.loads(row[0]))
        missing=list({key:t for key,t in zip(keys,texts) if key not in hits}.items())
        for i in range(0,len(missing),10):
            block=missing[i:i+10]
            vectors=client.embeddings([t for _,t in block])
            with db:
                for (key,_),v in zip(block,vectors,strict=True):
                    db.execute("INSERT OR REPLACE INTO vectors VALUES (?,?)",(key,json.dumps(v)))
                    hits[key]=v
                db.execute("DELETE FROM vectors WHERE rowid IN (SELECT rowid FROM vectors ORDER BY rowid DESC LIMIT -1 OFFSET 2048)")
        return [hits[k] for k in keys]
    finally:
        db.close()


def hybrid(series, query, candidates, *, variants=(), limit=6):
    from little_crew.runtime import director_retrieval as lexical
    import sqlite3
    rows=list(candidates)
    queries=list(dict.fromkeys([query,*variants]))[:3]
    def identity(r):
        return r["kind"],r["title"],r["location"],r["excerpt"]
    records={identity(r):r for r in rows}
    scores={}
    methods=["关键词"]
    def fuse(items,weight=1):
        for i,r in enumerate(items):
            k=identity(r)
            scores[k]=scores.get(k,0)+weight/(20+i)
    for i,q in enumerate(queries):
        fuse(lexical.search(q,rows,limit=40),1 if not i else .65)
    edges={r["edgeId"]:r for r in rows if "edgeId" in r}
    if edges:
        methods.append("图谱")
        hits=lexical.search(query,edges.values(),limit=8)
        fuse(hits,.7)
        fuse([edges[p] for r in hits for p in r["causes"] if p in edges],.45)
    def ranked():
        return [records[k] for k in sorted(scores,key=lambda k:-scores[k])]
    def text(r):
        return redact(r["title"]+"\n"+r["excerpt"])[:650]
    warning=""
    result=ranked()
    try:
        config=series_bible.load(_directory(series),strict=True).get("config",{}) if series and rows else {}
        if config.get("provider","off")!="off":
            client=Client(config)
            if config.get("embedding"):
                # Include non-lexical candidates even on large libraries. Bound cold-start requests.
                pool=result[:14]
                used={identity(r) for r in pool}
                rest=[r for k,r in records.items() if k not in used]
                count=min(27-len(pool),len(rest))
                pool.extend(rest[i*len(rest)//count] for i in range(count))
                vectors=_vectors(client,series,[redact(q)[:300] for q in queries]+[text(r) for r in pool])
                if len(set(map(len,vectors)))!=1:
                    raise ValueError("向量维度不一致")
                sims=[max(math.fsum(a*b for a,b in zip(q,v)) for q in vectors[:len(queries)])
                      for v in vectors[len(queries):]]
                fuse([pool[i] for i in sorted(range(len(sims)),key=lambda i:-sims[i]) if sims[i]>0][:12],1.15)
                methods.append("向量")
                result=ranked()
                if len(pool)<len(records):
                    warning="本次向量对比覆盖 27 条候选，关键词检索覆盖全部可见资料。"
            if config.get("rerank") and result:
                top=result[:16]
                order=client.rerank(redact(query)[:300],[text(r) for r in top])
                result=[top[i] for i in order]+result[16:]
                methods.append("重排")
    except (ValueError,KeyError,TypeError,IndexError,AttributeError,OverflowError,OSError,sqlite3.Error):
        warning="部分检索模型不可用，已保留可用结果。请核对服务、模型和返回格式。"
    return dict(sources=[{**r,"id":f"S{i}"} for i,r in enumerate(result[:limit],1)],
                methods=methods,warning=warning)


def enabled(series):
    try:
        return series_bible.load(_directory(series),strict=True).get("config",{}).get("provider","off")!="off"
    except (ValueError,OSError,AttributeError):
        return False
