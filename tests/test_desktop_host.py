import json
from dataclasses import replace

import pytest

from little_crew.desktop.session import DesktopPaths, configure, open_service, read_local, verify_desktop


def test_desktop_reuses_only_a_matching_workbench(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text(
        '<script type="module" src="/assets/app.js"></script><link rel="stylesheet" href="/assets/app.css">',
        encoding="utf-8")
    (web / "assets").mkdir()
    (web / "assets/app.js").write_bytes(b"console.log(1)")
    (web / "assets/app.css").write_bytes(b"body {}")
    paths = DesktopPaths(tmp_path, web, 0)
    monkeypatch.setenv("LITTLE_CREW_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("LC_SECRETS_FILE", str(tmp_path / "secrets.env"))
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    configure(paths)
    with open_service(paths) as owner:
        assert owner.server is not None and not owner.is_busy()
        same_port = replace(paths, port=owner.port)
        status, raw = read_local(owner.port, "/healthz")
        assert status == 200 and json.loads(raw)["workbenchIdentity"]
        with open_service(same_port) as guest:
            assert guest.server is None and guest.origin == owner.origin
        assert read_local(owner.port, "/workspace/editing")[0] == 200
        verify_desktop(owner.port, web)
        with monkeypatch.context() as packaged:
            packaged.setattr("little_crew.version.desktop_build_id", lambda: "desktop-20261214")
            packaged.setattr("little_crew.desktop.session.desktop_build_id", lambda: "desktop-20261214")
            info = json.loads(read_local(owner.port, "/healthz")[1])
            code, settings = owner.server.api.route("GET", "/v1/settings", {})
            assert code == 200 and settings["desktop"] == {"version": info["version"], "build": info["desktopBuild"]}
            verify_desktop(owner.port, web)
        with monkeypatch.context() as different_build:
            different_build.setattr("little_crew.desktop.session.desktop_build_id", lambda: "new-build")
            with pytest.raises(ValueError, match="应用构建"):
                with open_service(same_port):
                    pytest.fail("connected to a previous backend build")
        (web / "assets/app.js").unlink()
        with pytest.raises(ValueError, match="资源缺失"):
            verify_desktop(owner.port, web)
        alternate = tmp_path / "another-web"
        alternate.mkdir()
        (alternate / "index.html").write_text('<script type="module" src="/assets/new.js"></script>', encoding="utf-8")
        with pytest.raises(ValueError, match="前端版本"):
            with open_service(replace(same_port, web=alternate)):
                pytest.fail("connected to a different frontend build")
        monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "other-runs"))
        with pytest.raises(ValueError, match="工作目录"):
            with open_service(same_port):
                pytest.fail("connected to a different workspace")
