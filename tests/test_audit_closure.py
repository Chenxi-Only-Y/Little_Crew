"""Offline regressions for the December audit; only fixture data is used."""
from concurrent.futures import ThreadPoolExecutor
from email.message import Message
from io import BytesIO
import json
from pathlib import Path
from types import SimpleNamespace
from urllib.error import URLError

import pytest

from little_crew.api import provider_settings, server
from little_crew.runtime import (director_batch, director_context, director_dialogue, director_policy,
                                 model_gateway, storage_cleanup, video_h3_jobs, workspace_folders)
from little_crew.runtime.director_harness import DirectorBlocked
from little_crew.runtime.director_journal import DirectorJournal
from little_crew.runtime.run_registry import Run, RunRegistry, RunState
from test_director_sessions import board, create, message


@pytest.mark.parametrize("route", ["workspaces/prepare", "script-file/read", "previs/project"])
def test_local_workspace_api_denies_nonlocal_server(route):
    h = object.__new__(server._Handler)
    h.server = SimpleNamespace(server_address=("0.0.0.0", 1234))
    h.client_address = ("192.0.2.10", 1234)
    h.headers = Message()
    h.headers["Host"] = "workbench.example"
    h.headers["Content-Type"] = "application/json"
    h.headers["X-Little-Crew-Workspace"] = "1"
    from little_crew.runtime.previs_http import RENDER_HEADER
    if RENDER_HEADER not in h.headers:
        h.headers[RENDER_HEADER] = "1"
    h._send = lambda status, body: None
    assert not h._check_api_request("/v1/" + route, write=True)


def test_old_workspace_rename_ignores_unmanaged_files(tmp_path):
    item = tmp_path / "private"
    item.write_text("fixture")
    with pytest.raises(ValueError):
        workspace_folders.rename(tmp_path, "private", "renamed")
    assert item.read_text() == "fixture"


def test_keep_filter_cannot_remove_explicit_gate(board):
    api, ctx = board
    with pytest.raises(DirectorBlocked):
        director_batch.propose_batch_changes(api.director, ctx, [
            {"op": "remove", "keepArtifacts": ["shot.list"], "nodeId": "review.precompose:manual-review"}])
    assert not api.director._pending


@pytest.mark.parametrize("mode,disabled", [("chat", set()), ("orchestration", {"edit_canvas"})])
def test_disabled_tools_do_not_reach_handlers(monkeypatch, mode, disabled):
    def fake(*args, **kw):
        assert "edit_canvas" in kw["disabled_tools"]
        yield {"tool_calls": [{"id": "x", "function": {"name": "edit_canvas", "arguments": "{}"}}]}
    monkeypatch.setattr(director_dialogue, "_stream", fake)
    with pytest.raises(ValueError, match="禁用"):
        director_dialogue.run_dialogue(SimpleNamespace(director_workflow=True), "查看进度",
            lambda exchange, fit: {}, "", {"edit_canvas": lambda: pytest.fail("disabled")}, lambda e: None,
            mode=mode, disabled_tools=disabled)


def test_queue_deduplicates_and_drains_inline_responses(board):
    api, ctx = board
    session = create(api, ctx)
    worker = api.director_sessions
    active = (session["id"], "fixture")
    worker._active[active] = True
    try:
        for key in ("first", "first", "second", "third"):
            assert message(api, session, "你好", key=key)[0] == 202
        assert len(worker._queued[session["id"]]) == 3
        assert message(api, session, "不同的请求", key="first")[0] == 409
    finally:
        del worker._active[active]
    worker._drain_queue(session["id"])
    assert not worker._queued.get(session["id"])
    assert len([e for e in worker.state(session["id"])["recent"] if e["kind"] == "user"]) == 3


def test_memory_recovers_corruption_and_serializes_updates(tmp_path):
    path = tmp_path / "memory.json"
    path.write_bytes(b"{broken")
    assert director_context.read_memory(path) == {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda i: director_context.save_note(path, text=f"note-{i}"), range(8)))
    assert len(director_context.read_notes(path)) == 8
    assert next(tmp_path.glob("*.damaged-*")).read_bytes() == b"{broken"


def test_secret_not_forwarded_to_an_unbound_service(monkeypatch, tmp_path):
    monkeypatch.setenv("LITTLE_CREW_PROVIDERS_FILE", str(tmp_path / "providers.json"))
    monkeypatch.setenv("EXAMPLE_API_KEY", "fixture")
    monkeypatch.setattr(provider_settings, "_fetch", lambda *args: pytest.fail("unexpected network"))
    assert not provider_settings.probe_models({"baseUrl": "https://demo.example", "apiKeyEnv": "EXAMPLE_API_KEY",
                                               "protocol": "openai.chat"})["ok"]
    from little_crew.config import external_environment
    assert "EXAMPLE_API_KEY" not in external_environment()
    assert "sample123" not in director_policy.redact("密钥：sample123")


def test_media_is_protected_in_recovery_and_new_tables(tmp_path):
    names = [f"{n:032x}.png" for n in range(7)]
    run = Run("r", "engine-workflow", context={"image": names[0]}, receipts={"n": {"media": names[1]}})
    journal = DirectorJournal(tmp_path / "director.db")
    with journal.connect(write=True) as db:
        db.execute("INSERT INTO crew_threads VALUES ('a','s','v',0,?)", (names[2],))
        db.execute("INSERT INTO crew_memory VALUES ('p','e','t',?)", (names[3],))
        db.execute("INSERT INTO production_chains VALUES ('a','s','waiting',0,?)", (names[4],))
        db.execute("INSERT INTO season_tickets(ticket,session,binding,signature,expires) VALUES ('t','s',?,'x',0)", (names[5],))
        db.execute("INSERT INTO goals(id,session,version,phase,action_id,detail) VALUES ('a','s','v','p','b',?)", (names[6],))
    assert set(names) <= storage_cleanup.references([], {"version": 1, "boards": {}}, [run], journal)


def test_h3_connection_refusal_releases_marker(tmp_path, monkeypatch):
    monkeypatch.setattr(video_h3_jobs, "_endpoint", lambda: "http://127.0.0.1:1")
    def refused(*args):
        raise URLError(ConnectionRefusedError())
    monkeypatch.setattr(video_h3_jobs, "_open", refused)
    recorded = []
    with model_gateway.job_scope("n", lambda key, job: recorded.append(job)):
        video_h3_jobs.prepare(tmp_path, identity="n", size=(32,32), seconds=5, fps=24)
        with pytest.raises(ValueError, match="未连接"):
            video_h3_jobs.submit_or_resume(b"fixture", tmp_path / "movie", 5, 1)
    assert recorded[-1]["phase"] == "rejected"
    assert not list((tmp_path / "_h3_jobs").glob("*.txt"))


def test_h3_manually_resolve_only_unconfirmed_local_job(tmp_path):
    registry = RunRegistry(tmp_path / "state")
    digest = "a" * 64
    marker = video_h3_jobs._pending(tmp_path, digest)
    marker.parent.mkdir()
    job = {"phase": "unverified", "adapter": video_h3_jobs.PROTOCOL, "pending": digest}
    run = Run("r", "engine-workflow", state=RunState.FAILED, receipts={"n": job})
    registry._runs["r"] = run
    marker.write_text("accepted")
    with pytest.raises(ValueError):
        registry.resolve_local_submission("r", "n", tmp_path)
    marker.write_text("!unverified")
    registry.resolve_local_submission("r", "n", tmp_path)
    assert not marker.exists() and not run.unsettled_jobs()
    assert RunRegistry(tmp_path / "state").get("r").receipts["n"]["confirmedUnaccepted"]


def test_large_media_range_reads_only_requested_bytes(tmp_path):
    fixture = tmp_path / "fixture.mp4"
    fixture.write_bytes(b"0123456789")
    handler = object.__new__(server._Handler)
    handler.path = "/v1/workflow-media/fixture.mp4"
    handler.headers = {"Range": "bytes=2-4"}
    handler.wfile = BytesIO()
    handler.api = SimpleNamespace(web_root=None)
    result = {}
    handler.send_response = lambda code: result.update(status=code)
    handler.send_header = result.__setitem__
    handler.end_headers = lambda: None
    with fixture.open("rb") as file:
        handler._send_bytes(200, b"", source=file)
        assert file.tell() == 5
    assert handler.wfile.getvalue() == b"234" and result["status"] == 206
    assert result["Content-Range"] == "bytes 2-4/10"
