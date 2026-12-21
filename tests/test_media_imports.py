"""Exercise desktop/browser media imports through the actual HTTP handler."""
import base64
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from io import BytesIO
import json
import shutil
from threading import Thread
import wave

from PIL import Image
import pytest

from little_crew.api.server import ApiServer, _Handler
from little_crew.runtime.comfy_inputs import prepare
from little_crew.runtime.node_workflow_media import (
    MAX_FRAME_BYTES, ffmpeg_run, probe_media, render_reference_clip,
)


@pytest.fixture
def post(tmp_path, monkeypatch):
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path))
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.delenv("LITTLE_CREW_API_TOKEN", raising=False)

    class MediaHandler(_Handler):
        api = ApiServer()

    with ThreadingHTTPServer(("127.0.0.1", 0), MediaHandler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()

        def request(data, path="workflow-frames", **headers):
            connection = HTTPConnection(*server.server_address, timeout=60)
            try:
                connection.request("POST", "/v1/" + path, data, {
                    "Content-Type": "application/octet-stream", **headers,
                })
                response = connection.getresponse()
                return response.status, json.loads(response.read())
            finally:
                connection.close()

        try:
            yield request
        finally:
            server.shutdown()
            thread.join()


def sample(size, **kwargs):
    data = BytesIO()
    with Image.new("RGBA", size, (120, 130, 200, 77)) as image:
        image.save(data, "PNG", **kwargs)
    return data.getvalue()


def test_large_upload_and_legacy_base64_keep_alpha_and_resolution(post, tmp_path):
    data = sample((2560, 1440), compress_level=0)
    assert 9 * 1024**2 < len(data) < MAX_FRAME_BYTES
    for status, result in (
        post(data),
        post(json.dumps({"image": base64.b64encode(data).decode()}),
             **{"Content-Type": "application/json"}),
    ):
        assert status == 201, result
        with Image.open(tmp_path / "_workflow_media" / result["frame"]) as image:
            assert image.size == (2560, 1440)
            assert image.getpixel((2559, 1439)) == (120, 130, 200, 77)


def test_high_pixel_image_and_comfy_use_separate_sizes(post, tmp_path):
    status, result = post(sample((5760, 3240)))
    assert status == 201, result
    source = tmp_path / "_workflow_media" / result["frame"]
    with Image.open(BytesIO(prepare(source, 512, 288))) as working:
        assert working.size == (512, 288)
    with Image.open(source) as original:
        assert original.size == (5760, 3240)


def test_jpeg_orientation_and_metadata(post, tmp_path):
    data = BytesIO()
    exif = Image.Exif()
    exif[274] = 6
    exif[315] = "private"
    Image.new("RGB", (600, 400)).save(data, "JPEG", exif=exif)
    status, result = post(data.getvalue())
    assert status == 201
    with Image.open(tmp_path / "_workflow_media" / result["frame"]) as frame:
        assert frame.size == (400, 600) and not frame.getexif()


def test_reject_empty_invalid_oversize_and_unsafe_uploads(post, tmp_path):
    assert post(b"")[0] == 400
    assert post(b"invalid")[0] == 400
    assert post(b"", **{"Content-Length": str(MAX_FRAME_BYTES + 1)})[0] == 413
    assert post(b"abc", **{"Origin": "https://other.invalid"})[0] == 403
    assert post(b"{}", "engine-plan")[0] == 415
    assert post(b"x", **{"X-Little-Crew-Upload": '{"image": "local.png"}'})[0] == 400
    assert post(b"x", "workflow-videos", **{"X-Little-Crew-Upload": '{"timeline":true,"motionReference":{}}'})[0] == 400
    assert not list((tmp_path / "_workflow_media").glob("*"))


def test_series_preview_limit_accepts_30_chinese_episodes(post):
    scripts = ["[场1] 车站\n" + "灯光渐暗。" * 1990 + str(i) for i in range(1, 31)]
    script = "\n".join(f"[第{i}集]\n{text}" for i, text in enumerate(scripts, 1))
    payload = json.dumps({"script": script}, ensure_ascii=False).encode()
    assert len(payload) > 768 * 1024 and len(script) <= 300_000
    status, result = post(payload, "director/episodes/preview", **{
        "Content-Type": "application/json", "X-Little-Crew-Director": "1"})
    assert status == 200, result.get("error")
    assert [item["script"] for item in result["episodes"]] == scripts


def test_audio_accepts_longer_uncompressed_recording(post, tmp_path):
    data = BytesIO()
    with wave.open(data, "wb") as stream:
        stream.setparams((2, 2, 48000, 0, "NONE", "none"))
        stream.writeframes(bytes(90 * 48000 * 4))
    assert len(data.getvalue()) > 16 * 1024**2
    status, result = post(data.getvalue(), "workflow-audio")
    assert status == 201, result
    assert (tmp_path / "_workflow_media" / result["audio"]).read_bytes() == data.getvalue()


@pytest.mark.requires_ffmpeg
def test_timeline_video_over_24mb_preserves_hd_and_adopted_audio(post, tmp_path):
    if not (ffmpeg := shutil.which("ffmpeg")):
        pytest.skip("FFmpeg unavailable")
    path = tmp_path / "source.mp4"
    ffmpeg_run(ffmpeg, ["-f", "lavfi", "-i", "color=c=blue:s=1920x1080:r=12:d=1",
                        "-f", "lavfi", "-i", "sine=d=1", "-c:v", "libx264", "-c:a", "aac", str(path)])
    with path.open("ab") as f:
        padding = 25 * 1024**2
        f.write(padding.to_bytes(4, "big") + b"free")
        f.truncate(f.tell() + padding - 8)
    with path.open("rb") as f:
        status, result = post(f, "workflow-videos", **{
            "X-Little-Crew-Upload": '{"timeline":true}', "Content-Length": str(path.stat().st_size)})
    assert status == 201, result
    root = tmp_path / "_workflow_media"
    source = root / result["video"]
    still = tmp_path / "still.png"
    ffmpeg_run(ffmpeg, ["-i", str(source), "-frames:v", "1", str(still)])
    with Image.open(still) as image:
        assert image.size == (1920, 1080)
    for keep in (True, False):
        url = render_reference_clip(root, ffmpeg, source, 1, keep_audio=keep)
        _, video, audio = probe_media(ffmpeg, root / url.split("/")[-1], formats="mov,mp4,m4a,3gp,3g2,mj2")
        assert video and audio is keep
