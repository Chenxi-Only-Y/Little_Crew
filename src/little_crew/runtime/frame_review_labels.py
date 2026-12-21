"""Offline human observations. Compare each claim independently of the release decision."""
from collections import defaultdict

GRADES = ("pass", "S3", "S2", "S1", "S0")
GRADE_NAMES = dict(zip(GRADES, ("无问题", "细节偏差", "轻微问题", "主要问题", "严重错误")))
_FIELDS = {
    "overlap": {
        "overlap": ("指定部位的遮挡", dict(expected="符合分镜", reversed="前后颠倒",
                                      missing="未形成遮挡", misplaced="遮挡范围有误")),
        "structure": ("前景轮廓", dict(intact="连续", broken="断裂、扭曲或融合")),
    },
    "gate": {
        "front": ("重叠处谁在前", dict(gate="门体", person="人物")),
        "lowestVisible": ("可辨认的最低部位", dict(head="头", chest="胸", waist="腰", thigh="大腿",
                                              knee="膝盖", calf="小腿", feet="脚")),
        "knees": ("双膝实际可见程度", dict(complete="双膝完整", partial="仅部分可见", absent="均不可见")),
        "obstruction": ("膝部缺失原因", dict(crop="画面裁切", occlusion="被遮挡", both="两者都有")),
    },
    "shoulder": {
        "shoulder": ("近处肩背在画面哪边", dict(left="左侧", right="右侧", absent="未出现")),
    },
    "close": {
        "lowestVisible": ("画面下沿可见至", dict(head="头", shoulder="肩颈", chest="胸", waist="腰或以下")),
        "crown": ("头顶是否完整", dict(complete="完整", clipped="被裁切")),
        "headBand": ("头部占画高", dict(below="低于目标", inside="目标范围内", above="高于目标")),
    },
}


def layout_of(contract):
    return (contract.get("direction") or {}).get("layout") or {}


def fields(contract, label_targets=()):
    layout = layout_of(contract)
    result = dict(_FIELDS.get(layout.get("kind"), {}))
    if layout.get("gatePattern") == "regular/v1":
        result["bars"] = ("门杆间距与衔接", dict(regular="正常", gap="人物处扩缝", broken="断杆或错位", both="两者兼有"))
    if "headBand" in result:
        lo, hi = layout["headRange"]
        result["headBand"] = (f"头部占画高（目标 {lo/10:g}%–{hi/10:g}%）", result["headBand"][1])
    for i, target in enumerate(contract.get("targets") or label_targets, 1):
        result[f"hand{i}"] = (f"{target['character']} · {target['prop']}由人物哪只手持握",
                               dict(left="左手", right="右手", both="双手", hidden="被遮挡或裁切，无法辨认"))
    return {**result, "cameraGrade": ("仅构图问题等级", GRADE_NAMES)}


def index_labels(labels):
    by_key = defaultdict(dict)
    for label in labels:
        if not isinstance(label, dict):
            raise ValueError("每份人工标签应为对象")
        reviewer = label.get("reviewer")
        key = label.get("image"), label.get("contractHash")
        facts = label.get("facts", {})
        if (not all(isinstance(k, str) for k in key) or not isinstance(reviewer, str)
                or not reviewer.strip() or label.get("split") not in ("fit", "holdout")
                or ("keep" in label and type(label["keep"]) is not bool)
                or label.get("grade") not in (None, *GRADES) or not isinstance(facts, dict)
                or not (facts or "keep" in label or label.get("grade"))):
            raise ValueError("人工标签缺少有效的判断、评审人、指纹或分组")
        reviewer = reviewer.strip()
        if reviewer in by_key[key]:
            raise ValueError("同一评审人对同一张图重复提交")
        by_key[key][reviewer] = label
    return by_key


def consensus(reviews, contract, label_targets=()):
    """A disagreement excludes just that field. A skipped field is not a vote."""
    schema = fields(contract, label_targets)
    votes = defaultdict(dict)
    split = None
    for reviewer, label in reviews.items():
        if split and split != label["split"]:
            raise ValueError("同一图片不可同时参与拟合与留出验证")
        split = label["split"]
        facts = label.get("facts", {})
        for key, value in facts.items():
            if key not in schema or not isinstance(value, str) or value not in schema[key][1]:
                raise ValueError(f"构图标注与镜头不符或取值无效 {key}")
            votes[key][reviewer] = value
        if (facts.get("knees") == "complete" and ("obstruction" in facts
                or facts.get("lowestVisible") not in (None, "knee", "calf", "feet"))):
            raise ValueError("双膝完整与遮挡或裁切标注矛盾")
        if facts.get("crown") == "clipped" and "headBand" in facts:
            raise ValueError("头顶被裁时不能判断完整头高")
        for key in ("keep", "grade"):
            if label.get(key) is not None:
                votes[key][reviewer] = label[key]
    agreed, disputed = {}, {}
    for key, entries in votes.items():
        values = set(entries.values())
        if len(values) == 1:
            agreed[key] = values.pop()
        else:
            disputed[key] = entries
    if "headBand" in agreed and (agreed.get("crown") == "clipped" or "crown" in disputed):
        disputed["headBand"] = votes["headBand"]
        agreed.pop("headBand")
    if agreed.get("knees") == "complete":
        for key in ("obstruction", "lowestVisible"):
            if key in agreed and agreed[key] not in ("knee", "calf", "feet"):
                for conflict in ("knees", key):
                    disputed[conflict] = votes[conflict]
                    agreed.pop(conflict, None)
    return dict(split=split, reviewer=next(iter(reviews)) if len(reviews) == 1 else None,
                reviewers=sorted(reviews), disputed=disputed, votes=dict(votes), **agreed)


def predictions(sample):
    """Keep raw camera claims available when validation puts this frame on hold."""
    review = sample["review"]
    layout = layout_of(sample["contract"])
    geometry = review.get("geometry") or {}
    camera = [f for f in review.get("findings") or [] if f.get("checkId") == "camera"
              and f.get("sample") == "待审镜头首帧" and f.get("visibility") == "visible"]
    grades = [f.get("impact") for f in camera]
    vision = {}
    if grades and all(g in GRADES for g in grades):
        vision["cameraGrade"] = max(grades, key=GRADES.index)
    elif not camera and review.get("verdict") == "pass" and not review.get("error"):
        vision["cameraGrade"] = "pass"
    kind = layout.get("kind")
    if kind == "close":
        lo, hi = layout["headRange"]
        height = geometry.get("headHeight")
        vision["crown"] = geometry.get("crown")
        vision["headBand"] = None
        box = geometry.get("headBox")
        clipped = (geometry.get("crown") in ("clipped", "unknown")
                   or isinstance(box, list) and len(box) == 4 and (box[1] == 0 or box[3] == 1000))
        if not clipped and type(height) is int and 0 < height <= 1000:
            vision["headBand"] = "below" if height < lo else "above" if height > hi else "inside"
        edges = {f["lowestVisible"] for f in camera if f.get("lowestVisible")}
        if geometry.get("lowestVisible") in ("head", "shoulder", "chest", "waist"):
            edges.add(geometry["lowestVisible"])
        vision["lowestVisible"] = edges.pop() if len(edges) == 1 else None
    elif kind == "gate":
        vision.update({key: geometry.get(key) for key in ("front", "knees", "lowestVisible", "obstruction")})
        if layout.get("gatePattern") == "regular/v1":
            vision["bars"] = geometry.get("bars")
    elif kind == "overlap":
        vision.update({key: geometry.get(key) for key in ("overlap", "structure")})
    elif kind == "shoulder":
        vision["shoulder"] = geometry.get("shoulder")
    from little_crew.runtime.frame_observation import normalize, targets
    for fact in normalize(review.get("observedState"), targets(sample["contract"]) or sample.get("labelTargets", [])):
        vision[f"hand{fact['target']}"] = None if fact["hand"] == "unknown" else fact["hand"]
    result = {"vision": vision}
    if kind == "shoulder":
        local = review.get("localGeometry") or {}
        result["local"] = {"shoulder": (local.get("composition") or {}).get("shoulder")}
    # A predicted joint centre does not establish knee visibility or occlusion.
    schema = fields(sample["contract"], sample.get("labelTargets", []))
    return {source: {key: value if value in schema[key][1] else None for key, value in values.items()}
            for source, values in result.items()}


def comparison(rows):
    """Separate missing predictions, missing labels and disagreements from errors."""
    totals, raters = {}, {}
    for row in rows:
        for key, votes in row["votes"].items():
            item = raters.setdefault(key, dict(single=0, unanimous=0, disputed=0))
            item["single" if len(votes) == 1 else "disputed" if key in row["disputed"] else "unanimous"] += 1
        for source, claims in row["claims"].items():
            for key, value in claims.items():
                item = totals.setdefault(source, {}).setdefault(key, dict(
                    total=0, predicted=0, labelled=0, unknown=0, comparable=0, same=0, different=0,
                    agreement=None))
                if key == "cameraGrade":
                    item.setdefault("overrated", 0)
                    item.setdefault("underrated", 0)
                item["total"] += 1
                item["predicted"] += int(value is not None)
                expected = row["facts"].get(key)
                if expected is None:
                    continue
                item["labelled"] += 1
                if value is None:
                    item["unknown"] += 1
                    continue
                item["comparable"] += 1
                item["same" if value == expected else "different"] += 1
                if key == "cameraGrade" and value != expected:
                    item["overrated" if GRADES.index(value) > GRADES.index(expected) else "underrated"] += 1
                item["agreement"] = round(item["same"] / item["comparable"], 4)
    return dict(sources=totals, raters=raters)
