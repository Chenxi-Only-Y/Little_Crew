"""Optional pinned Jianying connector. Only local stdio, no user-supplied commands."""
from __future__ import annotations

import atexit
import base64
import functools
import hashlib
import io
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import tarfile
import tempfile
import threading
import urllib.request

from little_crew.config import env_path


VERSION = "0.8.118"
URL = f"https://registry.npmjs.org/@capcut/jianying-mcp/-/jianying-mcp-{VERSION}.tgz"
INTEGRITY = "sha512-yn3fMB02avTXBMZdyNRVufIVzzy1O8fOwlAcXethlOu1F3vUODQ+vlgrP9jMGZJh+HlWUbsdmrNZJry7TlTfQg=="
ENTRY = "bin/jianying-mcp.cjs"
TOOLS = {"list_projects", "create_and_submit_task", "open_and_submit_task", "get_task", "export_video"}
_lock = threading.RLock()
_connection = None


def home():
    return env_path().parent / "extensions" / "jianying"


def desktop():
    if os.name != "nt":
        return None
    import winreg
    candidates = []
    for key in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            path = winreg.QueryValue(key, r"Software\Microsoft\Windows\CurrentVersion\App Paths\JianyingPro.exe")
            candidates.append(Path(path.strip('"')))
        except OSError:
            pass
    for root in ("LOCALAPPDATA", "ProgramFiles"):
        if os.environ.get(root):
            candidates.extend(Path(os.environ[root]) / rel / "JianyingPro.exe"
                              for rel in ("JianyingPro/Apps", "JianyingPro", "Programs/JianyingPro"))
    candidates.append(Path(r"D:\剪映\JianyingPro\JianyingPro.exe"))
    return next((p for p in candidates if p.is_absolute() and not p.drive.startswith("\\\\")
                 and p.name.lower() == "jianyingpro.exe" and p.is_file()), None)


def _files(blob):
    if "sha512-" + base64.b64encode(hashlib.sha512(blob).digest()).decode() != INTEGRITY:
        raise ValueError("剪映连接器校验失败，请重新安装。")
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as archive:
        for entry in archive:
            path = Path(entry.name)
            if not entry.isfile() or path.parts[0] != "package" or ".." in path.parts:
                raise ValueError("剪映连接器包结构无效。")
            yield path.relative_to("package"), archive.extractfile(entry).read()


def install(blob=None):
    if blob is None:
        try:
            with urllib.request.urlopen(URL, timeout=30) as response:
                blob = response.read(8_000_001)
        except OSError as exc:
            raise ValueError("下载剪映连接器失败，请检查与 npm 官方源的连接。") from exc
    folder = home()
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder) as temp:
        root = Path(temp) / VERSION
        for name, data in _files(blob):
            (root / name).parent.mkdir(exist_ok=True, parents=True)
            (root / name).write_bytes(data)
        (root / "source.tgz").write_bytes(blob)
        target = folder / VERSION
        previous = Path(temp) / "previous"
        if target.exists():
            target.rename(previous)
        try:
            root.rename(target)
        except OSError:
            if previous.exists():
                previous.rename(target)
            raise


@functools.lru_cache(maxsize=4)
def _node_version(node, modified):
    try:
        result = subprocess.run([node, "--version"], capture_output=True, timeout=2, check=True,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                                env={k: v for k, v in os.environ.items() if k.upper() in {"SYSTEMROOT", "WINDIR", "PATH"}})
        return tuple(map(int, result.stdout.strip().lstrip(b"v").split(b".")))
    except (ValueError, OSError, subprocess.SubprocessError):
        return ()


def _node():
    node = shutil.which("node.exe" if os.name == "nt" else "node")
    try:
        if node and Path(node).is_absolute() and not Path(node).drive.startswith("\\\\") and (
                _node_version(node, Path(node).stat().st_mtime_ns) >= (18, 17, 0)):
            return node
    except OSError:
        pass
    return None


def enabled():
    return (home() / ("enabled-" + VERSION)).is_file() and (home() / VERSION / ENTRY).is_file() and (
        home() / VERSION / "source.tgz").is_file() and bool(_node())


def status():
    conn = _connection
    root = home() / VERSION
    installed = damaged = False
    if root.is_dir():
        try:
            _verify(root)
            installed = True
        except ValueError:
            damaged = True
    configured = (home() / ("enabled-" + VERSION)).is_file()
    active = not damaged and enabled()
    return dict(enabled=active, configured=configured, installed=installed, damaged=damaged,
                available=bool(desktop()), node=bool(_node()), version=VERSION,
                connected=bool(active and conn and conn.verified and conn.proc.poll() is None))


def _verify(root):
    try:
        files = dict(_files((root / "source.tgz").read_bytes()))
        expected = {Path("source.tgz"), *files}
        if (root.is_symlink() or root.is_junction() or
                any(p.is_symlink() or p.is_junction() or (p.is_file() and p.relative_to(root) not in expected)
                    for p in root.rglob("*"))):
            raise ValueError("剪映连接器目录中存在未登记文件，请重新安装。")
        for name, data in files.items():
            if (root / name).resolve() != root.resolve() / name or (root / name).read_bytes() != data:
                raise ValueError("剪映连接器文件已变化，请重新安装。")
    except OSError as exc:
        raise ValueError("剪映连接器文件不完整，请重新安装。") from exc


def _command():
    root = home() / VERSION
    node = _node()
    if not node:
        raise ValueError("剪映 MCP 需要 Node.js 18.17 或更高版本。")
    _verify(root)
    return [node, str((root / ENTRY).resolve())]


class Connection:
    def __init__(self):
        self.verified = False
        keep = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "USERPROFILE", "HOME", "LOCALAPPDATA",
                "APPDATA", "TEMP", "TMP", "PROGRAMFILES", "PROGRAMDATA", "USERNAME", "HOMEDRIVE", "HOMEPATH"}
        # The native app can outlive stdio and inherit its working directory. On Windows
        # using the version directory here would prevent connector repair until app exit.
        self.proc = subprocess.Popen(_command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            cwd=Path.home(), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            env={k: v for k, v in os.environ.items() if k.upper() in keep})
        self.responses = queue.Queue(maxsize=32)
        self.seq = 0
        threading.Thread(target=self._read, daemon=True).start()
        try:
            self.rpc("initialize", dict(protocolVersion="2025-06-18", capabilities={},
                clientInfo=dict(name="LittleCrew", version="1.0")))
            self._send(dict(method="notifications/initialized"))
            catalog = self.rpc("tools/list", {})
            self.tools = {item["name"] for item in catalog.get("tools", [])}
            if not TOOLS <= self.tools:
                raise ValueError("剪映 MCP 缺少多轨任务或导出能力。")
        except Exception:
            self.close()
            raise

    def _read(self):
        try:
            while line := self.proc.stdout.readline(4_000_001):
                if len(line) > 4_000_000:
                    break
                msg = json.loads(line)
                if "id" in msg:
                    self.responses.put_nowait(msg)
        except (ValueError, OSError, queue.Full):
            pass
        finally:
            if not self.responses.full():
                self.responses.put_nowait(None)

    def _send(self, msg):
        self.proc.stdin.write((json.dumps(dict(jsonrpc="2.0", **msg), ensure_ascii=False) + "\n").encode())
        self.proc.stdin.flush()

    def rpc(self, method, params):
        self.seq += 1
        self._send(dict(id=self.seq, method=method, params=params))
        while True:
            msg = self.responses.get(timeout=90 if method == "tools/call" else 20)
            if msg and msg.get("method") == "ping":
                self._send(dict(id=msg["id"], result={}))
                continue
            if not msg or msg.get("id") != self.seq or not isinstance(msg.get("result"), dict):
                raise ValueError("剪映 MCP 未返回有效回执，请检查连接和客户端版本。")
            return msg["result"]

    def close(self):
        try:
            self.proc.stdin.close()
            self.proc.wait(timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            self.proc.kill()
            self.proc.wait()


def close():
    global _connection
    with _lock:
        if _connection:
            _connection.close()
            _connection = None


atexit.register(close)


def call(tool, args):
    global _connection
    if tool not in TOOLS:
        raise ValueError("剪映操作不受支持。")
    with _lock:
        if not enabled():
            raise ValueError("请先在外置服务启用剪映 MCP。")
        try:
            if not _connection or _connection.proc.poll() is not None:
                _connection = Connection()
            result = _connection.rpc("tools/call", dict(name=tool, arguments=args))
            data = result.get("structuredContent")
            if not isinstance(data, dict):
                data = json.loads(next((v["text"] for v in result.get("content", []) if v.get("type") == "text"), "{}"))
            if not isinstance(data, dict) or not data:
                raise ValueError("未收到剪映的结构化结果。")
            failed = result.get("isError") or data.get("isError") or data.get("failure") or data.get("accepted") is False
            if tool == "list_projects":
                _connection.verified = not failed and isinstance(data.get("projects"), list)
            elif failed:
                _connection.verified = False
            return dict(data, isError=True) if result.get("isError") else data
        except (queue.Empty, OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            close()
            raise ValueError("未取得剪映回执，请检查客户端连接。已提交的任务请先在剪映核对。") from exc


def configure(action):
    with _lock:
        marker = home() / ("enabled-" + VERSION)
        if action == "disable":
            close()
            marker.unlink(missing_ok=True)
        elif action in ("enable", "install"):
            close()
            if action == "install":
                install()
            _command()
            marker.touch()
        elif action == "probe":
            reply = call("list_projects", {"kind": "editor", "pageSize": 1})
            if reply.get("isError") or reply.get("failure") or reply.get("accepted") is False or not isinstance(reply.get("projects"), list):
                close()
                raise ValueError("请打开剪映并完成登录、授权或更新，再测试连接。")
        else:
            raise ValueError("无效的剪映插件操作。")
        return status()
