"""One private loopback Studio for the enabled plugin. Its lifetime follows the parent pipe."""
from __future__ import annotations

import atexit
from pathlib import Path
from queue import Empty, Queue
import re
import subprocess
import threading

_LOCK = threading.Lock()
_worker = None
_binding = None
_endpoint = None

_BOOT = """
(async () => {
  const {startStudio} = await import('./studio/server/server.mjs');
  const studio = await startStudio({port: 0, advertise: false, stays: true,
    openBrowser() {}, openPath() {}});
  process.stdin.once('end', async () => {
    setTimeout(() => process.exit(1), 6000).unref();
    await studio.close();
    process.exit(0);
  });
  process.stdin.resume();
  process.stdout.write('READY ' + studio.port + ' ' + studio.key + '\\n');
})().catch(() => process.exit(1));
"""


def _read(pipe, ready):
    try:
        for line in pipe:
            match = re.fullmatch(rb"READY ([1-9]\d{0,4}) ([a-f0-9]{48})", line.strip())
            if match and int(match[1]) <= 65535:
                ready.put((int(match[1]), match[2].decode("ascii")))
    finally:
        pipe.close()
        ready.put(None)


def _stop(proc):
    proc.stdin.close()
    try:
        proc.wait(timeout=8)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def close():
    global _worker, _endpoint
    with _LOCK:
        if _worker is not None:
            _stop(_worker)
            _worker = _endpoint = None


atexit.register(close)


def connect(root: Path, exe: Path | None, env: dict):
    global _worker, _binding, _endpoint
    if not exe:
        raise ValueError("后台剪辑需要安装 OpenFilm 桌面版。")
    resources = exe.parent / "resources"
    runtime = resources / "runtime"
    node = runtime / "node/node.exe"
    studio = resources / "app.asar.unpacked/node_modules/openfilm"
    required = (node, studio / "studio/server/server.mjs", runtime / "ffmpeg/ffmpeg.exe",
                runtime / "ffmpeg/ffprobe.exe")
    if any(not p.is_file() or p.resolve() != p for p in required):
        raise ValueError("当前 OpenFilm 安装缺少后台剪辑组件，请检查桌面版。")
    home = root.resolve() / ".studio"
    if home.resolve() != home:
        raise ValueError("后台剪辑目录无效。")
    binding = (home, node)
    with _LOCK:
        if _worker is not None and _worker.poll() is None:
            if _binding != binding:
                raise ValueError("工作目录已变化，请重新启用剪辑插件。")
            return _endpoint
        home.mkdir(exist_ok=True)
        env.update(OPENFILM_HOME=str(home), OPENFILM_LIBRARY=str(home / "projects"),
                   OPENFILM_SKILLS=str(home / "skills"), PLAYWRIGHT_BROWSERS_PATH=str(runtime / "ms-playwright"),
                   PATH=str(runtime / "ffmpeg") + ";" + str(node.parent) + ";" + env.get("PATH", ""))
        try:
            proc = subprocess.Popen([str(node), "-e", _BOOT], cwd=studio, env=env,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except OSError:
            raise ValueError("后台剪辑服务启动失败，请检查 OpenFilm 安装。") from None
        ready = Queue()
        threading.Thread(target=_read, args=(proc.stdout, ready), daemon=True).start()
        try:
            endpoint = ready.get(timeout=30)
        except Empty:
            endpoint = None
        if not endpoint or proc.poll() is not None:
            _stop(proc)
            raise ValueError("后台剪辑未就绪，请检查 OpenFilm 版本或重新连接。")
        _worker, _binding, _endpoint = proc, binding, endpoint
        return endpoint
