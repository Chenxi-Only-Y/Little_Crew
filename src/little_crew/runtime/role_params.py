"""职业参数 schema（P0，2026-11-24）：**参数必须真的被运行时消费**。

设计目标（与用户确认过的三层模型一致）：

1 **项目/画布级**：一次运行内共享（画风、主渲染模型、目标镜头数/时长、开关…）；
2 **职业级**：每个职业一组默认值（文本模型、出图服务、音色、单镜时长/帧率…）；
3 **节点级**：画布节点覆盖职业默认（前端已有 15 个控件，均确认被运行时消费）。

本模块只做三件事：**加载 schema、校验值、把项目级参数翻译成单集请求体**。
它不猜参数：每个字段都声明 `runtime.kind/key`，由
`runtime/role_params_check.py` 验证这个 key 在后端**确实被读取**——
没有消费的字段宁可不出现在 schema 里（避免假控件）。

放置位置：`contracts/role_params.json`，与产物契约同一目录，
前后端读同一份（前端构建期 import，后端运行期读）。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

__all__ = ["schema", "project_fields", "validate", "to_episode_body",
           "crew_defaults", "role_group", "node_defaults", "PARAM_KINDS"]

#: 允许的参数落点（必须是运行时会读的地方）
PARAM_KINDS = ("episode.body", "workflow.params", "node.field", "ir",
               "crew_settings")


def _contracts_path() -> Path:
    packaged = Path(__file__).with_name("role_params.json")
    if packaged.is_file():
        return packaged
    from little_crew.config import repo_root

    return repo_root() / "contracts" / "role_params.json"


def schema() -> dict[str, Any]:
    """整份 schema（读文件；坏了返回空 dict，不抛）。"""
    try:
        data = json.loads(_contracts_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def project_fields() -> dict[str, dict[str, Any]]:
    groups = schema().get("groups") or {}
    project = groups.get("project") if isinstance(groups, dict) else None
    fields = (project or {}).get("fields") if isinstance(project, dict) else None
    return dict(fields or {})


def _coerce(value: Any, spec: Mapping[str, Any]) -> tuple[Any, str]:
    """按控件类型把值收敛；非法时返回 `(None, 错误)`。"""
    control = str(spec.get("control") or "text")
    if control == "switch":
        return bool(value), ""
    if control == "number":
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None, f"应为数字，收到 {value!r}"
        if not (number == number) or number in (float("inf"), float("-inf")):
            return None, "不是有效数字"
        lo, hi = spec.get("min"), spec.get("max")
        if lo is not None and number < float(lo):
            return None, f"不能小于 {lo}"
        if hi is not None and number > float(hi):
            return None, f"不能大于 {hi}"
        return number, ""
    if control == "select":
        return str(value), ""
    return str(value), ""


def validate(values: Mapping[str, Any] | None) -> tuple[dict[str, Any], list[str]]:
    """校验项目级参数：未知字段拒绝，类型/范围收敛。

    返回 `(clean, errors)`；`clean` 只含 schema 里声明过的字段（带默认值）。
    """
    fields = project_fields()
    clean: dict[str, Any] = {key: spec.get("default") for key, spec in fields.items()}
    errors: list[str] = []
    for key, raw in dict(values or {}).items():
        spec = fields.get(str(key))
        if not isinstance(spec, dict):
            errors.append(f"未知参数 {key!r}（不在 role_params.json 的 project 组里）")
            continue
        value, why = _coerce(raw, spec)
        if why:
            errors.append(f"{spec.get('label') or key}：{why}")
            continue
        clean[str(key)] = value
    return clean, errors


def to_episode_body(values: Mapping[str, Any] | None) -> dict[str, Any]:
    """把项目级参数翻译成 `POST /v1/episode` 的请求字段（只翻译有 runtime 映射的）。"""
    fields = project_fields()
    body: dict[str, Any] = {}
    for key, value in dict(values or {}).items():
        if value is None:
            continue
        spec = fields.get(str(key)) or {}
        runtime = spec.get("runtime") if isinstance(spec, dict) else None
        if not isinstance(runtime, dict) or runtime.get("kind") != "episode.body":
            continue
        target = str(runtime.get("key") or "").strip()
        if target:
            body[target] = value
    return body


def crew_defaults(values: Mapping[str, Any] | None) -> dict[str, dict[str, Any]]:
    """项目级 → 文本岗位的 crewLlm 默认值（只对 crew_settings 落点、且值非空）。"""
    fields = project_fields()
    data = schema()
    roles = data.get("roles") or {}
    out: dict[str, dict[str, Any]] = {}
    for key, value in dict(values or {}).items():
        if value is None:
            continue
        spec = fields.get(str(key)) or {}
        runtime = spec.get("runtime") if isinstance(spec, dict) else None
        if not isinstance(runtime, dict) or runtime.get("kind") != "crew_settings":
            continue
        target = str(runtime.get("key") or "").strip()
        if not target:
            continue
        for role_id, entry in roles.items():
            group = data.get("groups", {}).get(str((entry or {}).get("group") or "")) or {}
            if group.get("title", "").startswith("文本") or str((entry or {}).get("group")) == "text":
                out.setdefault(str(role_id), {})[target] = value
    return out


def role_group(role_id: str) -> dict[str, Any]:
    """某职业的参数组（含分组字段默认值）。"""
    data = schema()
    roles = data.get("roles") or {}
    entry = roles.get(str(role_id)) if isinstance(roles, dict) else None
    if not isinstance(entry, dict):
        return {}
    groups = data.get("groups") or {}
    group = groups.get(str(entry.get("group") or ""))
    if not isinstance(group, dict):
        return {}
    return {"group": str(entry.get("group") or ""), "title": group.get("title"),
            "fields": dict(group.get("fields") or {})}


def node_defaults(role_id: str) -> dict[str, Any]:
    """职业级默认值：只取 `workflow.params` 落点的字段（节点级可覆盖）。"""
    group = role_group(role_id)
    out: dict[str, Any] = {}
    for name, spec in (group.get("fields") or {}).items():
        if not isinstance(spec, dict):
            continue
        runtime = spec.get("runtime") or {}
        if runtime.get("kind") == "workflow.params":
            default = spec.get("default")
            if default not in (None, ""):
                out[str(runtime.get("key") or name)] = default
    return out
