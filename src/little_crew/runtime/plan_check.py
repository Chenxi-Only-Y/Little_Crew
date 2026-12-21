"""计划画布自检（2026-11-24）：先建画布再跑。

锁住六件事：

1 **预览是真的**：计划里的职位节点覆盖名册每个职位的每个契约产物；
   不含名册外的职位，也不漏产物。
2 **确定性与可对账**：同一输入两次构建，hash 相同；节点顺序稳定。
3 **开关生效**：关掉 cover/voice 等开关，对应产物节点变 skipped；
   重新打开又回来。
4 **跑前打回有底线**：关掉某个产物的生产者，仍启用的消费者必须报错
   （而不是跑到一半才崩）。
5 **计划 → 请求体**：`body_from_plan` 把计划里的编制与开关原样转成运行字段。
6 **落盘/回读**：计划能序列化成 JSON 且再解析回来仍通过校验（`plan.json` 用）。
"""
from __future__ import annotations

import copy
import json
import sys

from little_crew.runtime.canvas_plan import (
    OPTION_TITLES,
    PLAN_KIND,
    STAGE_ORDER,
    body_from_plan,
    build_plan,
    validate_plan,
)
from little_crew.runtime import pipeline_graph as PG
from little_crew.agent.roster import DEFAULT_ROSTER
from little_crew.runtime.node_workflow import ROLE_CONTRACTS

_r: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    _r.append((name, bool(cond), detail))


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    print("=" * 68)
    print("计划画布 —— 自检")
    print("=" * 68)

    base = build_plan(episode_id="E01", script="[场1] 站台\n下雨。",
                      options={"cover": True, "voice": True})

    print(); print("A. 预览覆盖名册与契约")
    check("A1 ★★★ 计划类型/视角正确",
          base.get("kind") == PLAN_KIND and base.get("view") == "artifact",
          str(base.get("kind")) + " " + str(base.get("view")))
    role_ids = {n["roleId"] for n in base["nodes"] if n["kind"] == "crew"}
    check("A2 ★★★ 职位节点覆盖默认名册", role_ids == {s.agent_id for s in DEFAULT_ROSTER},
          str(sorted(role_ids ^ {s.agent_id for s in DEFAULT_ROSTER})))
    expected: set[tuple[str, str]] = set()
    for spec in DEFAULT_ROSTER:
        outs = (ROLE_CONTRACTS.get(spec.agent_id) or {}).get("outputs") or list(spec.produces)
        expected.update((spec.agent_id, str(out)) for out in outs)
    got = {(n["roleId"], n["artifactType"]) for n in base["nodes"] if n["kind"] == "crew"}
    check("A3 ★★★ 每个职位的每个契约产物都有节点", got == expected,
          str(sorted(got ^ expected))[:120])
    check("A4 ★★ 制片按产物展开，对白和配乐分别归属对应职位",
          len([n for n in base["nodes"] if n["roleId"] == "producer"]) >= 2
          and {("dialogue_editor", "shot.voice"), ("composer", "shot.music")} <= got,
          str(len(got)))
    stages = {n["stage"] for n in base["nodes"]}
    check("A5 ★★ 阶段都落在已知列", stages <= set(STAGE_ORDER), str(sorted(stages)))
    check("A6 ★★ 边不悬空", all(e["from"] in {n["id"] for n in base["nodes"]}
                                and e["to"] in {n["id"] for n in base["nodes"]}
                                for e in base["edges"]), str(len(base["edges"])))

    print(); print("B. 确定性与可对账")
    again = build_plan(episode_id="E01", script="[场1] 站台\n下雨。",
                       options={"cover": True, "voice": True})
    check("B1 ★★★ 同输入 hash 相同", again["hash"] == base["hash"],
          f"{base['hash'][:18]} vs {again['hash'][:18]}")
    check("B2 ★★ 节点顺序稳定", [n["id"] for n in again["nodes"]] == [n["id"] for n in base["nodes"]])
    changed = build_plan(episode_id="E02", script="[场1] 站台", options={"cover": True, "voice": True})
    check("B3 ★★ 集号变了 hash 也变（可区分不同集）", changed["hash"] != base["hash"], "")

    print(); print("C. 开关（跑前打回的便宜位置）")
    full_on = build_plan(profile="full", options={"cover": True, "voice": True})
    full_off = build_plan(profile="full", options={"cover": False, "voice": True})
    cover_on = [n for n in full_on["nodes"] if n["artifactType"] == "cover.image"]
    check("C1 ★★★ cover 打开 -> 封面节点 planned",
          cover_on and all(n["status"] == "planned" for n in cover_on),
          str([n["status"] for n in cover_on]))
    no_cover = full_off
    check("C2 ★★★ cover 关掉 -> 封面节点 skipped",
          all(n["status"] == "skipped" for n in no_cover["nodes"]
              if n["artifactType"] == "cover.image"))
    no_voice = build_plan(profile="full", options={"cover": True, "voice": False})
    check("C3 ★★★ voice 关掉 -> 对白音轨 skipped、配乐仍在",
          all(n["status"] == "skipped" for n in no_voice["nodes"]
              if n["artifactType"] == "shot.voice")
          and all(n["status"] == "planned" for n in no_voice["nodes"]
                  if n["artifactType"] == "shot.music"))
    check("C4 ★★ skips.stages 标出未启用的开关",
          {"cover", "visionReview"} <= set(no_cover["skips"]["stages"]),
          str(no_cover["skips"]["stages"]))

    print(); print("D. 跑前打回：依赖不能被拆断")
    broken = copy.deepcopy(base)
    for node in broken["nodes"]:
        if node["artifactType"] == "script.final":
            node["status"] = "skipped"
    patch, errors = validate_plan(broken)
    check("D1 ★★★ 关掉终稿剧本 -> 下游消费者报错（开跑前就拦）",
          bool(errors) and any("script.final" in e for e in errors), str(errors[:2]))
    ok_patch, ok_errors = validate_plan(base)
    check("D2 ★★★ 未改动的计划通过校验", ok_errors == [], str(ok_errors[:2]))
    check("D3 ★★ 校验返回运行补丁（编制 + 开关）",
          ok_patch.get("profile") and "options" in ok_patch, str(ok_patch)[:80])
    bad_shape = {"kind": "not-a-plan"}
    _, shape_errors = validate_plan(bad_shape)
    check("D4 ★★ 非计划对象 -> 明确报错", bool(shape_errors), str(shape_errors[:1]))
    bad_roster = copy.deepcopy(base)
    bad_roster["nodes"][0]["roleId"] = "no_such_role"
    bad_roster["nodes"][0]["kind"] = "crew"
    _, roster_errors = validate_plan(bad_roster)
    check("D5 ★★ 名册外的职位 -> 明确报错", bool(roster_errors), str(roster_errors[:1]))

    print(); print("E. 计划 → 运行请求体")
    body = body_from_plan(ok_patch)
    check("E1 ★★★ 编制与开关原样传到运行字段",
          body.get("crewProfile") == ok_patch["profile"]
          and body.get("cover") == ok_patch["options"]["cover"]
          and body.get("voice") == ok_patch["options"]["voice"], str(body))
    check("E2 ★★ 空补丁 -> 空字段（不污染原有请求）", body_from_plan({}) == {})

    print(); print("F. 落盘 / 回读")
    text = json.dumps({"kind": "canvas.plan.used", "plan": base}, ensure_ascii=False)
    back = json.loads(text)["plan"]
    _, back_errors = validate_plan(back)
    check("F1 ★★★ 序列化后回读仍通过校验", back_errors == [], str(back_errors[:2]))
    check("F2 ★★ hash 在回读后不变", back["hash"] == base["hash"], "")

    print(); print("G. 上下游连通（悬空节点 / 幽灵引用）")
    full = build_plan(profile="full",
                      options={k: True for k in OPTION_TITLES})
    ids = {n["id"] for n in full["nodes"]}
    adj: dict[str, set[str]] = {i: set() for i in ids}
    has_in: set[str] = set()
    for e in full["edges"]:
        adj[e["from"]].add(e["to"])
        has_in.add(e["to"])
    sources = {n["id"] for n in full["nodes"] if n["kind"] == "source"}
    seen = set(sources)
    stack = list(sources)
    while stack:
        cur = stack.pop()
        for nxt in adj.get(cur, ()):
            if nxt not in seen:
                seen.add(nxt)
                stack.append(nxt)
    allowed = {"channel:delivery.evidence"}   # 交付证据链：终端汇总，本来就没有上下游
    unreachable = sorted(ids - seen - allowed)
    isolated = sorted(i for i in ids - allowed if not adj.get(i) and i not in has_in)
    check("G1 ★★★ 产物图：除交付证据链外，每个节点都能从来源走到、且不是孤岛",
          not unreachable and not isolated,
          f"不可达={unreachable[:5]} 孤立={isolated[:5]}")
    check("G2 ★★★ 来源节点有出边（source.novel -> 编剧）",
          any(n["id"] == "source:source.novel" and adj.get(n["id"]) for n in full["nodes"]),
          str({k: sorted(v)[:2] for k, v in adj.items() if k.startswith("source:")})[:120])
    # 契约不能有"幽灵引用"：旧产物删了、契约没删，会变成永远连不上的线
    import json as _json
    from pathlib import Path as _Path
    cpath = _Path(__file__).resolve().parents[3] / "contracts" / "workflow_contracts.json"
    contracts = _json.loads(cpath.read_text(encoding="utf-8")) if cpath.is_file() else {}
    produced = {str(a) for c in contracts.values() if isinstance(c, dict)
                for a in (c.get("outputs") or ())}
    known = produced | set(PG.SOURCE_NODES) | set(PG.CHANNEL_NODES)
    ghosts: list[str] = []
    for rid, c in contracts.items():
        if not isinstance(c, dict):
            continue
        arts = list(c.get("required") or ()) + list(c.get("optional") or ())
        for v in (c.get("variants") or {}).values():
            if isinstance(v, dict):
                arts += list(v.get("required") or ()) + list(v.get("optional") or ())
        for art in arts:
            if str(art) not in known:
                ghosts.append(f"{rid}->{art}")
    check("G3 ★★★ 契约没有幽灵引用（required/optional/variant 都有生产者/来源）",
          not ghosts, str(ghosts[:6]))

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
