"""Build a minimal, time-scoped context and check the entire public answer before streaming."""
from __future__ import annotations

from dataclasses import dataclass
import re
import unicodedata

from little_crew.runtime import story_graph, story_bible
from little_crew.runtime.director_turn import inline_delivery, instruction

_LINE = re.compile(r"台词|对白|独白|内心话|以.{1,12}(?:的)?(?:口吻|视角)")
_VIEWER = re.compile(r"(?:观众|读者)(?:此时|现在|这时|目前|已经|应该|能|可以|的|在本集)*(?:知|已知|看|视角|掌握|得知|了解|可见|线索)|(?:给|面向)(?:观众|读者)")
_CAUSE = re.compile(r"为什么|为何|原因|因果|追溯|往前追")
_PERSONAL = re.compile(r"亲手|亲眼|亲耳|亲自|我(?:自己|当时|刚刚|刚才|昨天|早就|之前|一直|曾经?)?(?:放|藏|收|拿|交|听见|见过|看见|看过|告诉|答应|保管)|是我.{0,5}的")
_SINGLE = re.compile(r"(?:一|1)句|只说一句")
_LOCATION = re.compile(r"(?:放在|藏在|躲在|就在|位于|存于|在|是|为|叫)([\w\u4e00-\u9fff]{2,20}?)(?:里面|内|里|中|下|旁|后|上|$|[，。；])")
_MARKDOWN = re.compile(r"[\s*_~\x60#\u200b-\u200f]+")


def _clean(text):
    return _MARKDOWN.sub("",unicodedata.normalize("NFKC",text)).casefold()


def _distinct_terms(edges, allowed):
    public=_clean(" ".join(e["subject"]+e["object"] for e in allowed))
    terms=set()
    for e in edges:
        value=e["object"]
        for term in (value,*_LOCATION.findall(value)):
            normalized=_clean(term)
            if len(normalized)>=2 and normalized not in public:
                terms.add(normalized)
    return terms


def _speaker(query, recent, actors):
    def names(s):
        return {a for a in actors if a and a in s}
    matches=names(query)
    if not matches and re.search(r"他|她|这人|该角色|主角|刚才|上面",query):
        for turn in reversed(recent[-8:]):
            if turn["role"]=="user" and (matches:=names(turn["content"])):
                break
    if len(matches)!=1:
        return ""
    return next(iter(matches))


def _causes(query,visible):
    """Only expose a requested event and its actual predecessors, never sibling facts."""
    events={e["id"]:e for e in visible if e["mode"]=="事实" and e["relation"]=="事件"}
    if not _CAUSE.search(query):
        return []
    roots=[e for e in events.values() if e["subject"] in query and e["causes"]]
    def rank(e):
        text=e["object"]
        return sum(text[i:i+2] in query for i in range(len(text)-1))
    roots.sort(key=rank,reverse=True)
    if not roots or len(roots)>1 and rank(roots[0])==rank(roots[1]):
        return []
    result=[]
    seen=set()
    def visit(key,depth):
        if key in seen or key not in events or depth>6 or len(seen)>=12:
            return
        seen.add(key)
        for prev in events[key]["causes"]:
            visit(prev,depth+1)
        result.append(events[key])
    visit(roots[0]["id"],0)
    return result if len(result)>1 else []


@dataclass
class Perspective:
    actor: str
    knowledge: list
    causes: list
    withheld: set
    single: bool
    version: int
    question: str = ""

    def sources(self):
        return [dict(id=f"S{i}",kind="knowledge",title="作品图谱 · "+e["holder"]+e["mode"],
                     location=f"{e['since']} · v{self.version}",
                     excerpt=f"{e['subject']} · {e['relation']} · {e['object']}")
                for i,e in enumerate(self.knowledge+self.causes,1)]

    def instruction(self):
        if self.actor:
            return (f"只用{self.actor}本集知情或误信的内容写台词。误信按角色主观推测呈现。"
                    "不补充未记录的经历、目击、经手或消息来源。不要附幕后解释。"
                    +("只给角色的一句台词。" if self.single else ""))
        return ("只回答本轮问题。观众线索仅来自标为观众已知的条目。"
                "如有单独提供的因果链，只用于说明指定事件的前因，不能推断观众也已知。不要复述其他剧情或解释隐藏内容。")

    def fallback(self):
        if self.question:
            return self.question
        if self.actor:
            e=self.knowledge[0]
            lead="我以为" if e["mode"]=="误信" else ""
            return f'{self.actor}：“{lead}{e["subject"]}{e["object"].rstrip("。！？")}。”'
        lines=[]
        if self.causes:
            lines.append("事件前因　"+" → ".join(e["subject"]+e["object"] for e in self.causes))
        lines.append("观众已知　"+("；".join(e["subject"]+e["object"] for e in self.knowledge) or "本集尚无明确记录。"))
        return "\n".join(lines)

    def review(self, reply):
        if self.question:
            return self.question
        text=re.split(r"\n\s*(?:判断依据|补充说明)[：:]",reply,1)[0].strip()
        if self.actor and self.single:
            lines=[s.strip(" \t*>-") for s in text.splitlines() if s.strip()]
            quoted=[line for line in lines if line.startswith((self.actor+"：",self.actor+":","“","「","\""))]
            if len(quoted)==1:
                text=quoted[0]
            elif len(lines)!=1:
                return self.fallback()
        clean=_clean(text)
        if not clean or any(t in clean for t in self.withheld):
            return self.fallback()
        if self.actor:
            if re.search(r"^[^：:\n]{1,16}[：:]",text) and not text.startswith((self.actor+"：",self.actor+":")):
                return self.fallback()
            evidence=_clean(" ".join(e["object"] for e in self.knowledge))
            if any(m[0] not in evidence for m in _PERSONAL.finditer(clean)):
                return self.fallback()
            if self.single and len(self.knowledge)==1:
                obj=self.knowledge[0]["object"]
                anchors=_LOCATION.findall(obj)
                if anchors and not any(_clean(word) in clean for word in anchors):
                    return self.fallback()
            if self.single and (len(text)>160 or len(re.findall(r"[。！？?!]+",text))>1):
                return self.fallback()
            if re.search(r"观众|图谱|事实是|真相是|实际上|资料显示|知识库",text):
                return self.fallback()
        elif (self.causes and any(_clean(e["object"]) not in clean for e in self.causes)
              or not self.knowledge or not any(_clean(e["object"]) in clean for e in self.knowledge)):
            return self.fallback()
        return text


def resolve(book,board,query,recent):
    text=instruction(query)
    dialogue=bool(_LINE.search(text) and (inline_delivery(query) or re.search(r"认知|知情|误信|口吻|视角|剧透|揭晓",text)))
    audience=bool(_VIEWER.search(text))
    if not (dialogue or audience) or re.search(r"写入|新建节点|改动节点|生成视频|运行节点",text):
        return None
    edges=book.get("graph",[])
    active=next((e for e in book["episodes"] if e["id"]==board),None)
    legacy=story_bible.context(book,active).get("events",[]) if active else []
    if not edges and not legacy:
        return None
    visible=story_graph.visible(book,board)
    if active:
        for i,event in enumerate(legacy):
            if event["kind"]=="知情" and event["actor"]:
                visible.append(dict(id=f"event-{i}",subject="",relation="知情",mode="知情",holder=event["actor"],
                                    object=event["fact"],causes=[],since=active["season"]+"/"+active["code"]))
    question=""
    actor=""
    causes=[]
    if dialogue:
        actor=_speaker(text,recent,{e["holder"] for e in visible if e["holder"]})
        if not actor:
            question="要按哪位角色的认知写？请给出角色名。"
        knowledge=[e for e in visible if actor and e["holder"]==actor]
        if actor and not knowledge:
            question="本集还没有该角色的知情记录，请先确认角色知道哪些事。"
        if knowledge:
            topic=text+" "+next((t["content"] for t in reversed(recent) if t["role"]=="user"),"")
            knowledge.sort(key=lambda e:not e["subject"] or e["subject"] not in topic)
    else:
        knowledge=[e for e in visible if e["mode"]=="观众已知"]
        causes=_causes(text,visible)
        if not knowledge and not causes:
            question="本集还没有明确的观众知情记录，暂不推测观众掌握了什么。"
    knowledge=knowledge[:12]
    hidden=edges+[{"object":e["fact"]} for e in book.get("events",[])]
    return Perspective(actor,knowledge,causes,_distinct_terms(hidden,knowledge+causes),
                       bool(_SINGLE.search(text)),book["version"],question)
