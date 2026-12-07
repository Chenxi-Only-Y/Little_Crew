"""取消/中断链路回归（2026-12-06）。"""

from __future__ import annotations

import sys
import threading
import time

import pytest

from little_crew.agent import cancellation
from little_crew.agent.llm import LLMError, LlmClient
from little_crew.runtime import process_runner
from little_crew.runtime.run_registry import RunRegistry, RunState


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

def test_88api_poll_can_be_cancelled(monkeypatch):
    from little_crew.runtime import video_88api
    from little_crew.runtime.process_runner import ProcessCancelled
    import pytest
    monkeypatch.setattr(video_88api, "cancelled", lambda: True)
    with pytest.raises(ProcessCancelled):
        video_88api._poll("https://api.88api.ai", "key", "task_test")
