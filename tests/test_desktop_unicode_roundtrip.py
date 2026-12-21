"""Transport-level regressions found running the Windows speech and ComfyUI adapters."""
import os
import subprocess
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

from little_crew.models.spec import Backend, BackendKind
from little_crew.runtime import tts_sapi
from little_crew.runtime.channels.base import JobHandle, JobStatus
from little_crew.runtime.channels.comfy import ComfyChannel


@pytest.mark.parametrize("prompt_id", ["从未提交过的-id", "a b?x#7", "a/b+%&q", "a-01"])
def test_comfy_prompt_id_round_trip(monkeypatch, prompt_id):
    ch = ComfyChannel(Backend(kind=BackendKind.COMFYUI, endpoint="http://127.0.0.1:8188"))
    paths = []

    def history(path, **kwargs):
        paths.append(path)
        return {}

    monkeypatch.setattr(ch, "_get_json", history)
    monkeypatch.setattr(ch, "_queue_ids", lambda: (set(), set()))
    handle = JobHandle(job_id="local", channel_id=prompt_id, status=JobStatus.PENDING)
    ch.poll(handle)
    assert ch.reconcile([prompt_id]) == {}
    assert len(paths) == 3 and paths[0] == paths[-1] and paths[1] == "/history"
    path = paths[0]
    assert path.isascii() and path.count("/") == 2 and "?" not in path and "#" not in path
    assert unquote(path.split("/")[-1]) == prompt_id


@pytest.mark.parametrize("key", ["images","gifs","videos","audio"])
def test_comfy_file_query_round_trip(key):
    ch = ComfyChannel(Backend(kind=BackendKind.COMFYUI, endpoint="http://127.0.0.1:8188"))
    handle = JobHandle(job_id="local", channel_id="prompt", status=JobStatus.SUCCEEDED)
    file = dict(filename="初稿 #3&夜景+1.png", subfolder="第一季/主角 100%", type="output")
    ch._absorb_outputs(handle, {"9": {key: [file]}})
    uri = handle.artifacts[0].uri
    assert uri.isascii()
    assert parse_qs(urlsplit(uri).query) == {k: [v] for k,v in file.items()}


@pytest.mark.skipif(os.name!="nt", reason="Windows PowerShell only")
def test_sapi_real_pipe_roundtrip():
    # Echo bytes instead of depending on a particular installed voice or language.
    text = "雾渐渐散了。红伞还留在渡口。 伊莎贝尔·Élodie $name '1+2'"
    ps = tts_sapi._READ_UTF8 + "\n[Console]::Write([Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($lineText)))"
    result = subprocess.run(["powershell","-NoProfile","-NonInteractive","-Command",ps],
        input=text,text=True,encoding="utf-8",capture_output=True,check=True,timeout=15)
    import base64
    assert base64.b64decode(result.stdout.strip()).decode("utf-8") == text
    assert tts_sapi._READ_UTF8 in tts_sapi._PS
