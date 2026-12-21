import json
import ssl
import time
from base64 import b64encode
from email.message import Message
from threading import Condition
from urllib.error import HTTPError
from unittest.mock import Mock
from urllib.request import Request, urlopen

import pytest

from little_crew.api.server import ApiServer, RequestBodyError, _Handler, serve
from little_crew.api.settings import allow_api_origin


def test_api_origin_policy_and_normal_local_write(tmp_path, monkeypatch):
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path))
    monkeypatch.delenv("LITTLE_CREW_API_TOKEN", raising=False)
    assert allow_api_origin("127.0.0.1", "127.0.0.1", {"Host": "localhost:8792", "Origin": "http://localhost:8792"})
    assert not allow_api_origin("127.0.0.1", "127.0.0.1", {"Host": "localhost:8792", "Origin": "https://localhost:8792"})
    assert not allow_api_origin("127.0.0.1", "127.0.0.1", {"Host": "localhost:8792", "Origin": "https://example.invalid"})
    with pytest.raises(ValueError, match="LITTLE_CREW_API_TOKEN"):
        serve(host="0.0.0.0", port=0)
    server = serve(port=0, api=ApiServer())
    try:
        url = f"http://127.0.0.1:{server.server_port}"
        request = Request(url + "/v1/engine-plan",
                          data=json.dumps({"episodeId": "E01", "manual": True}).encode(),
                          headers={"Content-Type": "application/json", "Origin": url})
        with urlopen(request, timeout=4) as response:
            assert response.status == 200 and json.load(response)["episodeId"] == "E01"
    finally:
        server.shutdown()
        server.server_close()


def test_paginated_history_includes_canvas_runs_and_uses_canvas_controls(tmp_path, monkeypatch):
    from little_crew.runtime.run_registry import RunState

    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path))
    monkeypatch.delenv("LITTLE_CREW_API_TOKEN", raising=False)
    api = ApiServer()
    episode = api.runs.create("episode")
    episode.result = {"title": "短片", "scenes": ["large payload"]}
    canvas = api.runs.create("engine-workflow")
    archived = api.runs.create("engine-workflow")
    archived.state = RunState.INTERRUPTED
    archived.created_at = time.time() - 91 * 86400
    control = {"state": "running", "pauseEffective": False}
    api.engine_workflows.controls[canvas.run_id] = (Condition(), control)
    server = serve(port=0, api=api)
    try:
        url = f"http://127.0.0.1:{server.server_port}/v1/runs"
        with urlopen(url + "?limit=1", timeout=4) as response:
            first = json.load(response)
        assert first["nextOffset"] == 1
        assert [(row["runId"], row["kind"]) for row in first["runs"]] == [(canvas.run_id, "engine-workflow")]
        with urlopen(url + "?limit=1&offset=1", timeout=4) as response:
            second = json.load(response)
        assert second["nextOffset"] is None
        assert second["runs"][0]["result"] == {"title": "短片", "episodeId": None}
        with urlopen(url + "?archive=1", timeout=4) as response:
            assert [run["runId"] for run in json.load(response)["runs"]] == [archived.run_id]
        with urlopen(url + "/" + archived.run_id, timeout=4) as response:
            assert json.load(response)["state"] == RunState.INTERRUPTED
        with pytest.raises(HTTPError) as invalid:
            urlopen(url + "?limit=0", timeout=4)
        assert invalid.value.code == 400
        invalid.value.close()
    finally:
        server.shutdown()
        server.server_close()

    path = f"/v1/runs/{canvas.run_id}"
    assert api.route("POST", path + "/pause", {}) == (200, {"state": "paused"})
    status = api.route("GET", path, {})[1]
    assert status["pauseRequested"] and not status["paused"]
    control["pauseEffective"] = True
    assert api.route("GET", path, {})[1]["paused"]
    assert api.route("POST", path + "/resume", {}) == (200, {"state": "running"})


def test_https_browser_auth_covers_workbench_and_events(tmp_path, monkeypatch):
    crypto = pytest.importorskip("cryptography.x509")
    from datetime import UTC, datetime, timedelta
    from ipaddress import ip_address

    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    secret = "fixture-browser-token"
    monkeypatch.setenv("LITTLE_CREW_API_TOKEN", secret)
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text("<html>Fixture workbench</html>", encoding="utf-8")
    with pytest.raises(ValueError, match="TLS"):
        serve(host="0.0.0.0", port=0, web_root=web)

    key = ec.generate_private_key(ec.SECP256R1())
    name = crypto.Name([crypto.NameAttribute(crypto.oid.NameOID.COMMON_NAME, "Fixture workbench")])
    now = datetime.now(UTC)
    cert = (crypto.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(crypto.random_serial_number()).not_valid_before(now - timedelta(minutes=1))
            .not_valid_after(now + timedelta(minutes=5))
            .add_extension(crypto.SubjectAlternativeName([crypto.IPAddress(ip_address("127.0.0.1"))]), critical=False)
            .sign(key, hashes.SHA256()))
    cert_path, key_path = tmp_path / "fixture-cert.pem", tmp_path / "fixture-key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                          serialization.NoEncryption()))
    api = ApiServer(web_root=web)
    run = api.runs.create("episode")
    api.runs.abort_pending(run.run_id)
    trust = ssl.create_default_context(cafile=str(cert_path))
    basic = "Basic " + b64encode(f"little-crew:{secret}".encode()).decode()
    server = serve(port=0, api=api, tls_cert=cert_path, tls_key=key_path)
    try:
        base = f"https://127.0.0.1:{server.server_port}"
        for route in ("/", f"/v1/runs/{run.run_id}/events"):
            with pytest.raises(HTTPError) as unauthorized:
                urlopen(base + route, context=trust, timeout=4)
            assert unauthorized.value.code == 401
            assert unauthorized.value.headers["WWW-Authenticate"].startswith("Basic ")
            unauthorized.value.close()
            req = Request(base + route, headers={"Authorization": basic, "Origin": base})
            with urlopen(req, context=trust, timeout=4) as response:
                assert response.status == 200
                assert (b"Fixture workbench" in response.read() if route == "/"
                        else response.headers.get_content_type() == "text/event-stream")
        req = Request(base + "/v1/runs", headers={"Authorization": basic, "Origin": "https://other.invalid"})
        with pytest.raises(HTTPError) as forbidden:
            urlopen(req, context=trust, timeout=4)
        assert forbidden.value.code == 403
        forbidden.value.close()
    finally:
        server.shutdown()
        server.server_close()

    server = serve(port=0, api=api)
    try:
        plain = f"http://127.0.0.1:{server.server_port}/v1/runs"
        with pytest.raises(HTTPError) as unsupported:
            urlopen(Request(plain, headers={"Authorization": basic}), timeout=4)
        assert unsupported.value.code == 401 and not unsupported.value.headers.get("WWW-Authenticate")
        unsupported.value.close()
        with urlopen(Request(plain, headers={"Authorization": f"Bearer {secret}"}), timeout=4) as response:
            assert response.status == 200
    finally:
        server.shutdown()
        server.server_close()


def test_output_scope_compares_windows_long_path_aliases_without_weakening_boundary():
    from pathlib import PureWindowsPath

    from little_crew.config import path_scope_key

    root = PureWindowsPath(r"D:\test\outputs")
    target = PureWindowsPath(r"\\?\D:\test\outputs\_engine_cache")
    sibling = PureWindowsPath(r"\\?\D:\test\other\_engine_cache")
    assert path_scope_key(target).relative_to(path_scope_key(root)) == PureWindowsPath("_engine_cache")
    assert not path_scope_key(sibling).is_relative_to(path_scope_key(root))
    assert path_scope_key(PureWindowsPath(r"\\?\UNC\server\share\outputs")) == PureWindowsPath(r"\\server\share\outputs")


def test_compare_promote_requires_successful_playable_unvetoed_run(tmp_path, monkeypatch):
    from little_crew.runtime.run_registry import RunState

    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    api = ApiServer()
    run = api.runs.create("episode")
    api.compares["fixture"] = {"groupId": "fixture", "baseDir": str(tmp_path), "runs": {"a": run.run_id}, "chosen": ""}
    path = "/v1/compare/fixture/promote"

    assert api.route("POST", path, {"side": "b"})[0] == 409
    assert api.route("POST", path, {"side": "a"})[0] == 409
    run.state = RunState.FAILED
    assert api.route("POST", path, {"side": "a"})[0] == 409
    run.state = RunState.SUCCEEDED
    run.result = {"ok": True, "playable": True, "sceneVeto": True}
    assert api.route("POST", path, {"side": "a"})[0] == 409
    assert not (tmp_path / "chosen.json").exists()

    run.result["sceneVeto"] = False
    assert api.route("POST", path, {"side": "a"})[0] == 200
    assert json.loads((tmp_path / "chosen.json").read_text(encoding="utf-8"))["runId"] == run.run_id


def test_request_reader_keeps_body_limits_and_restores_socket_timeout():
    handler = object.__new__(_Handler)
    handler.headers = Message()
    handler.headers["Content-Length"] = "2"
    handler.connection = Mock()
    handler.rfile = Mock()
    with pytest.raises(RequestBodyError) as limit:
        handler._read_body(1)
    assert limit.value.status == 413
    handler.rfile.read1.assert_not_called()

    handler.rfile.read1.side_effect = TimeoutError
    with pytest.raises(RequestBodyError) as timed_out:
        handler._read_body(2)
    assert timed_out.value.status == 408
    handler.connection.settimeout.assert_called_with(handler.timeout)


@pytest.mark.parametrize("params", [{"width": -1}, {"height": 0}, {"steps": 8.5}, {"width": True}])
def test_shot_image_ir_checks_numbers_in_both_request_forms(tmp_path, monkeypatch, params):
    from little_crew.ir.image_request import image_request_ir

    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path))
    api = ApiServer()
    body = {"prompt": "a test scene", **params}
    for request in (body, {"ir": image_request_ir(body)}):
        status, result = api.route("POST", "/v1/shot", request)
        assert status == 400 and "必须是" in result["error"]
