"""Check grounded source labels and the continuity of short, in-chat storyboards."""
from __future__ import annotations

import re

from little_crew.runtime.shot_handoff import location_conflict, projected_location

_CITE = re.compile(r"(?:【|\[)\s*(S\d{1,6})\s*(?:】|\])")
_ATTRIBUTION = re.compile(r"(?m)^(?P<lead>[ \t>*-]*(?:出处|资料来源|来源|引用来源)[：:][ \t*]*)(?P<body>[^。；\n]+)")
_DOC = re.compile(r"《[^《》\n]{1,180}》")
_VISUAL = re.compile(r"【画面】|\[画面\]|(?:^|\n)[ \t]*(?:镜头\s*\d+|第\s*\d+\s*镜|\d+[.、])\s*[：:]?",re.M)
_EMPTY = re.compile(r"^(?:(?:车窗|玻璃|窗户)(?:这边|那边|旁边|边)的?|靠窗的?|她的|他的|原来那(?:个|张))?"
                    r"(?:座位|座椅|椅子|位子)(?:上)?(?:已经|已|突然|变得|现在|此时|竟然)?(?:空了|空着|空空如也|空无一人)[。！]?$")
_CROSS = re.compile(r"起身|站起|下车|上车|离座|走出|走入|离开座位|回到座位|移开|换座|让座|挪开|重新坐|坐回|"
                    r"闪回|回忆|转场|跳切|切至|跳时|片刻后|[分秒时天年]后|梦境|空座|幻觉|超现实|刻意留空")
_MOTION = re.compile(r"走到|走进|走出|离开|跨过|穿过|上车|下车|站起|起身|移动到|换到|挪到|登上|回到|跳切|闪回|转场")


def source_map(rows):
    return {r["id"]:r for r in rows if isinstance(r,dict) and isinstance(r.get("id"),str)
            and r.get("title") and r.get("location")}


def cite_reply(text,sources):
    """The resolver owns filenames, versions and lines. No guessing when an ID is unknown."""
    def metadata(key):
        row=sources.get(key)
        if not row:
            return "〔来源未核实〕"
        title=" ".join(row["title"].splitlines())
        loc=" ".join(row["location"].splitlines())
        return f"【{key}】《{title}》 · {loc}"

    def replace_label(match):
        body=match["body"]
        keys=list(dict.fromkeys(_CITE.findall(body)))
        if not keys:
            return match[0]
        # Keep any quote that follows the source metadata in the same sentence.
        tail=re.search(r"(?:，|,|。)?(?:原文|摘录|引文)[：:为“「]",body)
        return match["lead"]+"、".join(map(metadata,keys))+(body[tail.start():] if tail else "")

    def replace_inline(match):
        line=match[0]
        keys=set(_CITE.findall(line))
        if len(keys)==1:
            row=sources.get(next(iter(keys)))
            if row and row.get("documentId") and len(_DOC.findall(line))==1:
                def document(title):
                    if re.search(r"\.(?:md|txt|pdf|docx?)》$",title[0],re.I) or re.search(r"据|查阅|参见|见《|出自|来自",line):
                        return "《"+" ".join(row["title"].splitlines())+"》"
                    return title[0]
                line=_DOC.sub(document,line)
        return _CITE.sub(lambda m:"【"+m[1]+"】" if m[1] in sources else "〔来源未核实〕",line)
    return re.sub(r"[^。；\n]+",replace_inline,_ATTRIBUTION.sub(replace_label,text))


def storyboard_request(query):
    return bool(re.search(r"分镜|镜头表|分成.{0,4}镜|小镜头",query)
                and not re.search(r"照抄|逐字|原文不动|保持原文|不要改|只读|仅核对",query))


def check_storyboard(text,query):
    """Repair only a standalone unsupported empty-seat assertion between occupied views."""
    if "行" in query and "分镜" in query and storyboard_request(query) and not re.search(r"分行|换行|代码块",query):
        # Preserve the pairing when the model splits each sound/visual cue onto two lines.
        text=re.sub(r"(?m)^([^\n]*【声音】[^\n【]+)\n[ \t]*(?=【画面】)",r"\1 ",text)
        text=re.sub(r"\n{2,}(?=【声音】)", "\n",text)
    visual=re.compile(r"【画面】|\[画面\]") if "【画面】" in text or "[画面]" in text else _VISUAL
    matches=list(visual.finditer(text))
    if len(matches)<2:
        return text,[]
    scenes=[]
    for index,match in enumerate(matches):
        end=matches[index+1].start() if index+1<len(matches) else len(text)
        scenes.append(re.split(r"【声音】|\[声音\]|\n\s*判断依据",text[match.end():end],1)[0].strip())
    changes=[]
    warnings=[]
    for i,scene in enumerate(scenes):
        if i and not _CROSS.search(scene) and not _MOTION.search(scene):
            for actor in ("她","他"):
                old=projected_location(scenes[i-1],actor,2)
                new=projected_location(scene,actor,2)
                if location_conflict(old,new):
                    warnings.append(f"第{i}镜到第{i+1}镜，{actor}从「{old}」变到「{new}」，需要交代移动。")
        if not i or i+1==len(scenes):
            continue
        before,after=scenes[i-1],scenes[i+1]
        if _CROSS.search(query+before+scene+after) or re.search(r"空(?:位|了|着)|空荡|无人|离开|消失",query):
            continue
        actor=next((name for name in ("她","他") if name in before and name in after
                    and re.search(r"窗|座|椅|玻璃",before)
                    and re.search(r"倒影|映出|映着|仍然?坐|还坐|坐着|玻璃|靠窗",after)),None)
        if not actor:
            continue
        for sentence in re.finditer(r"[^。！？\n]+[。！？]?",scene):
            if sentence[0].strip().startswith(("他的","她的")) and not sentence[0].strip().startswith(actor+"的"):
                continue
            if not _EMPTY.fullmatch(sentence[0].strip()) or not (scene[:sentence.start()]+scene[sentence.end():]).strip():
                continue
            if any(re.search(actor+r"(?:已经|悄悄|缓缓|突然|转身|独自|默默)*(?:离开|走了|走出|起身|不在|消失|换座|离去|站起|下车)",s)
                   for s in (before,scene,after)):
                continue
            start=text.index(scene,matches[i].end())+sentence.start()
            changes.append((start,start+len(sentence[0])))
    for start,end in reversed(changes):
        text=text[:start]+text[end:]
    return text,list(dict.fromkeys(warnings))[:3]
