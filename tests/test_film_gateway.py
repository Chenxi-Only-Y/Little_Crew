"""OpenFilm local gateway and constrained native ACP checks, no cloud."""
import json
import http.client
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from little_crew.runtime import film_editor, film_gateway as gw, openfilm_pi as pi


def request(info, route="/responses", *, token=None, origin=None, **params):
    conn = http.client.HTTPConnection("127.0.0.1", urlsplit(info["url"]).port, timeout=4)
    headers = {"Authorization": "Bearer " + (token or info["token"]), "Content-Type": "application/json"}
    if origin:
        headers["Origin"] = origin
    try:
        data = None if route == "/models" else json.dumps({"model": gw.ALIAS, "input": "hello", **params})
        conn.request("GET" if data is None else "POST", "/v1" + route, body=data, headers=headers)
        res = conn.getresponse()
        return res.status, res.read().decode()
    finally:
        conn.close()


def test_private_session_caps_and_revoke(monkeypatch):
    class Client:
        def require_license(self, **kw):
            assert kw["vision"]
        def chat(self, prompt, **kw):
            assert self.model_parameters["maxTokens"] <= 4096
            return SimpleNamespace(text="剪辑建议")
    monkeypatch.setattr(film_editor, "_client", lambda model: Client())
    opts = dict(action="gateway_open", model="fixture", maxCalls=2)
    with pytest.raises(ValueError):
        gw.manage(opts)
    info = gw.manage(dict(**opts, confirmModelUse=True))
    try:
        assert "token" not in gw.manage(dict(action="gateway_status"))
        assert request(info, token="other")[0] == 403
        assert request(info, origin="http://localhost")[0] == 403
        assert request(info, model="other")[0] == 400
        assert request(info, "/models")[0] == 200
        code, data = request(info, stream=True, max_output_tokens=100000)
        assert code == 200 and "response.completed" in data and "剪辑建议" in data
        code, data = request(info, "/chat/completions", input="test")
        assert code == 200 and json.loads(data)["choices"][0]["message"]["content"] == "剪辑建议"
        assert request(info)[0] == 403
        assert gw.manage(dict(action="gateway_status"))["remaining"] == 0
        old = gw._public
        gw.manage(dict(**opts, confirmModelUse=True))
        assert not old.alive()
    finally:
        gw.manage(dict(action="gateway_close"))
    assert not gw.manage(dict(action="gateway_status"))["active"]


def test_no_download_or_arbitrary_tools():
    with pytest.raises(ValueError):
        gw._messages({"input": [{"role": "user", "content": [{"type": "input_image", "image_url": "https://invalid"}]}]})
    with pytest.raises(ValueError):
        gw._messages({"input": [{"type": "function_call", "name": "powershell"}]})
    answer = json.loads(gw._response(gw.Write('{"cuts":[]}'), False, False))
    assert answer["output"][0]["name"] == "write"
    assert json.loads(answer["output"][0]["arguments"])["path"] == "cuts.json"


def test_native_must_write_and_verify(monkeypatch):
    task = pi.Task(None)
    client = pi.PiClient(SimpleNamespace(chat_image=lambda *a: '{"cuts":[]}'), task)
    def launch(folder, session, *args):
        result = session.respond(dict(input=[dict(role="user", content=[dict(text="brief")])], tools=[dict(name="write")]))
        assert result.content == '{"cuts":[]}'
        (folder / "cuts.json").write_text("changed", "utf8")
    monkeypatch.setattr(pi, "_launch", launch)
    with pytest.raises(ValueError, match="校验失败"):
        client.chat_image("brief", "image")
    task.stopped.set()
    with pytest.raises(ValueError, match="已停止"):
        client.chat_image("brief", "image")
