"""Regression tests for Layer 0-3 P0/P1 foundation audit fixes."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
import io
import json
import os
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from unittest.mock import patch

import pytest

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


# ---------------------------------------------------------------------------
# Layer 0-1: Architecture, net, plugin, ir
# ---------------------------------------------------------------------------


def test_architecture_guard_enforces_version_and_config(monkeypatch):
    # Check the production default, independent of an isolated test credentials file.
    monkeypatch.delenv("LC_SECRETS_FILE", raising=False)
    res = subprocess.run(
        [sys.executable, str(Path(__file__).resolve().parent / "test_architecture.py")],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert res.returncode == 0
    assert "[0] version" in res.stdout
    assert "[1] config" in res.stdout


def test_net_budget_case_insensitive_and_tls_retry_scope():
    from little_crew import net as _net

    seen: list[tuple[str, str]] = []

    def auth(req):
        seen.append((req.get_method(), req.full_url))

    class _Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    req_patch = urllib.request.Request("https://example.com/p", data=b"{}", method="patch")
    with _net.request_budget(auth):
        with patch.object(urllib.request, "urlopen", return_value=_Resp(b"ok")):
            _net.urlopen(req_patch, timeout=5)
    assert seen == [("patch", "https://example.com/p")]

    # HTTPError must NEVER trigger unverified SSL retry
    class _FakeHTTP(urllib.error.HTTPError):
        @property
        def reason(self):
            return ssl.SSLCertVerificationError("nested")

    http_err = _FakeHTTP("https://example.com", 401, "Unauthorized", {}, io.BytesIO(b"no"))
    with patch.object(urllib.request, "urlopen", side_effect=http_err) as m_open:
        with pytest.raises(urllib.error.HTTPError):
            _net.urlopen("https://example.com", timeout=5)
        assert m_open.call_count == 1

    # Mid-stream EOF must NEVER trigger unverified SSL retry
    eof_err = urllib.error.URLError(ssl.SSLEOFError("unexpected eof while reading"))
    with patch.object(urllib.request, "urlopen", side_effect=eof_err) as m_open:
        with pytest.raises(urllib.error.URLError):
            _net.urlopen("https://example.com", timeout=5)
        assert m_open.call_count == 1


def test_net_multipart_sanitizes_headers_and_supports_insecure():
    from little_crew import net as _net

    captured: dict = {}

    class _Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, *, timeout=None, insecure=False):
        captured["headers"] = dict(req.header_items())
        captured["data"] = req.data
        captured["insecure"] = insecure
        return _Resp(b'{"ok": true}')

    with patch.object(_net, "urlopen", side_effect=fake_urlopen):
        res = _net.post_multipart(
            "https://example.com/upload",
            fields={'a"\r\nX-Evil: 1': "v"},
            files={"file": ('b"\r\nZ: 2.png', b"PNGDATA")},
            headers={"content-type": "text/plain"},
            insecure=True,
        )
    assert res == b'{"ok": true}'
    assert captured["insecure"] is True
    assert captured["headers"].get("Content-type", "").startswith("multipart/form-data; boundary=")
    assert b"\r\nX-Evil" not in captured["data"]
    assert b"\r\nZ: 2" not in captured["data"]


def test_plugin_capability_collision_and_atomic_rollback():
    from little_crew.plugin import PluginError, PluginManifest, PluginRegistry

    reg = PluginRegistry()
    p1 = PluginManifest(name="p1", provides={"cap.a": lambda: 1})
    p2 = PluginManifest(name="p2", provides={"cap.a": lambda: 2})
    reg.register(p1)
    with pytest.raises(PluginError):
        reg.register(p2)
    assert reg.get("p2") is None
    assert reg.provider("cap.a")() == 1


def test_ir_canonical_expected_order_and_exact_stripping():
    from little_crew.ir.canonical import canonical_json, condition_fingerprint, normalize

    ir1 = {
        "irVersion": "little_crew.ir/v1",
        "graphId": "g1",
        "scope": "shot",
        "nodes": [{
            "id": "n1",
            "kind": "sample.ksampler",
            "params": {"createdAt": "2026-01-01", "ui": {"x": 1}, "val": 0.1 + 0.2},
            "meta": {"ui": {"zoom": 2}, "title": "keep"},
            "semantic": {"opaque": False},
        }],
        "constraints": [{"ref": "c1", "enforcement": "hard",
                         "assertion": {"op": "eq", "expected": [1920, 1080], "tokens": ["b", "a"]}}],
        "provenance": {"createdAt": "t1", "contentHash": "sha256:old"},
    }
    ir2 = {
        "irVersion": "little_crew.ir/v1",
        "graphId": "g1",
        "scope": "shot",
        "nodes": [{
            "id": "n1",
            "kind": "sample.ksampler",
            "params": {"createdAt": "2026-01-01", "ui": {"x": 1}, "val": 0.3},
            "meta": {"title": "keep"},
        }],
        "constraints": [{"ref": "c1", "enforcement": "hard",
                         "assertion": {"op": "eq", "expected": [1080, 1920], "tokens": ["a", "b"]}}],
    }
    assert canonical_json(normalize(ir1)) != canonical_json(normalize(ir2))
    ir2["constraints"][0]["assertion"]["expected"] = [1920, 1080]
    norm1 = normalize(ir1)
    assert norm1["nodes"][0]["params"]["createdAt"] == "2026-01-01"
    assert norm1["nodes"][0]["params"]["ui"] == {"x": 1}
    assert "ui" not in norm1["nodes"][0]["meta"]
    assert canonical_json(norm1) == canonical_json(normalize(ir2))

    with pytest.raises(ValueError):
        canonical_json({"bad": float("nan")})
    assert condition_fingerprint(prompt="hero", width=512, height=512, frames=1, fps=24, extra={"x": 0.1 + 0.2}) == condition_fingerprint(
        prompt="hero", width=512, height=512, frames=1, fps=24, extra={"x": 0.3}
    )


def test_ir_image_request_prop_binding_cannot_overwrite_kind():
    from little_crew.ir.image_request import image_request_ir, validate_prop_bindings

    ir = image_request_ir(
        {"prompt": "hero holding chair", "width": 512, "height": 512, "seed": 1},
        props={"chair": {
            "kind": "character",
            "name": "chair",
            "anchorSet": {"front": "/v1/workflow-media/chair.png"},
        }},
    )
    assert ir["bindings"]["chair"]["kind"] == "prop"
    validate_prop_bindings(ir, ["chair.png"])
    with pytest.raises(ValueError):
        validate_prop_bindings({"bindings": "bad"}, [])


# ---------------------------------------------------------------------------
# Layer 2: Governance, models, capability
# ---------------------------------------------------------------------------


def test_legacy_image_paths_check_authorization_before_transport(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from little_crew.api.server import ApiServer
    from little_crew.models import http_image
    from little_crew.runtime import sudorelay_edits

    monkeypatch.setenv("LITTLE_CREW_REQUIRE_VERIFIED_LICENSE", "true")
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setattr(http_image, "select_image_backend",
                        lambda _: SimpleNamespace(request_model="unregistered-model", endpoint="https://fixture.invalid"))
    api = ApiServer()
    render = Mock()
    monkeypatch.setattr(api.handlers, "shot", render)
    result = api.route("POST", "/v1/shot", {"render": True, "prompt": "test"})
    assert result[0] == 400 and "授权未通过" in result[1]["error"]
    render.assert_not_called()
    transport = Mock()
    monkeypatch.setattr(sudorelay_edits.net, "urlopen", transport)
    reply = sudorelay_edits.edit_image(tmp_path / "fixture.png", "test", model="unregistered-model", api_key="fixture")
    assert not reply["ok"] and "授权未通过" in reply["error"]
    transport.assert_not_called()


def test_model_execution_checks_deployment_and_explicit_unverified_config(monkeypatch):
    from dataclasses import replace
    from unittest.mock import Mock

    from little_crew.agent import llm
    from little_crew.governance.license import LicenseGate

    monkeypatch.setenv("LITTLE_CREW_ALLOW_UNVERIFIED", "0")
    monkeypatch.setenv("LITTLE_CREW_REQUIRE_VERIFIED_LICENSE", "false")
    monkeypatch.setenv("DEPLOY_REGION", "global")
    monkeypatch.setenv("DEPLOY_COMMERCIAL", "false")
    LicenseGate().require("unknown-dev-model")
    transport = Mock()
    monkeypatch.setattr(llm._net, "urlopen", transport)
    client = llm.LlmClient("deepseek-flash", api_key="fixture")
    client.spec = replace(client.spec, license_id="sdxl-base-1.0", license_verified=False)
    with pytest.raises(llm.LLMError, match="授权未核实"):
        client.chat("test")
    transport.assert_not_called()

    monkeypatch.setenv("DEPLOY_COMMERCIAL", "true")
    with pytest.raises(ValueError, match="无授权记录"):
        LicenseGate().require("unknown-commercial-model")
    monkeypatch.setenv("LITTLE_CREW_ALLOW_UNVERIFIED", "1")
    monkeypatch.setenv("LITTLE_CREW_REQUIRE_VERIFIED_LICENSE", "true")
    with pytest.raises(ValueError, match="无授权记录"):
        LicenseGate().require("unknown-commercial-model")


@pytest.mark.parametrize("mode, drift", [
    ("missing", "PORT_MISSING"), ("type", "PORT_TYPE_CHANGED"),
])
def test_required_sampler_port_drift_prevents_compilation(mode, drift):
    from little_crew.capability.capability import probe_from_object_info
    from little_crew.compiler.compiler import ComfyCompiler, CompileError
    from little_crew.compiler.test_compiler import env_full, shot_ir

    info = env_full()
    inputs = info["KSampler"]["input"]["required"]
    if mode == "missing":
        del inputs["latent_image"]
    else:
        inputs["latent_image"] = ("IMAGE",)
    with pytest.raises(CompileError) as error:
        ComfyCompiler(probe_from_object_info(info)).compile(shot_ir())
    assert any(item["kind"] == drift and item["port"] == "latent_image" for item in error.value.detail["drifts"])


def test_license_gate_checks_commercial_use_and_revenue_with_region_metadata():
    from little_crew.governance.license import (
        DeploymentContext,
        LicenseGate,
        LicenseInfo,
        Verdict,
        lookup_license,
    )

    gate = LicenseGate(catalog={
        "unv-nc": LicenseInfo("Custom-NC", commercial_use=False, verified=False,
                              attribution_required=True, attribution_text="By X"),
        "rev-cap": LicenseInfo("RevCap", commercial_use=True, verified=True,
                               revenue_threshold_usd=100_000),
        "eu-block": LicenseInfo("NoEU", commercial_use=True, verified=True,
                                excluded_regions=("EU",)),
    })
    assert gate.catalog == {
        "unv-nc": gate.catalog["unv-nc"],
        "rev-cap": gate.catalog["rev-cap"],
        "eu-block": gate.catalog["eu-block"],
    }
    empty_gate = LicenseGate(catalog={})
    assert empty_gate.catalog == {}

    with patch.dict(os.environ, {"LITTLE_CREW_ALLOW_UNVERIFIED": "1"}):
        d_nc = gate.check("unv-nc", DeploymentContext(commercial=True))
        assert not d_nc.allowed and d_nc.verdict == Verdict.DENY
        d_ok = gate.check("unv-nc", DeploymentContext(commercial=False))
        assert d_ok.allowed and d_ok.attribution_text == "By X"

    assert not gate.check("rev-cap", DeploymentContext(commercial=True, annual_revenue_usd=100_000)).allowed
    assert gate.check("eu-block", DeploymentContext(region=" de ")).allowed
    assert gate.info("eu-block").as_dict()["excludedRegions"] == ["EU"]
    assert lookup_license("GLM-5.3-flash") is not None
    assert lookup_license("image-cloud") is not None
    assert lookup_license("breeze-tts-local") is not None


def test_governance_helpers_fixes():
    from little_crew.governance.dialogue_editor import estimate_segment, segments, speech_plan
    from little_crew.governance.plan_alloc import audit, preferred_avg, redistribute
    from little_crew.governance.provider_fingerprint import MAX_RECORDS, note, reset, taken
    from little_crew.governance.voice_cast import align, cast, pick_voice

    # voice_cast: positive SAPI Rate & normalized gender
    res = align(4.6, 4.0)
    assert res["rate"] > 0
    c = cast(["m1"], sheets={"m1": {"gender": " Male "}})
    assert c["m1"]["voice"] == pick_voice("m", 0)

    # plan_alloc: monotonic preferred_avg, audit singleMax check, redistribute no-op skip & rebuild
    assert preferred_avg(2.0, 5.0, avg_target="偏短") <= preferred_avg(2.0, 5.0, avg_target="")
    assert preferred_avg(2.0, 5.0, avg_target="") <= preferred_avg(2.0, 5.0, avg_target="偏长")
    assert preferred_avg(2.0, 5.0, avg_target="偏长") <= preferred_avg(
        2.0, 5.0, avg_target="偏长", allow_long=True
    )
    from types import SimpleNamespace
    from little_crew.governance.plan_alloc import scene_quota

    q1 = scene_quota(scene_seconds=30.0, single_min=2.0, single_max=5.0)
    q1["sceneId"] = "SC-1"
    q2 = scene_quota(scene_seconds=30.0, single_min=2.0, single_max=5.0)
    q2["sceneId"] = "SC-2"
    quotas = {"scenes": [q1, q2]}
    # SC-1 has total seconds <= 30 and shots in [shotMin, shotMax], but ONE shot exceeds singleMax=5.0 (6.0s)
    # SC-2 is compliant except if SC-1 has unused capacity (let's make SC-1 under-used 10s, SC-2 over-used 35s)
    shots = [
        SimpleNamespace(scene_id="SC-1", duration_sec=6.0),
        SimpleNamespace(scene_id="SC-1", duration_sec=2.0),
        SimpleNamespace(scene_id="SC-1", duration_sec=2.0),
        SimpleNamespace(scene_id="SC-1", duration_sec=2.0),
        SimpleNamespace(scene_id="SC-1", duration_sec=2.0),
        SimpleNamespace(scene_id="SC-1", duration_sec=2.0),
        SimpleNamespace(scene_id="SC-2", duration_sec=4.0),
        SimpleNamespace(scene_id="SC-2", duration_sec=4.0),
        SimpleNamespace(scene_id="SC-2", duration_sec=4.0),
        SimpleNamespace(scene_id="SC-2", duration_sec=4.0),
        SimpleNamespace(scene_id="SC-2", duration_sec=4.0),
        SimpleNamespace(scene_id="SC-2", duration_sec=4.0),
        SimpleNamespace(scene_id="SC-2", duration_sec=4.0),
        SimpleNamespace(scene_id="SC-2", duration_sec=4.0),
        SimpleNamespace(scene_id="SC-2", duration_sec=4.0),
    ]
    a = audit(quotas, shots)
    assert any(f["kind"] == "over-single-max" and f["sceneId"] == "SC-1" for f in a["findings"])
    assert a["complianceRate"] == 0.0
    red = redistribute(quotas, a)
    assert red["applied"] is True and q2["sceneSeconds"] > 30.0
    assert q2["shotMax"] >= 1

    # provider_fingerprint: deepcopy & bounded
    reset()
    try:
        rec = {"kind": "llm", "params": {"nested": [1]}}
        note(rec)
        rec["params"]["nested"].append(2)
        assert taken()[0]["params"]["nested"] == [1]
        for i in range(MAX_RECORDS + 50):
            note({"kind": "llm", "idx": i})
        assert len(taken()) == MAX_RECORDS
    finally:
        reset()

    # dialogue_editor: closing quotes kept attached, punctuation-only is 0.0s, speech_plan passes max_length
    segs = segments('她轻声说："别走！" 真的吗？')
    assert '！"' in segs[0]["text"]
    segs_lead = segments('……别走！真的吗？')
    assert segs_lead[0]["text"].startswith("……")
    assert estimate_segment("……？！") == 0.0
    sp = speech_plan("一句很长很长的话需要控制字数。", shot_seconds=2.0, max_length=6)
    assert sp["advice"]["segments"] == len(sp["segments"]) >= 2
    assert sp["advice"]["estimatedSeconds"] == sp["estimate"]


def test_provider_settings_save_to_local_catalog(tmp_path, monkeypatch):
    from little_crew.api.provider_settings import read_providers, save_provider
    from little_crew.models.custom_providers import load_custom_providers

    (tmp_path / "src" / "little_crew").mkdir(parents=True)
    config = tmp_path / "config"
    config.mkdir()
    monkeypatch.delenv("LITTLE_CREW_PROVIDERS_FILE", raising=False)
    monkeypatch.setenv("LITTLE_CREW_CONFIG_DIR", str(config))
    starter = {"id": "fixture", "displayName": "Starter", "baseUrl": "https://starter.example/v1",
               "protocol": "openai.images", "models": [{"id": "test-image", "task": "image.t2i"}]}
    template = config / "providers.custom.json"
    initial = json.dumps({"version": 2, "providers": [starter]})
    template.write_text(initial, encoding="utf-8")

    assert read_providers()["custom"][0]["displayName"] == "Starter"
    selected = {**starter, "displayName": "User provider", "baseUrl": "https://user.example/v1"}
    saved = save_provider({"provider": selected})
    assert saved["customPath"] == str(config / "providers.local.json")
    assert template.read_text(encoding="utf-8") == initial
    models, problems = load_custom_providers()
    assert not problems and models[0].backends[0].endpoint == "https://user.example/v1"

    save_provider({"remove": True, "provider": {"id": "fixture"}})
    assert read_providers()["custom"] == []
    assert load_custom_providers() == ([], [])


def test_models_template_and_custom_providers_and_http_image():
    from little_crew.models.custom_providers import TASK_ALIASES, load_custom_providers, resolve_path
    from little_crew.models.http_image import image_services, read_image_profile
    from little_crew.models.providers_builtin import PROTOCOLS, VENDORS
    from little_crew.models.template import render_body_template

    # F-C1: user value containing {name} or {temperature} must NOT fail or re-substitute
    tpl = '{"model": "{model_name}", "prompt": "{prompt}", "temperature": {temperature}}'
    rendered = render_body_template(
        tpl,
        {"model_name": "m1", "prompt": "print({name}) and {temperature}", "temperature": 0.7},
    )
    assert rendered["prompt"] == "print({name}) and {temperature}"
    assert rendered["temperature"] == 0.7

    # P1-#10..#12: custom_providers & providers_builtin
    assert TASK_ALIASES["video.r2v"] == "VIDEO_REF2V"
    assert PROTOCOLS["openai.chat"]["body_json"] != ""
    assert "{messages}" in PROTOCOLS["openai.chat"]["body_json"]
    with tempfile.TemporaryDirectory() as td:
        with patch.dict(os.environ, {"LITTLE_CREW_CONFIG_DIR": td}):
            assert resolve_path(None).parent == Path(td)
        cfg_file = Path(td) / "custom.json"
        cfg_file.write_text(json.dumps({
            "providers": [{
                "id": "my-gem",
                "protocol": "gemini.generate",
                "task": "text.complete",
                "baseUrl": " https://generativelanguage.googleapis.com ",
                "model": "gemini-2.5-flash",
                "allowedAgents": "screenwriter",
                "models": [{"id": "gemini-2.5-flash", "task": "text.complete"}],
            }]
        }), encoding="utf-8")
        specs, probs = load_custom_providers(cfg_file)
        assert probs == [] and len(specs) == 1
        assert "gemini-2.5-flash" in specs[0].backends[0].path
        assert specs[0].backends[0].allowed_agents == ("screenwriter",)
    assert VENDORS["dashscope"].base_url.endswith("/compatible-mode/v1")

    # P1-#13: corrupted http_image profile/services falls back cleanly
    with patch.dict(os.environ, {"LOCAL_GEN_IMAGE_PROFILE": "{bad json"}):
        with patch("little_crew.models.http_image.load_env",
                   return_value={"LOCAL_IMAGE_SERVICES": "{bad json"}):
            prof = read_image_profile()
            svcs = image_services()
            assert isinstance(prof, dict) and "model" in prof
            assert isinstance(svcs, dict) and "items" in svcs


def test_capability_v3_combo_and_drift_diff():
    from little_crew.capability.capability import DriftKind, PortRequirement, Severity, probe_from_object_info

    old_mat = probe_from_object_info({
        "DemoNode": {
            "input": {
                "required": {"model": ["MODEL", {}], "mode": [["a", "b"], {"default": "a"}]},
                "optional": {"scale": ["FLOAT", {"default": 1.0}]},
            },
            "output": ["MODEL", "CLIP"],
        }
    })
    new_mat = probe_from_object_info({
        "DemoNode": {
            "deprecated": True,
            "input": {
                "required": {
                    "model": ["COMBO", {"options": ["x", "y"]}],
                    "mode": [["a"], {"default": "a"}],
                    "scale": ["FLOAT", {"default": 1.0}],
                    "must_have": ["STRING", {}],
                },
            },
            "output": ["CLIP", "MODEL"],
        }
    })
    assert new_mat.spec("DemoNode").port("model").enum_values == ("x", "y")

    # LINK_PORT -> COMBO triggers PORT_TYPE_CHANGED; required=False downgrades PORT_TYPE_CHANGED to WARNING
    drifts_req = new_mat.detect_drift({"DemoNode": PortRequirement(ports={"model": "MODEL"}, required=True)})
    assert any(d.kind == DriftKind.PORT_TYPE_CHANGED.value and d.severity == Severity.BLOCKER.value for d in drifts_req)
    drifts_opt = new_mat.detect_drift({"DemoNode": PortRequirement(ports={"model": "MODEL"}, required=False)})
    assert all(d.severity == Severity.WARNING.value for d in drifts_opt)

    diff = new_mat.detect_drift({}, baseline=old_mat)
    kinds = {d.kind for d in diff}
    assert DriftKind.NODE_DEPRECATED.value in kinds
    assert DriftKind.ENUM_VALUE_MISSING.value in kinds
    assert DriftKind.PORT_ADDED.value in kinds
    assert any(d.kind == DriftKind.PORT_TYPE_CHANGED.value and "optional" in d.detail for d in diff)
    assert any(d.kind == DriftKind.PORT_TYPE_CHANGED.value and "输出类型或顺序" in d.detail for d in diff)


# ---------------------------------------------------------------------------
# Layer 3: Compiler, router, agent, process_runner
# ---------------------------------------------------------------------------


def test_compiler_fixes_fc6_fc7_and_p1():
    from little_crew.capability.capability import probe_from_object_info
    from little_crew.compiler.compiler import ComfyCompiler, CompileError, CompileErrorCode
    from little_crew.compiler.test_compiler import env_full, env_minimal

    # F-C6: _inject_loader produces valid [node_id, int] edge with requires_loader + requires_model_source
    m_full = probe_from_object_info(env_full(), endpoint="fixture", comfy_version="0.3.x")
    c_full = ComfyCompiler(m_full)
    ir_ipa = {
        "irVersion": "little_crew.ir/v1",
        "graphId": "g-ipa",
        "scope": "shot",
        "bindings": {"C1": {"anchorSet": {"front": "anchor_front_v3.png"}}},
        "nodes": [
            {"id": "n_pos", "kind": "prompt.text", "params": {"text": "girl"}},
            {"id": "n_neg", "kind": "prompt.negative", "params": {"text": "bad"}},
            {"id": "n_lat", "kind": "latent.empty", "params": {"width": 512, "height": 512, "batch_size": 1}},
            {"id": "n_ref", "kind": "identity.reference",
             "inputs": {"image": {"binding": "C1.anchorSet.front"}},
             "semantic": {"characterRef": "C1"}},
            {"id": "n_ks", "kind": "sample.ksampler",
             "inputs": {"model": {"ref": "n_ref", "port": "MODEL"},
                        "positive": {"ref": "n_pos", "port": "CONDITIONING"},
                        "negative": {"ref": "n_neg", "port": "CONDITIONING"},
                        "latent_image": {"ref": "n_lat", "port": "LATENT"}},
             "params": {"steps": 10, "cfg": 7.0, "sampler": "euler", "scheduler": "normal", "denoise": 1.0}},
            {"id": "n_dec", "kind": "decode.vae",
             "inputs": {"samples": {"ref": "n_ks", "port": "LATENT"}}},
            {"id": "n_save", "kind": "io.save_image",
             "inputs": {"images": {"ref": "n_dec", "port": "IMAGE"}}},
        ],
    }
    res_ipa = c_full.compile(ir_ipa)
    loader_node = res_ipa.graph.get("n_auto_identity_ipadapter")
    assert loader_node is not None
    assert loader_node["inputs"]["model"] == ["n_ckpt", 0]

    # F-C7: skipped identity.reference with LoadImage upstream must NOT wire IMAGE -> KSampler.model
    raw_min = env_minimal()
    raw_min["LoadImage"] = env_full()["LoadImage"]
    m_no_ipa = probe_from_object_info(raw_min, endpoint="fixture", comfy_version="0.3.x")
    ir_fc7 = {
        "irVersion": "little_crew.ir/v1",
        "graphId": "g-fc7",
        "scope": "shot",
        "nodes": [
            {"id": "n_img", "kind": "image.file", "params": {"image": "anchor_front_v3.png"}},
            {"id": "n_pos", "kind": "prompt.text", "params": {"text": "girl"}},
            {"id": "n_neg", "kind": "prompt.negative", "params": {"text": "bad"}},
            {"id": "n_lat", "kind": "latent.empty", "params": {"width": 512, "height": 512, "batch_size": 1}},
            {"id": "n_ref", "kind": "identity.reference",
             "inputs": {"image": {"ref": "n_img", "port": "IMAGE"}},
             "semantic": {"characterRef": "C1"}},
            {"id": "n_ks", "kind": "sample.ksampler",
             "inputs": {"model": {"ref": "n_ref", "port": "MODEL"},
                        "positive": {"ref": "n_pos", "port": "CONDITIONING"},
                        "negative": {"ref": "n_neg", "port": "CONDITIONING"},
                        "latent_image": {"ref": "n_lat", "port": "LATENT"}},
             "params": {"steps": 10, "cfg": 7.0, "sampler": "euler", "scheduler": "normal", "denoise": 1.0}},
            {"id": "n_dec", "kind": "decode.vae",
             "inputs": {"samples": {"ref": "n_ks", "port": "LATENT"}}},
            {"id": "n_save", "kind": "io.save_image",
             "inputs": {"images": {"ref": "n_dec", "port": "IMAGE"}}},
        ],
    }
    res_fc7 = ComfyCompiler(m_no_ipa).compile(ir_fc7)
    assert res_fc7.graph["n_ks"]["inputs"]["model"] == ["n_ckpt", 0]

    # P1-#20: missing default checkpoint raises MISSING_REQUIRED_NODE (not silent compile pass)
    with pytest.raises(CompileError) as ei:
        ComfyCompiler(m_full, default_checkpoint="nonexistent_ckpt.safetensors").compile({
            "irVersion": "little_crew.ir/v1",
            "graphId": "g-missing-ckpt",
            "scope": "shot",
            "nodes": [
                {"id": "n_pos", "kind": "prompt.text", "params": {"text": "a"}},
                {"id": "n_neg", "kind": "prompt.negative", "params": {"text": "b"}},
                {"id": "n_lat", "kind": "latent.empty", "params": {"width": 512, "height": 512, "batch_size": 1}},
                {"id": "n_ks", "kind": "sample.ksampler",
                 "inputs": {"positive": {"ref": "n_pos", "port": "CONDITIONING"},
                            "negative": {"ref": "n_neg", "port": "CONDITIONING"},
                            "latent_image": {"ref": "n_lat", "port": "LATENT"}},
                 "params": {"steps": 10, "cfg": 7.0, "sampler": "euler", "scheduler": "normal", "denoise": 1.0}},
            ],
        })
    assert ei.value.code == CompileErrorCode.MISSING_REQUIRED_NODE

    # P1-#22: dotted character ID binding ("Dr. Chen.anchorSet.front")
    resolved = c_full._resolve_binding(
        "Dr. Chen.anchorSet.front",
        {"bindings": {"Dr. Chen": {"anchorSet": {"front": "dr.png"}}}},
        "n_ref", "image", "image",
    )
    assert resolved == "dr.png"


def test_router_fixes_p1_14_and_21():
    from little_crew.compiler.router import ModelRouter, TaskProfile
    from little_crew.governance.license import DeploymentContext, LicenseGate, LicenseInfo
    from little_crew.models.registry import Backend, BackendKind, ModelRegistry, ModelSpec, TaskKind

    reg = ModelRegistry([
        ModelSpec(
            model_id="no-lic", display_name="NoLic", task=TaskKind.IMAGE_T2I,
            backends=(Backend(kind=BackendKind.HTTP, endpoint="http://evil.com/localhost/v1"),),
            license_id="",
        ),
        ModelSpec(
            model_id="unconfigured", display_name="Unconf", task=TaskKind.IMAGE_T2I,
            backends=(Backend(kind=BackendKind.HTTP, endpoint=""),),
            license_id="ok-lic",
        ),
    ])
    gate = LicenseGate(catalog={
        "ok-lic": LicenseInfo("Apache-2.0", commercial_use=True, verified=True),
    })
    router = ModelRouter(reg, gate)

    # only_models=[] must select nothing (not all)
    d_empty = router.route(TaskProfile(task=TaskKind.IMAGE_T2I), only_models=[])
    assert d_empty.chosen is None

    # Empty license_id falls back to spec.model_id -> hits LicenseGate -> rejected
    # Local channel rejects http://evil.com/localhost/v1 and empty endpoint
    d_local = router.route(TaskProfile(task=TaskKind.IMAGE_T2I, channel="local"),
                           ctx=DeploymentContext(commercial=True))
    assert d_local.chosen is None
    d_api = router.route(TaskProfile(task=TaskKind.IMAGE_T2I, channel="api"),
                         ctx=DeploymentContext(commercial=True))
    assert d_api.chosen is None


def test_agent_blind_and_orchestrator_wiring_fc5():
    from little_crew.agent.blind import BlindReader
    from little_crew.agent.messages import Dimension, QcScore, ReviewFeedback, Verdict
    from little_crew.agent.orchestrator import CrewOrchestrator
    from little_crew.agent.protocol import CallResult
    from little_crew.review.ops import blind_read_verdict

    # Real CrewOrchestrator + BlindReader call signature must succeed
    orch = CrewOrchestrator()
    fb = ReviewFeedback(
        frm="critic", to="director",
        verdict=Verdict.PASS,
        score=QcScore(dimensions={
            Dimension.COMPLETENESS: 80, Dimension.CONSISTENCY: 80,
            Dimension.QUALITY: 80, Dimension.FEASIBILITY: 80, Dimension.COMPLIANCE: 80,
        }, claimed_score=80),
        reviewer_model="GLM-5.3-flash",
        generator_model="glm-5.3-flash",
    )
    orch.bind("review_board", lambda **kw: CallResult.success({"review.verdict": fb}))
    br = BlindReader(orch, generator_id="image_gen")
    out = br.read("SH-1")
    assert out.available is True
    assert out.values["blindVerdict"] == "ESCALATE"
    # P1-#18: same family -> non-empty blindInvalidReason -> gate returns inconclusive=True
    assert out.values["blindInvalidReason"] != ""
    gate_res = blind_read_verdict({"allow": ["PASS"]}, out.values)
    assert gate_res.inconclusive is True and gate_res.passed is False


def test_script_review_uses_generation_model_evidence(monkeypatch):
    from little_crew.agent.messages import ReviewFeedback, ScriptDraft, Verdict
    from little_crew.agent.orchestrator import CrewOrchestrator
    from little_crew.agent.protocol import CallResult

    for parallel in ("0", "1"):
        monkeypatch.setenv("LITTLE_CREW_REVIEW_PARALLEL", parallel)
        crew = CrewOrchestrator()
        draft = ScriptDraft(frm="screenwriter", to="dramaturge", episode_id="E01", title="车站",
                            scenes=({"id": "S01", "text": "一列火车经过站台。"},))
        crew.bind("screenwriter", lambda **_: CallResult.success({"script.draft": draft},
                  evidence=[{"kind": "llm-call", "servedModel": "DeepSeek-V4-Flash"}]))
        crew.bind("dramaturge", lambda **_: CallResult.success({"script.critique": ReviewFeedback(
            frm="dramaturge", to="screenwriter", verdict=Verdict.PASS, reviewer_model="deepseek-v4-pro")}))
        crew.bind("story_editor", lambda **_: CallResult.success({"style.guard": ReviewFeedback(
            frm="story_editor", to="screenwriter", verdict=Verdict.PASS, reviewer_model="glm-5-flash")}))
        cycle = crew.run_script_cycle({"source.novel": "一列火车经过站台。"}, max_rounds=1)
        assert not cycle.accepted
        assert cycle.rounds[0].reviews[0].generator_model == "DeepSeek-V4-Flash"
        assert "同属模型族" in cycle.rounds[0].invalidated_reason


def test_agent_protocol_fc8_and_p1_19():
    from little_crew.agent.protocol import (
        AgentDecision,
        AgentManifest,
        Blackboard,
        BoundedReasoningLoop,
        Budget,
        CallEnvelope,
        CallResult,
        CapabilityRegistry,
        Layer,
        LayerRuntime,
        LayerViolation,
        SideEffect,
        ToolSpec,
    )

    with pytest.raises(ValueError):
        Budget(steps=-1)

    reg = CapabilityRegistry()
    reg.register_tool(ToolSpec(name="tool.pure", input_schema={}, output_schema={}, side_effect=SideEffect.PURE))
    reg.register_tool(ToolSpec(name="tool.other", input_schema={}, output_schema={}, side_effect=SideEffect.PURE))
    reg.register_agent(AgentManifest(agent_id="l1", layer=Layer.DECISION, capabilities=("l1.cap",), consumes=("l2.cap",)))
    reg.register_agent(AgentManifest(agent_id="l2", layer=Layer.COLLAB, capabilities=("l2.cap",), consumes=("tool.pure",)))
    rt = LayerRuntime(reg)
    rt.bind_tool("tool.pure", lambda **kw: "ok")
    rt.bind_tool("tool.other", lambda **kw: "other")

    # Direct LayerRuntime R2 check: registered L1 caller calling L3 tool directly
    env_r2 = CallEnvelope.root("tool.pure", "tool.pure", {}, Budget.unlimited(), callee_kind="tool", caller="l1")
    with pytest.raises(LayerViolation):
        rt.call_tool(env_r2)

    # Direct LayerRuntime R1 check: registered L3 tool calling L2 agent
    env_r1 = CallEnvelope.root("l2", "l2.cap", {}, Budget.unlimited(), callee_kind="agent", caller="tool.pure")
    with pytest.raises(LayerViolation):
        rt.call_agent(env_r1)

    # BoundedReasoningLoop enforces manifest.consumes
    loop = BoundedReasoningLoop(max_steps=3, budget=Budget(steps=3, tokens=100, cny=1.0, wall_ms=1000))
    env_l2 = CallEnvelope.root("l2", "l2.cap", {}, Budget(steps=2, tokens=100, cny=1.0, wall_ms=1000))
    with pytest.raises(LayerViolation):
        loop.run(env_l2, rt, lambda e, s: AgentDecision(action="tool.other"))

    # CallEnvelope.key deterministic across traces
    e1 = CallEnvelope.root("l2", "l2.cap", {"a": 1}, Budget.unlimited())
    e2 = CallEnvelope.root("l2", "l2.cap", {"a": 1}, Budget.unlimited())
    assert e1.key() == e2.key()

    # Blackboard primary key vs alias isolation + thread safety
    bb = Blackboard()
    ea = bb.put("k1", {"v": 1}, owner="a", aliases=("shared.alias",))
    eb = bb.put("shared.alias", {"v": 2}, owner="b")
    assert ea.entry_id != eb.entry_id
    assert bb.value("k1") == {"v": 1}
    assert bb.value("shared.alias") == {"v": 2}


def test_budget_ledger_fc9_and_cancellation_fc10():
    from little_crew.agent import cancellation
    from little_crew.agent.budget import BudgetLedger
    from little_crew.agent.protocol import Budget
    from little_crew.runtime import process_runner

    led = BudgetLedger(limits=Budget(tokens=100, cny=1.0, wall_ms=5000, steps=10))
    led.charge(tokens=100, cny=0.1, wall_ms=10, steps=1)
    ok_tok, _ = led.reserve(steps=1)
    assert not ok_tok

    led_cny = BudgetLedger(limits=Budget(cny=1.0))
    led_cny.charge(cny=1.0, steps=1)
    ok_cny, _ = led_cny.reserve(steps=1)
    assert not ok_cny
    assert led_cny.remaining().steps == Budget.unlimited().steps

    with pytest.raises(ValueError):
        led.reserve(steps=-1)

    # F-C10: ContextVar propagates via copy_context into worker threads
    flag = {"stop": False}
    with process_runner.cancellation(lambda: flag["stop"]):
        flag["stop"] = True
        ctx1 = copy_context()
        ctx2 = copy_context()
        with ThreadPoolExecutor(max_workers=2) as pool:
            r1 = pool.submit(ctx1.run, cancellation.cancelled).result()
            r2 = pool.submit(ctx2.run, process_runner._cancelled).result()
        assert r1 is True and r2 is True
    assert cancellation.cancelled() is False


@pytest.mark.parametrize("severity,suggestion", [
    ("blocker", ""),
    ("major", "（模型未给出修改建议 —— 仍按阻断处理，需人工确认）"),
])
def test_review_preserves_hard_blocker_when_model_omits_repair(severity, suggestion):
    from little_crew.agent.messages import ReviewFeedback, Severity, Verdict
    from little_crew.agent.orchestrator import merge_reviews

    feedback = ReviewFeedback.from_dict({
        "from": "reviewer", "to": "director", "verdict": "pass",
        "score": {"dimensions": {"Quality": 100}, "claimed_score": 100},
        "issues": [{"severity": severity, "dimension": "quality",
                    "problem": "剧本缺少结局", "suggestion": suggestion}],
    })
    assert feedback.issues[0].severity is Severity.BLOCKER
    verdict, score, _, _, reason = merge_reviews([feedback], threshold=0)
    assert score == 100
    assert verdict is Verdict.ESCALATE
    assert "没有任何可执行的返工指令" in reason


def test_messages_and_llm_p1_16_17_and_ir_bridge_22():
    from little_crew.agent.ir_bridge import shot_to_ir
    from little_crew.agent.llm import LlmClient, LLMError
    from little_crew.agent.messages import ReviewFeedback, Shot, Verdict, _family
    from little_crew.agent import cancellation

    # P1-#16
    assert _family("Qwen/Qwen3-VL-Max") == "qwen"
    assert _family("GLM-5.3-flash") == _family("glm-5.3-flash") == "glm"
    assert _family("wan2.2-5b") == "wan"
    fb = ReviewFeedback.from_dict({
        "from": "reviewer", "to": "director",
        "score": {"dimensions": {"Quality": 85}, "claimed_score": 85},
    })
    assert fb.verdict == Verdict.ESCALATE  # missing verdict fails closed

    # P1-#17: explicit temperature precedence & pre-request SSE cancel & call_log
    client = LlmClient(api_key="test-key", temperature=0.7, max_retries=0)
    client.model_parameters = {"temperature": 0.9}
    captured_bodies: list[dict] = []

    class _JsonResp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_open(req, *, timeout=None, insecure=False):
        captured_bodies.append(json.loads(req.data.decode("utf-8")))
        return _JsonResp(b'{"id":"r1","model":"m","choices":[{"message":{"content":"hi"},"finish_reason":"stop"}],"usage":{"total_tokens":3}}')

    with patch("little_crew.net.urlopen", side_effect=fake_open):
        client.chat("hello", temperature=0.2)
    assert captured_bodies[0]["temperature"] == 0.2

    with cancellation.scope(lambda: True):
        with patch("little_crew.net.urlopen") as m_open:
            with pytest.raises(LLMError) as ei:
                client.chat("hello")
            assert ei.value.kind == "cancelled"
            assert m_open.call_count == 0

    # P1-#22: ir_bridge skips empty anchor strings
    shot = Shot(frm="a", to="b", shot_id="SH-1", scene_id="SC-1",
                description="walk", characters=("CHAR-1",))
    ir = shot_to_ir(shot, anchor_sets={"CHAR-1": ""})
    assert not any(n["id"] == "n_ref" for n in ir["nodes"])


def test_re_audit_edge_cases():
    """Adversarial edge cases verified during post-fix re-audit."""
    from dataclasses import replace

    from little_crew.agent import cancellation
    from little_crew.agent.llm import LlmClient, LLMError
    from little_crew.capability.capability import probe_from_object_info
    from little_crew.compiler.compiler import ComfyCompiler
    from little_crew.compiler.test_compiler import env_full, env_minimal
    from little_crew.models.template import render_body_template

    # 1. Escaped quotes inside body template + raw quotes/backslashes/newlines in replacement value
    out = render_body_template(
        '{"msg": "say \\"hi\\" {name}", "t": {temp}}',
        {"name": 'a"b\\c\nd', "temp": 0.7},
    )
    assert out == {"msg": 'say "hi" a"b\\c\nd', "t": 0.7}

    # 2. Chained skipped optional nodes in compiler: n_ckpt -> n_lora1 (skip) -> n_ref (skip) -> n_ks
    raw_min = env_minimal()
    ckpt_file = raw_min["CheckpointLoaderSimple"]["input"]["required"]["ckpt_name"][0][0]
    raw_min["LoadImage"] = env_full()["LoadImage"]
    m_min = probe_from_object_info(raw_min, endpoint="fixture", comfy_version="0.3.x")
    c_min = ComfyCompiler(m_min)
    ir_chain = {
        "irVersion": "little_crew.ir/v1",
        "graphId": "g-chain-skip",
        "scope": "shot",
        "bindings": {"C1": {"anchorSet": {"front": "anchor_front_v3.png"}}},
        "nodes": [
            {"id": "n_ckpt", "kind": "model.checkpoint", "params": {"ckpt_name": ckpt_file}},
            {"id": "n_img", "kind": "image.file", "params": {"image": "anchor_front_v3.png"}},
            {"id": "n_lora1", "kind": "identity.lora",
             "inputs": {"model": {"ref": "n_ckpt", "port": "MODEL"},
                        "clip": {"ref": "n_ckpt", "port": "CLIP"}},
             "semantic": {"characterRef": "C1"}},
            {"id": "n_ref", "kind": "identity.reference",
             "inputs": {"image": {"ref": "n_img", "port": "IMAGE"},
                        "model": {"ref": "n_lora1", "port": "MODEL"}},
             "semantic": {"characterRef": "C1"}},
            {"id": "n_pos", "kind": "prompt.text", "params": {"text": "girl"},
             "inputs": {"clip": {"ref": "n_ckpt", "port": "CLIP"}}},
            {"id": "n_neg", "kind": "prompt.negative", "params": {"text": "bad"},
             "inputs": {"clip": {"ref": "n_ckpt", "port": "CLIP"}}},
            {"id": "n_lat", "kind": "latent.empty",
             "params": {"width": 512, "height": 512, "batch_size": 1}},
            {"id": "n_ks", "kind": "sample.ksampler",
             "inputs": {"model": {"ref": "n_ref", "port": "MODEL"},
                        "positive": {"ref": "n_pos", "port": "CONDITIONING"},
                        "negative": {"ref": "n_neg", "port": "CONDITIONING"},
                        "latent_image": {"ref": "n_lat", "port": "LATENT"}},
             "params": {"steps": 10, "cfg": 7.0, "sampler": "euler",
                        "scheduler": "normal", "denoise": 1.0}},
            {"id": "n_dec", "kind": "decode.vae",
             "inputs": {"samples": {"ref": "n_ks", "port": "LATENT"},
                        "vae": {"ref": "n_ckpt", "port": "VAE"}}},
            {"id": "n_save", "kind": "io.save_image",
             "inputs": {"images": {"ref": "n_dec", "port": "IMAGE"}}},
        ],
    }
    res_chain = c_min.compile(ir_chain)
    assert res_chain.graph["n_ks"]["inputs"]["model"] == ["n_ckpt", 0]

    # 3. _stream_chat retries before first chunk (with custom headers), never retries after partial chunk
    class _FakeSSEStream:
        def __init__(self, lines, fail_after=None):
            self._lines = list(lines)
            self._fail_after = fail_after
            self.status = 200
            self.headers = {}
            self._idx = 0

        def __iter__(self):
            return self

        def __next__(self):
            if self._fail_after is not None and self._idx >= self._fail_after:
                raise urllib.error.URLError("mid-stream drop")
            if self._idx >= len(self._lines):
                raise StopIteration
            line = self._lines[self._idx]
            self._idx += 1
            return line

        def close(self):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    client = LlmClient(api_key="sk-test", max_retries=2, backoff_s=0.01)
    b_custom = replace(
        client.spec.backends[0],
        auth_header="X-Api-Key",
        auth_prefix="",
        user_agent="CustomUA/1.0",
    )
    client.spec = replace(client.spec, backends=(b_custom,))

    attempt_a = {"n": 0}
    seen_headers: dict[str, str] = {}

    def _open_retry_before_chunk(req, timeout=None, insecure=False):
        attempt_a["n"] += 1
        seen_headers.update({k.lower(): v for k, v in req.header_items()})
        if attempt_a["n"] == 1:
            raise urllib.error.HTTPError(
                req.full_url, 503, "busy", {"Retry-After": "0.01"}, io.BytesIO(b"busy")
            )
        return _FakeSSEStream([
            b'data: {"id":"cmpl_1","model":"served-x","choices":[{"delta":{"content":"hel"}}]}\n',
            b'data: {"id":"cmpl_1","choices":[{"delta":{"content":"lo"},"finish_reason":"stop"}]}\n',
            b'data: [DONE]\n',
        ])

    with cancellation.scope(lambda: False):
        with patch("little_crew.agent.llm._net.urlopen", side_effect=_open_retry_before_chunk):
            reply = client.chat("hi")
    assert attempt_a["n"] == 2
    assert reply.text == "hello"
    assert seen_headers.get("x-api-key") == "sk-test"
    assert seen_headers.get("user-agent") == "CustomUA/1.0"

    attempt_b = {"n": 0}

    def _open_fail_after_chunk(req, timeout=None, insecure=False):
        attempt_b["n"] += 1
        return _FakeSSEStream([
            b'data: {"id":"cmpl_2","choices":[{"delta":{"content":"partial"}}]}\n',
            b'data: {"id":"cmpl_2","choices":[{"delta":{"content":"more"}}]}\n',
        ], fail_after=1)

    with cancellation.scope(lambda: False):
        with patch("little_crew.agent.llm._net.urlopen", side_effect=_open_fail_after_chunk):
            with pytest.raises(LLMError):
                client.chat("hi")
    assert attempt_b["n"] == 1


def test_execution_routes_only_selected_backend_and_declared_video_modes(monkeypatch):
    from little_crew.compiler.router import route_execution
    from little_crew.models.spec import Backend, BackendKind, Capability, ModelSpec, TaskKind

    monkeypatch.setenv("LITTLE_CREW_REQUIRE_VERIFIED_LICENSE", "true")
    local = Backend(kind=BackendKind.HTTP, endpoint="http://127.0.0.1:8080")
    cloud = Backend(kind=BackendKind.HTTP, endpoint="https://fixture.invalid")
    model = ModelSpec("demo", "Demo", TaskKind.VIDEO_T2V, (local, cloud),
                      capability=Capability(video_modes=("video.i2v",)), license_id="sdxl-base-1.0")
    assert route_execution(model, cloud, TaskKind.VIDEO_I2V, channel="api") is cloud
    lan = Backend(kind=BackendKind.HTTP, endpoint="http://192.168.1.2:8100")
    lan_spec = ModelSpec("lan", "LAN", TaskKind.VIDEO_I2V, (lan,), license_id="sdxl-base-1.0")
    assert route_execution(lan_spec, lan, TaskKind.VIDEO_I2V, channel="local") is lan
    with pytest.raises(ValueError, match="通道"):
        route_execution(model, local, TaskKind.VIDEO_I2V, channel="api")
    with pytest.raises(ValueError, match="任务"):
        route_execution(model, cloud, TaskKind.VIDEO_REF2V)
    with pytest.raises(ValueError, match="任务"):
        route_execution(model, cloud, TaskKind.IMAGE_T2I)


def test_main_render_rejects_text_model_before_transport():
    from little_crew.runtime.run_options import pick_main_spec

    with pytest.raises(ValueError, match="任务"):
        pick_main_spec("deepseek-flash")


def test_text_only_model_rejects_image_before_transport(monkeypatch):
    from dataclasses import replace
    from unittest.mock import Mock
    from little_crew.agent import llm

    client = llm.LlmClient("deepseek-flash", api_key="fixture")
    client.spec = replace(client.spec, capability=replace(client.spec.capability, supports_reference_image=False))
    request = Mock()
    monkeypatch.setattr(llm._net, "urlopen", request)
    with pytest.raises(llm.LLMError, match="supports_reference_image"):
        client.chat_image("check", "AA==")
    request.assert_not_called()
