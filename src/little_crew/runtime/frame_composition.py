"""Geometric cues from independent pixels. Never infer identity or visibility from a pose peak."""
from math import hypot

SIDE = {"left": "左", "right": "右", "center": "中"}


def eyes(face):
    """Project each iris onto its eye axis. This is a screen direction cue, not a gaze target."""
    positions, centers = [], []
    for i, j, k in ((33, 133, 468), (362, 263, 473)):
        a, b, iris = face[i], face[j], face[k]
        dx, dy = b.x-a.x, b.y-a.y
        if dx < .018 or abs(dy) > dx*.6:
            return {}
        fraction = ((iris.x-a.x)*dx + (iris.y-a.y)*dy) / (dx*dx + dy*dy)
        if not .08 < fraction < .92:
            return {}
        positions.append(round(fraction*1000))
        centers.append([round(iris.x*1000), round(iris.y*1000)])
    side = "left" if max(positions) < 430 else "right" if min(positions) > 570 else None
    return dict(irisPositions=positions, irises=centers, gazeHint=side)


def _supported(point, threshold):
    return (point and point[2] >= threshold and 0 <= point[0] <= 1000 and 0 <= point[1] <= 1000)


def _joint(models, name, threshold=550):
    a, b = [models[k]["joints"].get(name) for k in ("rtmpose", "dwpose")]
    if (not _supported(a, threshold) or not _supported(b, threshold)
            or hypot(a[0]-b[0], a[1]-b[1]) > 45):
        return None
    return [round((a[i]+b[i])/2) for i in (0, 1)]


def crossing(image, bounds, center, top, bottom):
    """Look for long, unbroken foreground edges across the actor, not arbitrary rails nearby."""
    import cv2
    import numpy as np

    h, w = image.shape[:2]
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    edges = cv2.Canny(gray, 30, 90)
    lines = cv2.HoughLinesP(edges, 1, np.pi/720, 45, minLineLength=w*.22, maxLineGap=w*.012)
    if lines is None:
        return []
    margin = max(18, min(55, (bounds[2]-bounds[0])*.2))
    results = []
    for line in np.asarray(lines).reshape(-1, 4):
        x1, y1, x2, y2 = (line * [1000/w, 1000/h, 1000/w, 1000/h]).round().astype(int).tolist()
        if x1 > center-margin or x2 < center+margin or abs(y2-y1) > .18*(x2-x1):
            continue
        mid = y1 + (center-x1)*(y2-y1)/(x2-x1)
        if top < mid < bottom and not any(abs(mid-r[0]) < 12 for r in results):
            results.append((mid, [x1, y1, x2, y2]))
    return [line for _, line in sorted(results)[:8]]


def describe(pose, kind, image):
    if "box" not in pose:
        return {"notes": ["多人或人体框不可靠，跳过姿态比对"]}
    box, models = pose["box"], pose["models"]
    notes = []
    points = {}
    for name in models["rtmpose"]["joints"]:
        point = _joint(models, name, 700 if name.endswith("Knee") else 550)
        if point:
            points[name] = point
    result = dict(notes=notes, points=points, border=[s for s, v in zip(
        ("left","top","right","bottom"), (box[0], box[1], 1000-box[2], 1000-box[3])) if v <= 15])
    if kind == "close":
        chin = models["dwpose"]["joints"].get("chin")
        if _supported(chin, 700):
            result["chinEstimate"] = chin[1]
            notes.append(f"DWPose 下巴位于画高 {chin[1]/10:g}%")
    if len(points) >= 3:
        span = max(p[1] for p in points.values()) - min(p[1] for p in points.values())
        result["jointSpan"] = span
        notes.append(f"已定位关节纵向跨度 {span/10:g}%")
    shoulders = [points.get(key) for key in ("leftShoulder", "rightShoulder")]
    if not all(shoulders):
        notes.append("双肩位置未达成一致")
        return result
    x = round(sum(p[0] for p in shoulders)/2)
    side = "left" if x < 400 else "right" if x > 600 else "center"
    result.update(centerX=x, side=side)
    notes.append(f"肩部中心距左 {x/10:g}%")
    if kind == "shoulder" and side != "center" and side in result["border"]:
        result["shoulder"] = side
        notes.append(SIDE[side]+"侧肩背贴边")
    if kind == "gate":
        legs = [points.get(k) for k in ("leftHip","rightHip","leftKnee","rightKnee")]
        if all(legs) and min(p[1] for p in legs[2:]) > max(p[1] for p in legs[:2])+65:
            knee = max(p[1] for p in legs[2:])
            result["kneeEstimate"] = knee
            notes.append(f"两模型估计较低膝中心距下沿 {(1000-knee)/10:g}%，完整度待核对")
        lines = crossing(image, box, x, min(p[1] for p in shoulders), result.get("kneeEstimate", 960))
        result["crossings"] = lines
        if lines:
            notes.append("有连续横边穿过人物，疑似前景遮挡，门体前后关系待核对")
    return result


def compare(local, observation):
    cues = local.get("composition") or {}
    if not isinstance(cues, dict):
        return "本地构图记录无效"
    if cues.get("shoulder") and observation.get("shoulder") in ("left", "right", "absent") and observation["shoulder"] != cues["shoulder"]:
        return "过肩前景方向与两种姿态模型不符"
    y = cues.get("kneeEstimate")
    if type(y) is int:
        if y <= 950 and observation.get("lowestVisible") in ("head","chest","waist","thigh"):
            return "两种姿态模型估计膝中心在画内，与主审截幅记录不符，请核对遮挡和双膝"
        if y >= 980 and observation.get("knees") == "complete":
            return "两种姿态模型估计膝中心贴边，需核实是否完整入镜"
    chin = cues.get("chinEstimate")
    if type(chin) is int and type(local.get("chin")) is int and abs(chin-local["chin"]) > 65:
        return "两种本地检测的下巴位置不一致"
    return ""


def augment(pic, root, local, digest):
    import cv2
    import numpy as np
    from little_crew.runtime.frame_pose import infer

    image = cv2.cvtColor(np.asarray(pic), cv2.COLOR_RGB2BGR)
    pose = infer(root, image)
    cues = describe(pose, local["kind"], image)
    if local.get("gazeHint") in SIDE:
        cues["notes"].append("双眼虹膜偏"+SIDE[local["gazeHint"]]+"，仅供视线方向参考")
    out = dict(local, image=digest, pose=pose, composition=cues)
    if "box" in pose and local["state"] == "unknown" and local["kind"] != "close":
        out.update(state="partial", summary="姿态模型已定位单人，轮廓未核实")
    return out
