"""Workspace paths, output boundaries and episode parameters."""
from __future__ import annotations

import json
import os
import re
from hashlib import sha256
from pathlib import Path
from typing import Any
from typing import Mapping


#: 集号的合法形状。它会进 shotId、检查点账本与报告 ——
#: 放行任意字符串等于把那三处都交给调用方决定。
_EPISODE_ID = re.compile(r"^[A-Za-z0-9_-]{1,32}$")

_SCRIPT_ARTIFACT_EXTS = frozenset({".html", ".htm", ".svg", ".xml", ".js", ".mjs", ".xhtml"})
_SENSITIVE_DIR_NAMES = frozenset({".git", ".ssh", ".gnupg", ".aws", ".kube", ".docker"})


def _apply_episode_params(body: Mapping[str, Any], *, prevalidated: bool = False) -> tuple[dict[str, Any], list[str]]:
    out = dict(body)
    if out.get("params") is None:
        return out, []
    from little_crew.runtime.role_params import (
        crew_defaults as _params_crew,
        to_episode_body as _params_body,
        validate as _params_validate,
    )

    if prevalidated and isinstance(out.get("params"), Mapping):
        clean = dict(out["params"])
    else:
        clean, errors = _params_validate(out.get("params"))
        if errors:
            return out, list(errors)
    crew_patch = _params_crew(clean)
    existing_crew = {
        str(k): dict(v)
        for k, v in (out.get("crewLlm") or {}).items()
        if isinstance(v, Mapping)
    }
    if crew_patch:
        merged_crew = {**existing_crew}
        for role, values in crew_patch.items():
            merged_crew[role] = {**values, **(existing_crew.get(role) or {})}
        out["crewLlm"] = merged_crew
    elif existing_crew:
        out["crewLlm"] = existing_crew
    return {**_params_body(clean), **out, "params": clean}, []


def _is_sensitive_script_path(raw_path: Path, resolved: Path) -> bool:
    if (any(p.is_symlink() or p.is_junction() for p in (raw_path, *raw_path.parents))
            or any(p.startswith(".") for p in (*raw_path.parts, *resolved.parts))):
        return True
    if any(part.lower() in _SENSITIVE_DIR_NAMES or part.lower().startswith(".env") for part in resolved.parts):
        return True
    from little_crew.config import env_path, repo_root, secrets_path
    from little_crew.models.custom_providers import resolve_path

    protected = [env_path().resolve(), secrets_path().resolve(), resolve_path().resolve(), (repo_root() / "config").resolve()]
    custom_cfg = str(os.environ.get("LITTLE_CREW_CONFIG_DIR") or "").strip()
    if custom_cfg:
        protected.append(Path(custom_cfg).expanduser().resolve())
    return any(resolved == target or resolved.is_relative_to(target) for target in protected)


def run_state_dir() -> Path:
    return Path(os.environ.get("LITTLE_CREW_RUNS_DIR") or "outputs/.api-runs")


def workbench_identity() -> str:
    """Identify the local service data so desktop clients can safely reuse it."""
    from little_crew.config import env_path
    from little_crew.models.custom_providers import resolve_path

    paths = (env_path(), resolve_path(), run_state_dir(), out_root())
    values = [os.path.normcase(str(path.expanduser().resolve())) for path in paths]
    return sha256(json.dumps(values, ensure_ascii=False).encode("utf-8")).hexdigest()


def out_root() -> Path:
    """`POST /v1/episode` 允许写盘的**唯一根目录**。

    默认 `outputs/`（相对进程工作目录）；可用 `LITTLE_CREW_OUT_ROOT` 覆盖。
    存在的理由见 `safe_out()` —— 写盘范围必须有一处**可声明**的边界。
    """
    raw = os.environ.get("LITTLE_CREW_OUT_ROOT") or "outputs"
    return Path(raw).expanduser().resolve()


def _episode_media(body: Mapping[str, Any]) -> dict[str, Any]:
    from little_crew.runtime.run_options import media_options

    maximum = body.get("visionMax")
    return media_options(voice=bool(body.get("voice", False)),
                         vision_review=bool(body.get("visionReview", False)),
                         vision_model=str(body.get("visionModel") or ""),
                         vision_max=int(maximum) if maximum is not None else 12,
                         lipsync=bool(body.get("lipsync", False)))


def resolve_out(raw: Any) -> Path:
    """**只解析与校验** `out`，不建目录；越界抛 `ValueError`。

    分成两步的理由：路由层要在**开后台任务之前**就拦住越界请求 ——
    否则客户端拿到 `runId`、任务在后台失败，它永远等不到结果
    （而"错在客户端"这种情况本来能立刻说清）。
    """
    from little_crew.config import path_scope_key

    root = out_root()
    want = Path(str(raw or "outputs/api")).expanduser()
    target = (want if want.is_absolute() else Path.cwd() / want).resolve()
    try:
        path_scope_key(target).relative_to(path_scope_key(root))
    except ValueError:
        raise ValueError(
            f"out 越界：{raw!r} 不在允许的根目录 {root} 之内"
            f"（要改根目录请设 LITTLE_CREW_OUT_ROOT）") from None
    return target


def resolve_series_dir(raw: Any) -> Path | None:
    """API 系列目录只能由配置的根目录承接。"""
    value = str(raw or os.environ.get("LITTLE_CREW_SERIES_DIR") or "").strip()
    if not value:
        return None
    root = Path(os.environ.get("LITTLE_CREW_SERIES_ROOT") or out_root()).expanduser().resolve()
    target = Path(value).expanduser().resolve()
    if not target.is_relative_to(root):
        raise ValueError(f"seriesDir 必须位于系列根目录 {root}")
    return target


def episode_series_dir(body: Mapping[str, Any]) -> Path | None:
    series_key = body.get("seriesKey")
    if series_key is None:
        return resolve_series_dir(body.get("seriesDir"))
    from little_crew.runtime.story_bible import project_path
    return project_path(series_key)


def safe_out(raw: Any) -> Path:
    """把请求体里的 `out` 变成**根目录之内**的真实路径并建目录；越界就拒。

    ## 为什么必须有（2026-10-23 审计 M-25）

    原来是：

        out = Path(str(body.get("out") or "outputs/api"))
        out.mkdir(parents=True, exist_ok=True)

    于是请求体里的 `out` 可以是**绝对路径**（`C:\\Windows\\...`）或含 `..`
    的相对路径（`../../.ssh`）—— `mkdir(parents=True)` 会照单创建，
    而它随后成为整集的**工作目录**（产物、缓存、检查点、报告全写进去）。
    HTTP 请求经过来源检查，输出路径仍由运行时独立校验。

    判据与 `runtime.studio._static` 一致：`resolve()` 之后必须 `relative_to(root)`。
    相对路径仍按**进程 cwd** 解析（保持既有调用方的行为不变），
    只是解析完必须落在根目录里 —— 这才是把 `..` 夹住的地方。
    """
    target = resolve_out(raw)
    target.mkdir(parents=True, exist_ok=True)
    return target
