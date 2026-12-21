"""One evidence-based, non-executable recommendation per professional handoff."""
from __future__ import annotations

from collections import Counter
from math import isfinite

from little_crew.agent.production_fit import PROSE_RATE, assess_shot, script_size


def _choice(kind, basis, action):
    return {"kind": kind, "basis": basis, "action": action}


def _rows(rows):
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, (list, tuple)) else []


def _seconds(value):
    return value if type(value) in (int, float) and isfinite(value) and value > 0 else 0


def _scene(row):
    return row.get("sceneId") or row.get("scene_id") or row.get("id")


def _coverage(product, data, script):
    scenes = _rows(script.get("scenes"))
    if not scenes:
        return
    if product == "character.sheet":
        cast = {name for row in scenes for name in row.get("characters") or () if isinstance(name, str) and name}
        names = {row.get("name") for row in _rows(data.get("sheets"))}
        if missing := cast - names:
            return _choice("verify", f"终稿有 {len(missing)} 个角色名未匹配设定", "先核对别名和已有定妆，再决定是否补角色。")
        return
    keys = [_scene(row) for row in scenes]
    if not all(keys) or len(set(keys)) != len(keys):
        return _choice("verify", "终稿场次编号缺失或重复", "先核对场次编号，避免把不同场次的设定合并。")
    listing = product == "shot.list"
    rows = _rows(data.get("shots" if listing else "scenes"))
    counts = Counter(_scene(r) for r in rows)
    for i, key in enumerate(keys, 1):
        if not counts[key]:
            return _choice("verify", f"第 {i} 场在产物中没有对应记录", "先核对是否合场或共用设定，保留其余场次。")
        if not listing and counts[key] > 1:
            return _choice("verify", f"第 {i} 场有 {counts[key]} 份记录", "明确本场使用哪一版，避免下游按顺序取错。")
    if set(counts) - set(keys):
        return _choice("verify", "有记录未匹配当前终稿场次", "对照本版终稿核对场次编号。")
    if listing:
        for i, scene in enumerate(scenes, 1):
            spans = [_seconds(r.get("durationSec")) for r in rows if _scene(r) == keys[i-1]]
            duration = sum(spans) if all(spans) else 0
            speech = script_size([scene])["dialogueSec"]
            if duration and speech > duration:
                return _choice("coordinate", f"第 {i} 场对白估计 {speech:g} 秒，分镜共 {duration:g} 秒",
                               "先让对白跨反应镜延续，仍不足时与编剧核对必留原句。")


def _script(data, target):
    scenes = _rows(data.get("scenes"))
    if not scenes or not target:
        return
    size = script_size(scenes)
    if size["dialogueSec"] > target:
        return _choice("coordinate", f"仅对白估计超时 {size['dialogueSec']-target:g} 秒",
                       "先确认必留台词或调整片长，只删动作无法解决。")
    over = size["words"] - PROSE_RATE * target
    if over > 0:
        main = max(size["scenes"], key=lambda row: row["action"])
        if main["action"]:
            return _choice("adjust", f"全稿比建议篇幅多 {over} 字",
                           f"从第 {main['scene']} 场约 {main['action']} 字的动作叙述开始去重，保留原句与结尾。")


def recommend(node, value, goal, sources, records, trace):
    """Use only actual direct inputs. Never fetch other episodes or turn advice into approval."""
    product = node["output"]
    data = value if isinstance(value, dict) else {}
    target = _seconds(goal.get("productionSeconds"))
    if trace["mode"] in ("revision", "upload"):
        return
    if trace["decision"] == "verify_review":
        return _choice("verify", "核验记录不完整", "先补核验依据，暂不据此判定通过或重做。")
    if trace["decision"] == "needs_revision" and product != "script.planning":
        action = {"review.precompose": "按合成前检查报告定位异常片段，复核前保留原结论。",
                  "review.verdict": "按审片记录回看对应时间段，另行复审。",
                  "compliance.report": "核对授权凭证与使用范围，交由合规岗位复核。"}
        return _choice("verify", "已有修改或退回意见", action.get(product, "查看原报告并定位问题项，复核前保留原结论。"))
    if product in ("script.draft", "script.final"):
        return _script(data, target)
    if product == "script.planning":
        if issues := _rows(data.get("issues")):
            blockers = sum(row.get("severity") == "BLOCKER" for row in issues)
            return _choice("verify", f"{len(issues)} 条意见，其中 {blockers} 条阻断",
                           "先处理阻断项，核对原句和结尾。" if blockers else "按场次合并重复意见，保留作者指定的情节。")
        return
    upstream = [records[s["id"]]["value"] for s in sources if s.get("output") == "script.final"
                and records.get(s["id"], {}).get("status") == "ready"
                and isinstance(records[s["id"]].get("value"), dict)]
    if product in ("episode.plan", "scene.library", "art.bible", "lighting.plan", "character.sheet", "shot.list"):
        if len(upstream) == 1 and (gap := _coverage(product, data, upstream[0])):
            return gap
    if product == "episode.plan":
        count = data.get("totalShotBudget")
        requested = goal.get("productionShotTarget")
        if requested and count and count != requested:
            return _choice("coordinate", f"拍摄方案 {count} 镜，目标 {requested} 镜", "先核对固定镜数和各场配额，避免下游擅改。")
        spans = [_seconds(row.get("sceneSeconds")) for row in _rows(data.get("scenes"))]
        if spans and all(spans) and target and abs(sum(spans)-target) > .5:
            return _choice("coordinate", f"各场计划合计 {sum(spans):g} 秒，目标 {target:g} 秒",
                           "先核对各场配额与对白余量，再交给分镜师。")
    if product == "production.schedule" and (risks := _rows(data.get("riskShots"))):
        first = risks[0]
        basis = f"排期标出 {len(risks)} 个风险镜头"
        if first.get("shotId") and first.get("why") and not (node.get("params") or {}).get("model"):
            return _choice("verify", basis + f" · {str(first['shotId'])[:60]}", str(first["why"])[:140])
        return _choice("verify", basis, "优先核对风险镜的参考素材和动作难度，再安排批量制作。")
    if product == "shot.list":
        fixed = node.get("fixedShotCounts")
        if fixed and goal.get("productionShotTarget") and sum(fixed.values()) != goal["productionShotTarget"]:
            return _choice("coordinate", f"固定画布 {sum(fixed.values())} 镜，目标 {goal['productionShotTarget']} 镜",
                           "保留固定镜数，如需增删先确认画布变更。")
        for i, row in enumerate(_rows(data.get("shots")), 1):
            decision = assess_shot(row)
            if decision["kind"] in ("stage", "simplify", "speech"):
                return _choice("adjust", f"第 {i} 镜 · {row.get('durationSec') or 0:g} 秒", decision["advice"])
    if product == "previs.layouts":
        for i, row in enumerate(_rows(value), 1):
            layout = row.get("layout") or row
            if len(_rows(layout.get("subjects"))) > 1:
                return _choice("verify", f"第 {i} 个机位有多个主体", "按白模检查视线和前后遮挡，确认动作路径留有空间。")
    if product == "shot.image" and (shot := data.get("shot")):
        if assess_shot(shot)["kind"] == "stage":
            return _choice("verify", "分镜有交手或受限空间内的接触", "核对首帧支点与运动空间，别把动作结果提前到起势。")
    if product == "shot.video":
        for details in _rows(data.get("generationDetails")):
            plan = (details.get("compilation") or {}).get("modelPlan") or {}
            for row in _rows(plan.get("choices")):
                if row.get("kind") in ("preserve", "reference"):
                    return _choice("preserve", "本镜沿用既定构图或动作参考", "回看起势、交会和收势，先核对动作衔接。")
        if len(data.get("shotIds") or ()) == 2 and (cut := _seconds(data.get("plannedCutSec"))):
            return _choice("verify", f"两镜合拍，计划切点 {cut:g} 秒", "核对实际切点与对白落点，再拆回时间线。")
    if product in ("character.anchor_set", "scene.image", "prop.image"):
        if trace["mode"] == "reuse" or (data.get("seriesContinuity") or {}).get("mode") == "reused":
            action = {"character.anchor_set": "沿用人物身份，服饰变化单独核对。",
                      "scene.image": "保留空间结构，单独核对时段和天气。",
                      "prop.image": "保留道具造型，单独核对持有人和开合状态。"}[product]
            return _choice("preserve", "已复用已有参考", action)
    if product == "cover.image" and data.get("candidateCount") == 1:
        return _choice("verify", "只有一张候选图", "核对人物遮挡和标题留白，当前没有其他候选可比较。")
    if product == "continuity.report":
        pairs = _rows(data.get("pairs"))
        if count := sum(pair.get("status") == "revise" for pair in pairs):
            return _choice("verify", f"{count} 处相邻镜头需核对", "先比对前镜末态与后镜起势，只定位发生变化的边界。")
        if count := sum(not pair.get("visualChecked") for pair in pairs):
            return _choice("verify", f"{count} 处边界缺画面核验", "分镜记录不能证明实际画面连续，需核对相邻画面。")
    if product == "post.plan" and data.get("audioStrategy") == "native":
        return _choice("preserve", "后期计划保留原声", "先确认源片有可用对白，避免再叠一遍配音。")
    if product == "shot.voice" and (spans := _rows(data.get("lineRanges"))):
        end = max(_seconds(row.get("end")) for row in spans)
        if target and end > target:
            return _choice("adjust", f"末句超出片长 {end-target:g} 秒", "先缩短句间停顿，仍超长再核对台词，保留尾音。")
    if product in ("shot.music", "episode.master") and target and (duration := _seconds(data.get("seconds"))):
        if abs(duration-target) > .5:
            action = ("按对白间隙安排音乐进出和尾奏。" if product == "shot.music" else
                      "核对合镜切点和音轨尾部，避免为凑片长截断对白。")
            return _choice("adjust", f"记录时长 {duration:g} 秒，目标 {target:g} 秒", action)
    if product in ("review.precompose", "review.verdict", "compliance.report") and data.get("mediaIssues"):
        return _choice("verify", "报告有媒体异常", "先核对报告标出的时间段和原片，再由原审核岗位复核。")
