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
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Mapping

from little_crew.config import path_scope_key


log = logging.getLogger(__name__)


class WorkdirBusy(RuntimeError):
    """A task already holds the same work directory or an overlapping directory."""


class RunState:
    """Durable run states. Pause and provider phases are tracked separately."""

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
    context: dict[str, Any] = field(default_factory=dict)
    # Internal receipts contain no API keys, prompts, signed URLs or client-supplied paths.
    receipts: dict[str, dict[str, Any]] = field(default_factory=dict)
    _event_lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False, compare=False)

    def unsettled_jobs(self) -> set[str]:
        nodes = (self.result or {}).get("nodes", {})
        return {key for key, job in self.receipts.items()
                if job.get("phase") in {"unverified", "polling", "queued", "rendering", "downloading", "processing", "ready"}
                and nodes.get(key, {}).get("status") != "ready"}

    def needs_reconciliation(self) -> bool:
        return bool(self.unsettled_jobs())

    def recovered_versions(self, latest: dict) -> dict[str, str]:
        """Only completed, board-bound downloads can resolve an outstanding receipt."""
        versions = {}
        for key in self.unsettled_jobs():
            child = latest.get((self.run_id, key))
            if (child and child.state == RunState.SUCCEEDED and self.workflow_board
                    and child.workflow_board == self.workflow_board
                    and (revision := (child.result or {}).get("mediaRevision"))):
                versions[key] = revision
        return versions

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


def latest_retrievals(runs) -> dict:
    """Input is newest first. Keep the source run immutable, including its error."""
    latest = {}
    for run in runs:
        if run.kind == "media-retrieval":
            latest.setdefault((run.context.get("sourceRunId"), run.context.get("nodeId")), run)
    return latest


class RunRegistry:
    """Persist each changed task independently and retain its last durable result."""

    def __init__(self, state_dir: Any = None) -> None:
        self._lock = threading.Lock()
        self._runs: dict[str, Run] = {}
        self._active_workdirs: dict[str, tuple[Path, ...]] = {}
        self._read_workdirs: dict[str, tuple[Path, ...]] = {}
        self._node_listeners: list[Callable[[Run, str], None]] = []
        self._finish_listeners: list[Callable[[str], None]] = []
        self._path = (Path(str(state_dir)) / "runs.sqlite3") if state_dir else None
        if self._path is not None:
            self._load()

    # ---- 落盘 ----------------------------------------------------------

    def _load(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self._path, timeout=2)) as db, db:
                db.execute("CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, snapshot TEXT NOT NULL)")
                db.execute("PRAGMA journal_mode=WAL")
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
                        recovery=item.get("_recovery"), context=item.get("_context") or {},
                        receipts=item.get("_receipts") or {})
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
                    r.finished_at = r.finished_at or time.time()
                    self._save(r)
            self._runs[r.run_id] = r

    def _save(self, run: Run) -> bool:
        if self._path is None:
            return True
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            data = run.as_dict()
            if run.context:
                data["_context"] = run.context
            if run.receipts:
                data["_receipts"] = run.receipts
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
            return False
        return True

    def _finish_locked(self, run: Run, state: str, error: str, result: Any = None) -> None:
        """Commit the terminal snapshot before polling, SSE or close handlers observe completion."""
        stage = {RunState.FAILED: "失败", RunState.INTERRUPTED: "已中断", RunState.SUCCEEDED: "完成"}[state]
        with run._event_lock:
            now = time.time()
            if (state == RunState.INTERRUPTED and run.kind == "engine-workflow" and run.recovery
                    and run.active_node_ids):
                run.recovery = {**run.recovery, "inFlight": list(run.active_node_ids)}
            event = {"at": now, "stage": stage, "state": state, "error": error}
            finished = replace(run, state=state, error=error, finished_at=now, stage=stage,
                               result=run.result if result is None else result, events=[*run.events, event])
            if not self._save(finished) and not self._save(finished):
                stage += "（任务记录未保存，重启前请核对原任务）"
                event["stage"] = stage
            self._active_workdirs.pop(run.run_id, None)
            self._read_workdirs.pop(run.run_id, None)
            run.stage, run.result, run.error, run.finished_at = stage, finished.result, error, now
            run.events.append(event)
            run.state = state

    # ---- 接口 ----------------------------------------------------------

    def create(self, kind: str, *, workdir: Path | None = None, episode_id: str = "", allow_reuse: bool = False,
               read_workdirs: tuple[Path, ...] = (), additional_writes: tuple[Path, ...] = (),
               director_task: dict | None = None, workflow_scope: str = "",
               workflow_board: str = "", recovery: dict | None = None,
               context: dict[str, Any] | None = None) -> Run:
        rid = uuid.uuid4().hex[:12]
        workdir = workdir.resolve() if workdir is not None else None
        writes = (workdir, *(path.resolve() for path in additional_writes)) if workdir is not None else ()
        read_workdirs = tuple(path.resolve() for path in read_workdirs)
        r = Run(run_id=rid, kind=kind, director_task=director_task, workflow_scope=workflow_scope,
                workflow_board=workflow_board, workdir=workdir,
                recovery=recovery, context=context or ({"episodeId": episode_id} if episode_id else {}))

        def overlaps(first: Path, second: Path) -> bool:
            first, second = path_scope_key(first), path_scope_key(second)
            return first.is_relative_to(second) or second.is_relative_to(first)

        with self._lock:
            recovered_from = (recovery or {}).get("fromRunId")
            if recovered_from and any((previous.recovery or {}).get("fromRunId") == recovered_from
                                      for previous in self._runs.values()):
                raise WorkdirBusy("该中断任务已经提交过续跑，请查看运行记录")
            if recovered_from and workflow_board and (source := self._runs.get(recovered_from)):
                # The workdir reservation below covers live writers. Catch a completed
                # retake between the original failure and confirmation under the same lock.
                for newer in self._runs.values():
                    if (newer.kind != kind or newer.workflow_board != workflow_board
                            or newer.created_at <= source.created_at):
                        continue
                    records = (newer.result or {}).get("nodes", {})
                    for key in r.context.get("resumeWrites", ()):
                        record = records.get(key, {})
                        if record.get("status") == "ready" and not record.get("cacheHit"):
                            raise WorkdirBusy("原任务中已有节点重新完成，请保留新产物，从当前画布选择剩余节点。")
            if workdir is not None:
                # Reserve the complete write set atomically. Readers may share the same inputs.
                if (any(overlaps(path, active) for group in self._active_workdirs.values()
                        for active in group for path in (*writes, *read_workdirs))
                        or any(overlaps(path, pending) for paths in self._read_workdirs.values()
                               for pending in paths for path in writes)):
                    raise WorkdirBusy("本集的同一节点或依赖分支正在运行，请等待完成" if kind == "engine-workflow"
                                      else "输出目录正在运行任务，请等待完成或指定另一目录")
                if episode_id and not allow_reuse:
                    from little_crew.runtime.episode import check_workdir_episode

                    _, conflict = check_workdir_episode(workdir, episode_id)
                    if conflict:
                        raise ValueError(f"{conflict}（换一个 out，或传 allowReuse=true）")
                if kind == "episode" and any(
                    previous.kind == "episode" and previous.state in RunState.TERMINAL
                    and previous.workdir is not None and path_scope_key(previous.workdir) == path_scope_key(workdir)
                    for previous in self._runs.values()
                ):
                    from little_crew.runtime.progress import CANCEL_FILE, PAUSE_FILE, PAUSED_FILE

                    try:
                        for name in (CANCEL_FILE, PAUSE_FILE, PAUSED_FILE):
                            (workdir / name).unlink(missing_ok=True)
                    except OSError as exc:
                        raise ValueError("无法清理输出目录里上次运行的停止或暂停标记") from exc
                self._active_workdirs[rid] = writes
                if read_workdirs:
                    self._read_workdirs[rid] = read_workdirs
            self._runs[rid] = r
            self._save(r)
        return r

    def control_episode(self, run_id: str, action: str) -> dict[str, bool]:
        """Apply a control only while the run owns its output directory."""
        from little_crew.runtime.progress import (
            pause_effective, pause_requested, request_cancel, request_pause, request_resume,
        )

        with self._lock:
            run = self._runs.get(run_id)
            writes = self._active_workdirs.get(run_id)
            if run is None or run.kind != "episode" or not writes:
                raise WorkdirBusy("该任务已结束或没有活动的输出目录")
            workdir = writes[0]
            if action == "cancel":
                if not request_cancel(workdir, "用户请求停止任务"):
                    raise WorkdirBusy("未能写入停止请求，请检查输出目录")
                return {"ok": True, "cancelled": True}
            if action == "pause":
                if not request_pause(workdir, "来自 API 的人工暂停"):
                    raise WorkdirBusy("未能写入暂停请求，请检查输出目录")
                run.emit("人工暂停请求", note="将在下一个阶段边界停住")
            elif action == "resume":
                request_resume(workdir)
                if pause_requested(workdir):
                    raise WorkdirBusy("未能移除暂停标记，请检查输出目录")
                run.emit("人工继续", note="若在等待中则立即继续")
            else:
                raise ValueError("未知的整集任务控制操作")
            return {"ok": True, "pauseRequested": pause_requested(workdir), "paused": pause_effective(workdir)}

    def record_model(self, run: Run, node_id: str, model: str) -> None:
        with self._lock:
            models = run.context.get("models", {})
            known = models.get(node_id, [])
            if model not in known and len(known) < 12:
                run.context = {**run.context, "models": {**models, node_id: [*known, model[:150]]}}

    def record_receipt(self, run: Run, node_id: str, receipt: dict) -> None:
        """Publish immutable snapshots so readers never see half-written task metadata."""
        with self._lock:
            before_send = receipt.get("phase") == "unverified" and not receipt.get("taskId")
            if before_send and receipt.get("requestHash") and run.workflow_board:
                # Local ComfyUI has no idempotency token. Never re-submit a lost response.
                for prior in reversed(self._runs.values()):
                    previous = prior.receipts.get(node_id)
                    if (prior is run or prior.kind != "engine-workflow" or not previous
                            or prior.workflow_board != run.workflow_board
                            or previous.get("binding") != receipt.get("binding")
                            or previous.get("requestHash") != receipt["requestHash"]
                            or node_id not in prior.unsettled_jobs()):
                        continue
                    if node_id not in prior.recovered_versions(latest_retrievals(reversed(self._runs.values()))):
                        raise ValueError(f"相同请求已有待核对任务 {prior.run_id}，请到任务中心查看，未重复提交。")
            old = run.receipts
            run.receipts = {**old, node_id: dict(receipt)}
            if not self._save(run) and not self._save(run):
                if before_send and old.get(node_id, {}).get("phase") in {"waiting", "preparing"}:
                    run.receipts = old
                    raise ValueError("无法保存任务记录，已停止提交，请检查磁盘空间。")
                if receipt.get("taskId"):
                    raise ValueError("任务已受理，编号暂未落盘，请先核对原任务，避免重复提交。")

    def resolve_local_submission(self, run_id: str, key: str, root: Path) -> None:
        """Record a manual rejection only. Never re-submit or forget an accepted job."""
        from little_crew.runtime import video_h3_jobs

        with self._lock:
            run = self._runs.get(run_id)
            job = run.receipts.get(key, {}) if run else {}
            if (not run or run.kind != "engine-workflow" or run.state not in RunState.TERMINAL
                    or key not in run.unsettled_jobs() or job.get("phase") != "unverified"
                    or job.get("adapter") != video_h3_jobs.PROTOCOL or job.get("taskId")
                    or not isinstance(job.get("pending"), str)):
                raise ValueError("没有可核对的本机回执")
            marker = video_h3_jobs._pending(root, job["pending"])
            if marker.is_symlink() or marker.parent.is_symlink() or marker.parent.is_junction():
                raise ValueError("回执路径异常")
            if any(other.state not in RunState.TERMINAL and
                   any(item.get("pending") == job["pending"] for item in other.receipts.values())
                   for other in self._runs.values()):
                raise ValueError("仍有任务在使用回执")
            if marker.is_file():
                if marker.read_text(encoding="ascii") != "!unverified":
                    raise ValueError("本机任务已有编号")
                marker.unlink()
            old = run.receipts
            run.receipts = {**old, key: {**job, "phase": "rejected", "confirmedUnaccepted": True}}
            if not self._save(run):
                run.receipts = old
                raise ValueError("回执写入失败")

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
            if run is None or run.state != RunState.PENDING:
                return
            self._finish_locked(run, RunState.FAILED, error)
        self._notify_finished(rid)

    def on_node_settled(self, listener: Callable[[Run, str], None]) -> None:
        with self._lock:
            self._node_listeners.append(listener)

    def notify_node_settled(self, run: Run, node_id: str) -> None:
        with self._lock:
            listeners = tuple(self._node_listeners)
        for listener in listeners:
            try:
                listener(run, node_id)
            except Exception:
                log.exception("节点产物检查失败：%s / %s", run.run_id, node_id)

    def on_finished(self, listener: Callable[[str], None]) -> None:
        with self._lock:
            self._finish_listeners.append(listener)

    def _notify_finished(self, run_id: str) -> None:
        with self._lock:
            listeners = tuple(self._finish_listeners)
        for listener in listeners:
            try:
                listener(run_id)
            except Exception:  # Completion and workdir release already succeeded.
                log.exception("任务完成事件回调失败：%s", run_id)

    def start(self, run: Run, fn: Callable[[Run], Any]) -> None:
        """执行后台任务，保存业务结果并释放输出目录。"""
        def _wrap() -> None:
            with self._lock:
                if run.state != RunState.PENDING:
                    return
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
                    interrupted = isinstance(out, Mapping) and bool(
                        out.get("interrupted") or out.get("cancelled"))
                    state = RunState.INTERRUPTED if interrupted else (
                        RunState.FAILED if error else RunState.SUCCEEDED)
                    self._finish_locked(run, state, error, out)
                self._notify_finished(run.run_id)

        try:
            threading.Thread(target=_wrap, daemon=True, name=f"run-{run.run_id}").start()
        except RuntimeError as exc:
            with self._lock:
                self._finish_locked(run, RunState.FAILED, str(exc))
            raise
