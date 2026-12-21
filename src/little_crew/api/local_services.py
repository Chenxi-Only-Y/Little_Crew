"""Launch external programs and resolve the loopback endpoint they actually serve."""

from __future__ import annotations

import atexit
import os
import signal
import socket
import subprocess
import sys
import threading
from dataclasses import dataclass
from ipaddress import ip_address
from pathlib import Path
from time import monotonic
from urllib.parse import urlsplit

COMFY_HOME = "COMFYUI_HOME"
SPEECH_PROGRAM = "BREEZE_TTS_PROGRAM"
SPEECH_ARGS = "BREEZE_TTS_ARGUMENTS"
_LOCK = threading.Lock()


@dataclass(frozen=True)
class Program:
    path: str
    args: tuple[str, ...] = ()


@dataclass
class RunningService:
    program: Program
    process: subprocess.Popen
    assigned_port: int
    deadline: float
    address: str = ""
    failure: str = ""


_RUNNING: dict[str, RunningService] = {}


def local_host(hostname: str) -> bool:
    if hostname == "localhost":
        return True
    try:
        return ip_address(hostname).is_loopback
    except ValueError:
        return False


def local_port_free(address: str) -> bool:
    endpoint = urlsplit(address)
    host = endpoint.hostname or ""
    if not local_host(host):
        return False
    host = "127.0.0.1" if host == "localhost" else host
    port = endpoint.port or (443 if endpoint.scheme == "https" else 80)
    try:
        with socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_STREAM) as probe:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            probe.bind((host, port))
            return True
    except OSError:
        return False


def validate_path(value: object) -> str:
    if not isinstance(value, str) or len(value) > 4096 or '"' in value or any(ord(ch) < 32 for ch in value):
        raise ValueError("请填写本机程序或安装目录的绝对路径。")
    if value and (not Path(value).is_absolute() or value.startswith(("//", "\\\\"))):
        raise ValueError("请填写本机程序或安装目录的绝对路径。")
    return value


def validate_args(value: object) -> tuple[str, ...]:
    if (not isinstance(value, (list, tuple)) or len(value) > 64 or
            any(not isinstance(arg, str) or len(arg) > 2048 or any(ord(ch) < 32 for ch in arg) for arg in value)):
        raise ValueError("启动参数格式无效。")
    return tuple(value)


def _venv(directory: Path) -> Path | None:
    return next((directory / relative for relative in (".venv/Scripts/python.exe", "venv/Scripts/python.exe",
                 ".venv/bin/python", "venv/bin/python") if (directory / relative).is_file()), None)


def _comfy_argv(path: Path, port: int) -> tuple[Path, list[str]] | None:
    directory = path.parent if path.is_file() else path
    if directory.name in {"python_embeded", "python_embedded"}:
        directory = directory.parent
    root = directory
    if not (root / "ComfyUI/main.py").is_file() and directory.name.casefold() == "comfyui":
        root = directory.parent
    portable, embedded_main = root / "python_embeded/python.exe", root / "ComfyUI/main.py"
    main = directory / "main.py"
    if embedded_main.is_file() and portable.is_file():
        directory, main = root, embedded_main
        args = [str(portable), "-s", str(main), "--windows-standalone-build"]
    else:
        python = _venv(directory)
        if python is None or not main.is_file():
            return None
        args = [str(python), str(main)]
    if not (main.parent / "comfy/cli_args.py").is_file():
        return None
    return directory, [*args, "--disable-auto-launch", "--listen", "127.0.0.1", "--port", str(port)]


def command(key: str, program: Program, port: int) -> tuple[Path, list[str]] | None:
    if not program.path:
        return None
    path = Path(validate_path(program.path))
    if key == "COMFYUI_ENDPOINT":
        comfy = _comfy_argv(path, port)
        if comfy:
            return comfy
    if not path.is_file():
        return None
    args = [arg.replace("{port}", str(port)) for arg in program.args]
    suffix = path.suffix.lower()
    if suffix == ".py":
        from little_crew.config import executable_on_path
        python = _venv(path.parent) or (executable_on_path("python") if getattr(sys, "frozen", False) else sys.executable)
        if not python:
            raise ValueError("请为本地服务配置 Python 或安装虚拟环境。")
        return path.parent, [str(python), str(path), *args]
    if suffix == ".ps1" and os.name == "nt":
        powershell = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
        return path.parent, [powershell, "-NoProfile", "-NonInteractive", "-File", str(path), *args]
    if suffix in {".bat", ".cmd"} and os.name == "nt":
        if args or any(char in str(path) for char in "%!^&|<>"):
            raise ValueError("批处理启动请使用程序自带参数。需要传参时请选择可执行程序或 Python 入口。")
        shell = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "cmd.exe")
        return path.parent, [shell, "/d", "/c", str(path)]
    if suffix == ".exe" or (os.name != "nt" and os.access(path, os.X_OK)):
        return path.parent, [str(path), *args]
    return None


def can_launch(key: str, program: Program) -> bool:
    try:
        return command(key, program, 0) is not None
    except ValueError:
        return False


def _windows_ports(pid: int) -> set[int]:
    import ctypes
    from ctypes import wintypes

    class Entry(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("usage", wintypes.DWORD), ("pid", wintypes.DWORD),
                    ("heap", ctypes.c_size_t), ("module", wintypes.DWORD), ("threads", wintypes.DWORD),
                    ("parent", wintypes.DWORD), ("priority", wintypes.LONG),
                    ("flags", wintypes.DWORD), ("name", wintypes.WCHAR * 260)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel.Process32FirstW.argtypes = kernel.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.POINTER(Entry))
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    parents = {}
    snapshot = kernel.CreateToolhelp32Snapshot(2, 0)
    if snapshot != ctypes.c_void_p(-1).value:
        entry = Entry()
        entry.size = ctypes.sizeof(entry)
        try:
            more = kernel.Process32FirstW(snapshot, ctypes.byref(entry))
            while more:
                parents[entry.pid] = entry.parent
                more = kernel.Process32NextW(snapshot, ctypes.byref(entry))
        finally:
            kernel.CloseHandle(snapshot)
    children = {pid}
    while extra := {child for child, parent in parents.items() if parent in children} - children:
        children.update(extra)
    netstat = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "netstat.exe")
    result = subprocess.run([netstat, "-ano"], capture_output=True, text=True,
                            errors="replace", timeout=4, creationflags=subprocess.CREATE_NO_WINDOW)
    ports = set()
    for line in result.stdout.splitlines():
        cols = line.split()
        if (len(cols) == 5 and cols[0] == "TCP" and cols[2] in {"0.0.0.0:0", "[::]:0"}
                and cols[-1].isdigit() and int(cols[-1]) in children):
            host, sep, port = cols[1].rpartition(":")
            if sep and port.isdigit() and (host.strip("[]") in {"0.0.0.0", "::"} or local_host(host.strip("[]"))):
                ports.add(int(port))
    return ports


def _linux_ports(pid: int) -> set[int]:
    proc = Path("/proc")
    family = [pid]
    inodes = set()
    for child in family:
        try:
            directory = proc / str(child)
            for task in (directory / "task").iterdir():
                try:
                    family.extend(value for item in (task / "children").read_text().split()
                                  if (value := int(item)) not in family)
                except (OSError, ValueError):
                    continue
            for fd in (directory / "fd").iterdir():
                try:
                    target = os.readlink(fd)
                    if target.startswith("socket:["):
                        inodes.add(target[8:-1])
                except OSError:
                    continue
        except OSError:
            continue
    ports = set()
    for table in ("tcp", "tcp6"):
        try:
            for line in (proc / "net" / table).read_text().splitlines()[1:]:
                fields = line.split()
                if len(fields) >= 10 and fields[3] == "0A" and fields[9] in inodes:
                    ports.add(int(fields[1].split(":")[-1], 16))
        except (OSError, ValueError):
            continue
    return ports


def listening_ports(pid: int) -> set[int]:
    try:
        import psutil
    except ImportError:
        pass
    else:
        try:
            root = psutil.Process(pid)
            ports = set()
            for process in [root, *root.children(recursive=True)]:
                try:
                    for entry in process.net_connections(kind="tcp"):
                        if entry.status == psutil.CONN_LISTEN and (entry.laddr.ip in {"0.0.0.0", "::"} or local_host(entry.laddr.ip)):
                            ports.add(entry.laddr.port)
                except psutil.Error:
                    continue
            if ports:
                return ports
        except psutil.Error:
            pass
    if os.name == "nt":
        try:
            return _windows_ports(pid)
        except (OSError, subprocess.TimeoutExpired):
            pass
    elif sys.platform.startswith("linux"):
        return _linux_ports(pid)
    return set()


def running_service(key: str) -> RunningService | None:
    return _RUNNING.get(key)


# A manually opened editor may hold unsaved work. Never register it for service shutdown.
_editor_windows: dict[str, subprocess.Popen] = {}


def open_editor(name: str, path: Path) -> bool:
    with _LOCK:
        previous = _editor_windows.get(name)
        if previous is not None and previous.poll() is None:
            return False
        if (name not in {"Blender", "OpenFilm"} or not path.is_absolute()
                or str(path).startswith(("//", chr(92) * 2)) or not path.is_file()
                or path.name.casefold() not in {name.lower(), name.lower() + ".exe"}):
            raise ValueError(f"请检查 {name} 程序路径。")
        env = {k: v for k, v in os.environ.items() if k.upper() in {
            "PATH", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "USERPROFILE", "HOME", "APPDATA", "LOCALAPPDATA",
            "PROGRAMFILES", "PROGRAMFILES(X86)", "TEMP", "TMP", "LANG", "DISPLAY", "COMSPEC", "PATHEXT",
            "USERNAME", "XDG_RUNTIME_DIR", "WAYLAND_DISPLAY", "PROGRAMDATA", "PROGRAMW6432"}}
        try:
            _editor_windows[name] = subprocess.Popen(
                [str(path)], cwd=path.parent, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError as exc:
            raise ValueError(f"无法启动 {name}，请检查路径和执行权限。") from exc
        return True


def launch(key: str, program: Program, out: Path) -> RunningService:
    with _LOCK:
        existing = _RUNNING.get(key)
        if existing and existing.process.poll() is None:
            if existing.program == program:
                return existing
            raise ValueError("此连接之前启动的程序还在运行，请先关闭旧程序。")
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        startup = command(key, program, port)
        if startup is None:
            raise ValueError("找不到可启动的程序，请检查程序路径。")
        directory, argv = startup
        logs = (out / "_service_logs").resolve()
        if not logs.is_relative_to(out.resolve()):
            raise ValueError("服务日志目录无效。")
        logs.mkdir(parents=True, exist_ok=True)
        name = "comfyui" if key == "COMFYUI_ENDPOINT" else key.lower()
        path = logs / (name + ".log")
        if path.is_symlink():
            raise ValueError("服务日志路径无效。")
        options = {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
        from little_crew.config import external_environment
        env = {**external_environment(), "PORT": str(port), "HOST": "127.0.0.1", "LITTLE_CREW_SERVICE_PORT": str(port)}
        try:
            with path.open("ab") as log:
                process = subprocess.Popen(argv, cwd=directory, stdin=subprocess.DEVNULL, stdout=log,
                                           stderr=subprocess.STDOUT, env=env, **options)
        except OSError as error:
            raise ValueError("无法启动本机程序，请检查路径和执行权限。") from error
        service = RunningService(program, process, port, monotonic() + 180)
        _RUNNING[key] = service
        return service


def stop(key: str) -> bool:
    """停止由应用启动的本机服务：先整组 SIGTERM/CTRL_BREAK，超时再强杀整棵进程树。"""
    with _LOCK:
        service = _RUNNING.pop(key, None)
    if service is None:
        return False
    process = service.process
    if process.poll() is not None:
        return True
    try:
        if os.name == "nt" and hasattr(subprocess, "CTRL_BREAK_EVENT"):
            process.send_signal(subprocess.CTRL_BREAK_EVENT)
        else:
            os.killpg(os.getpgid(process.pid), signal.SIGTERM)
        process.wait(timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        try:
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                               capture_output=True, timeout=10)
            else:
                os.killpg(os.getpgid(process.pid), signal.SIGKILL)
        except (OSError, subprocess.SubprocessError):
            pass
    return True


def stop_all() -> None:
    for key in list(_RUNNING):
        try:
            stop(key)
        except Exception:                                  # noqa: BLE001
            pass


atexit.register(stop_all)
