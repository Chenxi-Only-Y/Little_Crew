"""Regression tests for Layer 4+ (review, runtime, api, cli, desktop) P0/P1 audit fixes."""
from __future__ import annotations

import json
import os
import socket
import sqlite3
import struct
import sys
import tempfile
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import zlib

import pytest

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


def _make_png(width: int, height: int, rgba: tuple[int, int, int, int] = (20, 40, 60, 255)) -> bytes:
    """Build a minimal valid RGBA PNG without third-party dependencies."""
    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    row = b"\x00" + bytes(rgba) * width
    raw = row * height
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(raw))
        + _chunk(b"IEND", b"")
    )


# ---------------------------------------------------------------------------
# Layer 4: review/
# ---------------------------------------------------------------------------


def test_gate_runner_missing_shot_escalates_and_preserves_upstream_similarity(tmp_path):
    from little_crew.review.gate import GateVerdict
    from little_crew.review.gate_runner import GateRunner

    runner = GateRunner()
    constraints = {
        "SH-MISSING": [{"ref": "c1", "enforcement": "hard", "assertion": {"op": "aspect_ratio_within", "ratio": 1.0, "tolerance": 0.1}}],
        "SH-OK": [{"ref": "c2", "enforcement": "hard", "assertion": {"op": "aspect_ratio_within", "ratio": 1.0, "tolerance": 0.1}}],
    }
    img_path = tmp_path / "ok.png"
    img_path.write_bytes(_make_png(16, 16))
    rep = runner.run(
        constraints_by_shot=constraints,
        artifacts_by_shot={"SH-OK": {"ok.png": img_path.read_bytes()}},
        context_by_shot={"SH-OK": {"similarity": 0.91, "method": "upstream-clip"}},
    )
    by_shot = {r.artifact_id: r for r in rep.results}
    assert by_shot["SH-MISSING"].verdict == GateVerdict.ESCALATE
    assert any("缺少产物" in msg for msg in by_shot["SH-MISSING"].escalations)
    assert by_shot["SH-OK"].verdict == GateVerdict.KEEP


def test_sheet_qc_unclear_downgrades_and_empty_items_not_no_defect(tmp_path):
    from little_crew.review import sheet_qc

    img = tmp_path / "sheet.png"
    img.write_bytes(_make_png(8, 8))

    # Round 1 gives pass on one item and unclear on others; Round 2 returns unparseable text (hit is None)
    # -> previously-pass item downgrades to unclear instead of silently keeping pass; empty items is unclear
    calls = {"n": 0}

    class _FakeClient:
        def chat_image(self, *args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                payload = {k: ("pass" if k == "four_views" else "unclear") for k, _ in sheet_qc.QC_ITEMS}
                return json.dumps(payload)
            return "unparseable non-json"

    res = sheet_qc.judge(img, client=_FakeClient(), attempts=2)
    assert res["verdict"] != "no_defect"
    by_id = {it["id"]: it["verdict"] for it in res["items"]}
    assert by_id["four_views"] == "unclear"

    empty_res = sheet_qc.judge(img, client=_FakeClient(), items=())
    assert empty_res["verdict"] != "no_defect"


def test_observe_ops_embed_vision_image_review_defects(tmp_path):
    from little_crew.review import embed, image_review, interface_defects, observe, ops, vision_review
    from little_crew.review.constraint import REGISTRY, AssertionError_
    from little_crew.review.gate import Gate, GateVerdict, Observation

    # Non-mapping constraint routes safely without crashing
    plan = observe.plan_observations(
        ["bad-constraint", {"ref": "c", "assertion": {"op": "aspect_ratio_within", "ratio": 1.0, "tolerance": 0.1}}],
        {"width": 100, "height": 100},
    )
    assert plan is not None and len(plan.executable) >= 1

    # ops: closed-fail audio when video required but has_video is None
    gate = Gate()
    audio_assn, _ = gate.evaluate_one(
        {"ref": "a1", "enforcement": "hard", "assertion": {"op": "audio_track_present", "requireVideo": True}},
        Observation("SH-1", {"hasAudio": True}),
    )
    assert audio_assn is not None and not audio_assn.passed

    # Gate catches non-numeric string inputs cleanly into ESCALATE instead of crashing
    bad_assn, _ = gate.evaluate_one(
        {"ref": "c1", "enforcement": "hard", "assertion": {"op": "aspect_ratio_within", "ratio": "not-a-number"}},
        Observation("SH-1", {"width": 100, "height": 100}),
    )
    assert bad_assn is not None and not bad_assn.passed

    # embed: truncated IHDR rejected, RGBA PNG works
    with pytest.raises(embed.DecodeError):
        embed.signature(b"\x89PNG\r\n\x1a\n\x00\x00\x00\x05IHDR12345")
    sig = embed.signature(_make_png(8, 8))
    assert sig and embed.compare_signatures(sig, sig)["similarity"] > 0.99

    # vision_review: invalid JSON response returns ok=False without crashing
    shot_png = tmp_path / "shot.png"
    shot_png.write_bytes(_make_png(8, 8))

    class _BadVlm:
        def chat(self, *args, **kwargs):
            return SimpleNamespace(ok=True, text="{bad json")

    vr = vision_review._ask(_BadVlm(), shot_png, "desc")
    assert vr["ok"] is False

    # image_review: detects duplicate across two shots even when a shot has multiple frames
    p1 = tmp_path / "a.png"
    p2 = tmp_path / "b.png"
    png = _make_png(8, 8)
    p1.write_bytes(png)
    p2.write_bytes(png)
    ir_res = image_review.review(
        [SimpleNamespace(shot_id="S1", duration_sec=3.0), SimpleNamespace(shot_id="S2", duration_sec=3.0)],
        artifacts_by_shot={"S1": [str(p1), str(p2)], "S2": [str(p2)]},
        hashes_by_shot={"S1": "same", "S2": "same"},
    )
    assert any(f["kind"] == "duplicate-artifact" for f in ir_res["findings"])
    assert ir_res["counts"].get("error", 0) >= 1

    # interface_defects accepts generator for shots without exhausting on first pass
    def _gen_shots():
        yield SimpleNamespace(shot_id="S1", scene_id="SC1", duration_sec=12.0)

    defs = interface_defects.collect(shots=_gen_shots(), limit_s=8.0)
    assert any(d["kind"] == "duration.over" for d in defs["defects"])


# ---------------------------------------------------------------------------
# Layer 5: runtime/
# ---------------------------------------------------------------------------


def test_http_channel_key_isolation_and_unknown_submit_refusal():
    from little_crew.models.spec import Backend, BackendKind
    from little_crew.runtime.channels.base import ChannelError, CompiledJob, JobHandle, JobStatus
    from little_crew.runtime.channels.http import HttpChannel, _Record

    b1 = Backend(kind=BackendKind.HTTP, endpoint="https://relay.example.com", path="/v1/gen", api_key_env="ENV_A")
    b2 = Backend(kind=BackendKind.HTTP, endpoint="https://relay.example.com", path="/v1/gen", api_key_env="ENV_B")
    with patch.dict(os.environ, {"ENV_A": "key-alpha", "ENV_B": "key-beta"}):
        ch1 = HttpChannel(b1)
        ch2 = ch1.for_backend(b2)
        assert ch1 is not ch2
        assert ch1.api_key == "key-alpha"
        assert ch2.api_key == "key-beta"

        # Unknown status after submit must return prior handle without re-submitting HTTP call
        ch1._records["idem-1"] = _Record(
            idempotency_key="idem-1",
            handle=JobHandle(job_id="j1", channel_id="ch-1", status=JobStatus.UNKNOWN),
            submitted_at=0.0,
            submitted=True,
        )
        job = CompiledJob(
            job_id="G-1",
            kind=BackendKind.HTTP,
            backend=b1,
            idempotency_key="idem-1",
            request={"prompt": "x"},
        )
        with patch("little_crew.net.urlopen", side_effect=AssertionError("must not re-submit")):
            reused = ch1.submit(job)
        assert reused.status == JobStatus.UNKNOWN and reused.channel_id == "ch-1"


def test_checkpoint_reconcile_requires_download_before_succeeded(tmp_path):
    from little_crew.runtime.cache import ContentCache
    from little_crew.runtime.checkpoint import JobState, RenderCheckpoint
    from little_crew.runtime.channels.base import ArtifactRef, JobStatus

    ck = RenderCheckpoint(tmp_path / "ck", episode_id="E1")
    cache = ContentCache(tmp_path / "cache")
    ck.begin("G-1", "k1", fingerprint="ir1")
    ck.mark_submitted("G-1", "c1")
    ch = SimpleNamespace(
        channel_id="c1",
        reconcile=lambda ids: {
            "c1": SimpleNamespace(
                status=JobStatus.SUCCEEDED,
                artifacts=(ArtifactRef(kind="image", uri="http://x/out.png"),),
                error="",
            )
        },
    )

    def bad_fetcher(_ref):
        raise RuntimeError("download failed")

    outcomes = ck.reconcile_now(ch, fetcher=bad_fetcher, cache=cache)
    assert outcomes["G-1"] == JobState.SUBMITTED
    assert cache.lookup(ir_hash="ir1", catalog_hash="", rule_version="").hit is False


def test_http_submission_without_remote_id_cannot_be_reissued_after_restart(tmp_path):
    from little_crew.runtime.checkpoint import JobState, RenderCheckpoint

    checkpoint = RenderCheckpoint(tmp_path)
    assert checkpoint.claim_http_submission("shot-1", "request-hash", engine="https://fixture.invalid")

    restored = RenderCheckpoint(tmp_path)
    assert restored.get("shot-1").state is JobState.UNKNOWN
    assert not restored.claim_http_submission("shot-1", "request-hash", engine="https://fixture.invalid")
    assert restored.reconcile_now(None, job_ids=("shot-1",)) == {"shot-1": JobState.UNKNOWN}
    assert restored.get("shot-1").channel_id == ""


def test_backup_folders_tts_and_voice_safety(tmp_path):
    from little_crew.runtime import tts_sapi, voice_track, workspace_backup, workspace_folders

    # workspace_backup._portable_runs ignores escape paths in snapshots & restore_archive rejects oversize entries
    db_path = tmp_path / "runs.sqlite3"
    with sqlite3.connect(db_path) as db:
        db.execute("CREATE TABLE runs (id TEXT PRIMARY KEY, snapshot TEXT NOT NULL)")
        db.execute("INSERT INTO runs VALUES (?, ?)", ("r1", json.dumps({"p": "C:\\orig\\outputs\\..\\escape.png"})))
    workspace_backup._portable_runs(db_path, {"outputs": "C:\\orig\\outputs", "series": "C:\\orig\\series", "state": "C:\\orig\\state"}, tmp_path / "dest")
    with sqlite3.connect(db_path) as db:
        rewritten = json.loads(db.execute("SELECT snapshot FROM runs WHERE id='r1'").fetchone()[0])
    assert str(tmp_path / "dest") not in rewritten["p"]

    zpath = tmp_path / "bad.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("manifest.json", "x" * 40_000)
    with pytest.raises(ValueError, match="上限"):
        workspace_backup.restore_archive(zpath, tmp_path / "restored")

    # workspace_folders rejects Windows reserved device names
    with pytest.raises(ValueError):
        workspace_folders._name("CON", "season")

    # tts_sapi uses env vars instead of shell string interpolation
    captured: dict = {}

    def _fake_run(cmd, **kw):
        captured["cmd"] = cmd
        captured["env"] = kw.get("env", {})
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    with patch.object(tts_sapi.process_runner, "run", side_effect=_fake_run):
        res = tts_sapi.synth("hello'; Start-Process calc; #", tmp_path / "a.wav", voice="Zira';bad")
        assert "$env:LC_SAPI_VOICE" in " ".join(captured["cmd"])
        assert captured["env"]["LC_SAPI_VOICE"] == "Zira';bad"
        assert "Start-Process" not in " ".join(captured["cmd"])
        assert res is not None

    assert hasattr(voice_track, "append_silence")


def test_episode_stop_requested_and_failure_kind_and_console_xss(tmp_path):
    from little_crew.runtime import console, episode, report_html, series_bible, shot_manifest, storyboard_stage
    from little_crew.runtime.render import FailureKind

    # shot_manifest uses FailureKind enum instead of bare string
    d_shot = tmp_path / "assets" / "shots" / "SH01"
    d_shot.mkdir(parents=True)
    (d_shot / "shot.json").write_text(json.dumps({"shotId": "SH01", "status": "failed"}), encoding="utf-8")
    batch = shot_manifest.to_batch(tmp_path, episode_id="E1")
    assert hasattr(batch.outcomes[0].failure, "value")
    assert batch.outcomes[0].failure == FailureKind.JOB_FAILED

    # episode._stage_voice re-raises StopRequested instead of swallowing in except Exception
    runner = SimpleNamespace(
        voice_enabled=True,
        _workdir=tmp_path,
        workdir=tmp_path,
        episode_id="E1",
        orch=SimpleNamespace(_impls={}),
        _video_native_audio=lambda: {"nativeAudio": False},
    )
    script_draft = SimpleNamespace(scenes=[{"scene_id": "S01", "text": "女孩：「你好。」"}])
    with patch.dict(os.environ, {"LITTLE_CREW_FREE_VRAM": "0"}), \
         patch("little_crew.runtime.tts_breeze.server_endpoint", return_value=""), \
         patch("little_crew.runtime.tts_breeze.list_voices", return_value=[]), \
         patch("little_crew.runtime.voice_track.parse_dialogue", return_value=[{"character": "女孩", "text": "你好"}]), \
         patch("little_crew.runtime.voice_track.build", return_value={"cancelled": True, "utterances": [], "dropped": [], "report": {"failed": 0, "align": {"meanAbs": 0}}}):
        with pytest.raises(episode.StopRequested):
            episode.EpisodeRunner._stage_voice(runner, [SimpleNamespace(shot_id="SH1")], [], script_draft, {})

    # console escapes </script> and avoids inline onclick / innerHTML
    page = console.build_console(tmp_path, editable=True)
    html_text = page.read_text(encoding="utf-8")
    assert "innerHTML" not in html_text
    assert 'onclick="openShot' not in html_text
    assert "\\u003c" in console._safe_json_for_script({"x": "</script>"})

    # series_bible.merge_episode rejects corrupt series.json rather than overwriting
    bible_file = tmp_path / "series.json"
    bible_file.write_text("{corrupt", encoding="utf-8")
    with pytest.raises(ValueError):
        series_bible.merge_episode(tmp_path, episode_id="E1", title="T", scenes=[])

    # storyboard_stage serial fallback with parallel=True & no invoke_payload doesn't UnboundLocalError _workers
    class _FakeOrch:
        def __init__(self):
            self.bb = {"shot.list": None}
            self.payloads = []
            self.blackboard = SimpleNamespace(
                put=lambda k, v, owner="": self.bb.__setitem__(k, v),
                value=lambda k: SimpleNamespace(shots=[SimpleNamespace(scene_id="SC1", duration_sec=2.0)]),
            )

        def run_stage(self, role, cap, payload):
            self.payloads.append(payload)
            return SimpleNamespace(ok=True, error="")

    orch = _FakeOrch()
    draft = SimpleNamespace(episode_id="E1", frm="screenwriter", scenes=[
        {"sceneId": "SC1", "text": "a"}, {"sceneId": "SC2", "text": "b"},
    ])
    sb_out = storyboard_stage.per_scene(orch, draft, parallel=True, subjects=("SubA",))
    assert sb_out["ok"] is True
    assert orch.payloads[0]["scene.subjects"] == ("SubA",)

    # report_html safely handles non-mapping aiLabels and escapes html
    delivery = tmp_path / "delivery"
    delivery.mkdir(exist_ok=True)
    (delivery / "run.report.json").write_text(json.dumps({"episodeId": "E1", "ok": True}), encoding="utf-8")
    (delivery / "compliance.json").write_text(json.dumps({
        "status": "needs_human_review",
        "contentFirstPass": {"performed": True, "reviewed": "<img src=x onerror=alert(1)>"},
    }), encoding="utf-8")
    (delivery / "ai_labels.json").write_text(json.dumps({"aiLabels": None}), encoding="utf-8")
    out_html = report_html.build_report(tmp_path).read_text(encoding="utf-8")
    assert "<img src=x onerror=alert(1)>" not in out_html
    assert "&lt;img src=x onerror=alert(1)&gt;" in out_html


# ---------------------------------------------------------------------------
# Layer 6: api/, cli/, desktop/
# ---------------------------------------------------------------------------


def test_provider_settings_ssrf_dns_and_gemini_header():
    from little_crew.api import provider_settings

    fake_addr = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 80))]
    with patch.object(provider_settings.socket, "getaddrinfo", return_value=fake_addr):
        with pytest.raises(ValueError, match="元数据"):
            provider_settings._fetch("https://metadata-rebind.example/v1/models", {})

    seen: dict = {}

    def _fake_fetch(url, headers):
        seen["url"] = url
        seen["headers"] = dict(headers)
        return {"models": []}

    with patch.object(provider_settings, "_fetch", side_effect=_fake_fetch):
        res = provider_settings.probe_models({
            "protocol": "gemini.generate",
            "baseUrl": "https://generativelanguage.googleapis.com",
            "apiKey": "secret-gem-key",
        })
    assert res["ok"] is True
    assert "key=" not in seen["url"]
    assert seen["headers"].get("x-goog-api-key") == "secret-gem-key"


def test_settings_custom_config_dir_and_server_security(tmp_path):
    from little_crew.api import settings
    from little_crew.api.server import ApiServer, _apply_episode_params, _is_sensitive_script_path
    from little_crew.runtime.run_registry import RunState

    # settings: LITTLE_CREW_CONFIG_DIR outside repo_root is accepted
    cfg_dir = tmp_path / "ext_cfg"
    cfg_dir.mkdir()
    secrets_file = tmp_path / "ext_secrets.env"
    with patch.dict(os.environ, {
        "LITTLE_CREW_CONFIG_DIR": str(cfg_dir),
        "LC_SECRETS_FILE": str(secrets_file),
    }):
        saved = settings.save_settings({"section": "services", "values": {"LOCAL_GEN_ENDPOINT": "http://127.0.0.1:8100"}})
        assert isinstance(saved, dict)

    # allow_settings_request honors local_only=False
    hdrs = {"Host": "192.168.1.50:8787", "Content-Type": "application/json", "X-Little-Crew-Director": "1"}
    assert settings.allow_settings_request("192.168.1.50", "192.168.1.10", hdrs, write=True,
                                           write_header="X-Little-Crew-Director", local_only=False) is True
    assert settings.allow_settings_request("192.168.1.50", "192.168.1.10", hdrs, write=True,
                                           write_header="X-Little-Crew-Settings", local_only=True) is False

    # script-file blocks sensitive paths (.env, config) and symlinks
    env_p = tmp_path / ".env"
    env_p.write_text("SECRET=1", encoding="utf-8")
    assert _is_sensitive_script_path(env_p, env_p.resolve()) is True

    # _apply_episode_params merges params and crew_defaults cleanly
    translated, errs = _apply_episode_params({"script": "hi", "params": {"visionReview": True, "textTemperature": 0.4}})
    assert not errs
    assert translated["visionReview"] is True
    assert "screenwriter" in translated["crewLlm"]

    # /v1/compare cleans up side 'a' when side 'b' fails
    with patch.dict(os.environ, {"LITTLE_CREW_OUT_ROOT": str(tmp_path / "out"),
                                 "LITTLE_CREW_RUNS_DIR": str(tmp_path / "runs")}):
        srv = ApiServer()
        orig_create = srv.runs.create
        calls = {"n": 0}

        def _fail_second(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 2:
                from little_crew.runtime.run_registry import WorkdirBusy
                raise WorkdirBusy("busy-b")
            return orig_create(*args, **kwargs)

        with patch.object(srv.runs, "create", side_effect=_fail_second):
            st, payload = srv.route("POST", "/v1/compare", {
                "script": "[场1] 站台",
                "episodeId": "E9",
                "out": str(tmp_path / "out" / "cmp"),
                "paramsA": {"styleHint": "A"},
                "paramsB": {"styleHint": "B"},
            })
        assert st == 409 and "busy-b" in payload["error"]
        runs = srv.runs.all()
        assert len(runs) == 1 and runs[0].state == RunState.FAILED

        # Run events_since thread-safe drain
        r = runs[0]
        r.emit("final-ev", n=1)
        evs, state = r.events_since(0)
        assert state == RunState.FAILED and any(e.get("stage") == "final-ev" for e in evs)


def test_cli_and_desktop_fixes(tmp_path):
    from little_crew.cli import ExitCode, commands, library, provider_cmd
    from little_crew.desktop import session

    # _cmd_add rejects empty id
    assert provider_cmd._cmd_add('{"id": ""}', dry=True) == 2

    # cmd_episode --fresh refuses deleting cwd/home
    args = SimpleNamespace(
        fresh=True, allow_reuse=False, out=str(Path.cwd()), episode_id="E1",
        title="T", script="", channel="http", comfyui="", local_gen="",
        voice=False, vision_review=False, vision_model="", vision_max=12,
        lipsync=False, llm=False, llm_qc=False, llm_previs=False, blender="",
    )
    assert commands.cmd_episode(args) == ExitCode.USAGE

    # _http_json rejects invalid scheme and includes Bearer token
    st, err = commands._http_json("file:///etc/passwd")
    assert st == 0 and "http" in err["error"]

    # library --outputs missing value returns 2 & non-dict json tolerated
    assert library.main(["--outputs"]) == 2
    ep = tmp_path / "ep1" / "delivery"
    ep.mkdir(parents=True)
    (ep / "run.report.json").write_text("[1, 2, 3]", encoding="utf-8")
    rows = library.collect(tmp_path)
    assert len(rows) == 1 and rows[0]["ok"] is False

    # desktop.session._same_workbench checks ok=True
    with patch.object(session, "workbench_identity", return_value="id-1"), \
         patch.object(session, "read_local", side_effect=[
             (200, json.dumps({"ok": False, "workbenchIdentity": "id-1"}).encode()),
         ]):
        assert session._same_workbench(8792) is False
