import json
import sqlite3
from contextlib import closing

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
