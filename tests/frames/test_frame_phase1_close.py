"""Phase-one production advice, historical replay and bounded cross-episode checks."""
from hashlib import sha256
import json

import pytest

from little_crew.agent import llm
from little_crew.runtime import (frame_acceptance as fa, frame_joint, frame_observation as obs,
                                 frame_release, node_workflow_vision, production_review)


TARGET = dict(character="舟", prop="信封", propId="letter", hand="left")
SEEN = dict(target=1, facing="front", visibility="visible", hand="right",
            arm=[[33, 230], [200, 520], [410, 320]], evidence="腕部与信封接触")


def contract(mode="production", explicit=""):
    shot = dict(shotId="s", characters=["舟"], direction=dict(criticalChecks=["camera", "opening"]),
                continuityState=dict(start=dict(state="舟拿信封", holdings=[TARGET])))
    return fa.contract(shot, {}, explicit, mode=mode, visible_only=True, explicit=explicit)


def report(*findings, seen=SEEN):
    return dict(verdict="revise" if findings else "pass", findings=list(findings), model="judge",
                observedState=[seen], reviewDiagnostics=dict(stage="evidence", code="ok"),
                inputs=dict(images=[dict(label="待审镜头首帧", sha256="a"*64)]))


def legacy(c):
    body = {k: v for k, v in c.items() if k not in ("pinnedChecks", "hash")}
    body["releasePolicy"] = frame_release.SPATIAL_VERSION
    return dict(body, hash=sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest())


@pytest.mark.parametrize("data,code", [
    (None, "missing"), ([dict(SEEN, target=True)], "unbound"),
    ([dict(SEEN, image=2)], "unbound"), ([SEEN, SEEN], "duplicate"),
    ([dict(SEEN, arm=[])], "incomplete"), ([dict(SEEN, visibility="partial")], "occluded"),
    (dict(SEEN, image="1", target="1", hand=" Right "), "visible"),
])
def test_observation_status(data, code):
    facts, codes = obs.observations(data, [TARGET])
    assert codes == [code]
    assert facts[0]["hand"] == ("right" if code == "visible" else "unknown")


def test_no_release_for_stale_evidence_or_contradictory_judges():
    c = contract()
    r = report()
    result = fa.assess(r, c)
    assert result["action"] == "keep" and result["advisories"] and not result["strict"]
    assert not result["needsSecond"] and result["evidenceCheck"]["covered"] == 1
    for other in (legacy(c), contract("strict"), contract(explicit="左手拿信封"), dict(c, pinnedChecks=[])):
        assert not fa.assess(r, other)["usable"]
    assert not fa.assess(dict(r, inputs={}), c)["usable"]
    rec = frame_joint.freeze(dict(visualReview=dict(r, contract=c)))
    frames = [(1, "E01", None, rec)]
    def joint(hand):
        return frame_joint.reconcile(frames, dict(verdict="pass", observedState=[dict(SEEN, image="1", hand=hand)]))
    assert joint("right")["advisories"] and not joint("right")["conflicts"]
    assert joint("left")["verdict"] == "unverified"


def test_score_and_severe_blockers_survive_production_advice():
    mismatch = dict(checkId="camera", sample="待审镜头首帧", severity="major", impact="S1",
                    visibility="visible", fault="too_tight", problem="景别偏紧", evidence="只拍到肩膀")
    r = report(mismatch, seen=dict(SEEN, hand="left"))
    c = contract()
    before, after = fa.assess(r, legacy(c)), fa.assess(r, c)
    assert not before["usable"] and after["usable"] and before["rating"] == after["rating"]
    assert not fa.assess(r, contract(explicit="指定景别为全景"))["usable"]
    assert fa.assess(r, c, dict(r, model="second"))["action"] != "repair"
    assert not fa.assess(report(dict(mismatch, impact="S0")), c)["usable"]
    assert not fa.assess(report(dict(mismatch, checkId="anatomy", fault="distorted")), c)["usable"]


def test_joint_limit_retains_hashes_without_retry(tmp_path, monkeypatch):
    calls = []
    class Client:
        def __init__(self, model, **kwargs):
            assert kwargs["max_retries"] == 0

        def require_license(self, *, vision):
            assert vision

    def inspect(client, paths, prompt, **kwargs):
        calls.append(client.model_parameters["maxTokens"])
        assert kwargs["recovery"] is None and "observedState" in prompt
        raise llm.LLMError("output-limit", "sensitive upstream body")

    monkeypatch.setattr(llm, "LlmClient", Client)
    monkeypatch.setattr(node_workflow_vision, "inspect_images", inspect)
    frames = []
    for i in range(6):
        path = tmp_path / str(i)
        path.write_bytes(bytes([i]))
        frames.append((i+1, str(i), path, dict(targets=[TARGET])))
    result = production_review.compare(frames, "judge")
    assert calls == [5120] and result["reviewDiagnostics"]["code"] == "limit"
    assert len({im["sha256"] for im in result["inputs"]["images"]}) == 6
    assert result["verdict"] == "unverified" and "sensitive" not in str(result)
