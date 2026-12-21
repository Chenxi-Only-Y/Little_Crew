"""Route conflicts back to their owner without rewriting inputs or authorizing work."""
from __future__ import annotations

from little_crew.agent.production_fit import assess_shot, script_size
from little_crew.runtime.episode_continuity import ledger


def _rows(data, key):
    return [row for row in data.get(key) or () if isinstance(row, dict)]


def _seconds(value):
    return value if type(value) in (float, int) and 0 < value < float("inf") else 0


def _duration(rows, field):
    spans = [_seconds(row.get(field)) for row in rows]
    return sum(spans) if all(spans) else 0


def coordinate(node, value, goal, sources, records, names):
    """Use only direct, versioned graph inputs. Never choose between multiple scripts."""
    product = node["output"]
    target = _seconds(goal.get("productionSeconds"))
    by_product = {}
    for source in sources:
        by_product.setdefault(source["output"], []).append(source)

    def upstream(key):
        choices = by_product.get(key, [])
        if len(choices) != 1:
            return None, {}
        src = choices[0]
        result = records.get(src["id"], {})
        if (result.get("status") != "ready" or result.get("staleInputs") or src.get("freeCreation")
                or not isinstance(result.get("value"), dict)):
            return None, {}
        return src, result["value"]

    issues = []

    def add(code, reason, action, *, to=node, reviewer=None, shot=None, scene=None, decision=False):
        role = to.get("role")
        if role not in names or len(issues) >= 12:
            return
        issues.append(dict(code=code, nodeId=to["id"], role=role, name=names[role],
                           reviewer=names[reviewer or node["role"]], reason=reason[:160], action=action,
                           needsDecision=decision, **({"shotId": str(shot)[:80]} if shot else {}),
                           **({"sceneId": str(scene)[:80]} if scene else {})))

    scenes = _rows(value, "scenes")
    if product in ("script.final", "script.draft") and scenes and target:
        size = script_size(scenes)
        if size["estimatedSec"] > target:
            main = max(size["scenes"], key=lambda r: r["seconds"])
            speech = size["dialogueSec"] > target
            add("speech" if speech else "length",
                f"全稿估时 {size['estimatedSec']:g} 秒，目标 {target:g} 秒，最长为第 {main['scene']} 场",
                "先核对必留原句与片长，保留结尾。" if speech else "优先精简该场重复动作，保留对白和转折。",
                scene=scenes[main["scene"]-1].get("id"))
    elif product == "episode.plan":
        planned = _duration(scenes, "sceneSeconds")
        count = goal.get("productionShotTarget")
        if count and value.get("totalShotBudget") and value["totalShotBudget"] != count:
            add("quota", f"拍摄方案 {value['totalShotBudget']} 镜，目标 {count} 镜",
                "核对各场配额，修改总镜数前请用户决定。", decision=True)
        if planned and target and abs(planned-target) > .5:
            add("runtime", f"分场合计 {planned:g} 秒，目标 {target:g} 秒",
                "在目标时长内重新分配各场节奏，保留转折和反应时间。", decision=True)
    elif product == "shot.list":
        shots = _rows(value, "shots")
        script, text = upstream("script.final")
        _, plan = upstream("episode.plan")
        groups = {}
        for shot in shots:
            groups.setdefault(shot.get("sceneId"), []).append(shot)
        for quota in _rows(plan, "scenes"):
            scene = quota.get("sceneId")
            group = groups.get(scene, [])
            seconds = _duration(group, "durationSec")
            limit, count = _seconds(quota.get("sceneSeconds")), quota.get("shotBudget")
            if scene and count and count != len(group):
                add("quota", f"拍摄方案 {count} 镜，分镜表 {len(group)} 镜",
                    "先核对该场拆镜，调整配额须交回拍摄方案。", scene=scene, decision=True)
            if scene and seconds and limit and abs(seconds-limit) > .5:
                add("runtime", f"分镜合计 {seconds:g} 秒，场级配额 {limit:g} 秒",
                    "核对分镜节奏，不改动上游配额。", scene=scene, decision=True)
        for scene in _rows(text, "scenes"):
            key = scene.get("id") or scene.get("sceneId")
            allocated = _duration(groups.get(key, []), "durationSec")
            speech = script_size([scene])["dialogueSec"]
            if key and allocated and speech > allocated:
                add("speech", f"本场对白估计 {speech:g} 秒，分镜合计 {allocated:g} 秒",
                    "核对必留原句，优先让对白跨反应镜延续。", to=script, scene=key)
        if all(row.get("shotId") and _seconds(row.get("durationSec")) for row in shots):
            for row in ledger(shots):
                if row["issues"]:
                    issue = row["issues"][0]
                    add("continuity", issue["reason"], "核对上一条状态和本镜起势，若有跳时请标明。",
                        reviewer="continuity_supervisor", shot=row["id"], decision=issue["level"] == "block")
        for shot in shots:
            advice = assess_shot(shot)
            kind = advice["kind"]
            if kind in ("stage", "simplify", "speech"):
                add(kind, {"stage": "受限空间或交手动作", "simplify": "单镜动作密集", "speech": "单镜对白偏长"}[kind],
                    advice["advice"], reviewer="dialogue_editor" if kind == "speech" else "camera_operator",
                    shot=shot.get("shotId"))
    elif product == "shot.voice" and target:
        end = max((_seconds(row.get("end")) for row in _rows(value, "lineRanges")), default=0)
        if end > target:
            add("audio", f"末句结束于 {end:g} 秒，目标 {target:g} 秒", "核对停顿和语速，不裁掉尾音或改写原句。")
    elif product == "shot.video" and value.get("shotId") and not value.get("shotIds"):
        _, listing = upstream("shot.list")
        matched = [s for s in _rows(listing, "shots") if s.get("shotId") == value["shotId"]]
        seconds = _seconds(value.get("seconds"))
        planned = _duration(matched, "durationSec")
        if len(matched) == 1 and planned and seconds and abs(seconds-planned) > .5:
            add("duration", f"视频记录 {seconds:g} 秒，分镜 {planned:g} 秒",
                "核对生成时长与裁剪位置，保留动作收势。", shot=value["shotId"])
    return issues


def for_director(trace, current, nodes):
    """Expose only descriptive fields and existing producer IDs to the agent."""
    allowed = {current}
    allowed.update(row.get("nodeId") for row in _rows(trace, "inputs")
                   if row.get("status") == "ready" and isinstance(row.get("nodeId"), str))
    result = []
    for row in _rows(trace, "coordination"):
        target = row.get("nodeId")
        if (not isinstance(target, str) or target not in allowed or target not in nodes
                or not isinstance(row.get("reason"), str) or not isinstance(row.get("name"), str)):
            continue
        result.append({key: row[key][:160] for key in ("name", "reviewer", "code", "reason",
                                                       "action", "shotId", "sceneId") if isinstance(row.get(key), str)}
                      | {"nodeId": target, "needsDecision": row.get("needsDecision") is True})
    return sorted(result, key=lambda item: not item["needsDecision"])[:3]
