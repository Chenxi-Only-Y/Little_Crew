"""Second opinions on immutable visual samples. Never replaces a gate verdict."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import time

from little_crew.runtime import media_history, series_bible
from little_crew.runtime.node_workflow_media import media_path
from little_crew.runtime.node_workflow_vision import audit_images, preserved


def evidence(samples: list[tuple[str, Path]], prompt: str) -> dict:
    images = []
    for label, path in samples:
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        images.append({"label": label, "file": path.name, "sha256": digest})
    return {"images": images, "brief": prompt}


def _report(value):
    reports = [value.get(field) or {} for field in ("visualReview", "consistencyReview")]
    return next((r for r in reports if r.get("inputs")), {})


def _score(report):
    if report.get("error"):
        return None
    if "preservation" in report:
        lock = report["preservation"]
        if not preserved(lock):
            return None
    rows = report.get("findings")
    if not isinstance(rows, list) or report.get("samplingIssues"):
        return None
    verdict = report.get("verdict")
    if verdict == "pass" and not rows:
        return (0, 0)
    if verdict in ("revise", "reject") and rows:
        # A new major defect outweighs any number of cosmetic improvements.
        solid = [r for r in rows if r.get("severity") != "uncertain"]
        if not solid and verdict != "reject":
            return None
        major = sum(r.get("severity") != "minor" for r in solid)
        return (1 if verdict == "revise" else 2, major, len(solid), len(rows))
    return None


def _basis(report):
    inputs = report.get("inputs") or {}
    images = inputs.get("images")
    if not images or not inputs.get("brief") or not report.get("model"):
        return None
    return (report["model"], inputs["brief"], images[0]["label"],
            [(item["label"], item["sha256"]) for item in images[1:] if item["label"] != "返工原图"])


def frame_candidate(value, other=None):
    """Compare only reviewed frames with a matching brief, model, inputs and scoring policy."""
    from little_crew.runtime.frame_acceptance import assess
    from little_crew.runtime.frame_scoring import PRODUCTION_VERSION

    report = value.get("visualReview") or {}
    contract = report.get("contract") or {}
    if (contract.get("scoring") or {}).get("version") != PRODUCTION_VERSION:
        return None
    basis = _basis(report)
    if not basis:
        return None
    signature = json.dumps([basis, contract["hash"]], ensure_ascii=False, sort_keys=True)
    candidate = dict(basis=hashlib.sha256(signature.encode()).hexdigest(), score=None)
    if other or report.get("secondOpinion"):
        return candidate
    if "consistencyReview" in value:
        continuity = value.get("consistencyReview") or {}
        if (continuity.get("verdict") != "pass" or continuity.get("findings") != []
                or continuity.get("error") or continuity.get("samplingIssues")):
            return candidate
    outcome = assess(report, contract)
    if outcome["usable"] and outcome["rating"]["passed"]:
        candidate["score"] = outcome["rating"]["score"]
    return candidate


def retained(cache, media, board, node, result, parent, *, exclude):
    """Only auto-retain a strictly better, verified ancestor of this particular repair."""
    report = _report(result["value"])
    basis = _basis(report)
    if not basis or node["output"] == "shot.video":
        return None
    current = frame_candidate(result["value"])
    def rank_of(candidate, report):
        if not current:
            return _score(report)
        if not candidate or candidate["basis"] != current["basis"] or candidate["score"] is None:
            return None
        return (0, 100 - candidate["score"])

    score = rank_of(current, report)
    if score == (0, 0):
        return None
    best = None
    for _ in range(media_history.MAX_REPAIRS):
        if not parent:
            break
        try:
            row = media_history.read(cache, media, board, node, parent)
        except ValueError:
            break
        prior = _report(row["value"])
        if _basis(prior) != basis:
            break
        prior_candidate = frame_candidate(row["value"])
        if bool(current) != bool(prior_candidate) or (current and current["basis"] != prior_candidate["basis"]):
            break
        rank = rank_of(prior_candidate, prior)
        second = _saved(_path(cache, board, node, parent))
        uncontested = second is None or second.get("state") == "same"
        if uncontested and rank is not None and (score is None or rank < score) and not exclude(parent):
            best = {"mediaRevision": parent, "value": row["value"], "evidence": row.get("evidence"),
                    "runId": row["runId"], "repairAttempt": row["attempt"]}
            score = rank
        parent = row.get("repairFrom")
    return best


def _choices():
    from little_crew.agent.llm import resolve_api_key
    from little_crew.models.registry import build_default_registry
    from little_crew.runtime.canvas_models import vision_models_for_role

    return {m.model_id: (m.display_name, m.backends[0].request_model or m.model_id, bool(resolve_api_key(m)))
            for m in vision_models_for_role(build_default_registry(), "review_board")}


def _alternatives(choices, original):
    primary = choices.get(original)
    if not primary:
        return []
    return [{"id": key, "title": title} for key, (title, model, configured) in choices.items()
            if configured and key != original and model.casefold() != primary[1].casefold()]


def _path(cache, board, node, revision):
    return media_history.version_folder(cache, board, node) / "reviews" / (revision + ".json")


def _saved(path):
    try:
        data = json.loads(path.read_text(encoding="utf8"))
        if isinstance(data, dict) and data.get("state") in ("same", "different", "unverified"):
            return data
        if (isinstance(data, dict) and data.get("state") == "pending"
                and isinstance(data.get("started"), (int, float)) and time.time() - data["started"] < 900):
            return data
    except FileNotFoundError:
        return None
    except (ValueError, OSError):
        pass
    # An interrupted write may already have incurred a charge. Keep history readable and never resubmit.
    return {"state": "unverified", "model": "", "error": "复核记录不完整或等待超时，请核实供应商任务。"}


def with_opinion(cache, board, node, record):
    """Enrich a read projection only. Media revisions hash the unmodified producer value."""
    import re
    revision = record.get("mediaRevision")
    value = record.get("value")
    report = value.get("visualReview") if isinstance(value, dict) else None
    if (not board or not isinstance(report, dict) or not report.get("contract")
            or not isinstance(revision, str) or not re.fullmatch("[a-f0-9]{64}", revision)):
        return record
    other = _saved(_path(cache, board, node, revision))
    if not other or other.get("revision") != revision:
        return record
    from little_crew.runtime.frame_acceptance import priority
    view = dict(report, secondOpinion=other, priority=priority(report, report["contract"], other))
    return dict(record, value=dict(value, visualReview=view))


def decorate(cache, board, node, page):
    choices = None
    for row in page["versions"]:
        report = _report(row["value"])
        if not _basis(report):
            continue
        saved = _saved(_path(cache, board, node, row["id"]))
        if row.get("type") == "shot.image" and (candidate := frame_candidate(row["value"], saved)):
            row["frameCandidate"] = candidate
        if saved:
            row["secondOpinion"] = saved
        else:
            if choices is None:
                choices = _choices()
            options = _alternatives(choices, report["model"])
            if report.get("contract"):
                from little_crew.runtime.frame_acceptance import SECOND, assess
                if not assess(report, report["contract"])["needsSecond"]:
                    continue
                if report["model"] == "deepseek-flash":
                    options = [m for m in options if m["id"] == SECOND]
            row["reviewers"] = options
    return page


def recheck(cache, media, board, node, body):
    from little_crew.agent.llm import LlmClient, LLMError

    revision, model = body.get("revision"), body.get("reviewer")
    if body.get("confirmModelUse") is not True or body.get("confirmSecondOpinion") is not True:
        raise ValueError("请确认仅对这个版本调用第二个视觉模型。")
    row = media_history.read(cache, media, board, node, revision)
    first = _report(row["value"])
    if node["output"] == "shot.video" or not _basis(first):
        raise ValueError("此版本没有可复用的图片抽检证据。")
    path = _path(cache, board, node, revision)
    if previous := _saved(path):
        if previous.get("model") != model:
            raise ValueError("这个版本已有第二意见，请刷新版本。")
        return previous
    if not any(x["id"] == model for x in _alternatives(_choices(), first["model"])):
        raise ValueError("请选用另一款已配置且有审片权限的视觉模型。")
    contract = first.get("contract")
    if contract:
        from little_crew.runtime.frame_acceptance import SECOND, assess
        if not assess(first, contract)["needsSecond"] or (first["model"] == "deepseek-flash" and model != SECOND):
            raise ValueError("仅对严重或存疑首帧调用独立复核，请检查复核模型。")
    inputs = first["inputs"]
    samples = [(img["label"], media_path(media, img["file"])) for img in inputs["images"]]
    if (not any(path == media_path(media, row["value"]["image"]) for _, path in samples)
            or evidence(samples, inputs["brief"]) != inputs):
        raise ValueError("原抽检素材发生变化，不能复用。")
    client = LlmClient(model, max_retries=0)
    try:
        client.require_license(vision=True)
    except LLMError as exc:
        raise ValueError("第二模型授权未通过，未提交复核。") from exc
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = {"revision": revision, "model": model, "started": time.time(), "state": "pending"}
    try:
        with path.open("x", encoding="utf8") as stream:
            json.dump(stamp, stream)
    except FileExistsError as exc:
        raise ValueError("该版本已提交复核，请刷新查看。") from exc
    try:
        result = audit_images(client, samples, inputs["brief"], what="独立视觉复核", allow_recovery=False, contract=contract,
                              reframe=(first.get("preservation") or {}).get("reframe") is True)
        if evidence(samples, inputs["brief"]) != inputs:
            raise ValueError("复核过程中素材发生变化。")
        if contract and "localGeometry" in first:
            from little_crew.runtime.frame_landmarks import conflict
            result = {**result, "localGeometry": first["localGeometry"]}
            if issue := conflict(result, contract["direction"].get("layout") or {}):
                result["error"] = issue
                if result["verdict"] == "pass":
                    result.update(reportedVerdict="pass", verdict="unverified")
        if contract and "pixelGeometry" in first:
            from little_crew.runtime.frame_lines import conflict as line_conflict
            pixels = first["pixelGeometry"]
            result = dict(result, pixelGeometry=pixels)
            if issue := line_conflict(pixels, contract["direction"].get("layout") or {},
                                      result.get("geometry") or {}, inputs["images"][0]["sha256"]):
                result["error"] = issue
                if result["verdict"] == "pass":
                    result.update(reportedVerdict="pass", verdict="unverified")
        a, b = _score(first), _score(result)
        state = ("unverified" if a is None or b is None else
                 "different" if first["verdict"] != result["verdict"] else "same")
    except (ValueError, OSError, LLMError):
        result = {"verdict": "unverified", "findings": [], "error": "复核未取得有效结论，请核实供应商记录。"}
        state = "unverified"
    record = {**stamp, **result, "state": state, "seconds": round(time.time() - stamp["started"], 3)}
    if contract:
        record["assessment"] = assess(first, contract, record)
        if state != "unverified":
            record["state"] = "same" if record["assessment"].get("agreement") == "confirmed" else "different"
    series_bible._atomic_write(path, json.dumps(record, ensure_ascii=False))
    return record
