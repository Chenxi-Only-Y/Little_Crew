"""门边站位独立算例。用 python -B doorway.py 自测并生成研究资料目录中的 doorway.json。"""

import json
from itertools import product
from math import hypot, radians, tan
from pathlib import Path

HALF_WIDTH = 0.80
DEPTH = 0.18
TOP = 2.12
LOWER = 0.65
VFOV = 44
TARGET = (0, 0, 1)
WIDE = (0, -3.4, 1)
BACK = (0, -5.5, 1)
SHIFTED = (-0.85, -5.5, 1)


def box(label, left, right, bottom, top):
    return {"label": label, "min": (left, 0, bottom), "max": (right, DEPTH, top)}


SOLIDS = {
    "frameLeft": box("左框与墙", -3.5, -HALF_WIDTH, 0, TOP),
    "frameRight": box("右框与墙", HALF_WIDTH, 3.5, 0, TOP),
    "lintel": box("门楣与上墙", -3.5, 3.5, TOP, 3.2),
    "sill": box("下半扇", -HALF_WIDTH, HALF_WIDTH, 0, LOWER),
}
OPENING = [
    (-HALF_WIDTH, 0, TOP), (HALF_WIDTH, 0, TOP),
    (HALF_WIDTH, 0, LOWER), (-HALF_WIDTH, 0, LOWER),
]
POINTS = {
    "nearHead": ("近人头顶", (-0.95, -0.48, 1.72)),
    "nearEye": ("近人眼睛", (-0.95, -0.48, 1.60)),
    "nearHand": ("近人伸手", (-0.39, -0.30, 1.12)),
    "nearFeet": ("近人脚下", (-0.95, -0.48, 0)),
    "farHead": ("远人头顶", (0.95, 1.10, 1.75)),
    "farEye": ("远人眼睛", (0.95, 1.10, 1.63)),
    "farHand": ("远人持信", (0.53, 0.67, 1.25)),
    "farElbow": ("远人外侧肘部", (1.18, 1.10, 1.08)),
    "farFeet": ("远人脚下", (0.95, 1.10, 0)),
    "prop": ("信封中心", (0.43, 0.63, 1.27)),
}
KEY = ["nearEye", "farEye", "nearHand", "farHand", "prop"]


def entry(eye, point, solid):
    """相机到目标点的有限线段与三轴平行长方体求交，返回首次进入的线段比例。"""
    start, end = 0.0, 1.0
    for a, b, low, high in zip(eye, point, solid["min"], solid["max"]):
        if b == a:
            if not low <= a <= high:
                return None
            continue
        lo, hi = sorted(((low - a) / (b - a), (high - a) / (b - a)))
        start, end = max(start, lo), min(end, hi)
        if start > end:
            return None
    return start


def hull(uv):
    """长方体八角点透视投影的凸包，保留超画幅部分，绘制时按画幅裁剪。"""
    def half(points):
        path = []
        for x, y in points:
            while len(path) > 1:
                (ax, ay), (bx, by) = path[-2:]
                if (bx - ax) * (y - ay) > (by - ay) * (x - ax):
                    break
                path.pop()
            path.append((x, y))
        return path[:-1]

    ordered = sorted(set(uv))
    return half(ordered) + half(reversed(ordered))


def view(eye, aspect):
    width, height = map(int, aspect.split(":"))
    assert eye[2] == TARGET[2]  # 水平镜头，只改变偏航。
    dx, dy = TARGET[0] - eye[0], TARGET[1] - eye[1]
    length = hypot(dx, dy)
    fx, fy = dx / length, dy / length

    def project(point):
        x, y, z = (p - a for p, a in zip(point, eye))
        depth = x * fx + y * fy
        if depth <= 0:
            raise ValueError("此示例要求全部点位在相机前方")
        plane_height = 2 * depth * tan(radians(VFOV / 2))
        u = 0.5 + (x * fy - y * fx) * height / (width * plane_height)
        v = 0.5 - z / plane_height
        return u, v

    def test(point):
        u, v = project(point)
        inside = 0 <= u <= 1 and 0 <= v <= 1
        hits = [(entry(eye, point, obj), name) for name, obj in SOLIDS.items()]
        blocked = [name for _, name in sorted(h for h in hits if h[0] is not None)]
        return {"u": u, "v": v, "inFrame": inside, "clear": not blocked,
                "visible": inside and not blocked, "blocked": blocked}

    polygons = {}
    for name, obj in SOLIDS.items():
        corners = product(*zip(obj["min"], obj["max"]))
        polygons[name] = hull(project(p) for p in corners)
    return {
        "aspect": aspect, "eye": eye, "target": TARGET, "vfovDeg": VFOV,
        "opening": [project(p) for p in OPENING], "solids": polygons,
        "points": {k: test(p) for k, (_, p) in POINTS.items()},
    }


def build():
    return {
        "title": "门边 · 递信前", "axis": "+x 向右，+y 向门内，+z 向上", "units": "m",
        "geometry": SOLIDS, "keyPoints": KEY,
        "points": {k: {"label": label, "x": x, "y": y, "z": z}
                   for k, (label, (x, y, z)) in POINTS.items()},
        "views": {"wide": view(WIDE, "16:9"), "crop": view(WIDE, "9:16"),
                  "portrait": view(SHIFTED, "9:16")},
        "counterfactual": view(BACK, "9:16"),
        "limitations": [
            "两位站立成年人的离散标记点。只检验门体遮挡，不含人物互遮、身体厚度或信封轮廓。",
            "u、v 自左上向右、向下归一化，超界表示出画。碰到门框边界算遮挡。入画和通视分开计算。",
            "opening 是门前平面的开口。实际遮挡需计入门体厚度，solids 为未裁剪的投影凸包。",
            "直退机位 counterfactual 用于检查视差。未验证真实场地容纳、镜头清晰度、表演、模型生成结果。"
        ],
    }


def check(data):
    wide, crop, portrait = (data["views"][k]["points"] for k in ("wide", "crop", "portrait"))
    back = data["counterfactual"]["points"]
    # 固定高度视角居中裁切，视线及遮挡不动。只缩小水平范围。
    for k, w in wide.items():
        assert abs(crop[k]["u"] - (0.5 + (w["u"] - 0.5) * (16/9)**2)) < 1e-10
        assert crop[k]["v"] == w["v"] and crop[k]["blocked"] == w["blocked"]
    assert crop["nearEye"]["clear"] and not crop["nearEye"]["inFrame"]
    assert [k for k in KEY if not crop[k]["visible"]] == ["nearEye"]
    assert back["farEye"]["inFrame"] and back["farEye"]["blocked"] == ["frameRight"]
    assert [k for k in KEY if not back[k]["visible"]] == ["farEye"]
    for plan in (wide, portrait):
        assert all(plan[k]["visible"] for k in KEY)
        assert plan["nearEye"]["u"] < plan["farEye"]["u"]
        assert plan["farElbow"]["blocked"] == ["frameRight"]
        assert plan["farFeet"]["blocked"] == ["sill"]
    # 直退后，远眼的视线通过门前平面，却撞到右框进深处。
    ratio = entry(BACK, POINTS["farEye"][1], SOLIDS["frameRight"])
    assert 0 < BACK[1] + ratio * (POINTS["farEye"][1][1] - BACK[1]) < DEPTH
    assert entry(WIDE, (0, -0.2, 0), SOLIDS["sill"]) is None
    assert entry(WIDE, (0, 1, 3), SOLIDS["lintel"]) is not None


if __name__ == "__main__":
    data = build()
    check(data)
    source = Path(__file__).resolve()
    data = source.with_suffix(".json")
    if source.parents[1].name == "camera":
        data = source.parents[4] / "docs" / "skill-preview" / "study-03" / data.name
    data.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    for name, camera in {**data["views"], "back": data["counterfactual"]}.items():
        print(name, "key points visible", sum(camera["points"][k]["visible"] for k in KEY), "/", len(KEY))
