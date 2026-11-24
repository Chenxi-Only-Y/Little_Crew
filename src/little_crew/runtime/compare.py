"""双计划对比（A/B，P3，2026-11-24）：**跑之前先看清两套参数差在哪**。

A/B 两版拆成两件事：
1 **双计划对比**（本模块，纯函数）：同一剧本 + 两套参数 → 两份计划 → 差异化摘要。
   零成本，先在计划层做决定。
2 **双运行编排**（`api/server.py` 的 `/v1/compare*`）：各跑一集、分目录、并排对比、
   选一版"提升为交付"。

本模块只做纯计算：不建运行、不写盘（除了调用方要的 JSON），方便单测与复用。
"""
from __future__ import annotations

import json
from typing import Any, Mapping

__all__ = ["diff_plans", "plan_summary"]


def _nodes(plan: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    return {str(n.get("id")): n for n in (plan.get("nodes") or ()) if isinstance(n, Mapping)}


def _node_key(node: Mapping[str, Any]) -> str:
    role = str(node.get("roleId") or "")
    art = str(node.get("artifactType") or "")
    return f"{role}:{art}" if role else str(node.get("id") or "")


def plan_summary(plan: Mapping[str, Any]) -> dict[str, Any]:
    """给对比视图用的一行摘要。"""
    nodes = plan.get("nodes") or ()
    plan_roles = sorted({str(n.get("roleId")) for n in nodes if n.get("roleId")})
    return {
        "episodeId": str(plan.get("episodeId") or ""),
        "hash": str(plan.get("hash") or ""),
        "nodes": len(nodes),
        "edges": len(plan.get("edges") or ()),
        "roles": len(plan_roles),
        "skippedStages": list((plan.get("skips") or {}).get("stages") or ()),
        "skippedRoles": list((plan.get("skips") or {}).get("roles") or ()),
    }


def diff_plans(plan_a: Mapping[str, Any], plan_b: Mapping[str, Any]) -> dict[str, Any]:
    """比较两份计划：节点/产物/职位/跳过阶段/参数差异。

    `identical=True` 只表示"结构一致"，不比较 hash（hash 含集号与参数）。
    """
    nodes_a, nodes_b = _nodes(plan_a), _nodes(plan_b)
    # 只比较**会执行**的节点（status=planned）；被跳过的节点会让"看起来一样"，
    # 而 A/B 的差别恰恰常是"B 多跑了封面/配音"。
    keys_a = {_node_key(n) for n in nodes_a.values() if n.get("status") == "planned"}
    keys_b = {_node_key(n) for n in nodes_b.values() if n.get("status") == "planned"}
    roles_a = {str(n.get("roleId")) for n in nodes_a.values()
               if n.get("roleId") and n.get("status") == "planned"}
    roles_b = {str(n.get("roleId")) for n in nodes_b.values()
               if n.get("roleId") and n.get("status") == "planned"}
    skips_a = list((plan_a.get("skips") or {}).get("stages") or ())
    skips_b = list((plan_b.get("skips") or {}).get("stages") or ())
    params_a = dict(plan_a.get("params") or {})
    params_b = dict(plan_b.get("params") or {})
    params_diff = {key: {"a": params_a.get(key), "b": params_b.get(key)}
                   for key in set(params_a) | set(params_b)
                   if params_a.get(key) != params_b.get(key)}
    summary_a, summary_b = plan_summary(plan_a), plan_summary(plan_b)
    only_a = sorted(keys_a - keys_b)
    only_b = sorted(keys_b - keys_a)
    skipped_only_a = [s for s in skips_a if s not in skips_b]
    skipped_only_b = [s for s in skips_b if s not in skips_a]
    identical = (not only_a and not only_b and not params_diff
                 and set(skips_a) == set(skips_b)
                 and summary_a["nodes"] == summary_b["nodes"])
    return {
        "identical": identical,
        "a": summary_a,
        "b": summary_b,
        "nodes": {"a": summary_a["nodes"], "b": summary_b["nodes"],
                  "delta": summary_b["nodes"] - summary_a["nodes"]},
        "edges": {"a": summary_a["edges"], "b": summary_b["edges"],
                  "delta": summary_b["edges"] - summary_a["edges"]},
        "artifacts": {"onlyA": only_a, "onlyB": only_b},
        "roles": {"onlyA": sorted(roles_a - roles_b), "onlyB": sorted(roles_b - roles_a)},
        "skipped": {"onlyA": skipped_only_a, "onlyB": skipped_only_b},
        "params": params_diff,
    }


def dumps(diff: Mapping[str, Any]) -> str:
    return json.dumps(diff, ensure_ascii=False, indent=2)
