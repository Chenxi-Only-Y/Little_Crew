"""Project-local feedback on generated versions. No prompts, files or credentials in the index."""
from __future__ import annotations

from collections import Counter, defaultdict
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
from statistics import median
from threading import Lock

from little_crew.runtime import media_history, series_bible

_LOCK = Lock()
RATINGS = ("good", "fair", "poor")
ISSUES = ("identity", "costume", "scene", "prop", "action", "stability", "story", "continuity", "other")
MIN_RATINGS = 3


def selected_finding(source: dict, selection: dict) -> dict:
    if (not isinstance(selection, dict) or set(selection) != {"report", "index"}
            or selection["report"] not in ("visualReview", "consistencyReview")
            or (type(selection["index"]) is not int and selection["index"] != "all")):
        raise ValueError("返工问题定位无效")
    report = source["value"].get(selection["report"]) or {}
    if not isinstance(report, dict):
        raise ValueError("抽检记录无效，请重新核对。")
    rows = report.get("findings") or []
    index = selection["index"]
    if source.get("type") == "shot.video":
        from little_crew.runtime.video_repair import selection as video_selection
        return video_selection(source, selection)
    if selection["report"] == "visualReview" and report.get("contract"):
        if not isinstance(report["contract"], dict):
            raise ValueError("抽检依据无效，请重新核对。")
        from little_crew.runtime.frame_acceptance import evidence_issue
        if issue := evidence_issue(report, report["contract"]):
            raise ValueError(issue + "，请核对首帧或重新抽检。")
        if report.get("error") or report.get("samplingIssues"):
            raise ValueError("首帧证据不完整，请核对原图。")
        if isinstance(rows, list):
            chosen = rows if index == "all" else rows[index:index+1]
            from little_crew.runtime.frame_observation import check, targets
            if targets(report["contract"]):
                proof = check(report, report["contract"], report.get("secondOpinion"))
                if proof["conflicts"] or (proof["disputed"] and (index == "all" or str(index) in proof["disputed"])):
                    raise ValueError("持物证据有分歧，请核对原图后再决定调整。")
            from little_crew.runtime.frame_release import needs_motion, relation_note
            if any(isinstance(row, dict) and needs_motion(row, report["contract"]) for row in chosen):
                raise ValueError("运动方向或时序需要视频证据，请仅选择首帧可核实的问题。")
            if any(isinstance(row, dict) and relation_note(row, report["contract"]) for row in chosen):
                raise ValueError("空间关系缺少明确证据，请核对原图后再决定调整。")
            from little_crew.runtime.frame_layout import zoom_issue
            layout = (report["contract"].get("direction") or {}).get("layout") or {}
            if issue := zoom_issue(report, layout, chosen):
                raise ValueError(issue + "，请核对后再调景别。")
            if any(r.get("impact") == "U" or r.get("visibility") in ("hidden", "unknown")
                   or r.get("sample") != "待审镜头首帧" for r in chosen):
                raise ValueError("所选意见缺少首帧可见证据。")
    if report.get("verdict") not in ("revise", "reject") or not isinstance(rows, list):
        raise ValueError("原版本没有此项返工意见，请重新核对")
    if index == "all":
        if any(isinstance(r, dict) and r.get("severity") == "uncertain" for r in rows):
            raise ValueError("有待核实的意见，请只选择已有明确证据的项目。")
        if rows and all(isinstance(r, dict) and r.get("severity") == "minor" for r in rows):
            raise ValueError("仅有轻微偏差，请手动选择需要修复的项目。")
        # Never accept prompt text or a list of findings from the client.
        samples = report.get("samples")
        if (not 1 <= len(rows) <= 8 or not report.get("model") or report.get("samplingIssues")
                or not isinstance(samples, list) or not all(isinstance(s, str) and s.strip() for s in samples)
                or any(not isinstance(row, dict) or row.get("sample") not in samples
                       or not isinstance(row.get("problem"), str) or not row["problem"].strip()
                       or not isinstance(row.get("suggestion", ""), str) for row in rows)):
            raise ValueError("抽检证据不完整，请逐项核对。")
        categories = list(dict.fromkeys(row["category"] if row.get("category") in ISSUES else "other" for row in rows))
        return {**selection, "model": report["model"], "count": len(rows),
                "category": categories[0], "categories": categories,
                "sample": rows[0]["sample"], "samples": samples}
    if not 0 <= index < len(rows):
        raise ValueError("原版本没有此项返工意见，请重新核对")
    row = rows[index]
    if isinstance(row, dict) and row.get("severity") == "uncertain":
        raise ValueError("此项缺少可见证据，请先人工核对。")
    if not isinstance(row, dict) or not isinstance(row.get("sample"), str) or not row["sample"]:
        raise ValueError("返工意见缺少样本，请重新核对")
    return {**selection, "category": row.get("category", "other"), "sample": row["sample"],
            "model": report.get("model")}


def manual_finding(source, selection):
    """A user may group a subset. Resolve every index against this immutable version."""
    indices = selection.get("index") if isinstance(selection, dict) else None
    if not isinstance(indices, list):
        return selected_finding(source, selection)
    if (source.get("type") != "shot.image" or selection.get("report") != "visualReview"
            or not 2 <= len(indices) <= 8 or any(type(i) is not int for i in indices)
            or sorted(set(indices)) != indices):
        raise ValueError("请按原图顺序选择不同的首帧问题。")
    selected = [selected_finding(source, dict(selection, index=i)) for i in indices]
    report = source["value"]["visualReview"]
    if (not report.get("model") or report.get("samplingIssues")
            or any(x["sample"] != "待审镜头首帧" for x in selected)
            or not report.get("samples") or report["samples"][0] != "待审镜头首帧"):
        raise ValueError("请只合并同一首帧的有效意见。")
    return dict(selected[0], index=indices, count=len(indices), samples=report["samples"],
                categories=list(dict.fromkeys(x["category"] for x in selected)))


def compare_repair(finding: dict, value: dict) -> dict:
    """Compare evidence only. Never treat a successful render as an approval."""
    if finding.get("motionKind"):
        from little_crew.runtime.video_repair import compare
        return {**finding, "status": compare(finding, value)}
    report = value.get(finding["report"]) or {}
    verdict = report.get("verdict")
    status = "unverified"
    if (not report.get("samplingIssues") and not report.get("error")
            and report.get("model") and report["model"] == finding["model"]
            and finding["sample"] in (report.get("samples") or [])
            and ("samples" not in finding or finding["samples"] == report.get("samples"))):
        if verdict == "pass" and not report.get("findings"):
            status = "sample_pass"
        elif verdict in ("revise", "reject") and report.get("findings"):
            categories = {row.get("category", "other") for row in report["findings"]}
            if categories.intersection(finding.get("categories", [finding["category"]])) - {"other"}:
                status = "same_category"
            else:
                status = "needs_review"
    return {**finding, "status": status}


def _key(*parts) -> str:
    return sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()[:32]


def _directory(cache, series, board, artifact):
    if artifact not in media_history.PRODUCTS or not board:
        raise ValueError("请选择有画布的媒体节点")
    scope = _key("series", series) if series else _key("board", board)
    return cache / "quality" / scope / artifact


def _path(cache, series, board, node, revision):
    return _directory(cache, series, board, node["output"]) / (_key(board, node["id"], revision) + ".json")


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf8"))
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


def _number(n):
    return n if type(n) in (int, float) and isfinite(n) and n >= 0 else None


def director_facts(summary):
    """Disclose counts only, never a prompt, URL, raw feedback or credential."""
    eligible = [s for s in summary["rows"] if s["rated"] or s["checked"]]
    if not eligible:
        return {}
    rows = sorted(eligible, key=lambda s: (not s["recommended"], -s["rated"], -s["checked"]))
    return {"scope": summary["scope"], "artifact": summary["artifact"],
            "note": "仅为同类已生成版本的历史样本。好评与视觉抽检分开。按取材方式说明样本量，不能据此自动切换模型或审批交付。",
            "samples": [{key: s[key] for key in ("mode", "model", "rated", "good", "passed", "checked", "recommended")}
                        for s in rows[:5]]}


def _sample(row, params):
    value = row["value"]
    details = value.get("generationDetails")
    if not details or not isinstance(details, list):
        return {}
    video = row["type"] == "shot.video"
    detail = details[-1] if video else details[0]
    if not isinstance(detail, dict) or not detail.get("model") or not detail.get("stage"):
        return {}
    mode = detail["stage"]
    if video and mode not in ("首帧生视频", "参考图生视频", "文生视频", "参考视频", "图文与视频混合参考"):
        return {}
    if not video:
        mode = "参考图生图" if detail.get("references") else "文生图"
    checks = [value.get(k) or {} for k in ("visualReview", "consistencyReview")]
    report = next((r for r in checks if r.get("verdict") in ("revise", "reject")), None) or next(
        (r for r in checks if r.get("verdict")), {})
    strategy = "unknown" if params is None else "original"
    params = params or {}
    if value.get("creativeVariants"):
        strategy = params.get("promptStrategy", "smart") if params else "unknown"
    elif value.get("referencePrompt", {}).get("mode") == "vision":
        strategy = "vision"
    compiled = detail.get("compilation")
    if not isinstance(compiled, dict) or not all(isinstance(compiled.get(k), str) for k in ("version", "sha256", "profile")):
        compiled = {}
    if compiled.get("creativeApplied") is False:
        strategy = "original"
    return {**({"promptVersion": compiled["version"], "promptHash": compiled["sha256"],
                "promptProfile": compiled["profile"]} if compiled else {}),
            "model": detail["model"], "choice": params.get("videoModel" if video else "imageService"),
            "mode": mode, "strategy": strategy, "variant": value.get("creativeSelection") if strategy == "explore" else None,
            "seconds": _number(row.get("seconds")), "costCny": _number(row.get("costCny")),
            "verdict": report.get("verdict"), "issues": sorted({item["category"] for item in report.get("findings", [])
                                                               if item.get("category") in ISSUES})}


def register(cache, series, board, node, revision, result):
    """One successful generation per version, including multi-stage scenes."""
    if (result.get("cacheHit") or node.get("adoptReference") or node.get("mediaRevision")
            or "series/reused-reference" in result.get("evidence", {}).get("implementations", [])):
        return
    sample = _sample(result, node.get("params", {}))
    if not sample:
        return
    path = _path(cache, series, board, node, revision)
    with _LOCK:
        if not path.exists():
            series_bible._atomic_write(path, json.dumps(sample, ensure_ascii=False))


def feedback(cache, media, series, board, node, revision, rating, issues):
    if (rating not in (*RATINGS, None) or not isinstance(issues, list) or len(issues) > len(ISSUES)
            or any(issue not in ISSUES for issue in issues) or len(set(issues)) != len(issues)
            or (rating in (None, "good") and issues)):
        raise ValueError("请选择有效的评价和问题类别")
    row = media_history.read(cache, media, board, node, revision)
    path = _path(cache, series, board, node, revision)
    with _LOCK:
        sample = _read(path) or _sample(row, None)
        if not sample:
            raise ValueError("此版本没有可核实的模型生成记录")
        sample.update(rating=rating, userIssues=issues)
        series_bible._atomic_write(path, json.dumps(sample, ensure_ascii=False))
    return {"rating": rating, "userIssues": issues}


def rejected(cache, series, board, node, revision):
    return _read(_path(cache, series, board, node, revision)).get("rating") == "poor"


def decorate(cache, series, board, node, page):
    for version in page["versions"]:
        sample = _read(_path(cache, series, board, node, version["id"])) or _sample(version, None)
        if sample:
            version["quality"] = {k: sample.get(k) for k in ("rating", "userIssues", "strategy", "mode")}
    return page


def _median(rows, key):
    values = [v for row in rows if (v := _number(row.get(key))) is not None]
    return round(median(values), 3) if values else None


def summary(cache, series, board, artifact):
    """Group by effective model and actual media input. Unrated and unverified are distinct."""
    directory = _directory(cache, series, board, artifact)
    groups = defaultdict(list)
    for path in directory.glob("*.json"):
        sample = _read(path)
        key = (sample.get("mode"), sample.get("model"), sample.get("choice"))
        if all(isinstance(v, str) and v for v in key[:2]) and (key[2] is None or isinstance(key[2], str)):
            groups[key].append(sample)
    rows = []
    for (mode, model, choice), samples in groups.items():
        rated = [s for s in samples if s.get("rating") in RATINGS]
        good = sum(s["rating"] == "good" for s in rated)
        verified = [s for s in samples if s.get("verdict") in ("pass", "revise", "reject")]
        issues = Counter(i for s in rated for i in s.get("userIssues", []) if i in ISSUES)
        visual = Counter(i for s in verified for i in s.get("issues", []) if i in ISSUES)
        strategies = defaultdict(lambda: {"rated": 0, "good": 0})
        for sample in rated:
            name = sample.get("strategy", "unknown")
            if name == "explore" and sample.get("variant") in (1, 2, 3):
                name += str(sample["variant"])
            strategies[name]["rated"] += 1
            strategies[name]["good"] += int(sample["rating"] == "good")
        rows.append({"mode": mode, "model": model, "choice": choice, "count": len(samples),
                     "rated": len(rated), "good": good, "poor": sum(s["rating"] == "poor" for s in rated),
                     "checked": len(verified), "passed": sum(s["verdict"] == "pass" for s in verified),
                     "unverified": sum(s.get("verdict") == "unverified" for s in samples),
                     "issues": dict(issues), "visualIssues": dict(visual), "strategies": dict(strategies),
                     "medianSeconds": _median(samples, "seconds"), "medianCostCny": _median(samples, "costCny"),
                     "recommended": len(rated) >= MIN_RATINGS and good * 3 >= len(rated) * 2})
    rows.sort(key=lambda r: (r["mode"], not r["recommended"], -r["rated"], r["model"], r["choice"] or ""))
    return {"scope": "series" if series else "board", "artifact": artifact, "rows": rows}
