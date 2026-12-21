"""One OpenFilm ACP session per batch, with a single, constrained edit-list tool."""
from __future__ import annotations

from collections import OrderedDict
import json
import logging
from pathlib import Path
import queue
import re
import subprocess
from tempfile import TemporaryDirectory
import threading
import time

from little_crew.runtime import film_gateway as gateway

_log = logging.getLogger(__name__)
_tasks = {}
_started = OrderedDict()
_lock = threading.Lock()


def _paths():
    from little_crew.runtime.openfilm import _desktop

    exe = _desktop()
    if exe:
        root = exe.parent / "resources"
        node, pi = root / "runtime/node/node.exe", root / "app.asar.unpacked/src/pi-agent.mjs"
        if all(p.is_file() and p.resolve() == p for p in (node, pi)):
            return node, pi
    raise ValueError("没有找到 OpenFilm 原生 Pi 组件。可改用小剧组直连精剪。")


class Task:
    def __init__(self, folder):
        self.folder = folder
        self.stopped = threading.Event()
        self.stage = "抽取镜头采样"
        self.completed = 0

    def check(self):
        if self.stopped.is_set():
            raise ValueError("已停止原生剪辑。已发出的模型请求仍可能计费。")


def progress(body, folder):
    with _lock:
        task = _tasks.get(body.get("task")) if isinstance(body.get("task"), str) else None
        if task is None or task.folder != folder:
            return {"active": False}
        if body["action"] == "native_cancel":
            task.stopped.set()
        return dict(active=True, stage=task.stage, completed=task.completed, stopping=task.stopped.is_set())


def plan(doc, snapshot, folder, body, media, cache):
    from little_crew.runtime import film_editor

    key = body.get("task")
    if not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{16,64}", key) or not body.get("model") or not body.get("deep"):
        raise ValueError("请选择模型并发起原生多轨精剪。")
    _paths()
    task = Task(folder)
    with _lock:
        if key in _started:
            raise ValueError("该剪辑请求已提交，请勿重复调用。")
        if key in _tasks or any(t.folder == folder for t in _tasks.values()):
            raise ValueError("该工程已有原生剪辑任务。")
        _tasks[key] = task
        _started[key] = None
        if len(_started) > 512:
            _started.popitem(last=False)
    try:
        from little_crew.runtime.film_editor_selection import select
        inventory = select(doc, snapshot, folder, {**body, "action": "editor_inventory"}, media, cache)
        task.check()
        result = film_editor.plan(doc, snapshot, folder, body, native_task=task)
        result["bindings"] = [inventory["nodes"].get(item["id"], "") for item in result["items"]]
        task.check()
        return {**result, "agent": "OpenFilm Pi", "batches": task.completed}
    finally:
        _log.info("OpenFilm Pi task=%s batches=%s cancelled=%s", key[:8], task.completed, task.stopped.is_set())
        with _lock:
            _tasks.pop(key, None)


def _exchange(process, directory, prompt, image, task):
    inbox = queue.Queue(maxsize=256)

    def receive():
        try:
            for raw in process.stdout:
                inbox.put(json.loads(raw), timeout=2)
        except (OSError, ValueError, queue.Full):
            pass
        finally:
            if not inbox.full():
                inbox.put_nowait(None)

    threading.Thread(target=receive, daemon=True).start()
    deadline = time.monotonic() + 300

    def rpc(seq, method, params):
        request = dict(jsonrpc="2.0", id=seq, method=method, params=params)
        process.stdin.write(json.dumps(request).encode() + b"\n")
        process.stdin.flush()
        while time.monotonic() < deadline:
            task.check()
            try:
                msg = inbox.get(timeout=.25)
            except queue.Empty:
                continue
            if not isinstance(msg, dict) or "error" in msg:
                raise ValueError("OpenFilm 原生智能体会话失败，请检查安装或改用直连。")
            if msg.get("id") == seq and isinstance(msg.get("result"), dict):
                return msg["result"]
        raise ValueError("原生剪辑等待超时，请检查供应商任务。")

    init = rpc(1, "initialize", dict(protocolVersion=1, clientCapabilities={}))
    if init.get("agentInfo", {}).get("name") != "pi":
        raise ValueError("OpenFilm 智能体握手失败。")
    session = rpc(2, "session/new", dict(cwd=str(directory), mcpServers=[]))
    if not session.get("sessionId"):
        raise ValueError("OpenFilm 未创建剪辑会话。")
    blocks = [dict(type="text", text=prompt), dict(type="image", mimeType="image/jpeg", data=image)]
    response = rpc(3, "session/prompt", dict(sessionId=session["sessionId"], prompt=blocks))
    if response.get("stopReason") != "end_turn":
        raise ValueError("OpenFilm 未完成剪辑方案，请核对模型与原生组件。")


def _launch(folder, session, prompt, image, task):
    from little_crew.runtime.openfilm import _editor_env

    node, pi = _paths()
    model = dict(id="lc", name="小剧组剪辑师", api="openai-responses", baseUrl=session.url,
                 keyEnv="LC_EDITOR_SESSION", model=gateway.ALIAS, levels=["auto"], effort="auto")
    config = dict(agentDir=str(folder / "agent"), model="lc", models=[model],
                  systemPrompt="你是小剧组剪辑师。只能用 write 提交 cuts.json，不执行命令，不改原片。")
    env = dict(_editor_env(), OPENFILM_PI=json.dumps(config), LC_EDITOR_SESSION=session.token,
               USERPROFILE=str(folder), HOME=str(folder), APPDATA=str(folder), LOCALAPPDATA=str(folder))
    with subprocess.Popen([str(node), str(pi)], cwd=folder, env=env, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as process:
        try:
            _exchange(process, folder, prompt, image, task)
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=3)


class PiClient:
    """Pi sees just the batch; only validated data can reach its write tool."""
    def __init__(self, client, task):
        self.client = client
        self.task = task
        self.check_cancel = task.check

    def chat_image(self, prompt, image, **kwargs):
        from little_crew.runtime.node_workflow_vision import extract_json
        self.task.check()
        self.task.stage = "启动 OpenFilm Pi"
        with TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve()
            path = folder / "cuts.json"
            expected = None
            attempted = False
            error = None
            verified = False

            def matches():
                return (path.is_file() and path.resolve() == path and path.stat().st_nlink == 1
                        and path.stat().st_size < 256000 and path.read_text("utf8").strip() == expected)

            def respond(body):
                nonlocal expected, attempted, error, verified
                self.task.check()
                if attempted:
                    if expected and matches():
                        verified = True
                        return "剪辑清单已提交，等待小剧组核验。"
                    raise ValueError("剪辑清单未落盘。")
                attempted = True
                # Never proxy Pi's ambient context, working paths, tools or system messages.
                if not isinstance(body.get("input"), list) or not any(
                        isinstance(row, dict) and row.get("role") == "user" and isinstance(row.get("content"), list)
                        and any(isinstance(p, dict) and p.get("text") == prompt for p in row["content"])
                        for row in body["input"]):
                    raise ValueError("原生委托内容不符。")
                if not any(t.get("name") == "write" for t in body.get("tools", []) if isinstance(t, dict)):
                    raise ValueError("此版本不支持提交剪辑清单。")
                self.task.stage = "剪辑师核对画面与分镜"
                try:
                    from little_crew.runtime.director_policy import redact
                    raw = self.client.chat_image(redact(prompt), image, **kwargs)
                    obj = extract_json(raw, what="原生剪辑")
                    if not isinstance(obj, dict) or set(obj) != {"cuts"} or not isinstance(obj["cuts"], list):
                        raise ValueError("剪辑清单缺失。")
                    expected = gateway._json(obj)
                    if len(expected.encode()) > 128000:
                        raise ValueError("剪辑清单超长。")
                    self.task.check()
                    self.task.stage = "Pi 写入剪辑清单"
                    return gateway.Write(expected)
                except Exception as exc:
                    error = exc
                    raise

            session = gateway.Session(respond, 2, ttl=310)
            try:
                try:
                    _launch(folder, session, prompt, image, self.task)
                except ValueError:
                    if error is not None:
                        raise error
                    raise
                self.task.check()
                if not verified or not matches():
                    raise ValueError("原生剪辑清单校验失败，未改动工程。")
                self.task.completed += 1
                self.task.stage = "校验剪点和对白"
                return expected
            finally:
                session.close()
