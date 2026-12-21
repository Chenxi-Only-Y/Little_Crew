"""Strict single-object decoding and non-sensitive diagnostics for structured still reviews."""
import hashlib
import json
import re

from little_crew.agent.llm import LLMError
from little_crew.runtime.frame_acceptance import FAULTS

VERSION = "frame-review/v1"
CODES = {
    "empty": "审片服务没有返回正文", "limit": "审片回复超过输出上限",
    "multiple": "回复含重复字段或多个结论", "json": "审片回复不是完整 JSON 对象",
    "provider": "审片服务调用失败", "input": "无法读取审片素材",
    "schema": "审片字段缺失或格式错误", "reference": "审片引用了无效的图号",
    "contradiction": "审片结论与证据不一致", "geometry": "构图观测不完整",
    "uncertain": "关键证据有待核实", "blocked": "服务商未提供审片内容",
    "preservation": "返修前后缺少一致的对比证据",
}


class InvalidReview(ValueError):
    def __init__(self, code, field=""):
        super().__init__(code)
        self.code, self.field = code, field


def _invalid_constant(_):
    raise InvalidReview("json")


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise InvalidReview("multiple")
        result[key] = value
    return result


def decode(reply, trace):
    if not isinstance(reply, str) or not reply.strip():
        raise InvalidReview("empty")
    trace.update(responseHash=hashlib.sha256(reply.encode("utf8", "replace")).hexdigest(), chars=len(reply))
    if len(reply) > 100_000:
        raise InvalidReview("limit")
    text = reply.strip().lstrip("\ufeff").strip()
    # Tolerate wrappers only around one complete top-level object. Never extract
    # a nested 'pass' from a truncated envelope or choose one of several verdicts.
    start, stop = text.find("{"), text.rfind("}")
    if start < 0 or stop < start or text[:start].strip().lower() not in ("", "```", "```json", "~~~", "~~~json") or text[stop+1:].strip() not in ("", "```", "~~~"):
        raise InvalidReview("json")
    try:
        data = json.loads(text[start:stop+1], object_pairs_hook=_object,
                          parse_constant=_invalid_constant)
    except json.JSONDecodeError as exc:
        raise InvalidReview("multiple" if exc.msg == "Extra data" else "json") from None
    except InvalidReview:
        raise
    except (RecursionError, ValueError):
        raise InvalidReview("json") from None
    if start or stop+1 != len(text):
        trace["unwrapped"] = True
    return data


def schema(layout):
    fields = {
        "gate": "front,lowestVisible,knees（双膝完整时省略 obstruction）",
        "close": "headBox,crown,lowestVisible",
        "shoulder": "shoulder", "overlap": "overlap,structure",
    }.get(layout.get("kind"))
    shape = ('先填 geometry 的 ' + fields + '，再写意见。') if fields else ""
    return (shape + "仅返回一个 JSON 对象。顶层 verdict=pass/revise/reject/unverified，"
            "findings 为数组，最多8条。pass 留空，revise/reject 须列问题。每条含 image（图号整数）、"
            "category、severity、problem、suggestion 和下述验收字段。每条只列一处问题，依据和建议各不超过60字。")


def _enum(x):
    return x.strip().lower() if isinstance(x, str) else ""


def normalize(data, contract, count, trace):
    if not isinstance(data, dict):
        raise InvalidReview("schema", "root")
    verdict = _enum(data.get("verdict"))
    if verdict not in ("pass", "revise", "reject", "unverified"):
        raise InvalidReview("schema", "verdict")
    raw = data.get("findings")
    if not isinstance(raw, list) or len(raw) > 8:
        raise InvalidReview("schema", "findings")
    rows = []
    for i, item in enumerate(raw):
        field = f"findings[{i}]"
        if not isinstance(item, dict):
            raise InvalidReview("schema", field)
        row = dict(item)
        index = row.get("image")
        if isinstance(index, str) and re.fullmatch(r"(?:图\s*)?[1-9][0-9]?", index.strip()):
            index = int(index.strip().removeprefix("图").strip())
        if type(index) is not int or not 1 <= index <= count:
            raise InvalidReview("reference", field+".image")
        row["image"] = index
        # Keep a legacy opinion visible as advice only. No inferred severity
        # or fabricated subject: the error below prevents grading or repair.
        if (verdict == "revise" and set(row) == {"image", "problem", "suggestion"}
                and isinstance(row["problem"], str) and row["problem"].strip()
                and isinstance(row["suggestion"], str)):
            trace.setdefault("field", field+".checkId")
            rows.append(row)
            continue
        for key in ("problem", "subject", "checkId", "visibility", "impact", "severity"):
            if not isinstance(row.get(key), str) or not row[key].strip():
                raise InvalidReview("schema", field+"."+key)
        if not isinstance(row.get("fault", ""), str):
            raise InvalidReview("schema", field+".fault")
        for key in ("checkId", "fault", "visibility", "severity", "category", "lowestVisible"):
            if key in row:
                row[key] = _enum(row[key])
        if row["checkId"] not in contract["checks"]:
            raise InvalidReview("schema", field+".checkId")
        if row.get("fault") not in (*FAULTS, "other"):
            # Keep the other observations but do not grade or repair from an unrecognised code.
            trace.setdefault("field", field+".fault")
            row["fault"] = "other"
        if row["visibility"] not in ("visible", "partial", "hidden", "unknown"):
            raise InvalidReview("schema", field+".visibility")
        row["impact"] = row["impact"].strip().upper()
        if row["severity"] not in ("blocker", "critical", "major", "minor", "uncertain"):
            raise InvalidReview("schema", field+".severity")
        if row["severity"] in ("blocker", "critical"):
            row["impact"] = "S0"
        if not re.fullmatch(r"(S[0-3]|U)(?:[ ：:·-].*)?", row["impact"]):
            raise InvalidReview("schema", field+".impact")
        if row.get("suggestion") is None:
            row["suggestion"] = ""
        if not isinstance(row["suggestion"], str):
            raise InvalidReview("schema", field+".suggestion")
        rows.append(row)
    if verdict == "pass" and rows:
        raise InvalidReview("contradiction", "findings")
    if verdict in ("revise", "reject") and not rows:
        raise InvalidReview("contradiction", "findings")
    out = dict(data, verdict=verdict, findings=rows)
    if isinstance(data.get("geometry"), dict):
        geo = dict(data["geometry"])
        for k in ("front", "lowestVisible", "knees", "obstruction", "bars", "crown", "shoulder", "overlap", "structure", "crop", "space", "people"):
            if k in geo:
                geo[k] = _enum(geo[k])
        if geo.get("knees") == "complete" and geo.get("obstruction") in ("", "none", "不适用"):
            geo.pop("obstruction", None)
        out["geometry"] = geo
    layout = contract["direction"].get("layout") or {}
    geo = out.get("geometry") or {}
    if verdict != "unverified" and layout.get("mode") == "guide":
        required = {"close": ("headBox", "crown", "lowestVisible"),
                    "gate": ("front", "knees", "lowestVisible"),
                    "shoulder": ("shoulder",), "overlap": ("overlap", "structure")}.get(layout.get("kind"), ())
        if layout.get("kind") == "standing" and layout.get("spaceCheck") == "single/v1":
            required = ("space", "people") if layout.get("solo") else ("space",)
        for key in required:
            if not isinstance(geo, dict) or not geo.get(key):
                raise InvalidReview("geometry", "geometry."+key)
    if out != data:
        trace["normalized"] = True
    return out


def failure(exc, trace, recovery, labels):
    cause = exc.__cause__ or exc
    if isinstance(exc, InvalidReview):
        code = exc.code
        if exc.field:
            trace["field"] = exc.field
    elif isinstance(cause, LLMError):
        code = {"output-limit": "limit", "empty-output": "empty", "no-content": "empty",
                "content-blocked": "blocked"}.get(cause.kind, "provider")
        if cause.kind in ("timeout", "network", "http", "cancelled", "output-limit", "empty-output", "no-content"):
            trace["kind"] = cause.kind
        status = cause.detail.get("status")
        if type(status) is int and 400 <= status <= 599:
            trace["httpStatus"] = status
    elif isinstance(cause, OSError) and not isinstance(cause, TimeoutError):
        code = "input"
    else:
        code = "provider" if trace["stage"] == "request" else "schema"
    trace["code"] = code
    return dict(verdict="unverified", findings=[], samples=labels, reviewDiagnostics=trace,
                error=CODES[code]+(" · "+trace["field"] if trace.get("field") else ""),
                **({"visionRecovery": recovery} if recovery else {}))


def finish(report, trace):
    if trace.get("field"):
        trace.update(stage="schema", code="schema")
        if trace["field"].endswith(".fault"):
            return dict(report, reviewDiagnostics=trace, verdict="unverified",
                        reportedVerdict=report.get("reportedVerdict", report["verdict"]),
                        error="部分问题类型无法识别。已保留审片意见，需人工核对，未自动评分或返工。")
        return dict(report, reviewDiagnostics=trace, error=CODES["schema"]+" · "+trace["field"])
    geometry = report.get("geometry") or {}
    if geometry.get("state") == "conflict":
        code = "contradiction"
    elif geometry.get("state") == "unknown":
        code = "geometry"
    elif report.get("error") or report.get("verdict") == "unverified":
        code = "preservation" if "preservation" in report else "uncertain"
    elif any(r.get("impact") == "U" or r.get("severity") == "uncertain" for r in report["findings"]):
        code = "uncertain"
    else:
        code = "ok"
    trace.update(stage="evidence", code=code)
    return dict(report, reviewDiagnostics=trace)
