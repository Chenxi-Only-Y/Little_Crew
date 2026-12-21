"""Time-bounded story edges. Causal links never confer knowledge."""
from __future__ import annotations

import re
from hashlib import sha256
import json

from little_crew.runtime.director_policy import redact

MODES = ("事实", "知情", "误信", "观众已知", "计划", "废弃")
RELATIONS = ("事件", "持物", "结盟", "地点", "关系", "秘密", "伏笔", "回收", "状态", "造型")


def _field(row, name, limit=100, optional=False):
    value = row.get(name, "")
    if not isinstance(value, str) or len(value)>limit or "\0" in value or not optional and not value.strip():
        raise ValueError("请补全图谱中的主体、关系、内容和生效集")
    return redact(value.strip())


def validate(edges, ranks):
    if not isinstance(edges, list) or len(edges)>500:
        raise ValueError("作品图谱最多保存 500 条关系")
    result = {}
    for raw in edges:
        if not isinstance(raw,dict):
            raise ValueError("图谱关系格式无效")
        key = _field(raw,"id",128)
        if key in result or not re.fullmatch("[a-zA-Z0-9_-]+",key):
            raise ValueError("图谱关系标识无效或重复")
        mode, relation = _field(raw,"mode"), _field(raw,"relation")
        if mode not in MODES or relation not in RELATIONS:
            raise ValueError("请选择有效的知情状态和关系")
        holder = _field(raw,"holder",optional=mode not in ("知情","误信"))
        start, end = _field(raw,"start",128), _field(raw,"end",128,True)
        if start not in ranks or end and (end not in ranks or ranks[end]<ranks[start]):
            raise ValueError("请核对图谱关系的起止集")
        parents=raw.get("causes",[])
        if (not isinstance(parents,list) or len(parents)>12 or not all(isinstance(x,str) for x in parents)
                or len(set(parents))!=len(parents)):
            raise ValueError("图谱前因无效或重复")
        result[key]=dict(id=key,mode=mode,relation=relation,subject=_field(raw,"subject"),
                         object=_field(raw,"object",500),holder=holder if mode in ("知情","误信") else "",
                         causes=parents,start=start,end=end,pending=raw.get("pending") is True)
    for edge in result.values():
        for source in edge["causes"]:
            if source not in result or ranks[result[source]["start"]]>ranks[edge["start"]]:
                raise ValueError("前因必须存在，且不能晚于结果")
    _versions(result)
    return list(result.values())


def _versions(edges):
    versions = {}
    visiting=set()

    def visit(key):
        if key in visiting:
            raise ValueError("存在循环因果，请检查前因")
        if key not in versions:
            visiting.add(key)
            edge=edges[key]
            parents=[]
            for parent in edge["causes"]:
                parents.append(visit(parent))
            if edge.get("pending") or edge["mode"] in ("废弃","计划") or None in parents:
                versions[key]=None
            else:
                payload=json.dumps([edge,parents],ensure_ascii=False,sort_keys=True)
                versions[key]=sha256(payload.encode()).hexdigest()[:16]
            visiting.remove(key)
        return versions[key]

    for key in edges:
        visit(key)
    return versions


def visible(book, board, *, actor="", audience=False, whole=False):
    if not book.get("graph"):
        return []
    rows={r["id"]:r for r in book["episodes"]}
    ranks={k:i for i,k in enumerate(rows)}
    if board not in ranks:
        return []
    edges={r["id"]:r for r in book.get("graph",[])}
    versions=_versions(edges)
    result=[]
    for key,e in edges.items():
        if (not versions[key] or not whole and not
                ranks[e["start"]] <= ranks[board] <= ranks.get(e["end"],len(rows))):
            continue
        if actor and (e["mode"] not in ("知情","误信") or e["holder"]!=actor):
            continue
        if audience and e["mode"]!="观众已知":
            continue
        source=rows[e["start"]]
        item={k:e[k] for k in ("id","subject","relation","object","mode","holder")}
        item.update(since=source["season"]+"/"+source["code"],version=versions[key])
        if e.get("end"):
            end=rows[e["end"]]
            if whole or ranks[e["end"]]<=ranks[board]:
                item["until"]=end["season"]+"/"+end["code"]
        result.append(item)
    allowed={e["id"] for e in result}
    for item in result:
        item["causes"]=[p for p in edges[item["id"]]["causes"] if p in allowed]
    return result


def evidence(book, board, **kwargs):
    for e in visible(book,board,**kwargs):
        label=e["holder"]+e["mode"]
        yield dict(kind="knowledge",title=f"作品图谱 · {label} · {e['subject']}",
                   location=f"{e['since']} · {e['id']} · v{book['version']}",
                   excerpt=f"{label}｜{e['subject']} · {e['relation']} · {e['object']}",
                   edgeId=e["id"],causes=e["causes"])
