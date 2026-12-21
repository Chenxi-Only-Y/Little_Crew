"""Compile a still from the opening instant. No model calls or mutations of authored shots."""
import re

from little_crew.ir.shot_lexicon import canonical_angle
from little_crew.runtime import frame_occlusion, frame_space

_CLOSE = {"close", "medium_close", "extreme_close"}
_GAZE = re.compile(r"(?:^|[，。；,\s])(?:视线|目光)(?:锁向|望向|投向|看向|落在|钉在|注视)([^，。；,！、\n]{1,32})(?=[，。；,！\n]|$)")
_LIGHT = re.compile(r"([\u4e00-\u9fff]{0,6}灯(?:罩|泡)?)(未亮|熄灭着|暗着|亮着|已点亮)")


def _legacy_gaze(shot, state):
    cast = shot.get("characters") or []
    matches = _GAZE.findall(state)
    if (len(cast) != 1 or len(matches) != 1 or
            re.search("回头|身后|背对|转身|倒影|镜中|镜头|镜面|反射|正前方|低头|仰头|闭眼|移开|转向|直视|下方|上方", state)):
        return None
    target = matches[0].strip()
    if not target or re.search("自己|手中|手里|脚下|天空|地面|天花板|掌心|手上|屏幕|不再|随后|再|然后", target):
        return None
    if target.endswith("上") and len(target) > 2:
        target = target[:-1]
    # A wide shot can still point offscreen. Honour explicit blocking before size defaults.
    outside = re.fullmatch(r"(?:画面)?([左右])?(?:侧|边)?画外(?:的)?(.+)", target)
    if outside:
        side, subject = outside.groups()
        return {"character": cast[0], "target": subject, "visibility": "out",
                "side": {"左": "left", "右": "right"}.get(side)}
    return {"character": cast[0], "target": target}


def _distant_gaze(shot, state):
    """Side framing only for a single, explicit distant target in a local portrait."""
    cast = shot.get("characters") or []
    if len(cast) != 1 or shot.get("shotSize") not in _CLOSE | {"medium"}:
        return None
    first = re.split("随后|接着|然后|之后|稍后|再把|下一秒|[。；;]", state or str(shot.get("description") or ""), 1)[0]
    if re.search("不|没|未|避免|禁止|背对|身后|闭眼|低头|抬头|回头|转身|镜头|镜中|左|右|[“「]", first):
        return None
    targets = re.findall(r"(?:望向|眺望|凝望|远眺|注视)(?:远处的?)?(铁轨|轨道|远方|远处|地平线|海面|群山|山顶|天际线|街口|窗外)(?=[，、,！!\s]|$)", first)
    if len(targets) == 1:
        return {"character": cast[0], "target": targets[0]}
    return None


def _closing_target(target, opening, end):
    # The storyboard may include an offscreen bearing as part of the target name.
    noun = re.sub(r"^(?:画面|画外|画内|[左右](?:侧|边|前方|后方)|的|\s)+", "", target)
    noun = re.sub(r"[（(](?:画面|画外|画内|左侧|右侧|左边|右边|\s)+[）)]$", "", noun)
    return (len(noun) >= 2 and noun not in opening
            and re.search(r"(?:看向|望向|投向|目光|视线|抬眼)[^，。；;]{0,16}" + re.escape(noun), end))


def _opening_focus(opening, held):
    """Require one visible fixation and one matching authored prop, never guess between two."""
    matches = re.findall(r"(?:看|望|注视|盯|凝视|目光落在|视线落在)([^，。；、,;]{1,24})", opening)
    if not matches or re.search(r"(?:不|未|没|别|无意|并非|不要|不再)(?:低头|垂眸)?(?:看|望|盯|注视|凝视)", opening):
        return None
    targets = {_held_noun(focus, held, opening) for focus in matches}
    return next(iter(targets)) if len(targets) == 1 else None


def _held_noun(focus, held, opening):
    found = [p for p in held if p in focus]
    if len(found) == 1:
        return found[0]
    # Only bind an abbreviated noun when its complete name occurs in the opening.
    if not found and re.fullmatch("着?信", focus) and len(held) == 1:
        prop = next(iter(held))
        if prop.endswith(("信纸", "信封", "书信")) and prop in opening:
            return prop
    if not found and re.fullmatch("着?纸(?:(?:边|面|上)[^，。；]{0,8})?", focus):
        paper = [p for p in held if p.endswith("纸") and p in opening]
        if len(paper) == 1:
            return paper[0]
    return None


def _held_eyeline(shot, gaze, manual):
    """Resolve a near fixation from the opening, never import the final gaze into a still."""
    direction = shot.get("direction") or {}
    actor, target = gaze["character"], gaze["target"]
    if (len(shot.get("characters") or []) != 1 or
            re.search("看向|望向|目光|视线|直视|抬头|闭眼|不要低头", manual)):
        return None
    start = str(direction.get("startState") or "")
    facts = [row.get("pose") for row in direction.get("startFacts") or []
             if isinstance(row, dict) and row.get("character") == actor and isinstance(row.get("pose"), str)]
    opening = "，".join([start, *facts])
    if (not re.search("低[下着]?头|垂眸|垂眼|俯视|向下看", opening)
            or re.search("抬[起着]?头|直视|闭眼|未低头|不低头|(?:目光|视线|望向|看向)(?:朝|向)?画面[左右]", opening)):
        return None
    held = {h["prop"] for h in direction.get("startHoldings") or []
            if isinstance(h, dict) and h.get("character") == actor and isinstance(h.get("prop"), str) and h["prop"]}
    matches = [p for p in held if p in target]
    if len(matches) == 1 and gaze.get("visibility") != "out":
        return target, False
    # Some boards encode the final target in eyeline while explicitly opening on a held prop.
    end = str(direction.get("endState") or "")
    if _closing_target(target, opening, end) and (focused := _opening_focus(opening, held)):
        return focused, True
    return None


def _light(state, manual, note):
    if note is not None:
        source = note.get("source") if isinstance(note, dict) else None
        if not isinstance(source, str) or not source.strip() or len(source) > 80 or note.get("state") not in ("on", "off"):
            raise ValueError("请在镜头表中指定开场光源及状态 on 或 off。")
        states = {note["state"]}
        matches = re.findall(re.escape(source) + r"(未亮|熄灭着|暗着|亮着|已点亮)", state + "。" + manual)
    else:
        found = _LIGHT.findall(state)
        if len({s for s, _ in found}) != 1 or re.search("不是|并非|没有|并未|不再|不要", found[0][0]):
            return None
        source = found[0][0]
        states = set()
        matches = [*(status for _, status in found), *re.findall(re.escape(source) + r"(未亮|熄灭着|暗着|亮着|已点亮)", manual)]
    states.update("on" if x in ("亮着", "已点亮") else "off" for x in matches)
    if len(states) != 1:
        raise ValueError(f"「{source}」开场明暗冲突，请将开关动作移到后续节拍。")
    return {"source": source, "state": states.pop()}


def _same_light(source, target, inferred):
    if source == target or (len(source) > 1 and source in target):
        return True
    # Only resolve differently named legacy lights if their owner can be matched.
    # A shared word such as 灯罩 alone never makes two named fixtures equivalent.
    if inferred and source.endswith("灯罩") and target.endswith("灯罩"):
        owner = target[:-2].removesuffix("的").removesuffix("身")
        return bool(owner and source[:-2].endswith(owner))
    return False


def opening_description(shot):
    """Legacy startState can cover only a hand or a prop. Retain static blocking, never a later beat."""
    text = shot.get("description") or ""
    state = (shot.get("direction") or {}).get("startState")
    if not state:
        return text
    cast = shot.get("characters") or []
    if len(cast) != 1 or cast[0] in state or re.search("站在|坐在|蹲在|靠在|躺在", state):
        return ""
    match = re.match(r"^" + re.escape(cast[0]) + r"(?:站在|坐在|蹲在|靠在|躺在|位于)[^，。；,！\n]{1,24}", text)
    if match and not re.search("然后|随后|接着|突然|慢慢|开始|终于|之后|亮起|抬起|转身|走向|打开|推开|拿起", match[0]):
        return match[0]
    return ""


def compile_frame(shot: dict, node: dict, *, previs=False) -> dict:
    direction = shot.get("direction") or {}
    state = str(direction.get("startState") or "").strip()
    if node.get("freeCreation") or node.get("adoptReference") or node.get("frame"):
        return {}
    from little_crew.runtime.generation_intent import original_brief
    extra = original_brief(((node.get("params") or {}).get("prompt") or "").strip())
    manual = "。".join(filter(None, [node.get("sourceText"), extra]))
    decision = {}
    rules = []
    tight = shot.get("shotSize") in _CLOSE
    angle = canonical_angle(shot.get("cameraAngle")) if not previs else ""
    legacy = shot.get("special")
    if not previs and legacy in ("over_shoulder", "pov"):
        if angle in ("over_shoulder", "pov") and angle != legacy:
            raise ValueError("过肩与主观视角不能同时使用，请核对分镜机位。")
        angle = legacy
    if angle in ("over_shoulder", "pov"):
        decision["viewpoint"] = angle
    if light := _light(state, manual, direction.get("openingLight")):
        decision["light"] = light
        rules.append(light["source"] + ("已点亮，局部可见光源自身发光。" if light["state"] == "on" else
                                      "尚未点亮，只允许微弱环境反光，不出现主动发光、光晕或投射光带。"))
    local_layout = node.get("params", {}).get("comfyInput") == "layout"
    gaze = direction.get("eyeline")
    authored = node.get("sourceText") or re.search("机位|朝向|目光|看向|视线|直视|望向|画面左|画面右", extra)
    if angle == "over_shoulder":
        rules.append("摄影机在前景人物肩后，近侧肩背占据画面一角，越过肩线沿人物朝向取景。")
    elif angle == "pov":
        rules.append("机位代替观察者的双眼，沿观察方向取景，观察者本人不在镜头前。")
    if gaze is None and not (previs or authored or decision.get("viewpoint")):
        gaze = _legacy_gaze(shot, state)
        if not gaze and local_layout and not re.search("正面|背面|侧面|朝左|朝右|看镜头|抬头|低头", manual):
            gaze = _distant_gaze(shot, state)
    if gaze is not None:
        if (not isinstance(gaze, dict) or not isinstance(gaze.get("character"), str)
                or gaze.get("character") not in (shot.get("characters") or [])):
            raise ValueError("开场视线必须属于本镜出场人物，请核对镜头表。")
        actor, target = gaze["character"], gaze.get("target")
        if not isinstance(target, str) or not target.strip() or target == actor or len(target) > 80:
            raise ValueError("请指定明确的开场视线目标。")
        if target in ("镜头", "摄影机", "观众"):
            raise ValueError("直视镜头请在开场状态说明，移除侧向视线设定。")
        side, visibility = gaze.get("side"), gaze.get("visibility")
        if side not in (None, "left", "right") or visibility not in (None, "in", "out"):
            raise ValueError("请用 left / right 标明视线方向，in / out 标明目标是否入画。")
        near = None if previs or decision.get("viewpoint") else _held_eyeline(shot, gaze, manual)
        if near:
            target, deferred = near
            side, visibility = None, "in"
            if deferred:
                decision["gazeNote"] = "分镜视线指向收场目标，首帧沿用开场低头注视的持物。"
        stated = set(re.findall(r"(?:视线|目光|面朝|看向|望向|朝向|锁向)(?:朝|向|望向|锁向|看向)?画面([左右])", state + "。" + manual))
        if len(shot.get("characters") or []) == 1:
            behind = r"(?:目标|" + re.escape(target) + r")(?:位于|在)(?:人物|他|她|" + re.escape(actor) + r")身后"
            if re.search(behind, state + "。" + manual):
                raise ValueError("视线目标位于人物身后，请先明确转身后的开场朝向。")
            if len(stated) > 1 or (side and stated and ("左" if side == "left" else "右") not in stated):
                raise ValueError(f"{actor} 的开场视线左右冲突，请统一镜头表和节点描述中的画面方向。")
            if re.search(r"(?<!不要)(?<!避免)(?<!不)(?<!勿)(?:直视镜头|看向镜头|目视镜头)", state + "。" + manual) and "镜头" not in target:
                raise ValueError(f"{actor} 同时看向镜头和「{target}」，请只保留一个开场目标。")
        if target in (shot.get("characters") or []) and visibility == "out":
            raise ValueError(f"「{target}」既在出场名单内又被指定为画外目标，请核对构图。")
        if not side and not previs and not near:
            side = "left" if "左" in stated else "right"
        if not visibility:
            visibility = "out" if tight and target not in (shot.get("characters") or []) else "in"
        if (visibility == "out" and any(x in target for x in ("同框", "入画", "入镜"))
                or visibility == "in" and "画外" in target):
            raise ValueError("视线目标的入画要求与景别冲突，请指定目标是否入画。")
        if visibility == "out" and light and _same_light(light["source"], target, "openingLight" not in direction):
            light["offscreen"] = True
            rules[0] = light["source"] + ("在画外已点亮，仅以脸侧微弱反光表现，光源本体不入镜。"
                                           if light["state"] == "on" else "在画外尚未点亮，不出现主动发光。")
        if light and not light.get("offscreen") and _same_light(light["source"], target, False):
            specific = target.removeprefix("近处").removeprefix("远处")
            rules[0] = rules[0].replace(light["source"], specific, 1) + "仅约束该光源，其他环境照明独立。"
            light["source"] = specific
        decision["eyeline"] = {"character": actor, "target": target, "side": side, "visibility": visibility,
                                "source": "storyboard" if "eyeline" in direction else "opening"}
        axis = {"left": "画面左侧", "right": "画面右侧", None: "白模指定方向"}[side]
        if near:
            decision["eyeline"]["axis"] = "down"
            rules.append(f"{actor}低头看手中的「{target}」，身体朝向与低头视线分开。")
        elif previs:
            rules.append("沿用白模指定机位。")
        elif not decision.get("viewpoint") and angle not in ("bird_eye", "worm_eye"):
            rules.append("侧前方取景，保留眼部轮廓。" if tight else "侧向取景，沿视线留出前景空间。")
        if decision.get("viewpoint") or previs:
            rules.append(f"{actor}的观察方向朝{axis}，看向「{target}」。")
        elif not near:
            rules.append(f"{actor}的脸和视线朝{axis}，看向「{target}」，不看镜头。")
        if visibility == "out":
            rules.append(f"目标留在{axis}画外，不在背景重复绘制。")
        elif near:
            rules.append("近景按实际裁切保留可见部分。")
        elif angle == "pov":
            rules.append("目标在观察者前方，画内可见。")
        else:
            rules.append("目标位于人物视线前方，同框可见，不放在人物背后。")
    if not previs and not decision.get("viewpoint") and (subject := frame_space.close_subject(shot, manual)):
        decision["closeSubject"] = subject
    if facing := frame_space.prop_facing(shot, manual):
        decision["propFacing"] = facing
        rules.append(frame_space.facing_caption(facing))
    if rows := frame_space.placements(shot):
        decision["placements"] = rows
        preserve_gate = not frame_space.custom_gate(manual, state)
        rules.append(frame_space.describe(rows, tight or angle == "pov", regular_bars=preserve_gate))
    overlap = None if previs else frame_occlusion.opening(shot, manual, decision)
    soft = not previs and not decision.get("viewpoint") and frame_occlusion.allows_overlap(shot, manual, decision)
    if overlap or local_layout or (shot.get("shotSize") and (rules or soft or previs or len(shot.get("characters") or []) > 1)):
        from little_crew.runtime.frame_layout import plan
        layout = dict(version="layout/v1", **overlap) if overlap else plan(shot, decision, manual, previs, local_layout=local_layout)
        if overlap or (soft and not layout.get("kind")):
            decision["naturalOverlap"] = True
            if not overlap:
                rules.append("沿用原有空间结构，若发生重叠，前景轮廓连续，按可见特征保持身份。")
            if shot.get("shotSize") == "medium_full":
                rules.append("画面下沿取至膝下，允许前景自然遮挡。")
        decision["layout"] = layout
        if layout.get("cue"):
            rules.append(layout["cue"])
    if node.get("strictFraming"):
        decision["strictFraming"] = True
    if not local_layout and node.get("frameGuideMode") == "text" and decision.get("layout", {}).get("mode") == "guide":
        decision["guideDisabled"] = True
    if rules:
        decision["composition"] = "".join(rules)
    return decision


def check_batch(workflow, targets, records):
    """Check a local batch against the current shot list before any frame can enter the queue."""
    pending = [node for node in workflow["nodes"] if node["id"] in targets and node.get("shotIdentity")
               and node.get("params", {}).get("comfyInput") == "layout"
               and not (node.get("mediaRevision") or node.get("adoptReference") or node.get("frame"))]
    if not pending:
        return
    wanted = {n["id"] for n in pending}
    sources = {e["to"]: e["from"] for e in workflow["edges"]
               if e["label"] == "shot.list" and e["to"] in wanted}
    missing = set(sources.values())
    if not missing:
        return
    listings = {}
    for key, record, _, current in records:
        if current and key in missing:
            missing.remove(key)
            if record.get("type") == "shot.list" and record.get("status") == "ready":
                listings[key] = record["value"]
            if not missing:
                break
    from little_crew.runtime.frame_state import prepare
    from little_crew.runtime.opening_continuity import prepare_opening
    from little_crew.runtime.shot_handoff import resolve_opening
    for node in pending:
        listing = listings.get(sources.get(node["id"]))
        if not listing:
            continue  # Check unmaterialized boards once the shot list is available.
        shots = listing.get("shots", [])
        number = node["params"].get("shotNumber", 1)
        if not 1 <= number <= len(shots) or shots[number-1]["shotId"] != node["shotIdentity"]["id"]:
            raise ValueError(f"第 {number} 镜与镜头表版本不一致，请刷新分镜。")
        previous = shots[number-2] if number > 1 else None
        try:
            shot = resolve_opening(node, shots[number-1], previous)
            shot, _ = prepare_opening(node, shot)
            shot, _ = prepare(shot, node, previous)
            decision = compile_frame(shot, node)
            if (decision.get("layout") or {}).get("mode") != "guide":
                raise ValueError("无法绘制构图底图，请调整分镜或切换到参考图重绘。")
        except ValueError as exc:
            raise ValueError(f"第 {number} 镜未通过构图检查：{exc}") from exc


def inspection_scope(shot: dict, decision: dict) -> str:
    size = shot.get("shotSize")
    if subject := decision.get("closeSubject"):
        scope = f"道具特写以「{subject}」为主体，核对可见操作，不要求面部入画。"
    elif size in _CLOSE:
        scope = "特写或近景仅核对可见局部。画外的手、裤装、鞋和远景不要求出现。"
    elif size == "medium":
        scope = "腰部以上核对可见动作，鞋面、脚部在画外不列缺陷。"
    elif size == "medium_full" and decision.get("naturalOverlap"):
        scope = "中全景按画幅下沿核对至膝下，前景遮住膝部时不能据此判断取景偏紧。"
    elif size == "medium_full" and (decision.get("layout") or {}).get("gatePattern") == "regular/v1":
        scope = ("分开检查门体完整性、前后遮挡和画面下沿。中全景取至膝下，不要求鞋面。"
                 "透视收缩和门框、中缝的加粗合理。按重叠处实际遮挡判断前后，局部遮挡不能据此判错。")
    elif size == "medium_full":
        scope = "中全景需交代至膝部。下沿止于大腿时核对景别偏紧，不要求鞋面和脚尖入镜。"
    elif size in ("full", "wide", "extreme_wide"):
        scope = "按景别核对轮廓、站位、大色块与服装款式。远处不可分辨的纽扣、口袋等细节不单独要求。"
    else:
        scope = "只比较当前构图内可辨认的部位。"
    if decision.get("naturalOverlap"):
        scope += "只按露出的特征核对身份与肢体，正常遮挡不算缺失。保留可见畸变、身份错误和叙事必见项检查。"
    if light := decision.get("light"):
        scope += f"开关只核对「{light['source']}」，不得把其他灯具、日光或水面反光当成指定光源。"
        if light.get("offscreen"):
            scope += "光源在画外，不要求看见本体。"
    if decision.get("viewpoint") == "over_shoulder":
        scope += "过肩核对前景肩背、机位和观察方向，不要求观察者正脸或瞳孔可见。"
    elif decision.get("viewpoint") == "pov":
        scope += "主观视角只核对视野和取景方向，观察者无需出现在画面中。"
    elif decision.get("eyeline", {}).get("axis") == "down":
        scope += "只核对低头视线和持物位置，不用身体朝向推断眼睛的左右方向。"
    elif decision.get("eyeline"):
        scope += ("按观众画面左右核对视线，人物站在画面左边不代表朝左。先对照鼻尖与可见耳朵的横向位置，"
                  "鼻尖更靠右表示脸朝右，反之朝左。头部和瞳孔分别判断。")
    if decision.get("eyeline", {}).get("visibility") == "out":
        scope += "画外目标只看可见朝向，无法从画面确认具体落点不单列缺陷。"
    if decision.get("light") and not decision["light"].get("offscreen"):
        scope += "开场光源状态属于叙事重点，明确相反列 major。"
    return scope + "明确指定的必见细节仍须核对。无法核实的关键要求标 uncertain。"


def frame_brief(node, decision):
    """A series-wide background note must not turn on a specific opening light."""
    brief = node.get("creationBrief") or ""
    if not node.get("firstInstant") or not decision:
        return brief
    if decision.get("light") or decision.get("eyeline", {}).get("visibility") == "out":
        # Drop only background assertions in the generated series summary, never user node edits.
        parts = re.split(r"[，,。；;]", brief)
        brief = "，".join(p for p in parts if p and not re.search(
            r"(?:远处|背景|远方|天边).{0,16}(?:灯火|灯光|亮灯|灯亮)", p))
    return brief
