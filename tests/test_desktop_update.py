"""Exercise upgrade and rollback without touching the user's application or workspace."""
import hashlib
from pathlib import Path
import zipfile

import pytest

from little_crew.desktop import update as updater


def install(root: Path, version: str):
    (root / "_internal").mkdir(parents=True)
    (root / updater.APP).write_bytes(version.encode())
    (root / updater.SIDECAR).write_bytes(b"console")
    (root / updater.STAMP).write_text(version, encoding="ascii")
    return root


def build(root: Path):
    return (root / updater.APP).read_text(encoding="ascii")


def pin(archive: Path):
    return {"bytes": archive.stat().st_size, "build": "new",
            "sha256": hashlib.sha256(archive.read_bytes()).hexdigest()}


@pytest.fixture()
def portable(tmp_path, monkeypatch):
    root = install(tmp_path / "小剧组", "old")
    candidate = install(tmp_path / "build" / "LittleCrew", "new")
    archive = tmp_path / updater.ARCHIVE
    with zipfile.ZipFile(archive, "w") as z:
        for path in candidate.rglob("*"):
            z.write(path, path.relative_to(candidate.parent))
    calls = []
    monkeypatch.setattr(updater, "_smoke", lambda p: calls.append((p, build(p))))
    return root, archive, pin(archive), calls


def test_update_preserves_workspace_and_cleans_old_builds(portable):
    root, package, digest, calls = portable
    workspace = root.parent / "工作目录"
    workspace.mkdir()
    files = ["config/asset", "outputs/.desktop-profile/state", "outputs/_workflow_media/film",
             "outputs/_engine_cache/revision", "logs/runs.sqlite"]
    for key in files:
        path = workspace / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(key.encode())
    previous = install(updater._sibling(root, "previous"), "legacy")
    updater.update(root, "check", package, digest)
    assert build(root) == "old"
    assert build(previous) == "legacy"
    updater.update(root, "update", package, digest)
    assert len(calls) == 3 and calls[-1] == (root, "new")
    assert build(root) == "new"
    assert "已安装" in updater.update(root, "update", package, digest)
    assert not previous.exists()
    assert not list(root.parent.glob(f".{root.name}.*-*"))
    assert not updater._sibling(root, "pending").exists()
    with pytest.raises(ValueError, match="没有可回退"):
        updater.update(root, "rollback")
    assert build(root) == "new"
    assert all((workspace / key).read_bytes() == key.encode() for key in files)


def test_legacy_rollback_does_not_create_another_backup(portable):
    root, _, _, calls = portable
    previous = install(updater._sibling(root, "previous"), "older")
    updater.update(root, "rollback")
    assert build(root) == "older" and calls == [(root, "older")]
    assert not previous.exists()


def test_do_not_delete_unknown_previous_directory(portable):
    root, package, digest, _ = portable
    previous = updater._sibling(root, "previous")
    previous.mkdir()
    marker = previous / "user-data.txt"
    marker.write_bytes(b"keep")
    assert "未清理已有备份" in updater.update(root, "update", package, digest)
    assert marker.read_bytes() == b"keep" and build(root) == "new"


@pytest.mark.parametrize("failures", [2, 99])
def test_delayed_windows_probe_release(portable, monkeypatch, failures):
    root, package, digest, calls = portable
    rename = Path.rename
    waits = []
    monkeypatch.setattr(updater.time, "sleep", waits.append)

    def busy(path, target):
        if target == root and path.name == "LittleCrew" and len(waits) < failures:
            exc = PermissionError("probe handle still open")
            exc.winerror = 5
            raise exc
        return rename(path, target)

    monkeypatch.setattr(Path, "rename", busy)
    if failures > 12:
        with pytest.raises(PermissionError):
            updater.update(root, "update", package, digest)
        assert build(root) == "old" and len(calls) == 1
    else:
        updater.update(root, "update", package, digest)
        assert build(root) == "new" and len(calls) == 2
    assert len(waits) == min(failures, 12)
    assert not updater._sibling(root, "pending").exists()


def test_retire_rename_failure_restores_intact_program(portable, monkeypatch):
    root, package, digest, _ = portable
    rename = Path.rename

    def locked(path, target):
        if target.name == "retired":
            raise PermissionError("locked")
        return rename(path, target)

    monkeypatch.setattr(Path, "rename", locked)
    with pytest.raises(PermissionError, match="locked"):
        updater.update(root, "update", package, digest)
    assert build(root) == "old" and not updater._sibling(root, "pending").exists()


@pytest.mark.parametrize("failure", ["size", "digest", "id", "parent", "drive", "unknown", "unexpected-data"])
def test_invalid_package_or_layout_never_executes(portable, failure):
    root, package, digest, calls = portable
    if failure in {"parent", "drive", "unknown"}:
        with zipfile.ZipFile(package, "a") as z:
            z.writestr({"parent": "LittleCrew/../../escaped", "drive": "LittleCrew/D:/escaped",
                        "unknown": "OtherApp/probe"}[failure], "data")
        digest = pin(package)
    elif failure == "unexpected-data":
        (root / "my-project").mkdir()
    elif failure == "id":
        digest["build"] = "other"
    elif failure == "size":
        digest["bytes"] += 1
    else:
        digest["sha256"] = "0" * 64
    with pytest.raises(ValueError):
        updater.update(root, "update", package, digest)
    assert not calls and build(root) == "old" and not (root.parent / "escaped").exists()


@pytest.mark.parametrize("fail_at", [1, 2])
def test_bad_startup_restores_previous(portable, monkeypatch, fail_at):
    root, package, digest, calls = portable
    previous = install(updater._sibling(root, "previous"), "legacy")

    def probe(app):
        calls.append(app)
        if len(calls) == fail_at:
            raise ValueError("模拟自检失败")

    monkeypatch.setattr(updater, "_smoke", probe)
    with pytest.raises(ValueError, match="自检失败"):
        updater.update(root, "update", package, digest)
    assert build(root) == "old"
    assert build(previous) == "legacy"
    assert not updater._sibling(root, "pending").exists()


@pytest.mark.parametrize("after_switch", [False, True])
def test_interrupted_rename_is_recovered_without_launch(portable, after_switch):
    root, package, digest, calls = portable
    root.rename(updater._sibling(root, "pending"))
    if after_switch:
        install(root, "interrupted")
    with pytest.raises(ValueError, match="recover"):
        updater.update(root, "check", package, digest)
    assert "已恢复" in updater.update(root, "recover")
    assert "没有中断" in updater.update(root, "recover")
    assert build(root) == "old" and not calls


def test_matching_stamp_does_not_hide_damaged_files(portable):
    root, package, digest, _ = portable
    (root / updater.STAMP).write_text("new", encoding="ascii")
    assert "已更新" in updater.update(root, "update", package, digest)
    assert build(root) == "new"


def test_concurrent_update_is_rejected(portable):
    root, package, digest, calls = portable
    with updater._exclusive(updater._sibling(root, "update.lock")):
        with pytest.raises(ValueError, match="已有更新"):
            updater.update(root, "update", package, digest)
    assert not calls and build(root) == "old"


def test_probe_uses_isolated_storage(monkeypatch, tmp_path):
    root = install(tmp_path / 'app', 'test')
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", "production")
    monkeypatch.setenv("LC_SECRETS_FILE", "private")
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", "real")

    def simulate(argv, *, env, cwd, **kwargs):
        assert argv[1:] == ["--smoke-test", "--port", "0", "--workspace-root", cwd]
        assert env["LOCALAPPDATA"] == env["USERPROFILE"] == cwd
        assert not {"LITTLE_CREW_RUNS_DIR", "LC_SECRETS_FILE", "LITTLE_CREW_OUT_ROOT"}.intersection(env)
        return updater.subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(updater.subprocess, "run", simulate)
    updater._smoke(root)
