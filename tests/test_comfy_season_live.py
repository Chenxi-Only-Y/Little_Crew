"""No network access. Check the opt-in acceptance runner's transport and spend limits."""
import json
from pathlib import Path

import pytest


@pytest.fixture
def send(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools" / "experiments"))
    from comfy_season_live import guard_requests

    endpoint = "https://api.deepseek.com/chat/completions"
    guard = guard_requests(tmp_path, endpoint)

    def submit(text, vision=False, url=endpoint, **overrides):
        parts = [{"type":"text", "text":text}]
        if vision:
            parts.append({"type":"image_url", "image_url":{"url":"data:image/png;base64,test"}})
        request = {"model":"deepseek-flash", "messages":[{"role":"user", "content":parts}], **overrides}
        guard("urllib.Request", (url, json.dumps(request).encode(), {}, "POST"))
    return submit


def test_enforce_cumulative_caps_even_when_provider_times_out(send, tmp_path):
    for i in range(24):
        send(f"private test {i}")
    with pytest.raises(ValueError):
        send("extra")
    for i in range(10):
        send(f"private test {i}", vision=True)
    with pytest.raises(ValueError):
        send("extra", vision=True)
    receipts = list(tmp_path.glob("sent-*.json"))
    assert len(receipts) == 34
    assert all("private test" not in p.read_text("utf8") for p in receipts)


def test_block_wrong_model_replay_and_unapproved_endpoint(send, tmp_path):
    send("local", url="http://127.0.0.1:8188/prompt")
    for options in [{"n":2}, {"model":"another"}, {"url":"https://example.invalid/"},
                    {"url":"http://127.0.0.1:8188.example.invalid/"}]:
        with pytest.raises(ValueError):
            send("x", **options)
    assert not list(tmp_path.glob("sent-*.json"))
    send("one", vision=True)
    with pytest.raises(ValueError):
        send("one", vision=True)
    assert len(list(tmp_path.glob("sent-*.json"))) == 1
