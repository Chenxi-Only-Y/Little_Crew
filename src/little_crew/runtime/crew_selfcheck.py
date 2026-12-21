"""Read-only checks at the professional node boundary. No model or dispatch access."""
from math import isfinite

from little_crew.agent.production_fit import script_size
from little_crew.runtime.crew_handoff import review_incomplete


def _out(detail, status="checked"):
    return {"status": status, "detail": detail}


def _number(n):
    return type(n) in (int, float) and isfinite(n)


def _unique(rows, key):
    ids = [str(r.get(key) or "").strip() for r in rows]
    return all(ids) and len(ids) == len(set(ids))


def _check(node, value, inputs):
    product = node["output"]
    data = value if isinstance(value, dict) else {}
    scenes = data.get("scenes") or []
    if product in ("script.draft", "script.final"):
        if not scenes:
            return _out("剧本缺少场次", "blocked")
        if any(r.get("id") for r in scenes) and not _unique(scenes, "id"):
            return _out("剧本场次编号重复或缺失", "blocked")
        size = script_size(scenes)
        limit = node.get("productionSeconds")
        if limit and size["estimatedSec"] > limit:
            return _out(f"估时超过目标约 {size['estimatedSec'] - limit:.1f} 秒，保留全文待核对", "attention")
        return _out(f"已核对 {len(scenes)} 场的正文与对白长度")
    if product == "shot.list":
        shots = data.get("shots") or []
        if not shots or not _unique(shots, "shotId"):
            return _out("镜头表为空或镜头编号缺失、重复", "blocked")
        if any(not _number(s.get("durationSec")) or s["durationSec"] <= 0 for s in shots):
            return _out("镜头时长必须是正数", "blocked")
        for index, shot in enumerate(shots, 1):
            if (shot.get("direction") or {}).get("sourceOverflow"):
                return _out(f"第 {index} 镜内容超出 280 字，请精简或拆镜后再制作", "blocked")
        target = node.get("productionShotTarget")
        if target and target != len(shots):
            return _out(f"目标 {target} 镜，实际 {len(shots)} 镜", "attention")
        return _out(f"{len(shots)} 个镜头编号唯一，时长有效")
    if product == "episode.plan":
        if not scenes or not _unique(scenes, "sceneId"):
            return _out("拍摄方案场次编号为空或重复", "blocked")
        if any(type(r.get("shotBudget")) is not int or r["shotBudget"] < 1 for r in scenes):
            return _out("场次镜数无效", "blocked")
        count = sum(r["shotBudget"] for r in scenes)
        if data.get("totalShotBudget", count) != count:
            return _out("分场镜数与计划总数不一致", "blocked")
        action = sum(r.get("staging") == "action" for r in scenes)
        acting = sum(r.get("staging") == "performance" for r in scenes)
        return _out(f"分场合计 {count} 镜" + (f" · 动作 {action} 场 · 表演 {acting} 场" if action or acting else ""))
    if product in ("production.schedule", "post.plan"):
        listing = inputs.get("shot.list")
        if not listing:
            return
        ids = {s.get("shotId") for s in listing["shots"]}
        if product == "production.schedule":
            if data.get("shots") != len(ids) or any(r.get("shotId") not in ids for r in data.get("riskShots", [])):
                return _out("排期数量或风险镜头编号与镜头表不符", "blocked")
            return _out("排期数量与风险镜头编号已对照镜头表")
        if data.get("shotCount") != len(ids):
            return _out("后期方案镜数与镜头表不符", "blocked")
        gain = (data.get("bgm") or {}).get("gainDb")
        if data.get("audioStrategy") == "tts+bgm" and _number(gain):
            return _out(f"已核对 {len(ids)} 镜 · 配乐增益 {gain:g} dB")
        return _out(f"后期方案与镜头表均为 {len(ids)} 镜")
    if product == "shot.voice":
        spans = data.get("lineRanges") or []
        if not spans:
            return _out("缺少逐句时间，无法核对对白衔接", "attention")
        end = 0
        for i, span in enumerate(spans, 1):
            a, b = span.get("start"), span.get("end")
            if not (_number(a) and _number(b) and end <= a < b):
                return _out(f"第 {i} 句时间重叠或无效", "blocked")
            end = b
        if data.get("lineCount", len(spans)) != len(spans):
            return _out("对白句数与时间段数量不符", "blocked")
        return _out(f"{len(spans)} 句时间有序，无重叠")
    if product in ("review.verdict", "review.precompose", "compliance.report"):
        if review_incomplete(product, value):
            return _out("审查证据不完整，不能据此放行", "attention")
        return _out("已核对审查记录字段，结论以原报告为准")
    if product == "continuity.report":
        pairs = data.get("pairs") or []
        checked = sum(bool(r.get("visualChecked")) for r in pairs)
        return _out(f"视觉对照覆盖 {checked}/{len(pairs)} 组", "checked" if checked and checked == len(pairs) else "attention")
    if product == "cover.image" and data.get("selectedCandidate"):
        return _out(f"选用{data['selectedCandidate']} · {data.get('reason', '')}")
    if product in ("shot.image", "shot.video"):
        expected = (node.get("shotIdentity") or {}).get("id")
        actual = data.get("shotId") or (data.get("shot") or {}).get("shotId")
        if expected and actual and actual != expected:
            return _out("产物镜头编号与当前指定镜头不一致", "blocked")
        if product == "shot.video" and node.get("pairedShot"):
            ids = data.get("shotIds")
            cut, length = data.get("plannedCutSec"), data.get("seconds")
            if ids != [expected, node["pairedShot"]["id"]] or not (_number(cut) and _number(length) and 0 < cut < length):
                return _out("合镜顺序或计划切点与本次任务不符", "blocked")
            return _out(f"已核对两镜顺序 · 计划切点 {cut:g} 秒")
        if expected and actual:
            return _out("产物编号与指定镜头一致")
    if product in ("art.bible", "scene.library", "lighting.plan") and scenes:
        ids = {r.get("sceneId") or r.get("id") or r.get("scene_id") for r in scenes}
        if not all(ids) or len(ids) != len(scenes):
            return _out("存在未标场次或重复场次，请核对复用范围", "attention")
        return _out(f"{len(ids)} 个场次编号无重复")
    if product == "character.sheet" and data.get("sheets"):
        if not _unique(data["sheets"], "name"):
            return _out("存在同名或未命名角色，请核对身份", "attention")
        return _out("角色名无重复")
    if product == "previs.layouts" and isinstance(value, dict):
        value = value.get("layouts", [])
    if product == "previs.layouts" and isinstance(value, list) and value:
        if not _unique(value, "shotId"):
            return _out("机位布局镜头编号缺失或重复", "attention")
        return _out(f"{len(value)} 份机位布局镜号唯一")
    if product == "script.planning" and isinstance(data.get("issues"), list):
        missing = sum(not r.get("suggestion") for r in data["issues"])
        return _out(f"{missing} 条意见缺少修改建议", "attention") if missing else _out("未发现缺少建议的审读条目")
    field = {"scene.image": "image", "character.anchor_set": "image", "prop.image": "image",
             "shot.image": "image", "cover.image": "image", "shot.music": "audio",
             "shot.video": "video", "episode.master": "video"}.get(product)
    if field:
        if not data.get(field):
            return _out("未找到媒体引用，请核对产物", "attention")
        if field != "image" and _number(data.get("seconds")) and data["seconds"] > 0:
            return _out(f"已记录媒体地址与时长 {data['seconds']:g} 秒")
        if field == "image":
            return _out("已记录图像地址，画面质量另行审查")
        return _out("已记录媒体地址，时长待核对", "attention")
    if product in ("art.bible", "scene.library", "lighting.plan", "character.sheet", "previs.layouts", "script.planning"):
        return _out("未找到可核对的明细，请核对制作范围", "attention")


def inspect(node, value, inputs):
    if (not node.get("role") or node.get("freeCreation") or node.get("adoptReference")
            or node.get("textRevision") or node.get("mediaRevision")
            or node.get("referenceAudio") and node["output"] in ("shot.music", "shot.voice")):
        return
    try:
        return _check(node, value, inputs)
    except (KeyError, TypeError, AttributeError, OverflowError, ValueError):
        return _out("产物字段不足，无法完整核对", "attention")
