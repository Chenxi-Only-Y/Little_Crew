import json
import os
import time

from little_crew.api.server import ApiServer
from little_crew.runtime import storage_cleanup


def test_cleanup_rechecks_references_and_can_restore_before_purge(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "outputs"
    series = tmp_path / "series"
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(root))
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("LITTLE_CREW_SERIES_ROOT", str(series))
    media = root / "_workflow_media"
    cache = root / "_engine_cache"
    media.mkdir(parents=True)
    (cache / "text_revisions").mkdir(parents=True)
    asset_metadata = series / "frontend-series" / "assets.json"
    asset_metadata.parent.mkdir(parents=True)
    old = time.time() - 31 * 86400

    def file(parent, name, content="fixture", *, aged=True):
        target = parent / name
        target.write_text(content)
        if aged:
            os.utime(target, (old, old))
        return target

    browser_media = file(media, "1" * 32 + ".png")
    series_media = file(media, "2" * 32 + ".png")
    historic_media = file(media, "3" * 32 + ".mp4")
    orphan = file(media, "4" * 32 + ".png")
    recent = file(media, "5" * 32 + ".png", aged=False)
    director_media = file(media, "6" * 32 + ".wav")
    restored_media = file(media, "7" * 32 + ".png")
    stale_cache = file(cache, "b" * 64 + ".json", json.dumps({"value": "old result"}))
    used_cache = file(cache, "c" * 64 + ".json", json.dumps({"value": {"media": historic_media.name}}))
    revision = file(cache / "text_revisions", "d" * 64 + ".json")
    delivery = file(root, "final-delivery.mp4")
    file(tmp_path, "workspace.json", json.dumps({"image": restored_media.name}))
    asset_metadata.write_text(json.dumps({"image": series_media.name}))
    api = ApiServer()
    run = api.runs.create("engine-workflow")
    api.runs.abort_pending(run.run_id)
    run.result = {"nodes": {"video": {"status": "ready", "value": {"media": historic_media.name}}}}
    api.director_sessions.journal.emit("fixture", {"kind": "attachment", "source": director_media.name})

    workspace = {"version": 1, "boards": {"fixture": {"draft": browser_media.name}}}

    def call(action, **values):
        return api.route("POST", "/v1/settings/storage-cleanup", {"action": action, "workspace": workspace, **values})

    status, scan = call("preview")
    assert status == 200 and (scan["media"], scan["cache"]) == (1, 1), scan
    assert orphan.exists() and stale_cache.exists()
    workspace["boards"]["fixture"]["new"] = orphan.name
    assert call("quarantine", token=scan["token"], confirmed=True)[0] == 409
    del workspace["boards"]["fixture"]["new"]
    code, moved = call("quarantine", token=scan["token"], confirmed=True)
    assert code == 200 and len(moved["batches"]) == 1
    batch = moved["batch"]
    assert not orphan.exists() and not stale_cache.exists()
    assert storage_cleanup.read_media(media, orphan.name).read_text() == "fixture"
    assert all(path.is_file() for path in (
        browser_media, series_media, historic_media, recent, director_media, restored_media, used_cache, revision, delivery,
    ))
    workspace["boards"]["fixture"]["new"] = orphan.name
    assert call("purge", batch=batch, confirmed=True)[0] == 400
    assert call("restore", batch=batch)[0] == 200
    assert orphan.is_file() and stale_cache.is_file()
    del workspace["boards"]["fixture"]["new"]
    _, scan = call("preview")
    _, moved = call("quarantine", token=scan["token"], confirmed=True)
    assert call("purge", batch=moved["batch"])[0] == 400
    assert call("purge", batch=moved["batch"], confirmed=True)[0] == 200
    assert storage_cleanup.read_media(media, orphan.name) is None
    assert call("list")[1]["batches"] == []


def test_cleanup_waits_for_active_work(tmp_path, monkeypatch):
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path))
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    api = ApiServer()
    api.runs.create("engine-workflow")
    assert api.route("POST", "/v1/settings/storage-cleanup",
                     {"action": "preview", "workspace": {"version": 1, "boards": {}}})[0] == 409
