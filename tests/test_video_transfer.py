"""Offline tests. No supplier account, live GETs or generation calls."""
from http.client import IncompleteRead
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError

import pytest

from little_crew.runtime import video_88api as relay
from little_crew.runtime.process_runner import ProcessCancelled
from little_crew.runtime.video import find_ffmpeg


URL = "https://assets.88api.ai/media/clip.mp4?signature=private"


def response(data, length, span="", tag='"abc"'):
    result = BytesIO(data)
    result.status = 206 if span else 200
    result.headers = {"Content-Length": str(length), "ETag": tag}
    if span:
        result.headers["Content-Range"] = "bytes " + span
    return result


@pytest.fixture
def serve(monkeypatch):
    requests, replies = [], []

    def get(req, timeout):
        assert req.get_method() == "GET" and not req.has_header("Authorization")
        requests.append(req)
        item = replies.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(relay, "_open", get)
    monkeypatch.setattr(relay, "_wait", lambda _: None)
    monkeypatch.setattr(relay, "_poll", lambda *args: URL)
    return requests, replies


def retrieve(root, ffmpeg="stub"):
    return relay.retrieve_video(root, ffmpeg, origin="", key="", task_id="original-12",
                                pending_digest="a"*64, seconds=1, size=(128, 72), fps=24, silent=True)


def test_restart_from_receipt_after_interrupted_get(tmp_path, serve, monkeypatch):
    requests, replies = serve
    folder = tmp_path / "_88api_jobs"
    folder.mkdir()
    receipt = folder / ("a"*64 + ".txt")
    receipt.write_text("original-12")
    replies.extend([response(b"abcd", 8), TimeoutError(), TimeoutError()])
    with pytest.raises(ValueError, match="任务中心"):
        retrieve(tmp_path)
    assert receipt.exists() and next(folder.glob("*.part")).read_bytes() == b"abcd"
    saved = next(folder.glob("*.resume")).read_text()
    assert "private" not in saved and "https" not in saved

    def encode(_, args):
        assert Path(args[args.index("-i")+1]).read_bytes() == b"abcdefgh"
        Path(args[-1]).write_bytes(b"valid")

    monkeypatch.setattr(relay, "ffmpeg_run", encode)
    replies.append(response(b"efgh", 4, "4-7/8"))
    assert retrieve(tmp_path).endswith(".mp4")
    assert len(requests) == 4 and requests[-1].get_header("If-range") == '"abc"'
    assert requests[-1].get_header("Range") == "bytes=4-"
    assert not list(folder.iterdir())


@pytest.mark.parametrize("fault", ["range", "length", "total", "etag", "416", "encoding"])
def test_bad_range_never_spliced(tmp_path, serve, fault):
    requests, replies = serve
    path = tmp_path / "clip.part"
    bad = response(b"efgh", 4, "4-7/8")
    if fault == "416":
        bad = HTTPError(URL, 416, "", {}, BytesIO())
    else:
        bad.headers.update({"range": {"Content-Range": "bytes 3-6/8"},
                            "total": {"Content-Range": "bytes 4-7/9"},
                            "etag": {"ETag": '"xyz"'}, "length": {"Content-Length": "3"},
                            "encoding": {"Content-Encoding": "gzip"}}[fault])
    replies.extend([response(b"abcd", 8), bad, response(b"new", 3)])
    for _ in range(2):
        with pytest.raises(relay._TransferFailed):
            relay._download(URL, path)
        assert path.read_bytes() == b"abcd"
    relay._download(URL, path)
    assert not requests[-1].has_header("Range") and path.read_bytes() == b"new"


def test_no_etag_verifies_overlap_and_rotated_signature(tmp_path, serve):
    requests, replies = serve
    path = tmp_path / "clip.part"
    replies.extend([response(b"abcd", 8, tag=""), response(b"cdefgh", 6, "2-7/8", tag="")])
    with pytest.raises(relay._TransferFailed):
        relay._download(URL, path)
    relay._download(URL.replace("private", "new"), path)
    assert requests[-1].get_header("Range") == "bytes=2-"
    assert not requests[-1].has_header("If-range") and path.read_bytes() == b"abcdefgh"


def test_unknown_total_learned_from_range_after_chunked_read_failure(tmp_path, serve):
    requests, replies = serve
    path = tmp_path / "clip.part"
    first = response(b"", 8)
    del first.headers["Content-Length"]
    def interrupted(n):
        raise IncompleteRead(b"abc")
    first.read = interrupted
    replies.extend([first, response(b"defgh", 5, "3-7/8")])
    with pytest.raises(relay._TransferFailed):
        relay._download(URL, path)
    relay._download(URL, path)
    assert requests[-1].get_header("Range") == "bytes=3-" and path.read_bytes() == b"abcdefgh"


def test_changed_overlap_and_corrupt_checkpoint(tmp_path, serve):
    requests, replies = serve
    path = tmp_path / "clip.part"
    replies.extend([response(b"abcd", 8, tag=""), response(b"XYefgh", 6, "2-7/8", tag=""),
                    response(b"abcd", 8), response(b"new", 3)])
    for _ in range(3):
        with pytest.raises(relay._TransferFailed):
            relay._download(URL, path)
        assert path.read_bytes() == b"abcd"
    path.write_bytes(b"fake")
    relay._download(URL, path)
    assert not requests[-1].has_header("Range") and path.read_bytes() == b"new"


def test_ignored_range_does_not_destroy_longer_partial(tmp_path, serve):
    requests, replies = serve
    path = tmp_path / "clip.part"
    replies.extend([response(b"abcd", 8), response(b"x", 8), response(b"complete", 8)])
    for _ in range(2):
        with pytest.raises(relay._TransferFailed):
            relay._download(URL, path)
        assert path.read_bytes() == b"abcd"
    relay._download(URL, path)
    assert requests[-1].get_header("Range") == "bytes=4-" and path.read_bytes() == b"complete"


def test_cancel_and_incomplete_read_keep_progress(tmp_path, serve, monkeypatch):
    requests, replies = serve
    path = tmp_path / "clip.part"
    first = response(b"", 8)
    def dropped(n):
        raise IncompleteRead(b"abc")
    first.read = dropped
    replies.extend([first, response(b"de", 5, "3-7/8"), response(b"fgh", 3, "5-7/8")])
    with pytest.raises(relay._TransferFailed):
        relay._download(URL, path)
    def stop():
        if path.stat().st_size == 3 and calls.pop() == 0:
            raise ProcessCancelled()
    calls = [0, 1, 2]
    with monkeypatch.context() as scoped:
        scoped.setattr(relay, "_check_cancelled", stop)
        with pytest.raises(ProcessCancelled):
            relay._download(URL, path)
    assert path.read_bytes() == b"abcde"
    relay._download(URL, path)
    assert path.read_bytes() == b"abcdefgh"


@pytest.mark.requires_ffmpeg
def test_real_decoder_rejects_broken_container_then_accepts_resumed_video(tmp_path, serve):
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        pytest.skip("needs FFmpeg")
    requests, replies = serve
    fixture = tmp_path / "source.mp4"
    relay.ffmpeg_run(ffmpeg, ["-f", "lavfi", "-i", "color=size=128x72:rate=24:duration=1",
                              "-c:v", "libx264", str(fixture)])
    data = fixture.read_bytes()
    n = len(data)
    replies.append(response(data[:n//2], n//2))
    with pytest.raises(ValueError, match="FFmpeg"):
        retrieve(tmp_path, ffmpeg)
    assert list(tmp_path.glob("*.mp4")) == [fixture]
    replies.extend([response(data[:500], n), response(data[500:], n-500, f"500-{n-1}/{n}")])
    url = retrieve(tmp_path, ffmpeg)
    assert requests[-1].get_header("Range") == "bytes=500-"
    assert (tmp_path / Path(url).name).stat().st_size > 0
