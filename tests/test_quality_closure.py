"""First-stage quality loop. No network, even when provider credentials exist."""
import base64
import json
from io import BytesIO
from types import SimpleNamespace

from PIL import Image
import pytest

from little_crew.agent.llm import LLMError
from little_crew.runtime import frame_constraints as rules, frame_finish
from little_crew.runtime.node_workflow_vision import audit_images
from little_crew.runtime.vision_recovery import review_call


def test_completed_review_commit_keeps_temp_name_short(tmp_path, monkeypatch):
    from pathlib import Path
    from little_crew.runtime import series_bible

    target = tmp_path / "reviews" / ("a" * 64 + ".json")
    target.parent.mkdir()
    target.write_text('{"state":"pending"}', encoding="utf8")
    replace = series_bible.os.replace

    def checked_replace(source, dest):
        assert Path(source).parent == target.parent
        assert len(source) <= len(dest)
        assert json.loads(target.read_text("utf8"))["state"] == "pending"
        return replace(source, dest)

    monkeypatch.setattr(series_bible.os, "replace", checked_replace)
    series_bible._atomic_write(target, '{"state":"same"}')
    assert list(target.parent.iterdir()) == [target]
    assert json.loads(target.read_text("utf8"))["state"] == "same"


class Judge:
    timeout_s = 120
    model_parameters = {"reasoningEffort": "high", "maxTokens": 8192}
    max_retries = 2

    def __init__(self, replies):
        self.replies = iter(replies)
        self.calls = []

    def chat_image(self, prompt, image, **kw):
        self.calls.append((self.timeout_s, self.model_parameters, self.max_retries, image))
        result = next(self.replies)
        if isinstance(result, Exception):
            raise result
        return result


@pytest.mark.parametrize("bad", [" ", LLMError("timeout", "timeout"), TimeoutError(), LLMError("no-content", ""), LLMError("empty-output", "")])
def test_bounded_recovery(bad):
    client = Judge([bad, '{"ok":true}'])
    trace = []
    assert review_call(client, "p", "i", max_tokens=800, trace=trace) == '{"ok":true}'
    assert [v[0] for v in client.calls] == [90, 60]
    assert all(c[2] == 0 for c in client.calls)
    assert client.calls[1][1] == {"reasoningEffort": "none", "maxTokens": 800}
    assert client.model_parameters["reasoningEffort"] == "high" and trace[0]["retried"]


@pytest.mark.parametrize("kind", ["http", "cancelled", "no-api-key", "content-blocked"])
def test_never_retry_denial_or_cancellation(kind):
    client = Judge([LLMError(kind, "stop")])
    with pytest.raises(LLMError):
        review_call(client, "p", "i", max_tokens=800)
    assert len(client.calls) == 1


def test_no_infinite_empty_loop():
    client = Judge(["", ""])
    with pytest.raises(LLMError):
        review_call(client, "p", "i", max_tokens=100)
    assert len(client.calls) == 2


@pytest.mark.parametrize("answer,expected", [
    ("match", "pass"), ("mismatch", "revise"), ("unknown", "unverified"), ("forged", "unverified"),
    ("timeout", "unverified")])
def test_one_high_definition_recheck_with_bound_target(tmp_path, answer, expected):
    source = tmp_path / "f.png"
    Image.new("RGB", (1400, 900), "yellow").save(source)
    shot = {"shotId": "s", "characters": ["林夏"], "direction": {"startState": "帽兜垂在颈后"}}
    spec = rules.specifications([shot], None, set())
    frames = [{"frameSource": "generated", "nodeId": "real", "image": "image.png"}]
    raw = [{"id": "1.1", "observed": "远景看不清", "verdict": "unknown"}]
    checked = rules.verify(spec, raw, [shot], frames, [3])
    reply = {"checks": [{"id": "8.8" if answer == "forged" else "1.1", "observed": "细节",
                         "verdict": "match" if answer == "forged" else answer, "targetNodeId": "fake"}]}
    client = Judge([TimeoutError() if answer == "timeout" else json.dumps(reply)])
    pair = {"shotNumbers": [3]}
    budget = [1]
    for _ in range(2):
        rules.detail_review(client, checked, [("图", source, 0)], budget, pair, frames)
    assert len(client.calls) == 1 and budget == [0]
    with Image.open(BytesIO(base64.b64decode(client.calls[0][3]))) as sent:
        assert sent.size == (1400, 900)
    visual = {"findings": [], "status": "unverified"}
    rules.merge_checks(visual, checked, only=True)
    assert visual["status"] == expected
    assert checked[0].get("targetNodeId") == ("real" if expected == "revise" else None)


@pytest.mark.parametrize("identity,composition,expected", [
    ("same", "same", "pass"), ("unknown", "same", "unverified"),
    ("changed", "same", "unverified"), ("same", "changed", "unverified"), (None, None, "unverified")])
def test_old_frame_is_only_a_comparison_not_a_new_sample(tmp_path, identity, composition, expected):
    source = tmp_path / "f.png"
    Image.new("RGB", (64, 32), "yellow").save(source)
    response = {"verdict": "pass", "findings": []}
    if identity:
        response.update(preservation=dict(identity=identity, composition=composition, reason="compare"))
    client = Judge([json.dumps(response)])
    result = audit_images(client, [("待审镜头首帧", source), ("返工原图", source)], "p", what="test")
    assert result["verdict"] == expected
    assert result["samples"] == ["待审镜头首帧"] and len(client.calls) == 1


def test_anchor_order_capacity_and_tamper(tmp_path):
    file = tmp_path / ("a"*32 + ".png")
    Image.new("RGB", (64, 64), "blue").save(file)
    anchor = frame_finish.bind_anchor({"value": {"image": file.name}}, tmp_path, "v")
    ref = "b"*32 + ".png"
    def attach(limit):
        return frame_finish.attach_anchor({"prompt": "x", "referenceImages": [ref]},
                                          dict(anchor, limit=limit), tmp_path)
    assert attach(1) == [ref]
    assert attach(3) == [ref, file.name]
    file.write_bytes(b"changed")
    with pytest.raises(ValueError, match="发生变化"):
        attach(2)


@pytest.mark.parametrize("statuses,expected", [
    (["pass"], "verified"), (["pass", "revise"], "unverified"),
    (["unverified"], "unverified"), ([], "unverified"),
])
def test_director_checks_continuity_result(statuses, expected):
    from little_crew.runtime.director_task import task_snapshot
    from little_crew.runtime.director_followup import visual_decision

    step = {"id": "report", "artifact": "continuity.report", "title": "连续性报告"}
    record = {"type": step["artifact"], "status": "ready", "value": {"pairs": [{"status": s} for s in statuses]}}
    run = SimpleNamespace(director_task={"planHash": "p", "steps": [step], "proposalId": "1"},
                          result={"planHash": "p", "nodes": {"report": record}}, state="succeeded",
                          run_id="r", error=None, stage="done", events=[], finished_at=None)
    task = task_snapshot(run, None)
    assert task["state"] == expected
    action = visual_decision(task, run.result["nodes"])
    if expected == "verified":
        assert action is None
    else:
        assert action["kind"] == "inspect" and "连续性" in action["reason"]


@pytest.mark.parametrize("key", ["identity", "composition"])
def test_fewer_findings_do_not_excuse_drift(key):
    from little_crew.runtime.visual_comparison import _score

    report = {"verdict": "revise", "findings": [{"severity": "minor"}],
              "preservation": {"identity": "same", "composition": "same"}}
    assert _score(report) is not None
    for state in ("changed", "unknown"):
        report["preservation"][key] = state
        assert _score(report) is None


def test_explicit_single_opinion_does_not_retry(tmp_path):
    image = tmp_path / "test.png"
    Image.new("RGB", (24, 24)).save(image)
    client = Judge([LLMError("timeout", "timeout")])
    with pytest.raises(ValueError, match="timeout"):
        audit_images(client, [("首帧", image)], "test", what="独立视觉复核", allow_recovery=False)
    assert len(client.calls) == 1


def test_retry_network_once_on_same_vision_inputs():
    client = Judge([LLMError("network", "connection reset", retryable=True), "ok"])
    trace = []
    assert review_call(client, "p", "i", trace=trace, max_tokens=800) == "ok"
    assert trace == [{"retried": True, "reason": "network"}]
    assert [c[-1] for c in client.calls] == ["i", "i"]
    client = Judge([LLMError("network", "denied")])
    with pytest.raises(LLMError):
        review_call(client, "p", "i", max_tokens=800)
    assert len(client.calls) == 1


def test_visual_observations_do_not_trigger_rework(tmp_path):
    source = tmp_path / "sample.png"
    Image.new("RGB", (64, 32), "yellow").save(source)
    note = dict(image=1, severity="minor", problem="本镜符合冷青色调要求", suggestion="无需修改，保持本镜冷青色调。")
    def audit(rows):
        client = Judge([json.dumps(dict(verdict="revise", findings=rows))])
        return audit_images(client, [("待审镜头首帧", source)], "p", what="test")
    only = audit([note])
    assert only["verdict"] == "unverified" and not only["findings"] and only["observations"]
    real = dict(note, problem="袖口扣件缺失", suggestion="补齐扣件")
    combined = audit([note, real])
    assert [i["problem"] for i in combined["findings"]] == ["袖口扣件缺失"]
    issue = dict(image=1, severity="major", problem="构图为全身入镜（含鞋与地面）", suggestion="裁切")
    for extra in ({}, {"lowestVisible":"thigh"}):
        result = audit([{**issue, **extra}])
        assert result["verdict"] == "unverified" and result["findings"][0]["severity"] == "uncertain"
    assert audit([{**issue, "lowestVisible":"feet"}])["verdict"] == "revise"
