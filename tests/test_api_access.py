import json
from email.message import Message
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
