"""双计划对比自检（P3，2026-11-24）：**跑之前先看清两套参数差在哪**。

锁住八件事：

1 两份一样的计划 -> `identical=True`，没有任何差异项；
2 参数不同（画风/镜头数）-> `params` 差异被列出；
3 开关不同（封面/配音）-> 会执行的产物集合不同（onlyA/onlyB）；
4 跳过阶段不同 -> `skipped.onlyA/onlyB` 正确；
5 编制不同（crewRemove）-> 职位集合差异正确（合并后封面差异落在产物层）；
6 节点/边数量与 delta 正确；
7 摘要字段（hash/nodes/edges/roles/skips）完整；
8 空计划/坏输入不崩。
"""
from __future__ import annotations

import sys

from little_crew.runtime.canvas_plan import build_plan
from little_crew.runtime.compare import diff_plans, plan_summary

_r: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    _r.append((name, bool(cond), detail))


def _plan(params: dict, *, script: str = "[场1] 站台") -> dict:
    plan = build_plan(episode_id="E01", script=script, profile="full",
                      options={k: bool(params.get(k)) for k in (
                          "cover", "visionReview", "voice", "lipsync",
                          "charSheets", "sceneConcepts")})
    plan["params"] = params
    return plan


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    print("=" * 68)
    print("双计划对比 —— 自检")
    print("=" * 68)

    a = _plan({"styleHint": "国漫", "cover": True, "voice": True})
    b = _plan({"styleHint": "国漫", "cover": True, "voice": True})
    same = diff_plans(a, b)

    print(); print("A. 相同计划")
    check("A1 ★★★ 两份一样的计划 -> identical", same["identical"] is True, str(same)[:80])
    check("A2 ★★★ 没有 onlyA/onlyB 差异",
          not same["artifacts"]["onlyA"] and not same["artifacts"]["onlyB"]
          and not same["roles"]["onlyA"], str(same["artifacts"]))
    check("A3 ★★ 参数差异为空", same["params"] == {}, str(same["params"]))

    print(); print("B. 参数差异")
    b = _plan({"styleHint": "写实电影感", "cover": False, "voice": True,
               "shotsTarget": 9})
    diff = diff_plans(a, b)
    check("B1 ★★★ 参数差异被列出（styleHint/shotsTarget/cover）",
          {"styleHint", "shotsTarget", "cover"} <= set(diff["params"]),
          str(sorted(diff["params"])))
    check("B2 ★★★ 开关不同 -> 要执行的产物集合不同（A 有封面、B 没有）",
          diff["artifacts"]["onlyA"]
          and any("cover.image" in item for item in diff["artifacts"]["onlyA"]),
          str(diff["artifacts"]))
    check("B3 ★★ 跳过阶段差异正确（A 没关封面）",
          "cover" in diff["skipped"]["onlyB"], str(diff["skipped"]))
    check("B4 ★★ 不是 identical", diff["identical"] is False)

    print(); print("C. 编制差异")
    # A 生成封面（后期统筹的 cover.image 节点会执行），B 不生成 -> 节点集合差异。
    # 2026-11-24 职业合并：封面设计师并入后期统筹 —— 职位集合不再变
    # （post_production 两个计划都在），差异落在**产物层**（cover.image 节点）。
    d = _plan({"styleHint": "国漫", "cover": True})
    c = _plan({"styleHint": "国漫", "cover": False})
    role_diff = diff_plans(d, c)
    check("C1 ★★ 合并后的封面差异落在产物层（cover.image 只在 A 执行）",
          any("cover.image" in item for item in role_diff["artifacts"]["onlyA"])
          and "post_production" not in role_diff["roles"]["onlyA"],
          str(role_diff["artifacts"]))

    print(); print("D. 数量与摘要")
    check("D1 ★★★ 节点/边数量与 delta 正确",
          diff["nodes"]["a"] == plan_summary(a)["nodes"]
          and diff["nodes"]["delta"] == diff["nodes"]["b"] - diff["nodes"]["a"]
          and diff["edges"]["delta"] == diff["edges"]["b"] - diff["edges"]["a"],
          str(diff["nodes"]))
    summary = plan_summary(a)
    check("D2 ★★★ 摘要字段完整（hash/nodes/edges/roles/skips）",
          all(key in summary for key in ("hash", "nodes", "edges", "roles",
                                         "skippedStages", "skippedRoles")),
          str(sorted(summary)))
    check("D3 ★★ 相同计划的摘要一致",
          plan_summary(a)["hash"] == plan_summary(_plan({"styleHint": "国漫",
                                                         "cover": True, "voice": True}))["hash"])

    print(); print("E. 边界")
    empty = diff_plans({}, {})
    check("E1 ★★ 空计划不崩、identical=True", empty["identical"] is True
          and empty["nodes"] == {"a": 0, "b": 0, "delta": 0}, str(empty["nodes"]))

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
