"""职业参数 schema 自检（P0，2026-11-24）：**参数必须真的被运行时消费**。

锁住七件事：

1 **schema 可读**：版本/分组/角色映射齐全，前后端读同一份文件。
2 **落点合法**：每个字段的 `runtime.kind` 只能是
   episode.body / workflow.params / node.field / ir。
3 **真的有人读**：episode.body 的 key 必须在 `api/api_handlers.py` 里被读取；
   workflow.params / node.field 的 key 必须在节点执行器/请求校验里被读取。
   —— 这一条是"假控件"的守门员：前端可以加控件，但 control 的 key 没人读就是红。
4 **角色映射完整**：全部默认名册职位（15 位）都有参数组，组必须存在。
5 **校验语义**：未知字段拒绝、类型/范围收敛、默认值补齐。
6 **项目级 → 请求体**：只有 `episode.body` 落点的字段会进请求体。
7 **职业级默认值**：`workflow.params` 落点的字段可作为节点默认值。
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from little_crew.agent.roster import DEFAULT_ROSTER
from little_crew.runtime import role_params as RP

_r: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    _r.append((name, bool(cond), detail))


def _read(rel: str) -> str:
    return (Path(__file__).resolve().parents[3] / rel).read_text(encoding="utf-8")


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    print("=" * 68)
    print("职业参数 schema —— 自检")
    print("=" * 68)

    data = RP.schema()
    groups = data.get("groups") or {}
    roles = data.get("roles") or {}

    print(); print("A. schema 结构")
    check("A1 ★★★ schema 可读且有版本", data.get("version") == 1 and bool(groups),
          str(data.get("version")))
    check("A2 ★★★ 分组齐全（project/text/image/video/audio/post）",
          {"project", "text", "image", "video", "audio", "post"} <= set(groups),
          str(sorted(groups)))
    check("A3 ★★★ 每个字段都有 runtime 落点",
          all(isinstance(spec, dict) and isinstance(spec.get("runtime"), dict)
              and str(spec["runtime"].get("kind")) in RP.PARAM_KINDS
              and str(spec["runtime"].get("key") or "").strip()
              for group in groups.values()
              for spec in (group.get("fields") or {}).values()),
          "存在缺 runtime/kind 的字段")

    print(); print("B. 真的有人读（防假控件）")
    server = "\n".join(_read(f"src/little_crew/api/{name}.py") for name in ("api_handlers", "api_paths", "episode_routes"))
    node_fields = _read("src/little_crew/runtime/node_workflow.py")
    engines_dir = Path(__file__).resolve().parents[3] / "src/little_crew/runtime/workflow_engines"
    node_params = "\n".join([
        _read("src/little_crew/runtime/node_workflow_roles.py"),
        *(p.read_text(encoding="utf-8") for p in sorted(engines_dir.glob("*.py"))),
    ])
    role_overrides = _read("src/little_crew/runtime/role_overrides.py")
    crew_read = set(re.findall(r'"([a-z_]+)"', role_overrides.split("unsupported")[0]))
    body_read = set(re.findall(r'body\.get\("([a-zA-Z][\w.]*)"', server))
    body_read |= set(re.findall(r'body\["([a-zA-Z][\w.]*)"\]', server))
    nf_read = set(re.findall(r'node\.get\("([^"]+)"', node_fields))
    nf_read |= set(re.findall(r'node\["([^"]+)"\]', node_fields))
    np_read = set(re.findall(r'(?:run|self)\.params\.get\("([^"]+)"', node_params))
    np_read |= set(re.findall(r'run\.params\["([^"]+)"\]', node_params))
    # `settings = {key: self.params[key] for key in ("width", "height", ...)}` 这种批量读取
    for block in re.findall(r'self\.params\[key\] for key in \(([^)]*)\)', node_params):
        np_read |= set(re.findall(r'"([^"]+)"', block))
    missing: list[str] = []
    for group_name, group in groups.items():
        for field, spec in (group.get("fields") or {}).items():
            runtime = (spec or {}).get("runtime") or {}
            kind = runtime.get("kind")
            key = str(runtime.get("key") or "")
            if kind == "episode.body" and key not in body_read:
                missing.append(f"{group_name}.{field}→body.{key}")
            if kind == "workflow.params" and key not in np_read:
                missing.append(f"{group_name}.{field}→params.{key}")
            if kind == "node.field" and key not in nf_read:
                missing.append(f"{group_name}.{field}→node.{key}")
            if kind == "crew_settings" and key not in crew_read:
                missing.append(f"{group_name}.{field}→crewLlm.{key}")
    check("B1 ★★★ schema 里每个参数后端都真的读（没有假控件）", not missing,
          str(missing[:6]))
    crew_keys = {str((spec.get("runtime") or {}).get("key"))
                 for group in groups.values()
                 for spec in (group.get("fields") or {}).values()
                 if (spec.get("runtime") or {}).get("kind") == "crew_settings"}
    check("B2 ★★★ crew_settings 落点被 crewLlm 白名单接受", not crew_keys or crew_keys <= crew_read,
          str(sorted(crew_keys - crew_read)))

    print(); print("C. 角色映射")
    roster_ids = {str(spec.agent_id) for spec in DEFAULT_ROSTER}
    unmapped = sorted(roster_ids - set(roles))
    unknown = sorted(set(roles) - roster_ids)
    bad_group = [rid for rid, entry in roles.items()
                 if not isinstance(entry, dict) or str(entry.get("group")) not in groups]
    check("C1 ★★★ 全部默认名册职位（15 位）都有参数组", not unmapped, str(unmapped))
    check("C2 ★★ 没有名册外的职业", not unknown, str(unknown))
    check("C3 ★★ 每个职业引用的组都存在", not bad_group, str(bad_group))
    presets = data.get("presets") or {}
    project_keys = set(RP.project_fields())
    bad_presets = [name for name, preset in presets.items()
                   if not isinstance(preset, dict)
                   or not isinstance(preset.get("params"), dict)
                   or bool(set(preset["params"]) - project_keys)]
    check("C4 ★★★ 预设只引用项目级字段", not bad_presets, str(bad_presets))
    preset_errors = [name for name, preset in presets.items()
                     if RP.validate((preset or {}).get("params") or {})[1]]
    check("C5 ★★ 每个预设的参数都能通过校验", not preset_errors, str(preset_errors))

    print(); print("D. 校验语义")
    clean, errors = RP.validate({"styleHint": "国漫厚涂", "shotsTarget": 12,
                                 "cover": True, "scriptThreshold": 0.6})
    check("D1 ★★★ 合法值通过、默认值补齐", not errors and clean.get("styleHint") == "国漫厚涂"
          and clean.get("shotsTarget") == 12 and clean.get("cover") is True, str(errors[:2]))
    _, e1 = RP.validate({"不存在的参数": 1})
    check("D2 ★★★ 未知参数被拒绝", bool(e1), str(e1[:1]))
    _, e2 = RP.validate({"shotsTarget": 999})
    check("D3 ★★★ 越界被拒绝", bool(e2), str(e2[:1]))
    _, e3 = RP.validate({"shotsTarget": "不是数字"})
    check("D4 ★★ 类型不对被拒绝", bool(e3), str(e3[:1]))

    print(); print("E. 项目级 → 请求体 / 职业级默认值")
    body = RP.to_episode_body({"styleHint": "写实电影感", "shotsTarget": 8,
                               "cover": True, "scriptThreshold": 0.5})
    check("E1 ★★★ 只翻译 episode.body 落点、key 不变",
          body.get("styleHint") == "写实电影感" and body.get("shotsTarget") == 8
          and body.get("cover") is True and body.get("scriptThreshold") == 0.5,
          str(body))
    defaults = RP.node_defaults("dialogue_editor")
    check("E2 ★★ 职业默认值取 workflow.params 的 default",
          defaults.get("maxLine") == 60, str(defaults))
    check("E3 ★★ 未映射的职业返回空默认值", RP.node_defaults("no_such_role") == {})
    crew = RP.crew_defaults({"textTemperature": 0.3})
    text_roles = [rid for rid, entry in (data.get("roles") or {}).items()
                  if isinstance(entry, dict) and entry.get("group") == "text"]
    check("E4 ★★★ 项目级文本温度 → 文本岗位 crewLlm 默认值",
          bool(crew) and all(crew.get(rid, {}).get("temperature") == 0.3 for rid in text_roles),
          f"{len(crew)} 个岗位")
    check("E5 ★★ None 默认值不翻译进请求体",
          RP.to_episode_body({"textTemperature": None}) == {})

    print(); print("F. 稳定性")
    check("F1 ★★★ 两次加载内容一致", json.dumps(RP.schema(), sort_keys=True)
          == json.dumps(data, sort_keys=True))

    n = sum(1 for _, ok, _ in _r if ok)
    print()
    for name, ok, detail in _r:
        print(f" [{'v' if ok else 'X'}] {name}")
        if detail and not ok:
            print(f"       {detail}")
    print("=" * 68)
    print(f"结果：{n}/{len(_r)} 通过")
    return 0 if n == len(_r) else 1


if __name__ == "__main__":
    raise SystemExit(main())
