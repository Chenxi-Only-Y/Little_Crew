"""Pixel observations for structured stills. No learned weights, network or automatic approvals."""
from statistics import median

VERSION = "frame-lines/v1"


def viewport(size, fmt):
    """Reconstruct the foreground rectangle used by frame_finish._fit, in original pixels."""
    w, h = size
    if not fmt or not fmt.get("adjusted") or fmt.get("region"):
        return (0, 0, w, h)
    received = fmt.get("received")
    if not isinstance(received, (list, tuple)) or len(received) != 2 or any(type(v) is not int or v <= 0 for v in received):
        raise ValueError("received size")
    a, b = received
    if list(size) != fmt.get("output") or min(a, b) <= 0:
        raise ValueError("frame size")
    if abs(a*h-b*w) <= max(a, b):
        return (0, 0, w, h)
    width, height = (w, round(b*w/a)) if a*h > b*w else (round(a*h/b), h)
    x, y = (w-width)//2, (h-height)//2
    return (x, y, x+width, y+height)


def edges(pic):
    """Sample persistent near-vertical edges; isolated textures and tilted edges may abstain."""
    w, h = pic.size
    pix = pic.convert('L').load()
    step = max(1, w//640)
    yy = [int(h*(.16+i*.68/64)) for i in range(64)]
    scores = []
    for x in range(step, w-step):
        vals = [abs(pix[x-step, y]-pix[x+step, y]) for y in yy]
        if sum(v >= 7 for v in vals) >= 49:
            scores.append((sum(min(48, v) for v in vals), x))
    picked = []
    for _, x in sorted(scores, reverse=True):
        if not any(abs(x-prev) <= 2*step for prev in picked):
            picked.append(x)
        if len(picked) >= 100:
            break
    return sorted(picked)


def bands(xs, width):
    groups = []
    for x in xs:
        if not groups or x-groups[-1][-1] > max(5, width*.014):
            groups.append([])
        groups[-1].append(x)
    return [round((g[0]+g[-1])/2) for g in groups if len(g) > 1 and g[-1]-g[0] <= width*.022
            and not any(width*.012 < abs(x-(g[0]+g[-1])/2) < width*.021 for x in xs)]


def intervals(centers, width):
    """Find repeated narrow vertical bands. Never bridge a door seam to infer a missing rod."""
    groups = []
    for start in range(len(centers)-4):
        for end in range(min(start+20, len(centers)), start+4, -1):
            run = centers[start:end]
            steps = [r-l for l, r in zip(run, run[1:])]
            step = median(steps)
            if not .022*width <= step <= .2*width:
                continue
            if any(abs(d-step) > .15*step for d in steps):
                continue
            groups.append(dict(centers=run, spacing=steps))
            break
    selected = []
    used = set()
    for row in sorted(groups, key=lambda g: -len(g["centers"])):
        if not used.intersection(row["centers"]):
            selected.append(row)
            used.update(row["centers"])
    return sorted(selected, key=lambda g: g["centers"][0])


def isolated_gap(centers, width, span, edges):
    """Flag a single outlier only if bounded by two regular intervals on each side."""
    if not span:
        return None
    for i in range(2, len(centers)-3):
        left, right = centers[i:i+2]
        if right < span[0] or left > span[1]:
            continue
        neighbors = [centers[j+1]-centers[j] for j in (i-2, i-1, i+1, i+2)]
        unit = median(neighbors)
        if (not .022*width <= unit <= .2*width or any(abs(s-unit) > .15*unit for s in neighbors)
                or not 1.35*unit < right-left < 2.2*unit):
            continue
        # A wider divider, weak edge or seam could explain the apparent gap.
        if any(left+.2*unit < x < right-.2*unit for x in edges):
            continue
        return dict(fromX=left, toX=right, pitch=unit, distance=right-left)
    return None


def measure(pic, digest, layout, local, bounds):
    w, h = pic.size
    if min(w, h) < 160:
        return None
    xs = edges(pic)
    result = dict(version=VERSION, image=digest, kind=layout["kind"], width=w, height=h,
                  viewport=bounds,
                  state="unknown", summary="缺少可核对的连续竖边", lines=[])
    points = ((local or {}).get("composition") or {}).get("points") or {}
    shoulders = [points.get(k) for k in ("leftShoulder", "rightShoulder")]
    span = None
    if all(shoulders) and abs(shoulders[0][0]-shoulders[1][0]) >= 35:
        span = sorted(round(p[0]*w/1000) for p in shoulders)
        result["shoulderSpan"] = span
    if layout.get("gatePattern") == "regular/v1":
        centers = bands(xs, w)
        gap = isolated_gap(centers, w, span, xs)
        if gap:
            result.update(state="observed", gap=gap, lines=[gap["fromX"], gap["toX"]],
                          summary=f"肩部附近竖边间距约 {gap['distance']} 像素，两侧约 {gap['pitch']:g} 像素，需核对透视与门缝")
            return result
        groups = intervals(centers, w)
        if groups:
            # Report only measured runs. A gap outside these runs is unassessed.
            lines = [x for g in groups for x in g["centers"]]
            result.update(groups=groups, lines=lines, state="observed",
                          summary="连续竖边中心距（像素） " + " / ".join(
                              "、".join(map(str, g["spacing"])) for g in groups))
            if span:
                for g in groups:
                    if g["centers"][0] <= span[0] and g["centers"][-1] >= span[1]:
                        steps = [d for x, d in zip(g["centers"], g["spacing"]) if x <= span[1] and x+d >= span[0]]
                        result["actorIntervals"] = steps
                        result["summary"] += "。肩部范围内约 "+"、".join(map(str, steps))+" 像素，不能据此判定前后层次"
                        break
    elif span:
        near = [x for x in xs if span[0]-w*.06 <= x <= span[1]+w*.06]
        if near:
            inside = [x for x in near if span[0] <= x <= span[1]]
            result.update(state="observed", lines=near, intersects=bool(inside),
                          summary=("双肩之间有连续竖边" if inside else "双肩之间未检测到连续竖边")
                          + "，仅供核对遮挡位置")
    if not span and layout.get("kind") == "overlap":
        result["summary"] = "未定位双肩，无法比较前景位置"
    return result


def conflict(pixels, layout, geometry, expected_hash=None):
    if not isinstance(pixels, dict) or pixels.get("version") != VERSION or pixels.get("kind") != layout.get("kind"):
        return "竖边测量与构图不匹配"
    if expected_hash and pixels.get("image") != expected_hash:
        return "竖边测量与当前首帧不匹配"
    if pixels.get("state") != "observed":
        return ""
    if layout.get("gatePattern") == "regular/v1" and geometry.get("bars") == "regular" and pixels.get("gap"):
        return "人物处疑似扩缝，与视觉模型的正常间距记录冲突"
    if (layout.get("gatePattern") == "regular/v1" and geometry.get("bars") in ("gap", "both")
            and pixels.get("actorIntervals")):
        return "人物处的连续竖边间距与扩缝意见冲突，需核对门扇和透视"
    return ""
