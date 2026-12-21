"""Run the Python regression suite with disposable storage and no provider traffic."""
from __future__ import annotations

import ipaddress
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def local_only(event, args):
    if event not in {"socket.connect", "socket.getaddrinfo"}:
        return
    address = args[1][0] if event == "socket.connect" and isinstance(args[1], tuple) else args[0]
    if address in ("localhost", None, "", "::", "0.0.0.0"):
        return
    try:
        if ipaddress.ip_address(address).is_loopback:
            return
    except ValueError:
        pass
    raise OSError("Offline regression: nonlocal network disabled")


def main():
    if sys.argv[1:2] == ["--isolated"]:
        sys.addaudithook(local_only)
        import pytest
        return pytest.main(sys.argv[2:])
    from_path = {"SYSTEMROOT", "WINDIR", "PATH", "PROGRAMDATA", "SYSTEMDRIVE", "PATHEXT",
                 "COMSPEC", "USERNAME", "NUMBER_OF_PROCESSORS", "OS", "PROCESSOR_ARCHITECTURE",
                 "PROGRAMFILES", "PROGRAMFILES(X86)", "PROCESSOR_IDENTIFIER", "FFMPEG_BIN"}
    env = {k: v for k, v in os.environ.items() if k.upper() in from_path}
    base = ROOT / "outputs" / "_temp"
    base.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=base, prefix="p") as tmp:
        env.update(TEMP=tmp, TMP=tmp, HOME=tmp, USERPROFILE=tmp, APPDATA=tmp, LOCALAPPDATA=tmp,
                   NO_PROXY="localhost,127.0.0.1,::1", LITTLE_CREW_RUNS_DIR=tmp+"/runs",
                   LITTLE_CREW_OUT_ROOT=tmp+"/outputs", LITTLE_CREW_SERIES_ROOT=tmp+"/series",
                   LC_SECRETS_FILE=tmp+"/.env", LITTLE_CREW_CONFIG_DIR=tmp+"/config",
                   LITTLE_CREW_RESEARCH_DUMP="0", PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1",
                   PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", LITTLE_CREW_H3_URL="http://127.0.0.1:1",
                   PYTHONPATH=os.pathsep.join([str(ROOT/"src"), str(ROOT/"tools")]))
        for name in ("DEEPSEEK", "MIMO", "DASHSCOPE", "SUDORELAY", "GLM"):
            env[name + "_API_KEY"] = "offline-test"
        Path(tmp, "config").mkdir()
        shutil.copyfile(ROOT/"config"/"providers.custom.json", Path(tmp, "config", "providers.custom.json"))
        return subprocess.call([sys.executable, "-B", str(Path(__file__).resolve()), "--isolated",
                                *(sys.argv[1:] or ["tests"]), "-o", "addopts=", "-p", "no:cacheprovider",
                                "--tb=short", "--basetemp", tmp+"/p"], cwd=ROOT, env=env)


if __name__ == "__main__":
    raise SystemExit(main())
