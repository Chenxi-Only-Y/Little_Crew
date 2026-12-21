"""Optional, non-photographic blocking guides for structured opening frames."""
from hashlib import sha256
from io import BytesIO
import os
import re
from tempfile import TemporaryDirectory
from pathlib import Path

from little_crew.agent.directing import formation_cue
from little_crew.runtime import frame_occlusion
from little_crew.runtime.node_workflow_media import MAX_IMAGE_REFERENCES, render_references


def _standing_pose(shot, manual):
    """Use only explicit opening beats. No random pose variation or inferred screen direction."""
    state = (shot.get("direction") or {}).get("startState")
    action = str(state or shot.get("description") or "").split(" · ")[0]
    negation = "不再|不要|禁止|不能|没有|并未|并不|还未|尚未|没能|未曾|别再|切勿|不许|并非|避免|不可|不抬|不低|未(?:拆开|打开|展开|抬头|低头)"

    def first(text):
        return re.split("随后|接着|然后|之后|稍后|再把|下一秒|[。；;]", text, 1)[0]

    def pose(text):
        text = first(text)
        if re.search(negation, text):
            return {}
        result = {}
        down = re.search("低[下着]?头|垂[下着]?头|垂眸|低眉|俯视|低头|向下看", text)
        up = re.search("抬[起着]?头|仰[起着]?头|仰望|向上看", text)
        if bool(down) != bool(up):
            result["pitch"] = "down" if down else "up"
        if re.search(r"(?:拆开|打开|拆封|撕开).{0,6}信封|信封(?:已|已经)?(?:被)?(?:拆开|打开|撕开|开封)", text):
            result.update(hands="spread", paper="opening")
        elif re.search(r"(?:展开|打开|摊开).{0,5}(?:信纸|纸张|地图|报纸)", text):
            result.update(hands="spread", paper="sheet")
        elif re.search("握紧|攥紧|紧握|抱在胸前|捧在胸前", text):
            result["hands"] = "chest"
        elif re.search("(?:拆开|展开|翻开|打开).{0,6}(?:书|信|纸|册|地图|卷轴)|捧着|双手拿", text):
            result["hands"] = "spread"
        elif re.search("手(?:中|里|上)(?:拿|握|捏|提|持)|手持|拿着|握着|捏着", text):
            result["hands"] = "held"
        return result
    if re.search(negation, manual) and re.search("手|头|捧|拿|握|视线|朝向", manual):
        return {}
    direction = shot.get("direction") or {}
    result, override = pose(action), pose(manual)
    if not re.search(negation, action):
        for row in direction.get("startFacts") or []:
            if (isinstance(row, dict) and row.get("character") in shot.get("characters", [])
                    and isinstance(row.get("pose"), str)):
                result = {**pose(row["pose"]), **result}
        if any(isinstance(row, dict) and row.get("hand") == "both" and row.get("character") in shot.get("characters", [])
               for row in direction.get("startHoldings") or []):
            result.setdefault("hands", "chest")
    if "hands" in override:
        result.pop("paper", None)
    return {**result, **override}


def plan(shot, decision, manual, previs, *, local_layout=False):
    size = shot.get("shotSize")
    cast = shot.get("characters") or []
    base = {"version": "layout/v1", "mode": "text"}
    if previs:
        return dict(base, mode="previs", reason="沿用本镜已通过的白模投影")
    if len(cast) > 1:
        if (not manual and not decision.get("placements") and not decision.get("viewpoint")
                and (decision.get("eyeline") or {}).get("visibility") != "out"
                and (cue := formation_cue(shot))):
            return dict(base, cue=cue, reason="分镜指定的开场站位")
        return dict(base, reason="多人调度沿用分镜，可连接白模指定站位")
    if not cast or decision.get("viewpoint") == "pov":
        return dict(base, reason="按分镜取景，不指定人物框")
    state = (shot.get("direction") or {}).get("startState") or ""
    # Keeping an existing shot size does not supply a new camera instruction.
    camera = manual
    if local_layout:
        camera = re.sub(r"(?:^|[，,。；;\s])(?:沿用|保留|保持)(?:分镜|原有|原)(?:动作[与和、])?景别(?=[，,。；;\s]|$)",
                        "", manual)
    if (re.search(r"画面[左右]|居中|占画|构图|机位|景别|身后|背对|俯拍|仰拍|从门|门内拍|门外拍|裁切|全身|特写|[％%]", camera)
            or re.search("居中|蹲在|躺在|坐在|占画|机位|从门|门内拍|门外拍|画面[左右]半", state)
            or shot.get("cameraAngle") in ("bird_eye", "worm_eye")):
        return dict(base, reason="保留指定机位与姿态")
    side = (decision.get("eyeline") or {}).get("side")
    view = decision.get("viewpoint")
    actor = dict(base, mode="guide", subject=cast[0], side=side)
    if view == "over_shoulder" and side and size in ("medium", "medium_close"):
        return dict(actor, kind="shoulder", reason="过肩前景", cue="肩背压在视线反侧的近角，给观察方向留空。")
    if not view and size == "close" and side and decision["eyeline"].get("visibility") == "out":
        return dict(actor, kind="close", headRange=[650, 850], reason="人物特写",
                    cue="从头顶到下巴约占画高 65%–85%，下沿止于肩颈，不展开胸腹。")
    gates = [row for row in decision.get("placements", []) if row["kind"] == "actor"
             and row["landmark"].endswith(("栅门", "铁门", "闸门", "栅栏门"))
             and row["relation"] in ("内", "内侧", "里面", "外", "外侧", "外面")]
    if not view and size == "medium_full" and len(gates) == 1:
        gate = gates[0]
        inside = "内" in gate["relation"] or gate["relation"] == "里面"
        layers = ["门体", cast[0]] if inside else [cast[0], "门体"]
        prefix = "从门外向内拍，由近到远为" + "、".join(layers) + "。"
        locked = bool(re.search("链锁|上锁|锁着|锁住|挂锁", gate["landmark"]))
        result = dict(actor, kind="gate", foreground=inside, layers=layers,
                      reason="门与人物的前后关系", locked=locked)
        if gate["landmark"].endswith(("栅门", "栅栏门")):
            from little_crew.runtime.frame_space import custom_gate
            if custom_gate(manual, state):
                return dict(base, reason="按指定门体造型取景")
            overlap = ("前景门杆与横梁连续穿过人物投影，允许局部遮住脸、衣物或膝部轮廓。"
                       if inside else "人物遮住身后门杆，露出的上下两段保持对齐。")
            if re.search("无遮挡|不遮挡|不可遮|不要遮|露出全脸|完整露出", manual + "。" + state):
                return dict(base, reason="按指定可见范围安排机位，保留门体结构")
            return dict(result, gatePattern="regular/v1", cue=prefix + overlap +
                        "下沿在膝盖稍下，人物通过站位取景，门杆不为人物让位。")
        return dict(result, cue=prefix + "边界与人物局部重叠，脸部无遮挡，下沿在膝盖稍下，完整保留膝部。")
    if local_layout and not view and size in ("full", "wide", "medium_full", "medium", "medium_close", "close"):
        pose = _standing_pose(shot, manual)
        if (decision.get("eyeline") or {}).get("axis") == "down":
            pose["pitch"] = "down"
        if not side and pose.get("pitch") != "down":
            # A short lateral eyeline reserves negative space only when its side is authored.
            if facing := re.search(r"(?:面向|望向|看向|朝向)画面([左右])", state):
                actor["side"] = "left" if facing[1] == "左" else "right"
        if size in ("medium", "medium_close", "close") and (pose or actor.get("side")):
            actor["blocking"] = "portrait/v1"
        return dict(actor, kind="standing", background="continuous/v2", size=size, **pose,
                    reason="按景别和开场姿态绘制构图底图" if pose else "按单人景别绘制构图底图")
    return dict(base, reason="按分镜文字取景")


def zoom_issue(review, layout, selected):
    """A framing complaint can be valid yet insufficient for a zoom instruction."""
    zoom = [r for r in selected if r.get("checkId") == "camera"
            and r.get("fault") in ("too_tight", "too_wide")]
    if layout.get("kind") == "overlap" and any(row["fault"] == "too_tight" for row in zoom):
        if (review.get("geometry") or {}).get("crop") != "yes":
            return "缺少画幅边缘裁切证据，保留前景遮挡与景别"
    if not zoom or layout.get("kind") not in ("gate", "close"):
        return ""
    if (review.get("error") or review.get("samplingIssues") or len({r["fault"] for r in zoom}) != 1
            or any(r.get("visibility") != "visible" or r.get("sample") != "待审镜头首帧"
                   or r.get("subject") != layout.get("subject") for r in zoom)):
        return "取景意见没有指向同一首帧的可见主体"
    obs = measure(layout, review.get("geometry"), review.get("findings", selected))
    if obs["state"] != "deviation":
        return obs["summary"]
    if layout["kind"] == "gate" and obs.get("lowestVisible") != "feet" and obs.get("obstruction") != "crop":
        if obs.get("knees") in ("absent", "unknown"):
            return "膝部完整度未知，需区分画面裁切与遮挡"
        if obs.get("knees") == "partial" and not review.get("localGeometry"):
            return "需确认膝部缺失由画面裁切造成"
    if local := review.get("localGeometry"):
        from little_crew.runtime.frame_landmarks import conflict, correction
        if issue := conflict(review, layout):
            return issue
        if (("pose" in local and (not isinstance(local["pose"], dict) or "box" not in local["pose"]))
                or correction(local, layout["kind"], zoom[0]["fault"]) is None):
            return "本地测量未确认取景调整方向"
    return ""


def adjustment(review, selected):
    """Bounded correction from a confirmed camera fault. Never change the review target."""
    layout = ((review.get("contract") or {}).get("direction") or {}).get("layout") or {}
    if (review.get("error") or review.get("samplingIssues") or layout.get("kind") not in ("close","gate")
            or not layout.get("subject") or layout.get("version") != "layout/v1"):
        return None
    faults = {r.get("fault") for r in selected if r.get("checkId") == "camera"
              and r.get("visibility") == "visible" and r.get("subject") == layout["subject"]
              and r.get("fault") in ("too_wide","too_tight")}
    if len(faults) != 1 or zoom_issue(review, layout, selected):
        return None
    observed = measure(layout, review.get("geometry"), selected)
    if observed["state"] != "deviation":
        return None
    if layout["kind"] == "close":
        height = observed["headHeight"]
        if ("too_wide" in faults) != (height < layout["headRange"][0]):
            return None
        scale = max(900, min(1100, round(750000 / height)))
    else:
        edge = observed["lowestVisible"]
        if (edge == "calf" or (edge == "knee" and observed.get("knees") != "partial")
                or ("too_wide" in faults) != (edge == "feet")):
            return None
        scale = 1080 if edge == "feet" else 880
    if local := review.get("localGeometry"):
        from little_crew.runtime.frame_landmarks import correction
        scale = correction(local, layout["kind"], next(iter(faults)))
        return dict(layout=layout, scale=scale, source="landmarks")
    return dict(layout=layout, scale=scale)


def _regular_gate(pen, w, h, layout):
    """Fixed front elevation. Mirror-symmetric so gaze and repair scale cannot move the gate."""
    shade = 42 if layout["foreground"] else 142
    def panel(x, y, right, bottom, tone=shade):
        left = round(x*w)
        pen.rectangle((left, round(y*h), max(left, w-1-round((1-right)*w)), round(bottom*h)), fill=tone)

    # Round a single post width and mirror each pair on the pixel grid.
    half = max(1, round(.007*w))
    for i in range(1, 7):
        center = round((.5 - .072*i)*w)
        radius = half*2 if i == 6 else half
        for x in (center, w-center):
            pen.rectangle((x-radius, 0, x+radius-1, h-1), fill=shade)
    panel(.486, 0, .514, 1)
    panel(.054, .031, .946, .059)
    for y in (.32, .74):
        panel(.054, y, .946, y+.025)
    if layout["locked"]:
        panel(.458, .46, .542, .482)
        panel(.48, .482, .52, .55, 20)


def draw(layout, width, height, *, scale_permille=1000):
    """Flat value silhouettes only. The guide has exactly the requested aspect ratio."""
    from PIL import Image, ImageDraw
    if not (type(width) is int and type(height) is int and 1 <= min(width, height)
            and max(width, height) <= 16384 and 0.25 <= width / height <= 4):
        raise ValueError("构图参考图的宽高超出范围")
    scale = min(1, 1024 / max(width, height))
    w, h = max(1, round(width * scale)), max(1, round(height * scale))
    im = Image.new("L", (w, h), 224)
    pen = ImageDraw.Draw(im)
    def rect(x, y, x2, y2, color):
        pen.rectangle((x*w, y*h, x2*w, y2*h), fill=color)
    regular = layout.get("gatePattern") == "regular/v1"
    def gate():
        if regular:
            _regular_gate(pen, w, h, layout)
            return
        # Preserve the original guide bytes for archived layout/v1 contracts.
        shade = 42 if layout["foreground"] else 142
        for x in (.07, .19, .29, .51, .55, .71, .83, .93):
            rect(x, 0, x+.018, 1, shade)
        for y in (.32, .74):
            rect(.07, y, .948, y+.025, shade)
        if layout["locked"]:
            rect(.495, .46, .58, .48, shade)
            rect(.516, .48, .56, .55, 20)
    kind = layout["kind"]
    factor = scale_permille / 1000
    if kind == "standing" and layout.get("blocking") == "portrait/v1":
        from little_crew.runtime.frame_portrait import render
        render(pen, layout, w, h)
    elif kind == "standing":
        # A neutral upright pose. Frame height, rather than seed, controls the crop.
        ratio = {"wide": .56, "full": .82, "medium_full": 1.17, "medium": 1.72,
                 "medium_close": 2.65, "close": 4.3}[layout["size"]]
        unit = h * ratio
        x, top, head = w * (.40 if layout.get("side") else .50), h * .085, unit * .134
        def shape(points, tone):
            pen.polygon([(x + dx * unit, top + y * unit) for dx, y in points], fill=tone)
        # A hard horizon survives img2img as a panel divider. Keep old guides reproducible.
        if layout.get("background") != "continuous/v2":
            rect(0, .69, 1, 1, 170)
        for sign in (-1, 1):
            shape([(sign*a,b) for a,b in ((.005,.47),(.089,.47),(.072,.74),(.082,.96),
                                          (.105,.998),(.043,1),(.025,.76))], 73)
            if not layout.get("hands"):
                shape([(sign*a,b) for a,b in ((.093,.17),(.131,.207),(.145,.345),
                                              (.137,.545),(.102,.54),(.097,.34),(.079,.22))], 115)
        shape([(-.04,.14),(-.115,.18),(-.09,.36),(-.10,.515),
               (.10,.515),(.09,.36),(.115,.18),(.04,.14)], 99)
        if hands := layout.get("hands"):
            # Bent elbows and forearms. Leave the held object to the actual prompt/reference.
            reach, height = {"held": (.032, .37), "spread": (.082, .275), "chest": (.022, .235)}[hands]
            for sign in (-1, 1):
                palm = (x + sign*reach*unit, top + height*unit)
                elbow = (x + sign*.126*unit, top + .342*unit)
                pen.line([(x + sign*.094*unit, top + .195*unit), elbow, palm],
                         width=max(1, round(.047*unit)), fill=117, joint="curve")
                a, b = palm
                pen.ellipse((a-.024*unit, b-.031*unit, a+.024*unit, b+.031*unit), fill=155)
        if layout.get("pitch") == "down":
            top += .034 * unit
            head *= .88
        elif layout.get("pitch") == "up":
            top -= .013 * unit
            head *= .94
    elif kind in ("gate", "overlap"):
        if kind == "gate" and not layout["foreground"]:
            gate()
        x, top, head = .4*w, .065*h, .16*h*factor
        # Keep the knee line legible below the lower crossbar, including in wide shots.
        unit = min(h, .8*w)*factor
        def at(y):
            return top + (y*h-top)*factor
        def silhouette(points, shade):
            pen.polygon([(x+dx*unit, at(y)) for dx,y in points], fill=shade)
        end = 1.18 if factor < 1 else 1
        for sign in (-1, 1):
            silhouette([(sign*dx,y) for dx,y in ((.003,.56), (.112,.56), (.102,.85),
                       (.091,.91), (.097,end), (.02,end), (.028,.9))], 86)
            silhouette([(sign*dx,y) for dx,y in ((.095,.25), (.14,.28), (.151,.45),
                       (.15,.68), (.112,.68), (.1,.46))], 120)
            arm = x + sign*.131*unit
            pen.ellipse((arm-.019*unit, at(.663), arm+.019*unit, at(.732)), fill=91)
        silhouette([(-.045,.218), (-.14,.266), (-.09,.47), (-.119,.616),
                    (.119,.616), (.09,.47), (.14,.266), (.045,.218)], 103)
        if kind == "gate" and layout["foreground"] and not regular:
            gate()
    elif kind == "close":
        x, top, head = .43*w, .06*h, .75*h*factor
        pen.ellipse((x-.6*h, top+head+.02*h, x+.6*h, 1.38*h), fill=98)
    else:
        x, top, head = .12*w, .09*h, .6*h
        pen.ellipse((-.35*w, .65*h, .44*w, 1.46*h), fill=78)
    if kind != "standing" or layout.get("blocking") != "portrait/v1":
        radius = min(head*.37, .09*w if kind in ("gate", "overlap") else .38*w)
        pen.rectangle((x-radius*.45, top+.8*head, x+radius*.45, top+1.2*head), fill=98)
        pen.ellipse((x-radius, top, x+radius, top+head), fill=66)
    if kind == "overlap":
        frame_occlusion.draw(pen, w, h, layout)
    if kind == "gate" and regular and layout["foreground"]:
        gate()
    if layout.get("side") == "left":
        im = im.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    data = BytesIO()
    im.convert("RGB").save(data, "PNG")
    return data.getvalue()


def attach(request, layout, root, limit, change=None):
    refs = render_references(request)
    if len(refs) >= min(limit, MAX_IMAGE_REFERENCES):
        return dict(mode="text", reason="保留已有素材，参考图名额已满" if limit else "通道未提供参考图能力")
    try:
        scale = change["scale"] if change and change.get("layout") == layout else 1000
        raw = draw(layout, request["width"], request["height"], scale_permille=scale)
    except (ValueError, KeyError):
        return dict(mode="text", reason="画幅不适合构图示意，保留分镜要求")
    digest = sha256(raw).hexdigest()
    path = root / (digest[:32] + ".png")
    with TemporaryDirectory(dir=root) as folder:
        tmp = Path(folder) / "layout.png"
        tmp.write_bytes(raw)
        try:
            # On Windows rename is atomic within this directory tree and refuses
            # an existing destination, even on volumes without hard-link support.
            if os.name == "nt":
                os.rename(tmp, path)
            else:
                os.link(tmp, path)
        except FileExistsError:
            if path.is_symlink() or path.read_bytes() != raw:
                raise ValueError("构图参考图与记录不符，已停止出图")
        except OSError:
            return dict(mode="text", reason="媒体目录无法发布构图参考，保留分镜要求")
    if path.name in refs:
        return dict(mode="text", reason="保留已有素材的参考用途")
    request["linkedReferenceImages"] = [*request.get("linkedReferenceImages", []), path.name]
    request["requireReferenceImages"] = True
    # Local img2img uses the initial latent, not a numbered reference.
    if request.get("comfyInput") != "layout":
        if layout.get("gatePattern") == "regular/v1":
            request["prompt"] += (f"\n图片 {len(refs)+1} 示意机位、遮挡和门体骨架。沿用场景参考中的门型与材质，"
                                  "保持门框、横梁和竖杆的连接，不复制灰模外观。")
        else:
            request["prompt"] += (f"\n图片 {len(refs)+1} 只约束构图比例、站位与前后遮挡。"
                                  "忽略其造型、颜色与线条，以人物、场景参考为准，不画示意图或辅助线。")
    return dict(mode="guide", reason=layout["reason"], sha256=digest, image="/v1/workflow-media/" + path.name,
                **({"scalePermille": scale} if scale != 1000 else {}),
                **({"scaleSource": "landmarks"} if scale != 1000 and change.get("source") == "landmarks" else {}))


def instructions(layout):
    ask = {
        "close": "headBox=[左,上,右,下]框住可见头部，坐标为有效画幅千分比整数，左上为原点。"
                 "分别报 crown=complete/clipped/unknown（头顶）和 lowestVisible=head/shoulder/chest/waist（下沿）。"
                 "头顶被裁时不推算完整头高，下沿露胸不能单独判为 too_tight。",
        "gate": "front=gate/person（与人重叠处谁在前），lowestVisible=thigh/knee/calf/feet/waist/chest/head（可辨认的最低部位）。"
                "knees=complete/partial/absent/unknown，双膝均完整才填 complete。"
                "不完整时另报 obstruction=crop/occlusion/both/unknown，遮挡不等于裁切。",
        "shoulder": "shoulder=left/right/absent（近景肩背实际所在画面一侧，未出现填 absent）。",
    }.get(layout.get("kind"))
    if layout.get("kind") == "standing" and layout.get("spaceCheck") == "single/v1":
        ask = "space=continuous/split/unknown（同一空间/拼贴或人物与场景分离/不明）。"
        if layout.get("solo"):
            ask += "people=one/many/none/unknown（计入背景人物）。"
    if layout.get("kind") == "overlap":
        ask = frame_occlusion.instructions(layout)
    if layout.get("gatePattern") == "regular/v1":
        ask += ("另报 bars=regular/gap/broken/both/unknown（正常/人物处异常扩缝/断杆错位/两者兼有/不明）。"
                "沿同一门扇比较相邻杆距与遮挡前后轴线，排除透视变化、锁边和正常遮挡。"
                "可见变形单列 setting、distorted，subject 填门体，说明具体位置，不按人物缺失或景别偏紧处理。")
    return ("无论通过与否，顶层 geometry 对象记录图1实际观察值，忽略虚化填充带，不能按目标值反填。"
            + ask + "不确定填 unknown。") if ask else ""


def gate_defect(row):
    """Other distorted scene elements must not be repaired as gate bars."""
    return (row.get("checkId") == "setting" and row.get("fault") == "distorted"
            and any(word in str(row.get("subject", "")) for word in ("门", "杆", "栅", "横梁")))


def natural_gate_overlap(layout, obs):
    """Below-knee evidence is required. A predicted joint alone cannot certify framing."""
    return (layout.get("gatePattern") == "regular/v1" and layout.get("foreground") is True
            and obs.get("front") == "gate" and obs.get("bars") in ("regular", "broken", "gap", "both")
            and obs.get("knees") == "partial" and obs.get("obstruction") == "occlusion"
            and obs.get("lowestVisible") == "calf")


def _standing_measure(layout, observation, findings):
    """A guide is not a crop measurement. Only check requested spatial evidence."""
    obs = observation if isinstance(observation, dict) else {}
    space = obs.get("space")
    people = obs.get("people") if layout.get("solo") else None
    if space not in ("continuous", "split") or (layout.get("solo") and people not in ("one", "many", "none")):
        return dict(state="unknown", summary="单幅空间或出镜人数未核实", source="vision")
    notes = []
    conflict = False
    if space == "split":
        notes.append("人物与场景分离或画面拼贴")
    if people in ("many", "none"):
        notes.append("额外人物入镜" if people == "many" else "未见指定人物")
    # No pass from contradictory or incomplete findings. Never invent repair instructions.
    for row in findings:
        if row.get("sample") != "待审镜头首帧":
            continue
        problem = str(row.get("problem", ""))
        if ((space == "continuous" and re.search("拼贴|分屏|左右分割|人物与场景分离", problem))
                or (people == "one" and re.search("多名路人|背景另有|额外人物|其他人入镜", problem))):
            conflict = True
    if notes and not any(row.get("sample") == "待审镜头首帧" and row.get("severity") in ("major", "blocker", "critical")
                         and row.get("checkId") in ("user", "camera", "opening", "setting", "identity")
                         and row.get("visibility") == "visible" for row in findings):
        conflict = True
    return dict(state="conflict" if conflict else "deviation" if notes else "match",
                summary=" · ".join(notes) or ("构图意见矛盾" if conflict else "单幅空间符合"),
                source="vision", space=space, **({"people": people} if people else {}))


def measure(layout, observation, findings):
    """Compute deviations from visual observations, never turn a conflict into a repair."""
    kind = layout.get("kind")
    if kind == "overlap":
        return frame_occlusion.measure(layout, observation if isinstance(observation, dict) else {}, findings)
    if kind == "standing" and layout.get("spaceCheck") == "single/v1":
        return _standing_measure(layout, observation, findings)
    if kind not in ("close", "gate", "shoulder"):
        return None
    obs = observation if isinstance(observation, dict) else {}
    missing = dict(state="unknown", summary="缺少可核对的构图数据", source="vision")
    values, notes, conflicts, deviations = {}, [], [], []
    # Only compare observations measuring the same aspect. A camera-angle
    # complaint is independent of crop, and a missing lock is not layer reversal.
    expected = set()
    def check(key, fault, note):
        expected.add((key, fault))
        deviations.append(note)
        if not any(r.get("sample") == "待审镜头首帧" and r.get("checkId") == key
                   and r.get("visibility") == "visible" and r.get("fault") == fault for r in findings):
            conflicts.append(note)

    if kind == "close":
        box = obs.get("headBox")
        if not (isinstance(box, list) and len(box) == 4 and all(type(v) is int and 0 <= v <= 1000 for v in box)
                and box[0] < box[2] and box[1] < box[3]):
            return missing
        height = box[3] - box[1]
        lo, hi = layout["headRange"]
        crown, edge = obs.get("crown"), obs.get("lowestVisible")
        # In older reviews the bottom edge was recorded only on the camera finding.
        if edge is None:
            edge = next((f.get("lowestVisible") for f in findings
                         if f.get("sample") == "待审镜头首帧" and f.get("checkId") == "camera"
                         and f.get("visibility") == "visible" and f.get("lowestVisible")), None)
        if (crown not in (None, "complete", "clipped", "unknown")
                or edge not in (None, "head", "shoulder", "chest", "waist", "unknown")):
            return missing
        values.update(headBox=box, headHeight=height)
        if crown is not None:
            values["crown"] = crown
        if edge is not None:
            values["lowestVisible"] = edge
        incomplete = box[1] == 0 or box[3] == 1000 or crown in ("clipped", "unknown")
        if incomplete:
            notes.append(f"可见头部占画高 {height/10:g}%，请核对头顶和下巴是否完整")
        else:
            notes.append(f"头部占画高 {height/10:g}%（目标 {lo/10:g}%–{hi/10:g}%）")
        if edge in ("chest", "waist") and height >= lo:
            conflicts.append("下沿超出肩颈，需核对取景位置，不能单凭下沿调整远近")
        if edge == "head" and height <= hi:
            conflicts.append("下沿未到肩颈，需核对取景位置")
        if not incomplete and not lo <= height <= hi:
            check("camera", "too_wide" if height < lo else "too_tight", "取景偏宽" if height < lo else "取景偏紧")
    elif kind == "gate":
        front, edge = obs.get("front"), obs.get("lowestVisible")
        edges = {"head":"头","chest":"胸","waist":"腰","thigh":"大腿","knee":"膝","calf":"小腿","feet":"脚"}
        if front not in ("gate", "person") or not isinstance(edge, str) or edge not in edges:
            return missing
        values.update(front=front, lowestVisible=edge)
        notes.extend(["门在前" if front == "gate" else "人物在前", "可见至" + edges[edge]])
        if (front == "gate") != layout["foreground"]:
            check("setting", "reversed", "前后关系相反")
        if layout.get("gatePattern") == "regular/v1" and "bars" in obs:
            bars = obs["bars"]
            if bars not in ("regular", "gap", "broken", "both"):
                return dict(missing, summary="门杆间距或遮挡处的连续性待核实", bars="unknown", **values)
            values["bars"] = bars
            reported = any(gate_defect(f) and f.get("sample") == "待审镜头首帧"
                           and f.get("visibility") == "visible" for f in findings)
            if bars != "regular":
                deviations.append({"gap":"人物处杆距异常", "broken":"门杆断裂或错位",
                                   "both":"杆距异常且门杆断裂或错位"}[bars])
                if not reported:
                    conflicts.append("缺少对应的门体问题记录")
            elif reported:
                conflicts.append("门杆观测与门体变形意见不符")
            else:
                notes.append("门杆间距与衔接正常")
        overlap = natural_gate_overlap(layout, obs)
        knees, obstruction = obs.get("knees"), obs.get("obstruction")
        if obstruction is not None:
            if obstruction not in ("crop", "occlusion", "both", "unknown"):
                return missing
            values["obstruction"] = obstruction
            if overlap:
                notes.append("门杆局部遮膝，小腿仍在画内")
            elif obstruction != "crop":
                conflicts.append("膝部可能被遮挡，无法仅凭最低可见部位判断裁切")
            elif knees == "complete" or edge in ("calf", "feet"):
                conflicts.append("膝部裁切原因与可见范围不符")
        if knees is not None:
            if knees not in ("complete", "partial", "absent", "unknown"):
                return missing
            values["knees"] = knees
            if knees == "unknown" and edge in ("knee", "calf"):
                return missing
            if knees == "absent" and edge in ("knee", "calf", "feet"):
                conflicts.append("双膝不可见，需核对遮挡与下沿")
            if knees == "partial" and edge not in ("knee", "calf", "feet"):
                conflicts.append("部分膝盖可见与截幅不符")
            if knees == "complete" and edge not in ("knee", "calf", "feet"):
                conflicts.append("膝部完整度与截幅不符")
            if knees == "partial" and edge == "knee":
                check("camera", "too_tight", "膝部未完整入镜")
            elif knees == "partial" and edge in ("calf", "feet") and not overlap:
                conflicts.append("需区分裁切与局部遮挡")
        if edge not in ("knee", "calf"):
            check("camera", "too_wide" if edge == "feet" else "too_tight", "景别偏差")
    else:
        side = obs.get("shoulder")
        if side not in ("left", "right", "absent"):
            return missing
        values["shoulder"] = side
        notes.append({"left":"左侧肩背","right":"右侧肩背","absent":"无前景肩背"}[side])
        if side == "absent" or side == layout["side"]:
            check("camera", "missing" if side == "absent" else "reversed", "过肩构图偏差")
    tracked = {"gate": {("camera","too_tight"), ("camera","too_wide"), ("setting","reversed")},
               "close": {("camera","too_tight"), ("camera","too_wide")},
               "shoulder": {("camera","missing"), ("camera","reversed")}}[kind]
    for row in findings:
        if row.get("sample") != "待审镜头首帧":
            continue
        key, fault = row.get("checkId"), row.get("fault")
        if (isinstance(key, str) and isinstance(fault, str) and (key, fault) in tracked
                and (key, fault) not in expected):
            conflicts.append("意见与可见范围或前后关系不符")
        if kind == "close" and key == "camera" and edge and row.get("lowestVisible") not in (None, edge):
            conflicts.append("特写下沿记录不一致")
        if kind == "gate" and key == "camera":
            text = str(row.get("problem", ""))
            if row.get("lowestVisible") and row["lowestVisible"] != edge:
                conflicts.append("截幅记录不一致")
            if (edge in ("knee","calf") and
                    (re.search(r"(?:下沿|画面|画幅)(?:只|仅)?(?:截在|到|至|止于)大腿", text)
                     or (knees != "partial" and re.search(r"(?:双膝|膝盖|膝部)(?:未|没有|不)完整", text)))):
                conflicts.append("请核对双膝是否完整")
    if kind == "close" and (incomplete or edge == "unknown"):
        if edge == "unknown":
            notes.append("请核对特写下沿")
        return dict(state="conflict" if conflicts or (incomplete and not lo <= height <= hi) else "unknown",
                    summary=" · ".join(notes + list(dict.fromkeys(conflicts))), source="vision", **values)
    notes.extend(dict.fromkeys(conflicts))
    state = "conflict" if conflicts else "deviation" if deviations else "match"
    return dict(state=state, summary=" · ".join(notes + deviations), source="vision", **values)
