"""Local project reference library. Importing evidence never creates a production plan."""
from __future__ import annotations

from collections import Counter
from functools import lru_cache
import json
import re

from little_crew.runtime import series_bible, story_bible
from little_crew.runtime.director_policy import redact

LABELS = {
    "world": "作品总纲与世界观", "cast": "人物与关系", "arc": "分季故事线", "thread": "伏笔与回收",
    "visual": "美术与场景", "script": "剧本", "novel": "小说原文", "review": "审片与修改意见",
    "sound": "声音与表演", "camera": "镜头与动作", "reference": "创作参考",
    "image": "图片参考", "video": "视频参考", "audio": "音频参考", "node": "节点引用",
}
_SIGNALS = {
    "thread": r"伏笔|回收|暗线|埋线|线索表|揭晓",
    "arc": r"故事线|分季|分集|分卷|季纲|剧情大纲|分集梗概|集纲|剧情走向|主线规划",
    "cast": r"人物|人设|角色|人物小传|人物关系|结盟|人物志|主角团|角色卡",
    "visual": r"美术|场景|画风|视觉|配色|色调|灯光|场地|环境设定|造型|建筑",
    "world": r"创作总纲|世界观|世界设定|世界规则|总纲|作品设定|背景设定|故事框架|设定集|创作边界",
    "review": r"审片|审读|质检|修改意见|返工|纠错|审核报告",
    "sound": r"声音|声线|配音|配乐|音色|音效|表演指导",
    "camera": r"分镜|机位|调度|运镜|动作设计|镜头语言|镜头表",
    "script": r"剧本|台本|脚本|终稿|剧作|台词本",
    "novel": r"小说|原著|原文|章节|正文",
}
_HEADING = re.compile(r"(?m)^[ \t]{0,3}#{1,6}[ \t]+([^\r\n]+)")
_EP = re.compile(r"(?:第\s*)?(\d{1,4})(?:\s*[-~—–至到]\s*(\d{1,4}))?\s*集|(?<!\w)E(\d{1,4})(?!\d)",re.I)
_SCENE = re.compile(r"(?mi)^\s*(?:#{1,4}\s*)?(?:\[场\d+\]|场\d+[:：]|SC[- ]?\d+\b|第\s*\d+\s*场)")
ROLES = {
    "world": {"script.draft","script.final","script.planning","episode.plan","art.bible","scene.library","shot.list"},
    "cast": {"script.draft","script.final","character.sheet","character.anchor_set","shot.list","shot.voice"},
    "arc": {"script.draft","script.final","episode.plan","shot.list","script.planning"},
    "thread": {"script.draft","script.final","script.critique","continuity.report","shot.list"},
    "visual": story_bible.DESIGN | story_bible.MEDIA | {"shot.list","review.verdict"},
    "review": story_bible.REVIEW | {"post.plan"},
    "sound": story_bible.AUDIO | {"shot.video","post.plan"},
    "camera": {"shot.list","shot.video","shot.image","previs.layouts","post.plan"},
    "script": {"script.draft","script.final","script.critique","shot.list","continuity.report","shot.voice","post.plan"},
    "novel": {"script.draft","script.final","script.critique","script.planning","shot.list"},
}


def category(text):
    counts = {key:len(re.findall(pattern,text)) for key,pattern in _SIGNALS.items()}
    return max(counts,key=counts.get) if any(counts.values()) else ""


def describe(item):
    name = item.get("name","")
    if item.get("kind") != "text":
        return {"name":name, "category":item["kind"], "tags":[item["kind"]], "length":0}
    text = item.get("text","")
    headings = _HEADING.findall(text)
    heading_types = Counter(filter(None,(category(h[:120]) for h in headings)))
    declared = category(name) or category(text.splitlines()[0][:100] if text else "")
    from little_crew.agent.manuscript import TIMED_SECTION, LOCATION_SECTION
    short_script = LOCATION_SECTION.search(text)
    if (_SCENE.search(text) or TIMED_SECTION.search(text) or short_script) and (
            not declared or re.search(r"(?:剧本|台本|脚本|终稿)",name)):
        declared = "script"
    primary = declared or next(iter(dict(heading_types.most_common(1))), "") or (
        "novel" if re.search(r"第[一二三四五六七八九十百零\d]+章",text) else "reference")
    tags = list(dict.fromkeys([primary,*[k for k,n in heading_types.most_common() if n >= 2]]))
    return dict(name=name, category=primary, tags=tags, length=len(text), headings=len(headings))


def classify(items):
    return [describe(item) for item in items]


def supporting(items):
    return any(item.get("kind") == "text" and describe(item)["category"] in ROLES.keys()-{"script","novel"} for item in items)


def _home(series):
    home = series/"knowledge"
    if home.resolve() != home or (home/"series.json").is_symlink():
        raise ValueError("作品资料目录无效")
    return home


def records(series):
    if not series:
        return []
    return series_bible.load(_home(series),strict=True).get("documents",[])


def visible(doc, context):
    if doc["scope"]=="work":
        return True
    if doc["scope"]=="season":
        return doc["season"] == context.get("seasonId","S01")
    return doc["board"] == context.get("boardId") and bool(doc["board"])


def public(doc):
    return {k:v for k,v in doc.items() if k not in ("text","url","nodeId","choices","highlights")} | {"label": LABELS[doc["category"]], "highlightCount":len(doc.get("highlights",[]))}


def store(series, items, context, *, expected=None):
    scope = context.get("directorScope","auto")
    if scope=="auto":
        scope="work"
    if scope not in ("work","season","episode"):
        raise ValueError("请切换至作品、本季或本集范围保存资料")
    if scope=="episode" and not context.get("boardId"):
        raise ValueError("请先打开对应集的画布")
    docs = []
    for item in items:
        desc = describe(item)
        if desc["category"]=="node":
            continue
        row = {**desc, "scope":scope,"board":context.get("boardId","") if scope=="episode" else "",
               "season":context.get("seasonId","S01") if scope=="season" else ""}
        row["id"] = story_bible.fingerprint([row[k] for k in ("name","scope","board","season")])
        content = {k:item[k] for k in ("text","url") if k in item}
        row.update(content, digest=story_bible.fingerprint(content))
        docs.append(row)
    if not docs or len({d["id"] for d in docs}) != len(docs):
        raise ValueError("没有可归档文件或本批存在同名文件，请先区分名称")
    def save(data):
        old = {doc["id"]:doc for doc in data.get("documents",[])}
        if expected is not None and expected != revision(list(old.values())):
            raise ValueError("资料库已变化，请重新预览")
        for doc in docs:
            previous = old.get(doc["id"],{})
            doc["revision"] = previous.get("revision",0) + int(doc["digest"]!=previous.get("digest"))
            if previous.get("digest")==doc["digest"]:
                doc.update({k:previous[k] for k in ("choices","highlights") if k in previous})
            old[doc["id"]] = doc
        if len(old)>1000 or sum(d["length"] for d in old.values())>5_000_000:
            raise ValueError("资料库容量不足，请先整理旧资料。")
        data["documents"] = list(old.values())
    series_bible.locked_merge(_home(series),save,strict=True)
    actual = {doc["id"]:doc for doc in records(series)}
    if any(actual.get(d["id"]) != d for d in docs):
        raise ValueError("保存后核对未通过，请刷新资料库")
    return [public(doc) for doc in docs]


def revision(docs):
    return story_bible.fingerprint([(d["id"],d["revision"],d["digest"]) for d in docs])


def remove(series, item_id, expected):
    def update(data):
        docs = data.get("documents",[])
        if revision(docs)!=expected:
            raise ValueError("资料库已更新，请重新载入")
        if not any(doc["id"]==item_id for doc in docs):
            raise ValueError("资料已移除")
        data["documents"] = [doc for doc in docs if doc["id"]!=item_id]
    series_bible.locked_merge(_home(series),update,strict=True)


@lru_cache(maxsize=64)
def _sections(text, main):
    """Keep heading ancestry and precise line references. Do not parse numeric headings as scenes."""
    result, stack = [], []
    marker=""
    for line_no,line in enumerate(text.splitlines(),1):
        if not line.strip():
            continue
        if match := re.match(r"^\s*(#{1,6})\s+(.+)",line):
            level = len(match[1])
            stack = [entry for entry in stack if entry[0] < level]
            stack.append((level,match[2][:120]))
        if re.match(r"^\s*(?:#{1,6}\s*)?(?:[【\[]\s*)?(?:第\s*[一二两三四五六七八九十百零\d]+\s*集|(?:S\d+-)?E\d+)(?=$|[\s.。:：、·【】\[\]｜|])",line,re.I):
            marker=line[:80]
        heading = " / ".join(x[1] for x in stack[-2:])
        section=next((category(label) for _,label in reversed(stack) if category(label) in ROLES), "")
        kind = section or main
        location = (heading+" · " if heading else "")+f"第{line_no}行"
        ancestors=" / ".join([marker,*(label for _,label in stack)])
        for start in range(0,len(line),300):
            body = line[start:start+340].strip()
            if not body:
                continue
            result.append((kind,location,body,start,line_no,ancestors))
            if start+340 >= len(line):
                break
    return result


def _within_episode(doc, context, category_name, location, text):
    if context.get("directorScope")=="work":
        return True
    code = str(context.get("request",{}).get("episodeId") or "")
    ep = re.fullmatch(r"(?:S\d+-)?E?(\d+)",code,re.I)
    from little_crew.runtime.director_creation import _EP_NUMBER, _episode_number
    seasonal = re.findall(r"(?:第([一二三四五六七八九十\d]+)季|\bS(\d+)\b)", location+" "+text)
    if seasonal:
        for value, digits in seasonal:
            n = value or digits
            if not n.isdecimal() and re.fullmatch(_EP_NUMBER,n):
                n=str(_episode_number(n))
            season = str(context.get("seasonId","S01")).removeprefix("S")
            if not season.isdecimal() or not n.isdecimal() or int(n)!=int(season):
                return False
    if context.get("directorScope")=="season":
        return True
    tagged=re.sub(rf"第\s*({_EP_NUMBER})\s*集",lambda m:f"第{_episode_number(m[1])}集",location+" "+text)
    markers = list(_EP.finditer(tagged))
    if any(not ep or int(m[1] or m[3]) > int(ep[1]) or m[2] and int(m[2])>int(ep[1]) for m in markers):
        return False
    if doc["scope"]!="episode" and (doc["category"] in ("arc","thread") or category_name in ("thread","arc")):
        return bool(markers)
    return True


def raw_chunks(docs, context, *, products=None):
    for doc in docs:
        if not visible(doc,context):
            continue
        if "text" not in doc:
            if products is None:
                yield dict(kind="knowledge",title=doc["name"],excerpt=LABELS[doc["category"]]+"，仅登记素材，未分析内容",
                           location=f"作品资料 · v{doc['revision']}",mediaUrl=doc.get("url",""))
            continue
        for cat,loc,body,offset,line,section in _sections(doc["text"],doc["category"]):
            if products is not None and not products.intersection(ROLES.get(cat,set())):
                continue
            if not _within_episode(doc, context, cat,doc["name"]+" "+section,body):
                continue
            yield dict(kind="knowledge",title=doc["name"],category=cat,documentId=doc["id"],
                       line=line,section=section,episodeBound=doc["scope"]=="episode",
                       location=f"{LABELS[cat]} · v{doc['revision']} · {loc}"+(f" +{offset}" if offset else ""),
                       excerpt=body)


def chunks(docs,context,*,products=None):
    from little_crew.runtime import document_study
    if not docs:
        return
    for row in document_study.scan(docs,context)["rows"]:
        if row.get("withheld") or row.get("incomplete"):
            continue
        if products is not None and not products.intersection(ROLES.get(row.get("category"),())):
            continue
        yield {k:v for k,v in row.items() if k not in ("section","subject","episodeBound","highlight","approvedQuote","confirmed","duplicate")}


def handoffs(docs,context,plan):
    from little_crew.runtime import document_study
    result=document_study.packets(document_study.scan(docs,context),context,plan) if docs else {}
    return result
