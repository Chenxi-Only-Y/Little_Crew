"""Shared task lifecycle, work-directory coordination and durable run snapshots."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
import traceback
import uuid
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping


log = logging.getLogger(__name__)


class WorkdirBusy(RuntimeError):
    """A task already holds the same work directory or an overlapping directory."""


class RunState:
    """任务状态。**五态，不是三态** —— 理由与作业状态机一致。"""

    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    #: 服务重启后**无法确定**是否跑过 -> 必须对账，不可重试
    UNKNOWN = "unknown"
    INTERRUPTED = "interrupted"

    TERMINAL = frozenset({SUCCEEDED, FAILED, UNKNOWN, INTERRUPTED})


@dataclass
class Run:
    """一次后台任务。"""

    run_id: str
    kind: str
    state: str = RunState.PENDING
    created_at: float = field(default_factory=time.time)
    finished_at: float = 0.0
    #: 人类可读的阶段（"分镜"/"渲染 3/8"/"门禁"）
    stage: str = ""
    #: 结构化结果（成功时是 `EpisodeResult.as_dict()`）
    result: Mapping[str, Any] | None = None
    error: str = ""
    #: 进度事件（SSE 从这里读）
    events: list[dict[str, Any]] = field(default_factory=list)
    active_node_id: str | None = None
    active_node_ids: tuple[str, ...] = ()
    director_task: dict | None = None
    workflow_scope: str = ""
    workflow_board: str = ""
    workdir: Path | None = None
    recovery: dict | None = None
    _event_lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False, compare=False)

    def emit(self, stage: str, **extra: Any) -> None:
        """记一条进度。**同时更新 `stage`** —— 轮询与 SSE 看到的是同一份数据。"""
        event = {"at": time.time(), "stage": stage, **extra}
        with self._event_lock:
            self.stage = stage
            self.events.append(event)

    def events_since(self, index: int) -> tuple[list[dict[str, Any]], str]:
        """Snapshot events from ``index`` together with the current state safely."""
        with self._event_lock:
            start = max(0, int(index))
            return list(self.events[start:]), self.state

    def as_dict(self) -> dict[str, Any]:
        return {
            "runId": self.run_id,
            "kind": self.kind,
            "state": self.state,
            "stage": self.stage,
            "activeNodeId": self.active_node_id if self.state == RunState.RUNNING else None,
            "activeNodeIds": list(self.active_node_ids) if self.state == RunState.RUNNING else [],
            "createdAt": self.created_at,
            "finishedAt": self.finished_at,
            "seconds": (round(self.finished_at - self.created_at, 2)
                        if self.finished_at else None),
            "error": self.error,
            "result": self.result,
            **({"workflowScope": self.workflow_scope} if self.workflow_scope else {}),
            **({"workflowBoard": self.workflow_board} if self.workflow_board else {}),
            **({"recovery": {key: value for key, value in self.recovery.items() if key != "signature"}}
               if self.recovery else {}),
            **({"directorTask": self.director_task, "directorTrace": [
                {key: event[key] for key in ("at", "stage", "nodeId", "nodeStatus") if key in event}
                for event in self.events[-80:]
            ]} if self.director_task else {}),
        }


class RunRegistry:
    """Persist each changed task independently and retain its last durable result."""

    def __init__(self, state_dir: Any = None) -> None:
        self._lock = threading.Lock()
        self._runs: dict[str, Run] = {}
        self._active_workdirs: dict[str, Path] = {}
        self._read_workdirs: dict[str, tuple[Path, ...]] = {}
        self._path = (Path(str(state_dir)) / "runs.sqlite3") if state_dir else None
        if self._path is not None:
            self._load()

    # ---- 落盘 ----------------------------------------------------------

    def _load(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self._path, timeout=2)) as db, db:
                db.execute("CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, snapshot TEXT NOT NULL)")
                if db.execute("PRAGMA user_version").fetchone()[0] == 0:
                    legacy = self._path.with_name("runs.json")
                    if legacy.is_file():
                        try:
                            data = json.loads(legacy.read_text(encoding="utf-8"))
                            for item in data.get("runs", []):
                                if isinstance(item, dict) and isinstance(item.get("runId"), str):
                                    db.execute("INSERT OR IGNORE INTO runs VALUES (?, ?)",
                                               (item["runId"], json.dumps(item, ensure_ascii=False)))
                        except (OSError, ValueError, AttributeError):
                            log.exception("旧任务记录导入失败：%s", legacy)
                        else:
                            db.execute("PRAGMA user_version = 1")
                    else:
                        db.execute("PRAGMA user_version = 1")
                snapshots = db.execute("SELECT snapshot FROM runs").fetchall()
        except (OSError, sqlite3.Error):
            log.exception("读取任务记录失败：%s", self._path)
            return
        for (snapshot,) in snapshots:
            try:
                item = json.loads(snapshot)
                r = Run(run_id=str(item["runId"]), kind=str(item.get("kind") or ""),
                        state=str(item.get("state") or RunState.PENDING),
                        created_at=float(item.get("createdAt") or 0) or time.time(),
                        finished_at=float(item.get("finishedAt") or 0),
                        stage=str(item.get("stage") or ""),
                        result=item.get("result"),
                        error=str(item.get("error") or ""), director_task=item.get("directorTask"),
                        workflow_scope=str(item.get("workflowScope") or ""),
                        workflow_board=str(item.get("workflowBoard") or ""), events=item.get("directorTrace") or [],
                        workdir=Path(item["_workdir"]) if item.get("_workdir") else None,
                        recovery=item.get("_recovery"))
            except (ValueError, KeyError, TypeError, AttributeError):
                log.exception("跳过无法读取的任务记录")
                continue
            # 重启前还在跑 -> 无法确定是否跑完（产物可能已落盘）
            if r.state in (RunState.PENDING, RunState.RUNNING):
                if r.kind == "engine-workflow" and r.recovery:
                    r.state = RunState.INTERRUPTED
                    r.error = "工作台服务重启，任务已中断。已落盘结果可保留，未完成节点需确认后续跑。"
                    r.recovery["inFlight"] = item.get("activeNodeIds") or []
                    r.finished_at = time.time()
                    self._save(r)
                else:
                    r.state = RunState.UNKNOWN
                    r.error = r.error or "服务重启，未能确认该任务是否完成"
            self._runs[r.run_id] = r

    def _save(self, run: Run) -> None:
        if self._path is None:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            data = run.as_dict()
            if run.workdir is not None:
                data["_workdir"] = str(run.workdir)
            if run.recovery:
                data["_recovery"] = run.recovery
            snapshot = json.dumps(data, ensure_ascii=False, default=str)
            with closing(sqlite3.connect(self._path, timeout=2)) as db, db:
                db.execute("CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, snapshot TEXT NOT NULL)")
                db.execute("INSERT INTO runs VALUES (?, ?) ON CONFLICT(id) DO UPDATE SET snapshot = excluded.snapshot",
                           (run.run_id, snapshot))
        except (OSError, sqlite3.Error, TypeError, ValueError):
            log.exception("保存任务 %s 失败：%s", run.run_id, self._path)

    # ---- 接口 ----------------------------------------------------------

    def create(self, kind: str, *, workdir: Path | None = None, episode_id: str = "", allow_reuse: bool = False,
               read_workdirs: tuple[Path, ...] = (), director_task: dict | None = None, workflow_scope: str = "",
               workflow_board: str = "", recovery: dict | None = None) -> Run:
        rid = uuid.uuid4().hex[:12]
        r = Run(run_id=rid, kind=kind, director_task=director_task, workflow_scope=workflow_scope,
                workflow_board=workflow_board, workdir=workdir.resolve() if workdir is not None else None,
                recovery=recovery)

        def overlaps(first: Path, second: Path) -> bool:
            return first.is_relative_to(second) or second.is_relative_to(first)

        with self._lock:
            recovered_from = (recovery or {}).get("fromRunId")
            if recovered_from and any((previous.recovery or {}).get("fromRunId") == recovered_from
                                      for previous in self._runs.values()):
                raise WorkdirBusy("该中断任务已经提交过续跑，请查看运行记录")
            if workdir is not None:
                if (any(overlaps(workdir, active) for active in self._active_workdirs.values())
                        or any(overlaps(workdir, pending) for paths in self._read_workdirs.values() for pending in paths)
                        or any(overlaps(path, active) for path in read_workdirs for active in self._active_workdirs.values())):
                    raise WorkdirBusy("本集的同一节点或依赖分支正在运行，请等待完成" if kind == "engine-workflow"
                                      else "输出目录正在运行任务，请等待完成或指定另一目录")
                if episode_id and not allow_reuse:
                    from little_crew.runtime.episode import check_workdir_episode

                    _, conflict = check_workdir_episode(workdir, episode_id)
                    if conflict:
                        raise ValueError(f"{conflict}（换一个 out，或传 allowReuse=true）")
                self._active_workdirs[rid] = workdir
                if read_workdirs:
                    self._read_workdirs[rid] = read_workdirs
            self._runs[rid] = r
            self._save(r)
        return r

    def touch(self, run: Run) -> None:
        """状态变了之后调一下（落盘用；失败不影响主流程）。"""
        with self._lock:
            self._save(run)

    def get(self, rid: str) -> Run | None:
        with self._lock:
            return self._runs.get(rid)

    def all(self) -> list[Run]:
        with self._lock:
            return sorted(self._runs.values(), key=lambda r: r.created_at,
                          reverse=True)

    def workdir(self, rid: str) -> "Path | None":
        """Return the recorded directory, with a fallback for legacy runs."""
        run = self.get(rid)
        if run is None:
            return None
        if run.workdir is not None:
            return run.workdir
        delivery = str((run.result or {}).get("deliveryDir") or "")
        if not delivery:
            return None
        return Path(delivery).parent

    def abort_pending(self, rid: str, error: str = "任务启动取消") -> None:
        """Release active directory locks and mark an unstarted pending run failed."""
        with self._lock:
            run = self._runs.get(rid)
            self._active_workdirs.pop(rid, None)
            self._read_workdirs.pop(rid, None)
            if run is not None and run.state == RunState.PENDING:
                with run._event_lock:
                    run.error = error
                    run.finished_at = time.time()
                    run.state = RunState.FAILED
                run.emit("失败", state=RunState.FAILED, error=error)
                self._save(run)

    def start(self, run: Run, fn: Callable[[Run], Any]) -> None:
        """执行后台任务，保存业务结果并释放输出目录。"""
        def _wrap() -> None:
            with self._lock:
                with run._event_lock:
                    run.state = RunState.RUNNING
                run.emit("开始")
                self._save(run)
            out = None
            error = ""
            try:
                out = fn(run)
                if isinstance(out, Mapping) and out.get("ok") is False:
                    error = str(out.get("reason") or out.get("error") or "任务未交付")
            except Exception as exc:                            # noqa: BLE001
                error = f"{type(exc).__name__}: {exc}"
                traceback.print_exc()
            finally:
                with self._lock:
                    if out is not None:
                        run.result = out
                    run.error = error
                    run.finished_at = time.time()
                    interrupted = isinstance(out, Mapping) and bool(
                        out.get("interrupted") or out.get("cancelled"))
                    state = RunState.INTERRUPTED if interrupted else (
                        RunState.FAILED if error else RunState.SUCCEEDED)
                    run.emit("已中断" if interrupted else ("失败" if error else "完成"),
                             state=state, error=error)
                    with run._event_lock:
                        run.state = state
                    self._active_workdirs.pop(run.run_id, None)
                    self._read_workdirs.pop(run.run_id, None)
                    self._save(run)

        try:
            threading.Thread(target=_wrap, daemon=True, name=f"run-{run.run_id}").start()
        except RuntimeError as exc:
            with self._lock:
                with run._event_lock:
                    run.error = str(exc)
                    run.finished_at = time.time()
                    run.state = RunState.FAILED
                self._active_workdirs.pop(run.run_id, None)
                self._read_workdirs.pop(run.run_id, None)
                self._save(run)
            raise
