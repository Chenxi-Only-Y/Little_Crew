"""Opening-frame overlap. Only explicit, attributable facts create a review obligation."""
import re

from little_crew.agent.shot_direction import normalize_facts, shot_prop_refs

_OBJECTS = {
    "window": ("窗框", "窗棂", "窗格", "窗台", "窗沿"),
    "table": ("桌沿", "桌边", "桌面", "桌子", "木桌", "餐桌", "书桌", "柜台"),
    "chair": ("椅背", "椅子", "靠背", "扶手", "座椅"),
    "vehicle": ("车窗框", "车门框", "车窗沿", "车门", "车身", "车顶", "车柱", "A柱", "B柱"),
    "tree": ("树干", "树枝", "树干边缘", "树冠", "树丛"),
    "door": ("门框", "门扇", "门柱", "门板"),
}
_CONTINUITY = {
    "window": "保持窗框的衔接与透视，透明玻璃仍可透视",
    "table": "桌沿和台面按原透视连续延伸",
    "chair": "保持椅背和支撑结构相连",
    "vehicle": "沿用车身轮廓和开口边界，区分实体和透明玻璃",
    "tree": "枝干沿自然走势相连",
    "door": "保持门体与门框的连接和原开度",
    "person": "前后人物轮廓分明，肢体各自归属",
}
_PART = r"(?:左|右)?(?:肩膀|肩部|肩|臂|手臂|手|腿|膝盖|膝部|脸颊|脸|眼睛|侧身)|半边脸|半张脸|半边身体|部分身体|腰部以下|腰以下|腰部|下半身|双腿|双膝|上身|胸口|一侧肩膀"
_VERB = r"(?:局部|部分|恰好|正好|稍微|略微)?(?:遮住|遮挡|挡住|遮去|挡去)了?"
_SPLIT = r"[，,。；;：:\n！!]"
_OVERRIDE = r"无遮挡|不遮挡|不可遮|不要遮|露出全脸|完整露出|全身可见|不得遮|不能遮"


def kind_of(label):
    # Use the longest suffix: a car window frame is part of the vehicle.
    return max(((len(word), kind) for kind, words in _OBJECTS.items()
                for word in words if label.endswith(word)), default=(0, ""))[1]


def _pair(text, cast, owner):
    """A structured pose may omit its own subject. Narrative clauses may not."""
    names = "|".join(map(re.escape, sorted(cast, key=len, reverse=True)))
    objects = "|".join(word for words in _OBJECTS.values() for word in words)
    front = rf"(?:前景(?:的)?)?(?P<front>{names}|(?:(?:木质|木制|金属|粗大|老旧|红色|黑色|白色|左侧|右侧)的?)?(?:{objects}))"
    subject = rf"(?P<subject>{names})" + ("?" if owner else "")
    part = rf"(?P<part>{_PART})"
    forms = (
        front + _VERB + subject + "的?" + part,
        subject + "的?" + part + "被" + front + _VERB,
        subject + "被" + front + _VERB + part,
    )
    for pattern in forms:
        if match := re.fullmatch(pattern, text):
            label, actor = match["front"], match["subject"] or owner
            if actor != label and (not owner or actor == owner):
                return (label, actor, match["part"])
    return None


def allows_overlap(shot, manual, decision):
    """Soft staging only. A location does not prove a particular screen-space intersection."""
    state = str((shot.get("direction") or {}).get("startState") or "")
    if not shot.get("characters") or re.search(_OVERRIDE, manual + "。" + state):
        return False
    if any(row["kind"] == "actor" and kind_of(row["landmark"])
           for row in decision.get("placements", [])):
        return True
    for clause in re.split(_SPLIT, state):
        if re.search("随后|接着|然后|稍后|即将|将要", clause):
            break
        if (any(clause.strip().startswith(name) for name in shot["characters"] if isinstance(name, str) and name)
                and re.search(r"在.{0,12}(?:窗框|窗棂|桌|椅背|树干|车门|车身|门框)的?后(?:方|面)?$", clause.strip())):
            return True
    return False


def opening(shot, manual, decision):
    cast = [name for name in shot.get("characters") or [] if isinstance(name, str) and name]
    direction = shot.get("direction") or {}
    state = str(direction.get("startState") or "")
    if not cast or decision.get("viewpoint") or re.search(_OVERRIDE, manual + "。" + state):
        return None
    facts = normalize_facts(direction.get("startFacts"), cast, shot_prop_refs(shot))
    evidence = [(state, None)] + [(f["pose"], f["character"]) for f in facts if f.get("pose")]
    if re.search("遮|挡|前景|前后关系", manual):
        # A manual note owns the blocking. Never enforce a competing storyboard relation.
        if not re.search("遮|挡", manual):
            return None
        evidence = [(manual, None)]
    pairs = set()
    for text, owner in evidence:
        for clause in re.split(_SPLIT, text):
            if re.search("随后|接着|然后|稍后|即将|将要", clause):
                break
            if not re.search("遮|挡", clause):
                continue
            pair = _pair(clause.strip(), cast, owner)
            if not pair:
                return None
            pairs.add(pair)
    if len(pairs) > 1:
        return dict(mode="text", reason="多处遮挡沿用分镜", cue="按开场各处遮挡保持前后关系和轮廓连续，按可见特征核对身份。")
    if not pairs:
        return None
    front, actor, part = pairs.pop()
    kind = "person" if front in cast else kind_of(front)
    cue = (f"{front}在前，局部遮住{actor}的{part}。{_CONTINUITY[kind]}，"
           "不为露全人物挪动前景，身份按露出的特征保持。")
    # Never assign anatomical left/right to a screen edge without an orientation.
    lower = kind in ("table", "chair") and part in ("腰部以下", "腰以下", "下半身")
    vertical = (kind in ("window", "vehicle", "tree", "person", "door")
                and (kind == "person" or front.endswith(("窗框", "窗棂", "门框", "门柱", "树干", "车柱", "A柱", "B柱")))
                and (part in ("肩", "肩部", "肩膀", "一侧肩膀")
                     or (part == "半边身体" and kind in ("tree", "person"))))
    guide = (shot.get("shotSize") == "medium_full" and (lower or vertical)
             and not decision.get("eyeline") and not re.search("遮|挡", manual)
             and len(cast) == (2 if kind == "person" else 1)
             and not re.search("坐|蹲|躺|俯身|弯腰|画面[左右]|居中|机位|构图|身后|背对|俯拍|仰拍|左侧|右侧|占画|景别|全身|特写|裁切|[％%]",
                               manual + "。" + "。".join(text for text, _ in evidence))
             and shot.get("cameraAngle") not in ("bird_eye", "worm_eye", "high_angle", "low_angle"))
    return dict(kind="overlap", subject=actor, occluder=front, objectKind=kind, part=part,
                mode="guide" if guide else "text", reason="开场前后遮挡", cue=cue)


def draw(pen, w, h, layout):
    """Composite the near layer last. No cutouts to accommodate the rear actor."""
    kind = layout["objectKind"]
    unit = min(h, .8*w)
    x = .4*w - (0 if layout["part"] == "半边身体" else .085*unit)
    def rect(l, t, r, b):
        pen.rectangle((l, t*h, r, b*h), fill=42)
    if kind == "table":
        rect(0, .54, w, 1)
    elif kind == "chair":
        pen.rounded_rectangle((.4*w-.24*unit, .52*h, .4*w+.24*unit, 1.1*h),
                              radius=.045*unit, fill=42)
    elif kind == "person":
        center = x-.145*unit
        pen.ellipse((center-.084*unit, .03*h, center+.084*unit, .25*h), fill=42)
        rect(center-.048*unit, .21, center+.048*unit, .29)
        for sign in (-1, 1):
            pen.polygon([(center+sign*dx*unit, y*h) for dx, y in (
                (-.001, .24), (.046, .24), (.175, .30), (.20, .48), (.19, .84),
                (.146, .84), (.133, .51), (.155, 1), (-.001, 1))], fill=42)
    elif kind == "tree":
        pen.polygon([(x-.20*unit, 0), (x, 0), (x+.015*unit, .33*h), (x-.01*unit, .7*h),
                     (x+.025*unit, h), (x-.24*unit, h)], fill=42)
    elif kind == "door":
        rect(x-.09*unit, 0, x, 1)
        rect(x-.09*unit, 0, w, .038)
    elif kind == "vehicle":
        pen.polygon([(x-.16*unit, 0), (x+.04*unit, 0), (x-.08*unit, h), (x-.28*unit, h)], fill=42)
    else:
        rect(x-.048*unit, 0, x, 1)
        rect(0, .034, w, .06)


def instructions(layout):
    return (f"只核对「{layout['occluder']}」与「{layout['subject']}」的{layout['part']}。"
            "overlap=expected/reversed/missing/misplaced/unknown（指定部位受遮挡且人物仍可辨/前后颠倒/"
            "两者无重叠/遮错部位或遮挡过多/无法核实），structure=intact/broken/unknown（前景轮廓连续/断裂、扭曲或融合/不明）。"
            f"可见偏差分别单列 checkId=occlusion，subject 填「{layout['occluder']}」，"
            "fault 依次选 reversed、missing、wrong_pose，结构异常用 distorted。"
            "只在有画幅边缘裁切证据时报告景别偏紧，并另填 geometry.crop=yes。")


def measure(layout, obs, findings):
    relation, structure = obs.get("overlap"), obs.get("structure")
    meanings = {"expected": "遮挡符合分镜", "reversed": "前后颠倒", "missing": "未形成遮挡",
                "misplaced": "遮挡范围有误"}
    if (not isinstance(relation, str) or relation not in meanings or structure not in ("intact", "broken")):
        return dict(state="unknown", summary="需核对指定遮挡和前景轮廓", source="vision")
    expected = set()
    if relation != "expected":
        expected.add("wrong_pose" if relation == "misplaced" else relation)
    if structure == "broken":
        expected.add("distorted")
    reported = set()
    conflict = False
    for row in findings:
        if row.get("sample") != "待审镜头首帧":
            continue
        if row.get("checkId") == "occlusion":
            if row.get("subject") != layout["occluder"] or row.get("visibility") != "visible":
                conflict = True
            reported.add(str(row.get("fault")))
        if row.get("checkId") == "camera" and row.get("fault") == "too_tight" and obs.get("crop") != "yes":
            conflict = True
    notes = [meanings[relation], "前景轮廓连续" if structure == "intact" else "前景轮廓异常"]
    state = "deviation" if expected else "match"
    if conflict or reported != expected:
        state = "conflict"
        notes.append("需核对前景、裁切证据与问题记录")
    return dict(state=state, source="vision", overlap=relation, structure=structure,
                summary=" · ".join(notes), **({"crop": "yes"} if obs.get("crop") == "yes" else {}))


def correction(layout):
    return (f"保持{layout['occluder']}在前，让它局部遮住{layout['subject']}的{layout['part']}，"
            f"{_CONTINUITY[layout['objectKind']]}，保留原景别与人物身份")
