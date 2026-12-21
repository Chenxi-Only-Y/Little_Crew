"""Lossless planning boundaries for long, unmarked narrative. No model calls."""
from __future__ import annotations

import re

# Sizing applies to planning units only. It is not a duration or shot quota.
# Match numbered screenplay headings with timing, not arbitrary numbered notes.
TIMED_SECTION = re.compile(
    r"(?m)^[ \t]{0,3}#{1,6}[^\S\r\n]+(\d{1,3})[^\S\r\n]+"
    r"([^\r\n]{1,245}?[｜|][^\S\r\n]*\d{1,4}(?:\.\d+)?[^\S\r\n]*"
    r"(?:[-–—~～至])[^\S\r\n]*\d{1,4}(?:\.\d+)?[^\S\r\n]*(?:秒|[sS]))[^\S\n]*$"
)
# A scene slug requires an explicit location indicator. Numbered notes alone
# (for example "### 01 城市地图") are not scene boundaries.
LOCATION_SECTION = re.compile(
    r"(?m)^[ \t　]*(?:#{1,6}[ \t　]+)?(\d{1,3})[ \t　]+"
    r"((?:内外景|内景|外景)(?:[ \t　·.：:／/—-][^\r\n]{0,240})?)[ \t　\r]*$"
)
MIN_PROSE = 1200
_BLOCK = 480
_START = re.compile(
    r"^(?:[＊*#\s]*(?:第[零一二三四五六七八九十百\d]+[章节回]|(?:清晨|黄昏|翌日|次日|深夜|与此同时|另一边|几天后|数年后)[，。·：:])"
    r"|.{0,7}(?:走进|回到|来到|抵达|穿过|绕到|赶到|转入|踏进|推门进入).{1,24}(?:街|巷|路口|教堂|厅|房|室|院|楼|站|店|家|门))"
)
_BOUNDARY = re.compile(r"\n+|[。！？!?…]+[”」』’）)]*")
_LABEL = re.compile(r"^([\u4e00-\u9fffA-Za-z·]{1,12})(?:[（(][^()（）\n]{1,20}[）)])?\s*[：:]\s*(.+)$")
_SPEECH = re.compile(r"^([\u4e00-\u9fffA-Za-z·]{1,6}?)(?:低声|轻声|小声|大声|缓缓)?(?:说道|问道|答道|说|问|喊|道)[：:，,]?\s*[“「\"]([^”」\"]+)[”」\"]")


def long_prose(text: str) -> bool:
    return len(re.sub(r"\s+", "", text)) >= MIN_PROSE and not text.lstrip().split("\n", 1)[0].endswith("制作简报")


def prose_blocks(text: str) -> list[str]:
    """Prefer changes of place and paragraph breaks. Never cut through a quotation."""
    if not long_prose(text):
        return [text]
    points = []
    previous = 0
    quote = None
    pairs = {"“": "”", "「": "」", "『": "』", '"': '"'}
    for match in _BOUNDARY.finditer(text):
        for ch in text[previous:match.end()]:
            if quote and ch == quote:
                quote = None
            elif not quote and ch in pairs:
                quote = pairs[ch]
        previous = match.end()
        if not quote:
            points.append((previous, "\n" in match[0]))
    start = 0
    result = []
    while start < len(text):
        ends = [(i, para) for i, para in points if i-start >= 140]
        if not ends:
            break
        change = next((i for i, para in ends if para and i-start <= _BLOCK+120
                       and _START.match(text[i:i+64].strip())), None)
        if change:
            end = change
        elif len(text) - start <= _BLOCK + 120:
            break
        else:
            end = min(ends, key=lambda p: abs(p[0]-start-_BLOCK) + (0 if p[1] else 120))[0]
        if not text[end:].strip():
            break
        result.append(text[start:end])
        start = end
    result.append(text[start:])
    return result


def coverage_passages(source, limit):
    """Use the same ordered source spans for the writer and its coverage check."""
    parts = prose_blocks(source)
    count = min(len(parts), limit)
    if count < 2:
        return []
    return ["".join(parts[i*len(parts)//count:(i+1)*len(parts)//count]).strip() for i in range(count)]


def missing_passages(passages, scenes):
    # A location name alone is not evidence that a whole episode was adapted.
    excerpts = [s for scene in scenes for s in scene.get("sourceExcerpts", []) if len(s) >= 6]
    body = "\n".join(s.get("text", "") for s in scenes)
    missing = []
    for i, part in enumerate(passages, 1):
        if any(s in part and sum(s in other for other in passages) == 1 for s in excerpts):
            continue
        if any(part[j:j+10] in body and len(part[j:j+10].strip()) >= 8 for j in range(max(0, len(part)-9))):
            continue
        missing.append(i)
    return missing


def split_opening(rows, episode):
    if len(rows) != 1 or rows[0].get("heading") != "开场":
        return rows
    parts = prose_blocks(rows[0]["text"])
    if len(parts) < 2:
        return rows
    return tuple({"id": f"SC-{episode}-{i:03d}", "index": i, "heading": f"原文段落 {i:02d}",
                  "text": body.strip()} for i, body in enumerate(parts, 1))


def prose_dialogue(text: str):
    """Unattributed quotes remain in the source, not in the dubbing cast."""
    lines = []
    for line in text.splitlines():
        line = line.strip()
        match = _SPEECH.match(line) or _LABEL.match(line)
        if not match:
            continue
        speaker, words = match.groups()
        if speaker.endswith(("的", "声", "着", "说", "问", "叮嘱", "起伏")) or speaker in {"标题", "时间", "地点"}:
            continue
        words = words.strip(' “”「」"')
        if words:
            lines.append({"character": speaker, "line": words})
    return lines


def attributed_speech(text, cast):
    """Only infer a speaker from a single named participant outside the quotation."""
    names = sorted({name for name in cast if isinstance(name, str) and name}, key=len, reverse=True)
    lines = []
    for paragraph in text.splitlines():
        explicit = prose_dialogue(paragraph)
        if explicit and explicit[0]["character"] in names:
            lines.extend(explicit)
            continue
        quotes = list(re.finditer(r'“([^”\n]+)”|「([^」\n]+)」', paragraph))
        if not quotes:
            continue
        narration = re.sub(r'“[^”]*”|「[^」]*」', "", paragraph)
        speakers = [name for name in names if name in narration]
        if len(speakers) != 1:
            continue
        for quote in quotes:
            words = (quote[1] or quote[2]).strip()
            if words and (words[-1] in "。？！!?…" or paragraph[:quote.start()].endswith(("：", ":"))):
                lines.append({"character": speakers[0], "line": words})
    return lines
