"""Spatial facts at the first instant. Never infer a missing subject or a later event."""
import re

from little_crew.agent.shot_direction import normalize_facts, shot_prop_refs

# Position relative to a named landmark, not screen coordinates or camera movement.
_STANDING = (
    r"(?:仍然|仍|正|依然|已经|已)?(?:站在|坐在|蹲在|靠在|位于|停在|处在|立在)"
    r"(?P<landmark>[^，。；、,;：:\n]{1,24}?)(?:的)?(?P<side>内侧|外侧|左侧|右侧|前方|后方|旁边|里面|外面|内|外)"
    r"(?=$|[，。；,;！\n])")
_BAD = re.compile("随后|接着|稍后|然后|将要|画面|镜头|画外|屏幕|视野|构图|身后|左前|右前|远处|远方")


def custom_gate(manual, state):
    return bool(re.search("不等距|宽窄交替|断(?:裂|开)的?门杆|缺(?:口|杆)|镂花|雕花|门扇敞开", manual + "。" + state))


def _prop_aliases(ref, refs):
    """Allow a shorter noun only when it distinguishes one bound prop."""
    name = ref["prop"]
    aliases = [name]
    for length in range(min(4, len(name) - 1), 2, -1):
        suffix = name[-length:]
        if sum(p["prop"].endswith(suffix) for p in refs) == 1:
            aliases.append(suffix)
    return aliases


def close_subject(shot, manual):
    """Resolve the insert from the first framing clause, never copy subsequent action."""
    if shot.get("shotSize") != "close":
        return ""
    direction = shot.get("direction") or {}
    opening = str(direction.get("startState") or "")
    first = re.split("[，。；,;\n]", str(shot.get("description") or ""), 1)[0][:80]
    if (re.search("特写|对焦|聚焦|面部|脸部|双眼|眼睛", manual)
            or re.search("脸|面部|双眼|瞳孔|表情|看向|望向|盯着|随后|背景|画外", first)
            or not re.search("特写|近景|占据画面|占满画面", first)):
        return ""
    refs = shot_prop_refs(shot)
    facts = normalize_facts(direction.get("startFacts"), shot.get("characters") or [], refs)
    present = {fact["propId"] for fact in facts if fact.get("position") and fact.get("propId")}
    hits = [ref["prop"] for ref in refs
            if any(alias in first and (alias in opening or ref["propId"] in present)
                   for alias in _prop_aliases(ref, refs))]
    return hits[0] if len(hits) == 1 else ""


def prop_facing(shot, manual):
    """Only resolve an explicit front-to-actor relation at the opening instant."""
    direction = shot.get("direction") or {}
    cast = [name for name in shot.get("characters") or [] if name]
    refs = shot_prop_refs(shot)
    if not cast or not refs or re.search("朝向|正面朝|背面朝|背对|面向|朝镜头", manual):
        return []
    state = str(direction.get("startState") or "")
    facts = normalize_facts(direction.get("startFacts"), cast, refs)
    results = []
    for ref in refs:
        name = ref["prop"]
        aliases = _prop_aliases(ref, refs)
        positions = [f["position"] for f in facts if f.get("propId") == ref["propId"] and f.get("position")]
        for clause in re.split("[，；。,;\n]", state):
            if any(re.fullmatch(r"(?:台上|桌上|台面上|桌面上|眼前的|面前的)?[^，；。]{0,6}" + re.escape(alias)
                                + r"的?正面朝.*", clause) for alias in aliases):
                positions.append(clause)
        targets = set()
        for position in positions:
            if re.search("随后|接着|然后|将要|不要|不再|并非|不是|避免|改为|转向|背对|不可|禁止|不能|不让|勿让", position):
                continue
            for target in re.findall(r"正面朝(?:向)?([^，。；、,;！\n]+)", position):
                if target in ("他", "她") and len(cast) == 1:
                    target = cast[0]
                targets.add(target)
        if len(targets) == 1 and targets.issubset(cast):
            results.append(dict(subject=name, propId=ref["propId"], target=targets.pop()))
    return results


def facing_caption(rows):
    if not rows:
        return ""
    text = "；".join(f"「{row['subject']}」正面朝向{row['target']}" for row in rows)
    return text + "。按机位呈现可见面，允许只见侧背，不为展示细节转向镜头。"


def placements(shot):
    direction = shot.get("direction") or {}
    cast = shot.get("characters") or ()
    facts = normalize_facts(direction.get("startFacts"), cast, shot_prop_refs(shot))
    rows = []
    state = str(direction.get("startState") or "")
    for name in cast:
        if not name:
            continue
        evidence = [state, *(f["pose"] for f in facts if f.get("character") == name and f.get("pose")),
                    *("位于"+f["position"].removeprefix("位于") for f in facts
                      if f.get("character")==name and f.get("position"))]
        for i, text in enumerate(evidence):
            # Only a structured pose field already identifies the actor.
            subject = re.escape(name)
            if i:
                subject = "(?:" + subject + ")?"
            match = re.search(r"(?:^|[，。；,;：:\n])" + subject + _STANDING, text)
            if not match or _BAD.search(match["landmark"]):
                continue
            landmark, side = match["landmark"], match["side"]
            if len(landmark) < 2 or landmark in cast:
                continue
            rows.append(dict(subject=name, landmark=landmark, relation=side, kind="actor"))
            break
    for fact in facts:
        if fact.get("propId") and fact.get("position") and not _BAD.search(fact["position"]):
            rows.append(dict(subject=fact["prop"], propId=fact["propId"], relation=fact["position"], kind="prop"))
    return rows


def describe(rows, tight, *, regular_bars=False):
    parts = []
    for row in rows:
        if row["kind"] == "prop":
            parts.append(f"「{row['subject']}」的位置为{row['relation']}")
            continue
        landmark = row["landmark"]
        parts.append(f"{row['subject']}位于「{landmark}」{row['relation']}")
        if not tight and landmark.endswith(("门", "闸")) and not landmark.endswith(("部门", "家门", "校门口")):
            parts.append("画面需辨认出门体和出入口边界，栏杆或散置的链条不能替代门体")
            if regular_bars and landmark.endswith(("栅门", "栅栏门")):
                parts.append("沿用原门框与门扇，竖杆按同一节距排列，透视变化连续，人物处不扩缝、不断杆")
            if re.search("链锁|上锁|锁住|锁着|挂锁", landmark):
                parts.append("锁具附在门体闭合处")
    if not parts:
        return ""
    rule = ("保持相对位置，景别外的物件不为交代方位强行入画。" if tight else
            "用可见边界、前后遮挡交代站位。场景参考缺少本镜指定物件时，在对应位置补齐，保留其余结构。")
    return "空间定位：" + "；".join(parts) + "。" + rule
