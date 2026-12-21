"""Read-only measurements for exact graph versions. Never a capability or permission."""
from functools import lru_cache
import json
from pathlib import Path
import re

from little_crew.config import repo_root

_METRICS = ("single", "solo", "identity", "place", "framing", "action")


@lru_cache(maxsize=1)
def _study():
    path = Path(__file__).with_name("comfy_profiles.json")
    if not path.is_file():
        path = repo_root() / "contracts" / path.name
    try:
        data = json.loads(path.read_text("utf8"))
        if (data["input"] == "layout" and data["metrics"] == list(_METRICS)
                and data["shots"] == ["wide", "medium", "close"]
                and type(data["strength"]) is int and 5 <= data["strength"] <= 90
                and isinstance(data["workflows"], dict)
                and all(isinstance(data[k], str) for k in ("seed", "study", "reviewer"))):
            return data
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return {}


def measurements(workflow):
    data = _study()
    groups = data.get("workflows", {}).get(workflow["id"])
    if (not isinstance(groups, dict) or workflow.get("seed") != data["seed"]
            or "layout" not in workflow["inputModes"]):
        return {}
    rows = []
    for key, count in (("scenePortrait", 2), ("portrait", 1)):
        shots = groups.get(key)
        if (not isinstance(shots, list) or len(shots) != len(data["shots"])
                or any(not isinstance(row, dict) or not re.fullmatch("[0-9a-f]{64}", str(row.get("sha256")))
                       or any(row.get(k) not in ("yes", "no", "unknown") for k in _METRICS) for row in shots)
                or len({row["sha256"] for row in shots}) != len(shots)):
            continue
        yes = {k: sum(row[k] == "yes" for row in shots) for k in _METRICS}
        rows.append(dict(references=count, samples=len(shots), **yes))
    if not rows:
        return {}
    return {"layoutTrial": dict(study=data["study"], strength=data["strength"], reviewer=data["reviewer"],
                                seed=data["seed"], results=rows)}


def caution(workflow):
    trial = workflow.get("layoutTrial")
    if not trial:
        return ""
    row = trial["results"][0]
    n = row["samples"]
    refs = "场景和人物" if row["references"] == 2 else "人物"
    return (f"站台样本（{refs}参考，底图保留 {trial['strength']}%）"
            f"单幅 {row['single']}/{n}，仅一人 {row['solo']}/{n}，动作符合 {row['action']}/{n}。"
            "请核对拼贴、额外人物和持物动作。")


def reference_need(intent):
    if not intent.get("episodes"):
        return 0
    return len({"character", "scene", "prop"}.intersection(intent.get("continuity") or []))


def continuity_candidates(ready, intent):
    """For a series, prefer capacity for the requested assets. Never discard an explicit pin."""
    required = reference_need(intent)
    if not required:
        return ready
    best = max((min(row["layoutReferences"], required) for row in ready), default=0)
    capable = [row for row in ready if row["layoutReferences"] >= best]
    # No tested setup guarantees a solo frame. Explain tradeoffs instead of
    # treating a small difference in aggregate scores as permission to switch.
    return capable or ready
