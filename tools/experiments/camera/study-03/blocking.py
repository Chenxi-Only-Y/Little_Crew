"""《雨廊》红柱遮挡试验。用 python -B blocking.py 重建研究资料目录中的 blocking.json。"""

import json
from math import dist, radians, sqrt, tan
from pathlib import Path

PILLAR = (0.0, 0.0)
RADIUS = 0.45
TANGENCY = 0.75
CAMERAS = {
    name: {"xy": (x, -6.0), "target": (-0.85, 0.0), "hfovDeg": 56}
    for name, x in (("A", 2.5), ("B", 0.0))
}
EPS = 1e-10


def positions(t):
    # B 与沈青分别在贺川到圆柱的两条切线上。先求切点时刻的站位，
    # 再让演员按各自固定速度从切线两侧走过。两机位共用同一份走位。
    depth = -CAMERAS["B"]["xy"][1]
    y = 1.5
    x = RADIUS * (depth + y) / sqrt(depth**2 - RADIUS**2)
    # 另一条切线 X = x + slope * (Y - y)，到原点的垂距等于半径。
    slope = (x * y + RADIUS * sqrt(x*x + y*y - RADIUS**2)) / (y*y - RADIUS**2)
    delta = t - TANGENCY
    shen = (x - slope * (y + 1) + 0.10 * delta, -1.0 + 1.50 * delta)
    he = (x + 0.33 * delta, y)
    return shen, he


def clearance(a, b):
    """平面线段到圆柱表面的最小有符号间距。端点之外的柱子不会挡住视线。"""
    dx, dy = b[0] - a[0], b[1] - a[1]
    length2 = dx * dx + dy * dy
    if length2 == 0:
        return dist(a, PILLAR) - RADIUS
    k = ((PILLAR[0] - a[0]) * dx + (PILLAR[1] - a[1]) * dy) / length2
    k = min(1.0, max(0.0, k))
    return dist((a[0] + k * dx, a[1] + k * dy), PILLAR) - RADIUS


def project(camera, point):
    origin = camera["xy"]
    fx, fy = camera["target"][0] - origin[0], camera["target"][1] - origin[1]
    x, y = point[0] - origin[0], point[1] - origin[1]
    forward = x * fx + y * fy
    right = x * fy - y * fx
    u = None if forward <= 0 else 0.5 + right / (2 * forward * tan(radians(camera["hfovDeg"] / 2)))
    inside = u is not None and 0 <= u <= 1
    clear = clearance(origin, point) > EPS
    return {"inFrame": inside, "clear": clear, "visible": inside and clear,
            "u": None if u is None else round(u, 6)}


def sample(t):
    shen, he = positions(t)
    row = {"t": t, "shen": shen, "he": he, "shenSeesHe": clearance(shen, he) > EPS}
    for name, camera in CAMERAS.items():
        view = {"shen": project(camera, shen), "he": project(camera, he)}
        view["order"] = sorted((k for k in view if view[k]["inFrame"]), key=lambda k: view[k]["u"])
        row[name] = view
    return row


def check():
    assert clearance((-1, 0), (1, 0)) < 0
    assert clearance((-2, 0), (-1, 0)) > 0  # 柱在延长线上
    assert not project(CAMERAS["B"], (0, -7))["inFrame"]
    assert not project(CAMERAS["B"], (20, -5))["inFrame"]
    shen, he = positions(TANGENCY)
    for origin in (shen, CAMERAS["B"]["xy"]):
        assert abs(clearance(origin, he)) < EPS
    for ms in range(2001):
        row = sample(ms / 1000)
        assert row["A"]["he"]["visible"]
        assert row["B"]["he"]["visible"] == row["shenSeesHe"] == (row["t"] > TANGENCY)
        x, y = row["shen"]
        for name, camera in CAMERAS.items():
            cx, cy = camera["xy"]
            # 在两人连线同一侧，且投影顺序不翻转。
            assert (row["he"][0] - x) * (cy - y) - (row["he"][1] - y) * (cx - x) < 0
            assert row[name]["order"] == ["shen", "he"] and row[name]["shen"]["visible"]
            assert row[name]["shen"]["u"] < row[name]["he"]["u"]


def build():
    samples = [sample(i / 2) for i in range(5)]
    first = {name: next(r["t"] for r in samples if r[name]["he"]["visible"]) for name in CAMERAS}
    first["shen"] = next(r["t"] for r in samples if r["shenSeesHe"])
    return {
        "title": "雨廊 · 红柱前的视线",
        "units": "m", "axis": "+x 右，+y 上，地面俯视", "aspect": "16:9",
        "bounds": [-4.5, -7, 4.5, 3], "column": {"xy": PILLAR, "radius": RADIUS},
        "cameras": CAMERAS, "samples": samples, "firstVisible": first,
        "transitionSec": TANGENCY,
        "limitations": [
            "平面点位只验证几何通视机会。未模拟视线朝向、人体体积、面部细节、光照与认出熟人的时间。",
            "只考虑红柱，切线接触算遮挡。镜头仅核对水平视角，未判垂直构图或景深。",
            "u 从左 0 到右 1。order 按入画投影点排序，含被挡点。时间单位为秒。",
            "firstVisible 为首个可见采样时刻。transitionSec 为相切时刻，经过此时刻才露出。"
        ]
    }


if __name__ == "__main__":
    check()
    data = build()
    assert data["firstVisible"] == {"A": 0, "B": 1, "shen": 1}
    source = Path(__file__).resolve()
    data = source.with_suffix(".json")
    if source.parents[1].name == "camera":
        data = source.parents[4] / "docs" / "skill-preview" / "study-03" / data.name
    data.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print("PASS 2001 samples", data["firstVisible"])
