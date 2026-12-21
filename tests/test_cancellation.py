"""取消/中断链路回归（2026-12-06）。"""

from __future__ import annotations

import sys
import threading
import time
from unittest.mock import Mock

import pytest

from little_crew.agent import cancellation
from little_crew.agent.llm import LLMError, LlmClient
from little_crew.runtime import process_runner
from little_crew.runtime.run_registry import RunRegistry, RunState, WorkdirBusy


class _FakeStream:
    def __init__(self, lines: list[bytes]) -> None:
        self.lines = lines

    def __enter__(self) -> "_FakeStream":
        return self

    def __exit__(self, *_: object) -> bool:
        return False

    def __iter__(self):
        yield from self.lines


def test_process_runner_cancels_whole_process_group():
    cancelled = threading.Event()

    def arm() -> None:
        time.sleep(0.4)
        cancelled.set()

    threading.Thread(target=arm, daemon=True).start()
    started = time.monotonic()
    with process_runner.cancellation(cancelled.is_set):
        with pytest.raises(process_runner.ProcessCancelled):
            process_runner.run([sys.executable, "-c", "import time; time.sleep(30)"], timeout=20)
    assert time.monotonic() - started < 8


def test_streaming_chat_checks_cancel_between_chunks(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture")
    client = LlmClient("deepseek-flash")
    lines = [b'data: {"choices":[{"delta":{"content":"A"}}]}\n',
             b'data: {"choices":[{"delta":{"content":"B"}}]}\n',
             b'data: {"choices":[{"delta":{"content":"C"}}]}\n',
             b"data: [DONE]\n"]
    monkeypatch.setattr("little_crew.agent.llm._net.urlopen", lambda *args, **kwargs: _FakeStream(lines))
    calls = {"count": 0}

    def cancel() -> bool:
        calls["count"] += 1
        return calls["count"] >= 2

    with cancellation.scope(cancel):
        with pytest.raises(LLMError) as caught:
            client.chat("写一段")
    assert caught.value.kind == "cancelled", caught.value


def test_cancelled_run_is_interrupted_not_failed(tmp_path):
    registry = RunRegistry(tmp_path)
    run = registry.create("engine-workflow")

    def execute(_run) -> dict:
        return {"ok": False, "cancelled": True, "interrupted": True,
                "reason": "已按用户要求停止", "nodes": {}}

    registry.start(run, execute)
    deadline = time.monotonic() + 5
    while run.state not in RunState.TERMINAL and time.monotonic() < deadline:
        time.sleep(0.02)
    assert run.state == RunState.INTERRUPTED, run.as_dict()
    assert run.result and run.result.get("cancelled") is True


def test_episode_restart_clears_previous_controls_and_rejects_old_requests(tmp_path):
    from little_crew.runtime.progress import CANCEL_FILE, PAUSE_FILE, PAUSED_FILE

    registry = RunRegistry(tmp_path / "db")
    directory = tmp_path / "episode"
    old = registry.create("episode", workdir=directory)
    assert registry.control_episode(old.run_id, "pause")["pauseRequested"]
    assert registry.control_episode(old.run_id, "cancel")["cancelled"]
    (directory / PAUSED_FILE).write_text("paused", encoding="utf-8")
    registry.abort_pending(old.run_id)

    registry = RunRegistry(tmp_path / "db")
    new = registry.create("episode", workdir=directory)
    assert not any((directory / name).exists() for name in (CANCEL_FILE, PAUSE_FILE, PAUSED_FILE))
    with pytest.raises(WorkdirBusy):
        registry.control_episode(old.run_id, "cancel")
    assert not (directory / CANCEL_FILE).exists()
    assert registry.control_episode(new.run_id, "pause")["pauseRequested"]


def test_88api_poll_can_be_cancelled(monkeypatch):
    from little_crew.runtime import video_88api
    from little_crew.runtime.process_runner import ProcessCancelled
    monkeypatch.setattr(video_88api, "cancelled", lambda: True)
    with pytest.raises(ProcessCancelled):
        video_88api._poll("https://api.88api.ai", "key", "task_test")


@pytest.mark.parametrize("confirmed", [True, False])
def test_render_stops_before_next_poll_and_keeps_unconfirmed_submission(monkeypatch, confirmed):
    from little_crew.runtime.channels.base import ChannelError, JobHandle, JobStatus
    from little_crew.runtime.render import FailureKind, RenderSession

    channel = Mock(endpoint="http://localhost")
    handle = JobHandle(job_id="shot", channel_id="remote-1", status=JobStatus.RUNNING)
    session = RenderSession(channel, Mock(), poll_interval_s=10)
    session._submitted["idempotency"] = handle
    stopped = threading.Event()

    def cancel(remote):
        if not confirmed:
            raise ChannelError("F-FIXTURE", "没有可用的取消接口")
        remote.status = JobStatus.CANCELLED

    channel.cancel.side_effect = cancel
    monkeypatch.setattr("little_crew.runtime.render.time.sleep", lambda seconds: stopped.set())
    with cancellation.scope(stopped.is_set):
        outcome = session._await(handle, None, "shot", False, time.perf_counter(), None)

    channel.poll.assert_not_called()
    channel.cancel.assert_called_once_with(handle)
    assert outcome.failure is (FailureKind.CANCELLED if confirmed else FailureKind.NEEDS_RECONCILE)
    assert outcome.handle is handle
    assert session.already_submitted("idempotency") is (None if confirmed else handle)


def test_comfy_cancel_targets_pending_jobs_and_reconcile_sees_queue(monkeypatch):
    from little_crew.runtime.channels.base import Backend, BackendKind, ChannelError, JobHandle, JobStatus
    from little_crew.runtime.channels.comfy import ComfyChannel

    channel = ComfyChannel(Backend(kind=BackendKind.COMFYUI, endpoint="http://localhost"))
    queue = {"queue_pending": [[0, "pending"]], "queue_running": [[1, "running"]]}
    monkeypatch.setattr(channel, "_get_json", lambda path, **kwargs: queue if path == "/queue" else {})
    post = Mock()
    monkeypatch.setattr(channel, "_post_json", post)
    with pytest.raises(ChannelError):
        channel.cancel(JobHandle("running", "running", JobStatus.RUNNING))
    post.assert_not_called()
    pending = JobHandle("pending", "pending")
    channel.cancel(pending)
    post.assert_called_once_with("/queue", {"delete": ["pending"]}, timeout=5)
    assert pending.status is JobStatus.UNKNOWN
    state = channel.reconcile(["pending", "running", "missing"])
    assert {key: handle.status for key, handle in state.items()} == {
        "pending": JobStatus.PENDING, "running": JobStatus.RUNNING,
    }


@pytest.mark.parametrize("messages, expected", [([], "failed"), ([["execution_interrupted", {}]], "cancelled")])
def test_comfy_poll_and_reconcile_agree_on_incomplete_error_history(monkeypatch, messages, expected):
    from little_crew.runtime.channels.base import Backend, BackendKind, JobHandle
    from little_crew.runtime.channels.comfy import ComfyChannel

    channel = ComfyChannel(Backend(kind=BackendKind.COMFYUI, endpoint="http://localhost"))
    entry = {"status": {"status_str": "error", "completed": False, "messages": messages}}
    monkeypatch.setattr(channel, "_get_json", lambda path, **kwargs: {"prompt-1": entry})
    assert channel.poll(JobHandle("shot", "prompt-1")).status.value == expected
    assert channel.reconcile(["prompt-1"])["prompt-1"].status.value == expected


@pytest.mark.parametrize("late", [False, True])
def test_88api_interrupts_initial_and_later_wait_without_next_poll(monkeypatch, late):
    from little_crew.runtime import video_88api

    stop = threading.Event()
    request = Mock(return_value={"status": "running"})
    monkeypatch.setattr(video_88api, "_json_request", request)

    def sleep(seconds):
        assert seconds <= .2
        if request.called or not late:
            stop.set()

    monkeypatch.setattr(time, "sleep", sleep)
    with cancellation.scope(stop.is_set), pytest.raises(process_runner.ProcessCancelled):
        video_88api._poll("https://example.invalid", "fixture", "original")
    assert request.call_count == int(late)


@pytest.mark.parametrize("http", [False, True])
def test_cancelled_cache_batch_keeps_finished_shot_without_starting_next(http):
    from little_crew.runtime.cached_render import CacheOutcome, CachingRenderer

    stop = threading.Event()
    renderer = CachingRenderer.__new__(CachingRenderer)
    first = CacheOutcome(graph_id="S1", ok=True)

    def render(*args, **kwargs):
        stop.set()
        return first

    call = Mock(side_effect=render)
    renderer.render_http = renderer.render = call
    with cancellation.scope(stop.is_set):
        result = (renderer.render_http_batch([({}, "S1"), ({}, "S2")], Mock()) if http
                  else renderer.render_batch([{"graphId": "S1"}, {"graphId": "S2"}]))
    assert result.outcomes == (first,)
    call.assert_called_once()


def test_cloud_render_stops_dispatch_at_worker_limit_and_propagates_cancel(tmp_path, monkeypatch):
    from little_crew.runtime import cloud_render

    stop = threading.Event()
    started = threading.Barrier(2, timeout=4)

    def render(shot, *args, **kwargs):
        started.wait()
        stop.set()
        assert cancellation.cancelled()
        return {"shotId": shot["shot_id"], "ok": True}

    monkeypatch.setattr(cloud_render, "render_one", render)
    shots = [{"shot_id": str(i)} for i in range(8)]
    rows = [{"shotId": str(i)} for i in range(8)]
    with cancellation.scope(stop.is_set):
        result = cloud_render.render_plan(shots, rows, {}, tmp_path, workers=2)
    assert not result["ok"] and result["cancelled"]
    assert [item["shotId"] for item in result["records"]] == ["0", "1"]


@pytest.mark.parametrize("reply,confirmed", [({}, False), ({"status": "pending"}, False),
                                             ({"status": "canceled"}, True)])
def test_http_delete_requires_provider_confirmation(monkeypatch, reply, confirmed):
    from little_crew.models.spec import Backend, BackendKind
    from little_crew.runtime.channels.base import JobHandle, JobStatus
    from little_crew.runtime.channels.http import HttpChannel

    channel = HttpChannel(Backend(kind=BackendKind.HTTP, endpoint="https://fixture.invalid",
                                  async_task=True, status_path="/jobs/{task_id}"))
    request = Mock(return_value=reply)
    monkeypatch.setattr(channel, "_request_raw", request)
    handle = JobHandle(job_id="shot", channel_id="remote", status=JobStatus.RUNNING)
    channel.cancel(handle)
    request.assert_called_once_with("DELETE", "https://fixture.invalid/jobs/remote", None, timeout=5)
    assert handle.status is (JobStatus.CANCELLED if confirmed else JobStatus.UNKNOWN)
    assert handle.channel_id == "remote"


def test_lipsync_interrupt_preserves_original_task_for_resume(tmp_path, monkeypatch):
    import json
    from little_crew.runtime import lipsync

    image, audio = tmp_path / "shot.png", tmp_path / "audio.wav"
    image.write_bytes(b"fixture")
    audio.write_bytes(b"fixture")
    monkeypatch.setattr(lipsync, "wav_seconds", lambda *_: 4.0)
    client = lipsync.DashScopeClient(key="fixture")
    client.create_task = Mock(side_effect=AssertionError("duplicate submission"))
    monkeypatch.setattr(lipsync, "_req", Mock(side_effect=AssertionError("unexpected network")))
    dst = tmp_path / "sync.mp4"
    sidecar = dst.with_suffix(".task.json")
    sidecar.write_text(json.dumps({"taskId": "original", "image": str(image), "audio": str(audio)}))
    stop = threading.Event()
    monkeypatch.setattr(time, "sleep", lambda seconds: stop.set())
    with cancellation.scope(stop.is_set):
        report = lipsync.synth(image, audio, out_path=dst, client=client)
    assert report["interrupted"] and report["taskStatus"] == "UNKNOWN"
    assert json.loads(sidecar.read_text())["taskId"] == "original"
    client.create_task.assert_not_called()
