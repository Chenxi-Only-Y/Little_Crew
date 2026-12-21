import json
import sqlite3
import threading
from contextlib import closing

import pytest

from little_crew.runtime.run_registry import RunRegistry, RunState


def test_migrates_history_and_persists_only_the_changed_run(tmp_path):
    legacy = tmp_path / "runs.json"
    legacy.write_text(json.dumps({"runs": [
        {"runId": "old-id", "kind": "engine-workflow", "state": "running", "result": {"nodes": {}}},
    ]}), encoding="utf-8")
    runs = RunRegistry(tmp_path)
    assert runs.get("old-id").state == RunState.UNKNOWN
    assert runs.get("old-id").result == {"nodes": {}}
    first = runs.create("engine-workflow", workflow_board="episode-canvas")
    second = runs.create("episode")

    with closing(sqlite3.connect(tmp_path / "runs.sqlite3")) as reader:
        before = reader.execute("SELECT snapshot FROM runs WHERE id = ?", (second.run_id,)).fetchone()
        first.state = RunState.SUCCEEDED
        first.result = {"nodes": {"text": {"status": "ready"}}}
        runs.touch(first)
        assert reader.execute("SELECT snapshot FROM runs WHERE id = ?", (second.run_id,)).fetchone() == before

    restored = RunRegistry(tmp_path)
    assert restored.get(first.run_id).result == first.result
    assert restored.get(first.run_id).workflow_board == "episode-canvas"
    assert restored.get(second.run_id).state == RunState.UNKNOWN
    assert restored.get("old-id").state == RunState.UNKNOWN
    assert legacy.is_file()


def test_restores_failed_workdir_without_exposing_it_in_run_response(tmp_path):
    registry = RunRegistry(tmp_path / "runs")
    directory = tmp_path / "episode"
    run = registry.create("episode", workdir=directory)
    run.state = RunState.FAILED
    registry.touch(run)
    restored = RunRegistry(tmp_path / "runs")
    assert restored.workdir(run.run_id) == directory
    assert "workdir" not in restored.get(run.run_id).as_dict()
    assert "_workdir" not in restored.get(run.run_id).as_dict()


@pytest.mark.parametrize(("payload", "state"), [
    ({"ok": True}, RunState.SUCCEEDED),
    ({"ok": False, "reason": "下载失败"}, RunState.FAILED),
    ({"ok": False, "cancelled": True}, RunState.INTERRUPTED),
])
def test_terminal_publication_follows_commit(tmp_path, monkeypatch, payload, state):
    registry = RunRegistry(tmp_path)
    run = registry.create("engine-workflow", recovery={"signature": "test"})
    saving, release, notified = threading.Event(), threading.Event(), threading.Event()
    original = registry._save

    def delay(snapshot):
        if snapshot.state in RunState.TERMINAL:
            saving.set()
            assert release.wait(5)
        return original(snapshot)

    monkeypatch.setattr(registry, "_save", delay)
    registry.on_finished(lambda _: notified.set())
    registry.start(run, lambda _: payload)
    try:
        assert saving.wait(5)
        assert run.state == RunState.RUNNING and not run.finished_at and not notified.is_set()
        assert not any(event.get("state") in RunState.TERMINAL for event in run.events)
    finally:
        release.set()
    assert notified.wait(5)
    restored = RunRegistry(tmp_path).get(run.run_id)
    assert restored.state == run.state == state
    assert restored.result == payload and restored.finished_at == run.finished_at
    events, published = run.events_since(0)
    assert events[-1]["state"] == published == state


def test_terminal_save_retry_and_visible_warning(tmp_path, monkeypatch):
    registry = RunRegistry(tmp_path)
    run = registry.create("engine-workflow")
    attempts = []

    def unavailable(snapshot):
        attempts.append(snapshot.state)
        return False

    monkeypatch.setattr(registry, "_save", unavailable)
    registry.abort_pending(run.run_id)
    assert attempts == [RunState.FAILED] * 2
    assert "未保存" in run.stage and run.events[-1]["stage"] == run.stage
