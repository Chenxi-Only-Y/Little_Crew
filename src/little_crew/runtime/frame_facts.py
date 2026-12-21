"""Select visible structured facts for generation. Never edit the storyboard or review contract."""
import re

# Only recognise standalone descriptive attributes. An action involving a shoe,
# a hand holding a prop or a negative instruction must survive a crop.
_FEET = re.compile(r"脚尖摆正|(?:双脚|鞋面|鞋子|鞋底|鞋尖|脚踝)(?:已|被雨水|被海水)?(?:浸透|湿透|沾水|干燥|沾满泥水)|(?:穿着?|脚穿)?(?:黑|白|米|灰|红|蓝|棕)?色?(?:运动鞋|皮鞋|雨靴|布鞋|球鞋)")
_LEGS = re.compile(r"(?:身穿|穿着?|下穿)?(?:黑|白|米|灰|红|蓝|棕|深蓝|卡其)?色?(?:长裤|短裤|牛仔裤|裤腿湿透)")
_HANDS = re.compile(r"(?:她|他)?(?:双手|两手)(?:始终)?(?:自然)?(?:下垂|垂下|垂在身侧|垂于身侧)")
_ATTRIBUTE = re.compile(r"(?:黑|乌黑|棕|金|银|白|红|米|深蓝|蓝|灰|青|绿|黄|紫|粉|橙)色?(?:齐耳|及肩|长袖|短袖|长款|短款)?(短发|长发|外套|夹克|衬衫|长裤|短裤|牛仔裤)")
_EMPTY = re.compile(r"空镜(?:头)?|无人出镜|画面中没有人物|无人物入镜")
_PROTECTED = re.compile("必须|务必|不许|禁止|不要|不可|可见|入镜|特写|同框|露出|展示|看清|拍到|没有|不能|不得")


def empty_shot(shot, user):
    if shot.get("characters"):
        return False
    state = (shot.get("direction") or {}).get("startState") or shot.get("description") or ""
    return any(_EMPTY.match(part.strip()) for part in re.split("[，。；]", user + "。" + state))


def select(shot, edits, dynamic, facts, brief, assets, shared, notes):
    """Priority within a single actor: explicit edit, opening, state, sheet, series."""
    cast = shot.get("characters") or []
    direction = shot.get("direction") or {}
    user = "。".join(filter(None, edits))
    opening = str(direction.get("startState") or "")
    size = shot.get("shotSize")
    close = size in ("medium_close", "close", "extreme_close")
    empty = empty_shot(shot, user)
    opening_parts = re.split("[，。；、]", opening)
    protected = user + "。" + "。".join(part for part in opening_parts if _PROTECTED.search(part))
    keep_all = re.search("全身|从头到脚|全景", protected)
    clipped = set()
    merged = set()
    replaced = set()
    known = {}
    actor = cast[0] if len(cast) == 1 else ""

    locations = {f.split(" · ")[0] for f in facts if " · v" in f}

    def attribute(text):
        if not actor or _PROTECTED.search(text):
            return None
        value = text.removeprefix(actor)
        value = re.sub("^(?:换成|改穿|换上|身穿|穿着|穿|留着)", "", value)
        if _HANDS.fullmatch(value):
            return "手势", "下垂"
        if source_hair := re.fullmatch(r"(.{1,8}(?:短发|长发))(?:被|随).{1,18}", value):
            value = source_hair[1]
        if match := _ATTRIBUTE.fullmatch(value):
            slot = match[1]
            category = ("发型" if slot.endswith("发") else "裤装" if slot.endswith("裤") else
                        "外套" if slot == "夹克" else slot)
            return category, value.replace("色","")
        return None

    def filter_parts(text, source):
        out = []
        for match in re.finditer(r"([^，、；。]+)([，、；。]?)", text):
            part = match[1].strip()
            token = part.removeprefix(actor)
            if source == "系列" and part in locations:
                merged.add("地点")
                continue
            if source == "系列" and part == "不做其他手部动作" and "垂手姿势" in clipped:
                continue
            if not _PROTECTED.search(token) and not keep_all:
                if (size in ("medium", "medium_full") or close) and _FEET.fullmatch(token) and not re.search("鞋|脚|靴", protected):
                    clipped.add("鞋脚")
                    continue
                if close and _LEGS.fullmatch(token) and "裤" not in protected:
                    clipped.add("裤装")
                    continue
                if (close and _HANDS.fullmatch(token) and not re.search("手(?!绘)|持物|拿着|握着", protected)
                        and not direction.get("startHoldings")):
                    clipped.add("垂手姿势")
                    continue
            if (source == "连续性" and len(token) >= 3
                    and token in opening_parts):
                merged.add("姿态")
                continue
            attr = attribute(part)
            if (attr and (prior := known.get(attr[0])) and prior[0] != source
                    and not (source == "开场" and re.search("被|随", part))):
                if prior[1] == attr[1]:
                    merged.add(attr[0])
                else:
                    replaced.add(attr[0])
                continue
            if attr:
                known[attr[0]] = source, attr[1]
            out.append(match[0])
        return "".join(out).rstrip("，、；")

    for part in re.split("[，、。；\\n]", user):
        if attr := attribute(re.sub("^(?:必须|务必)", "", part.strip())):
            known[attr[0]] = "手动", attr[1]

    def clean(line, source, prefix):
        body = filter_parts(line[len(prefix):], source)
        return prefix + body if body else ""

    # Keep prose verbatim unless a recognised fact must be removed.
    if opening and actor and "\n" not in opening:
        filtered = clean("首帧状态：" + opening, "开场", "首帧状态：")
        if clipped or merged or replaced:
            dynamic = [filtered if x == "首帧状态：" + opening else x for x in dynamic]
    visible = []
    for fact in facts:
        prefix, sep, _ = fact.partition("：")
        if actor and sep and prefix in (actor+"穿戴", actor+"姿态", actor+"服装", actor+"发型"):
            fact = clean(fact, "连续性", prefix+sep)
        if fact:
            visible.append(fact)
    if actor:
        assets = [clean(x, "人物档案", actor+"：") if x.startswith(actor+"：") else x for x in assets]
    if brief.startswith(shared):
        if empty:
            notes.append("空镜未注入系列人物摘要，保留当前场景与光线。")
            brief = ""
        elif actor:
            brief = clean(brief, "系列", shared)
            if brief:
                brief = "系列补充：" + brief[len(shared):]
    if clipped:
        notes.append("按景别略去画外" + "、".join(sorted(clipped)) + "，原始状态仍用于连续性核对。")
    if merged:
        notes.append("合并重复描述：" + "、".join(sorted(merged)) + "。")
    if replaced:
        notes.append("按手动要求、开场、连续性、人物档案、系列摘要的顺序解决冲突：" + "、".join(sorted(replaced)) + "。")
    return dynamic, visible, brief, assets
