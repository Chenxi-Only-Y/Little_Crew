"""On-demand retrieval from the current project and shipped workbench guides."""

from __future__ import annotations

from collections import Counter
from math import log
import json
import unicodedata

import re
from collections.abc import Iterable
from pathlib import Path

from little_crew.runtime import series_bible


SCRIPT_TYPES = {"script.final", "script.draft"}
REVIEW_TYPES = {"review.verdict", "review.precompose", "continuity.report", "compliance.report", "script.critique"}
_GUIDES = ("docs/22-前端架构与交互规范.md", "docs/23-职业与画布工作流.md", "docs/25-模型-参考素材与资产库.md",
           "docs/26-预演-视频与剪辑.md")
_ROOT = Path(__file__).resolve().parents[3]
_LOOKUP = re.compile(r"查|搜|找|回顾|看看|列出|有哪些|哪一场|哪段|原文|全文|在哪里|怎么用|怎么做|怎么设置|写了什么|说了什么|说了啥|FAQ", re.I)
_SYNTHESIS = re.compile(r"总结|归纳|分析|评估|构思|提炼|给.{0,8}(?:方案|方向)|并.{0,6}(?:写|拟|设计)|帮我写|撰写|据此")
_KINDS = {
    "knowledge": re.compile(r"作品资料|知识库|已吸收|归档|作品圣经|资料库|人物小传|世界观|角色关系|伏笔|故事线|项目设定"),
    "script": re.compile(r"剧本(?:原文|全文|台词|里|中)|台词|对白|哪一场|场\s*(?:原文|剧本)"),
    "asset": re.compile(r"资产库|角色资产|场景资产|道具资产|素材库|历史参考图"),
    "decision": re.compile(r"历史决策|之前.{0,8}(?:决定|定过|定的)|上次.{0,8}(?:决定|选的)|历史计划"),
    "review": re.compile(r"历史审片|审片(?:报告|意见|原文)|合规报告|连续性报告|审读意见"),
    "doc": re.compile(r"文档|手册|使用指南|FAQ|操作指南|帮助里", re.I),
}
_MEDIA = re.compile(r"/v1/workflow-media/[a-f0-9]{32}\.(?:png|jpg|webp|mp4|wav)")
_FILLER = re.compile(r"(?:帮我|请问|一下|什么|怎么|如何|有哪些|哪些|查看|查询|查找|查阅|搜索|检索|看看|回顾|列出|找找|查|找|"
                     r"剧本(?:原文|全文|里|中)|资产库|素材库|历史决策|历史审片|审片报告|文档|FAQ|原文|全文|相关|根据|参考)", re.I)


def source_kinds(message: str, *, for_model: bool = False) -> set[str]:
    if not for_model and (not _LOOKUP.search(message) or _SYNTHESIS.search(message) or
                          re.match(r"^(?:请|帮我)?\s*(?:改写|修改|重写|调整|移除|删除|重拍|润色)", message)):
        return set()
    return {kind for kind, pattern in _KINDS.items() if pattern.search(message)}


def needs_synthesis(message: str) -> bool:
    return bool(_SYNTHESIS.search(message) and source_kinds(message, for_model=True))


def _words(text: str) -> set[str]:
    words = set(re.findall(r"[a-z0-9][a-z0-9._-]*|[\u3400-\u9fff]{2,}", text.casefold()))
    return words | {word[i:i + 2] for word in words if "\u3400" <= word[0] <= "\u9fff" for i in range(len(word) - 1)}


def _chunks(kind: str, title: str, text: str, location: str, **fields) -> Iterable[dict]:
    text = text.strip()
    for offset in range(0, len(text), 270):
        end = min(len(text), offset + 320)
        section = location if len(text) <= 320 else f"{location} · 字符 {offset + 1}–{end}"
        yield {"kind": kind, "title": title, "location": section, "excerpt": text[offset:end], **fields}
        if end == len(text):
            break


def _script_rows(title: str, value: object, location: str, **fields) -> Iterable[dict]:
    if isinstance(value, str):
        sections = re.split(r"(?m)(?=^\s*(?:[\[【]场\s*\d+|第\s*[0-9一二三四五六七八九十]+\s*场|场景\s*\d+))", value)
        for index, section in enumerate(filter(str.strip, sections), 1):
            heading = section.strip().splitlines()[0][:72] if len(sections) > 1 else title
            yield from _chunks("script", heading, section, f"{location} · 段 {index}", **fields)
    elif isinstance(value, dict):
        for index, scene in enumerate(value.get("scenes", []), 1):
            if not isinstance(scene, dict):
                continue
            heading = str(scene.get("heading") or scene.get("location") or "")
            label = f"第 {index} 场" + (f" · {heading}" if heading else "")
            body = [str(scene[key]) for key in ("summary", "text", "action") if isinstance(scene.get(key), str)]
            for line in scene.get("dialogue", []):
                if isinstance(line, dict) and (wording := line.get("line") or line.get("text")):
                    body.append(f"{line.get('character', '')}：{wording}")
            yield from _chunks("script", label, "\n".join(dict.fromkeys(body)), f"{location} · {title}", **fields)


def _report_rows(title: str, value: object, location: str, **fields) -> Iterable[dict]:
    if not isinstance(value, dict):
        if isinstance(value, str):
            yield from _chunks("review", title, value, location, **fields)
        return
    verdict = value.get("effectiveVerdict") or value.get("verdict") or value.get("status")
    note = value.get("note")
    if verdict or note:
        yield from _chunks("review", title, "\n".join(part for part in (f"结论：{verdict}" if verdict else "", str(note or "")) if part),
                           location, **fields)
    for key in ("issues", "actions", "findings", "humanReview", "mediaIssues"):
        for index, issue in enumerate(value.get(key) or [], 1):
            if isinstance(issue, dict):
                detail = " · ".join(dict.fromkeys(str(issue[field]) for field in
                    ("shotId", "problem", "action", "title", "suggestion", "why", "reason") if issue.get(field)))
                yield from _chunks("review", f"{title} · 意见 {index}", detail, location, **fields)


def _guides() -> Iterable[dict]:
    for file in _GUIDES:
        try:
            text = (_ROOT / file).read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
        for section in re.split(r"(?m)(?=^## )", text):
            title, _, body = section.partition("\n")
            yield from _chunks("doc", title.lstrip("# "), body, file)


def collect(kinds: set[str], context: dict, records: Iterable[dict], series_dir: Path | None, decisions: list[dict]) -> Iterable[dict]:
    request = context["request"]
    episode = request.get("episodeId", "E01")
    if "knowledge" in kinds and series_dir:
        from little_crew.runtime import director_knowledge, story_bible
        yield from director_knowledge.chunks(director_knowledge.records(series_dir),context)
        from little_crew.runtime import story_graph
        book=story_bible.load(series_dir)
        row=story_bible._row(book,context.get("boardId"),episode)
        if row:
            yield from story_graph.evidence(book,row["id"],whole=context.get("directorScope")=="work")
        view = story_bible.director_view(series_dir,context,episode)
        for field, value in view.get("facts",{}).items():
            if field=="graph":
                continue
            labels = {"theme":"主线","world":"世界观","cast":"人物","ending":"结局","visual":"画风","sound":"声音",
                      "season":"本季","episode":"本集","events":"连续性","outline":"集纲","confirmedOpening":"已核实收场"}
            text = value if isinstance(value,str) else json.dumps(value,ensure_ascii=False)
            yield from _chunks("knowledge","作品圣经 · "+labels.get(field,field),text,
                               f"{episode} · v{view['revision']}")
    if "script" in kinds:
        yield from _script_rows("输入剧本", request.get("script"), f"{episode} · 输入剧本")
    for record in records:
        artifact = record["artifact"]
        fields = {"nodeId": record["nodeId"], "runId": record["runId"]}
        location = f"{episode} · 运行 {record['runId']}"
        if "script" in kinds and artifact in SCRIPT_TYPES:
            yield from _script_rows(record["title"], record["value"], location, **fields)
        if "review" in kinds and artifact in REVIEW_TYPES:
            yield from _report_rows(record["title"], record["value"], location, **fields)
    if "decision" in kinds:
        for decision in decisions:
            if not isinstance(decision, dict):
                continue
            location = f"{decision.get('episode', episode)} · 决策 {decision.get('actionId', '')}"
            change = decision.get("change") or {}
            if isinstance(change, list):
                detail = " · ".join(f"{item.get('field', '')}：{item.get('value', '')}" for item in change if isinstance(item, dict))
            else:
                detail = " · ".join(f"{key}：{item}" for key, item in change.items()) if isinstance(change, dict) else str(change)
            yield from _chunks("decision", "制作决策 · " + str(decision.get("op", "")),
                               detail or str(decision.get("state") or "已记录"), location)
    if "doc" in kinds:
        yield from _guides()
    if series_dir is None or not kinds & {"asset", "review"}:
        return
    assets = series_bible.load(series_dir / "assets", strict=True).get("assets", {})
    for item in sorted((row for row in assets.values() if isinstance(row, dict)), key=lambda row: row.get("createdAt") or 0, reverse=True):
        if not isinstance(item, dict) or item.get("removed"):
            continue
        title = item.get("title") or "资产"
        location = f"{item.get('episode', episode)} · 资产库"
        if "review" in kinds and item.get("type") in REVIEW_TYPES:
            yield from _report_rows(title, item.get("value"), location)
        if "asset" in kinds:
            url = item.get("url") or ""
            yield from _chunks("asset", title, f"类型：{item.get('type', '')} · 归档于 {item.get('episode', episode)}",
                               location, **({"mediaUrl": url} if _MEDIA.fullmatch(url) else {}))
    if "asset" in kinds:
        for item in series_bible.load(series_dir, strict=True).get("characterAssets", []):
            if not isinstance(item, dict) or item.get("removed") or not isinstance(item.get("sheet"), dict):
                continue
            sheet = item["sheet"]
            url = item.get("image") or ""
            yield from _chunks("asset", f"{sheet.get('name', '角色')} · {item.get('label', '定妆')}",
                               str(sheet.get("notes") or sheet.get("appearance") or "角色定妆资产"),
                               f"{item.get('episode', episode)} · 资产库 · 定妆", **({"mediaUrl": url} if _MEDIA.fullmatch(url) else {}))



_SYNONYMS = (
    ("人物","角色","人设","角色设定","人物小传"), ("关系","结盟","同盟","羁绊"),
    ("场景","地点","空间","场地"), ("画风","美术","视觉","风格"),
    ("世界观","世界规则","背景设定","创作总纲"), ("造型","服装","服饰","穿着"),
    ("伏笔","暗线","铺垫","揭晓","回收"), ("机位","摄影","运镜","镜头"),
    ("台词","对白","对话"), ("声音","配音","声线","音色"), ("故事线","分集","集纲","主线"),
)


def relevant(message):
    """Avoid document reads for conversation, identity and live canvas state."""
    if re.fullmatch(r"\s*(?:你好呀?|您好|嗨|在吗|hello|hi|你是谁|你能做什么|谢谢|好的|继续|嗯+)[！!？?。.\s]*",message,re.I):
        return False
    if re.search("画布|任务状态|当前进度|运行进度|多少节点|运行到哪",message) and not re.search("设定|资料|剧本|原著",message):
        return False
    return bool(_LOOKUP.search(message) or _SYNTHESIS.search(message) or
                re.search("谁|为何|沿用|继续写|设定|上集|本集|改写|编剧|制作|构思|分镜|原著|之前|过去|人物|角色|画风|场景|出场|关系|造型|服饰|[？?]",message))


def _clean(value):
    return unicodedata.normalize("NFKC",value).casefold()


def _terms(value):
    normalized=_clean(value)
    for part in re.findall(r"[a-z0-9][a-z0-9._-]*|[\u3400-\u9fff]+",normalized):
        if len(part)<=28:
            yield part
        if "\u3400" <= part[0] <= "\u9fff" and len(part)>2:
            for i in range(len(part)-1):
                yield part[i:i+2]


def search(message: str, sources: Iterable[dict], *, limit: int = 6) -> list[dict]:
    """BM25 over Chinese word pairs, exact phrases, headings and related domain terms."""
    cleaned=_clean(_FILLER.sub(" ",message[:1800]))
    wanted=set(_terms(cleaned))-{"请","的","在","是","和","什么","一下","有没有","本集","当前","之前","里的","怎么","这集","帮我"}
    aliases=set()
    for group in _SYNONYMS:
        if any(term in cleaned for term in group):
            aliases.update(group)
    aliases-=wanted
    terms=wanted|aliases
    phrases=[x for x in re.split(r"[\s，。！？:：、,?]+",cleaned) if 2<=len(x)<=32]
    docs=[]
    seen=set()
    df=Counter()
    total=0
    for row in sources:
        key=(row["kind"],row["title"],row["excerpt"])
        if key in seen:
            continue
        seen.add(key)
        lengths=list(_terms(row["excerpt"]))
        counts=Counter(t for t in lengths if t in terms)
        heading=_clean(row["title"]+" "+row["location"])
        for word in set(_terms(heading)) & terms:
            counts[word]+=2
        for term in aliases:
            if term in row["excerpt"] or term in heading:
                counts[term]+=1
        df.update(counts.keys())
        docs.append((row,counts,len(lengths),heading))
        total+=len(lengths)
    avg=max(1,total/max(1,len(docs)))
    ranked=[]
    for row,counts,length,heading in docs:
        score=0
        for term,tf in counts.items():
            weight=.35 if term in aliases else 1
            idf=log(1+(len(docs)-df[term]+.5)/(df[term]+.5))
            score+=weight*idf*tf*2.2/(tf+1.2*(.25+.75*length/avg))
        excerpt=_clean(row["excerpt"])
        score+=sum(5*(phrase in excerpt)+3*(phrase in heading) for phrase in phrases)
        if score or not wanted:
            ranked.append((score,row))
    ranked.sort(key=lambda item:-item[0])
    result=[]
    for score,row in ranked:
        if len(result)>=limit:
            break
        result.append({**row,"id":f"S{len(result)+1}"})
    return result


def retrieve(query, candidates, series, context, *, actor="", audience=False, variants=(), limit=12):
    from little_crew.runtime import director_semantic, story_bible, story_graph
    if actor or audience:
        if actor and (audience or not actor.strip()):
            raise ValueError("每次只选一个有效人物或观众视角")
        book=story_bible.load(series)
        row=story_bible._row(book,context.get("boardId"),context["request"].get("episodeId"))
        if not row:
            raise ValueError("请先同步本集目录，再按视角检索")
        candidates=list(story_graph.evidence(book,row["id"],actor=actor.strip(),audience=audience))
        if actor:
            for event in story_bible.context(book,row).get("events",[]):
                if event["kind"]=="知情" and event["actor"]==actor.strip():
                    candidates.append(dict(kind="knowledge",title=actor+"知情",location=row["code"]+" · 连续性",
                                           excerpt=event["fact"]))
    data=director_semantic.hybrid(series,query,candidates,variants=variants,limit=limit)
    return {**data,"query":query,"count":len(data["sources"])}
