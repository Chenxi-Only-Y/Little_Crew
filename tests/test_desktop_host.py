import json
from dataclasses import replace

import pytest

from little_crew.desktop.session import DesktopPaths, configure, open_service, read_local


def test_desktop_reuses_only_a_matching_workbench(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text('<script type="module"></script>', encoding="utf-8")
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
        monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "other-runs"))
        with pytest.raises(ValueError, match="工作目录"):
            with open_service(same_port):
                pytest.fail("connected to a different workspace")
