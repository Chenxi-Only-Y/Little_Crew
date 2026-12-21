"""计划画布（2026-11-24）：**先建画布，再按计划跑**。

## 为什么要有它

原来的画布是"跑完之后的只读投影"：用户要等一集跑完，才知道它跑了哪些阶段、
产了什么。而"这一集该怎么跑"（哪些阶段要、哪些不要）本来是**跑之前**就该定的。

本模块把这件事变成数据：给一份 **计划（plan）** ——

    {
      "kind": "canvas.plan",
      "episodeId": "E01",
      "hash": "sha256:…",            # 计划指纹：落盘后可对账
      "ok": true, "warnings": [],
      "nodes": [ …产物视角的节点… ],   # 一个职位的一个产物 = 一个节点
      "edges": [ …依赖边… ],
      "sections": [ …按阶段分组… ],
      "skips": {"stages": [...], "roles": [...]},
      "run": {"profile","crewAdd","crewRemove","commercial","options"}
    }

- **预览**：前端拿到它就能画出"这一集准备怎么跑"；
- **编辑**：节点上的 `toggle` 是开关名（cover/voice/…），关掉即有对应阶段不跑；
  `run.crewRemove` 可以去掉可选职位 —— 但**依赖闭合由 `validate_plan` 兜住**；
- **驱动**：`POST /v1/episode` 带上 `plan`，服务端校验后把它转成运行选项；
  非法（关掉了别人还需要的产物生产者）直接 400，不会"跑到一半才崩"。

## 一条边界

计划只决定"**跑哪些阶段/职位、带什么开关**"，**不重排阶段顺序** ——
自动流水线的阶段顺序仍由 `episode.run()` 决定。这是刻意的：
重排会绕开门禁、预算预占和检查点，属于另一件大改。
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Iterable, Mapping, Sequence

from little_crew.agent.crew_spec import Department
from little_crew.agent.roster import DEFAULT_ROSTER
from little_crew.runtime.node_workflow import ROLE_CONTRACTS
from little_crew.runtime import crew_profile as CP
from little_crew.runtime import pipeline_graph as PG

__all__ = ["build_plan", "validate_plan", "body_from_plan", "stage_for_artifacts", "PLAN_KIND"]

PLAN_KIND = "canvas.plan"

#: 阶段顺序（决定画布列）
STAGE_ORDER: tuple[str, ...] = ("script", "asset", "storyboard", "render", "assemble")
STAGE_TITLES: dict[str, str] = {
    "script": "剧本", "asset": "资产", "storyboard": "分镜",
    "render": "渲染", "assemble": "合成与交付",
}

DEPT_TITLES: dict[str, str] = {
    "director": "导演组", "screenplay": "编剧组", "art": "美术组",
    "camera": "摄影组", "sound": "录音组", "editorial": "剪辑组",
    "production": "制片组", "review": "审片组", "channel": "执行通道",
}

#: 产物 → 画布上显示的名字（没登记的用产物名本身）
ARTIFACT_TITLES: dict[str, str] = {
    "episode.plan": "拍摄方案", "production.schedule": "排期",
    "script.draft": "剧本草稿", "script.final": "终稿剧本",
    "script.planning": "策划意见", "art.bible": "美术方案",
    "scene.library": "场景设定", "scene.image": "场景参考图",
    "character.sheet": "角色设定", "character.anchor_set": "角色参考",
    "prop.image": "道具参考图",
    "continuity.report": "场记报告", "continuity.sheet": "场记设定",
    "qc.report": "质检报告", "previs.layouts": "白模布局",
    "shot.list": "镜头表", "shot.image": "镜头首帧", "lighting.plan": "灯光方案",
    "shot.video": "镜头视频", "shot.voice": "对白音轨",
    "shot.music": "配乐", "post.plan": "后期方案", "episode.master": "成片",
    "compliance.report": "合规报告", "review.verdict": "审片结论",
    "cover.image": "封面图", "delivery.evidence": "交付证据链",
    "source.novel": "原始故事",
}

#: 计划里可被关掉的运行开关：plan 节点上的 toggle 名 → 运行选项键
#: （与 `episode` 请求体字段同名，服务端直接转成运行选项）
OPTION_TITLES: dict[str, str] = {
    "cover": "封面",
    "visionReview": "视觉抽检",
    "voice": "配音",
    "lipsync": "口型",
    "charSheets": "角色设定板",
    "sceneConcepts": "逐场概念图",
}

#: 哪些产物受哪个开关控制（None = 不受开关控制）
_TOGGLE_BY_ARTIFACT: dict[str, str] = {
    "cover.image": "cover",
    "shot.voice": "voice",
    "character.sheet": "charSheets",
    "scene.image": "sceneConcepts",
}


def _role_department(spec: Any) -> str:
    dept = getattr(spec, "department", None)
    return str(getattr(dept, "value", dept) or "")


def _outputs_of(spec: Any) -> list[str]:
    """职位在画布上能产出的产物：以契约为准，契约没有就退回名册声明。"""
    contract = ROLE_CONTRACTS.get(str(spec.agent_id)) or {}
    outs = list(contract.get("outputs") or ())
    return outs or [str(x) for x in (spec.produces or ())]


def _required_for(spec: Any, artifact: str) -> list[str]:
    """该产物这一路的必需输入（契约的 `variants` 优先，其次职位级 required）。"""
    contract = ROLE_CONTRACTS.get(str(spec.agent_id)) or {}
    variant = (contract.get("variants") or {}).get(artifact) or {}
    return list(variant.get("required", contract.get("required") or ()))


def _optional_for(spec: Any, artifact: str) -> list[str]:
    contract = ROLE_CONTRACTS.get(str(spec.agent_id)) or {}
    variant = (contract.get("variants") or {}).get(artifact) or {}
    return list(variant.get("optional", contract.get("optional") or ()))


def _hash(payload: Mapping[str, Any]) -> str:
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), default=str)
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def build_plan(*, episode_id: str = "", script: str = "",
               profile: str = "standard",
               crew_add: Iterable[str] = (), crew_remove: Iterable[str] = (),
               commercial: bool = False,
               options: Mapping[str, Any] | None = None,
               roster: Sequence[Any] | None = None) -> dict[str, Any]:
    """按名册 + 编制 + 开关，生成"这一集准备怎么跑"的计划画布。

    返回计划本身（`ok=False` 时 `errors` 里写原因，前端可照常显示但禁用"按计划运行"）。
    """
    opts = {str(k): bool(v) for k, v in dict(options or {}).items()}
    roster = list(roster if roster is not None else DEFAULT_ROSTER)
    crew = CP.resolve(profile=str(profile or "standard"),
                      add=tuple(dict.fromkeys(str(a) for a in crew_add)),
                      remove=tuple(str(r) for r in crew_remove),
                      commercial=bool(commercial),
                      feature_roles=("dialogue_editor",) if opts.get("voice") else ())
    active = set(crew.get("active") or ())
    skipped_roles = sorted(set(crew.get("skipped") or ()))

    nodes: list[dict[str, Any]] = []
    producers: dict[str, list[str]] = {}
    for spec in roster:
        aid = str(spec.agent_id)
        for art in _outputs_of(spec):
            producers.setdefault(art, []).append(aid)

    # ---- 职位节点（产物视角：一个职位的一个产物 = 一个节点）----
    counters: dict[str, int] = {stage: 0 for stage in STAGE_ORDER}
    for spec in roster:
        aid = str(spec.agent_id)
        dept = _role_department(spec)
        stage = str(getattr(spec.stage, "value", spec.stage) or "script")
        if stage not in counters:
            stage = "assemble"
        for art in _outputs_of(spec):
            toggle = _TOGGLE_BY_ARTIFACT.get(art)
            enabled = aid in active
            if toggle and not opts.get(toggle, False):
                enabled = False
            row = counters[stage]
            counters[stage] = row + 1
            nodes.append({
                "id": f"crew:{aid}:{art}",
                "kind": "crew",
                "roleId": aid,
                "artifactType": art,
                "title": f"{spec.crew_title} · {ARTIFACT_TITLES.get(art, art)}",
                "label": DEPT_TITLES.get(dept, dept),
                "department": dept,
                "stage": stage,
                "status": "planned" if enabled else "skipped",
                "requiredInputs": _required_for(spec, art),
                "optionalInputs": _optional_for(spec, art),
                "toggle": toggle,
                "position": {"x": 40 + STAGE_ORDER.index(stage) * 560,
                             "y": 40 + row * 150},
            })

    # ---- 通道节点（产物没有职位生产者：渲染/成片/证据链）----
    channel_ids: set[str] = set()
    for art, meta in PG.CHANNEL_NODES.items():
        if producers.get(art):
            continue
        nid = f"channel:{art}"
        nodes.append({
            "id": nid, "kind": "channel", "roleId": "", "artifactType": art,
            "title": meta["title"], "label": "执行通道", "department": "channel",
            "stage": "render", "status": "planned",
            "requiredInputs": [], "optionalInputs": [], "toggle": None,
            "position": {"x": 40 + STAGE_ORDER.index("render") * 560,
                         "y": 40 + counters["render"] * 150},
        })
        counters["render"] += 1
        channel_ids.add(art)

    # ---- 来源节点（用户提供的输入：原始故事）----
    for art, title in PG.SOURCE_NODES.items():
        if producers.get(art):
            continue
        nodes.append({
            "id": f"source:{art}", "kind": "source", "roleId": "", "artifactType": art,
            "title": title, "label": "素材", "department": "source",
            "stage": "script", "status": "planned",
            "requiredInputs": [], "optionalInputs": [], "toggle": None,
            "position": {"x": 40 + STAGE_ORDER.index("script") * 560,
                         "y": 40 + counters["script"] * 150},
        })
        counters["script"] += 1

    by_artifact: dict[str, list[str]] = {}
    for node in nodes:
        by_artifact.setdefault(str(node["artifactType"]), []).append(str(node["id"]))

    # ---- 依赖边：必需输入的生产者 → 消费者 ----
    enabled_ids = {str(n["id"]) for n in nodes if n["status"] == "planned"}
    edges: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()

    def _connect(node: dict[str, Any], art: str, *, optional: bool) -> None:
        for src in by_artifact.get(art) or []:
            if src == node["id"]:
                continue
            key = (src, str(node["id"]), str(art))
            if key in seen:
                continue
            seen.add(key)
            edge = {"from": src, "to": str(node["id"]), "label": art}
            if optional:
                # 可选输入也画出来：否则 source.novel / 审片 / 对白计划 这些
                # 节点在画布上会悬空（用户以为"没连通"）
                edge["optional"] = True
            edges.append(edge)

    for node in nodes:
        if node["status"] != "planned":
            continue
        for art in node.get("requiredInputs") or ():
            _connect(node, str(art), optional=False)
        for art in node.get("optionalInputs") or ():
            if art in (node.get("requiredInputs") or ()):
                continue
            _connect(node, str(art), optional=True)

    sections = [
        {"title": STAGE_TITLES[stage],
         "itemIds": [str(n["id"]) for n in nodes if n["stage"] == stage]}
        for stage in STAGE_ORDER
        if any(n["stage"] == stage for n in nodes)
    ]
    warnings: list[str] = []
    if not str(script or "").strip():
        warnings.append("剧本为空：运行时会先由编剧出稿（草稿节点）。")
    if skipped_roles:
        warnings.append("编制会跳过：" + "、".join(skipped_roles))
    for node in nodes:
        if node["status"] == "planned" and node["kind"] == "crew":
            for art in node.get("requiredInputs") or ():
                if art in by_artifact or art in channel_ids:
                    continue
                if art in PG.SOURCE_NODES:
                    continue
                warnings.append(f"{node['title']} 需要 {art}，但名册/契约里没有生产者")

    run = {
        "profile": str(profile or "standard"),
        "crewAdd": sorted(set(str(a) for a in crew_add)),
        "crewRemove": sorted(set(str(r) for r in crew_remove)),
        "commercial": bool(commercial),
        "options": {k: bool(opts.get(k, False)) for k in OPTION_TITLES},
        "active": sorted(active),
    }
    plan = {
        "kind": PLAN_KIND,
        "view": "artifact",
        "episodeId": str(episode_id or ""),
        "ok": bool(crew.get("ok")),
        "errors": list(crew.get("errors") or ()),
        "warnings": warnings,
        "nodes": nodes,
        "edges": edges,
        "sections": sections,
        "skips": {
            "roles": skipped_roles,
            "stages": [k for k, v in run["options"].items() if not v],
        },
        "toggles": {k: OPTION_TITLES[k] for k in OPTION_TITLES},
        "run": run,
    }
    plan["hash"] = _hash({"episodeId": str(episode_id or ""),
                          "nodes": [{k: n[k] for k in
                                     ("id", "artifactType", "roleId", "status", "toggle")}
                                    for n in nodes],
                          "edges": edges, "run": run})
    return plan


def validate_plan(plan: Any) -> tuple[dict[str, Any], list[str]]:
    """校验计划能否执行；返回 `(运行选项补丁, 错误列表)`。

    三类错误：
      ① 形状不对（没节点/未知职位/未知产物/重复 id/边悬空）；
      ② **依赖被拆断**：某个仍启用的节点，它必需的产物生产者被关掉了；
      ③ 编制不可用（去掉必需职位、依赖闭合失败）。
    """
    errors: list[str] = []
    if not isinstance(plan, Mapping) or plan.get("kind") != PLAN_KIND:
        return {}, ["不是有效的计划（kind 应为 canvas.plan）"]
    nodes = plan.get("nodes")
    if not isinstance(nodes, list) or not nodes:
        return {}, ["计划里没有节点"]
    roster_ids = {str(s.agent_id) for s in DEFAULT_ROSTER}
    enabled = {str(n.get("id")): n for n in nodes if n.get("status") == "planned"}
    for node in nodes:
        if not isinstance(node, Mapping):
            errors.append("节点格式无效")
            continue
        nid = str(node.get("id") or "")
        if not nid:
            errors.append("存在没有 id 的节点")
            continue
        kind = str(node.get("kind") or "")
        if kind == "crew":
            aid = str(node.get("roleId") or "")
            if aid not in roster_ids:
                errors.append(f"节点 {nid} 的职位 {aid!r} 不在默认名册里")
            art = str(node.get("artifactType") or "")
            outs = _outputs_of(next((s for s in DEFAULT_ROSTER if str(s.agent_id) == aid), None) or type("X", (), {"agent_id": aid, "produces": ()})())
            if art and art not in outs:
                errors.append(f"节点 {nid} 的产物 {art!r} 不属于该职位")
    if len(enabled) != len([n for n in nodes if n.get("status") == "planned"]):
        errors.append("节点 id 重复")
    edges = plan.get("edges") or []
    for edge in edges if isinstance(edges, list) else []:
        src, dst = str(edge.get("from") or ""), str(edge.get("to") or "")
        if src and src not in {str(n.get("id")) for n in nodes}:
            errors.append(f"边引用了不存在的节点 {src!r}")
        if dst and dst not in {str(n.get("id")) for n in nodes}:
            errors.append(f"边引用了不存在的节点 {dst!r}")
    producers: dict[str, set[str]] = {}
    for node in enabled.values():
        if node.get("kind") == "crew":
            producers.setdefault(str(node.get("artifactType") or ""), set()).add(str(node["id"]))
    for node in enabled.values():
        for art in node.get("requiredInputs") or ():
            if art in producers or art in PG.SOURCE_NODES or art in PG.CHANNEL_NODES:
                continue
            errors.append(f"启用节点 {node.get('title') or node.get('id')} 需要 {art}，"
                          f"但它的生产者已被关掉")
    run = plan.get("run") if isinstance(plan.get("run"), Mapping) else {}
    patch = {
        "profile": str(run.get("profile") or "standard"),
        "crewAdd": [str(x) for x in (run.get("crewAdd") or ())],
        "crewRemove": [str(x) for x in (run.get("crewRemove") or ())],
        "commercial": bool(run.get("commercial")),
        "options": {k: bool((run.get("options") or {}).get(k)) for k in OPTION_TITLES},
    }
    crew = CP.resolve(profile=patch["profile"], add=tuple(patch["crewAdd"]),
                      remove=tuple(patch["crewRemove"]),
                      commercial=patch["commercial"],
                      feature_roles=("dialogue_editor",) if patch["options"].get("voice") else ())
    if not crew.get("ok"):
        errors.extend(crew.get("errors") or ("编制不可用",))
    return patch, errors


def body_from_plan(patch: Mapping[str, Any]) -> dict[str, Any]:
    """计划补丁 → `POST /v1/episode` 请求体里的运行字段（同名直通）。"""
    if not patch:
        return {}
    body: dict[str, Any] = {
        "crewProfile": str(patch.get("profile") or "standard"),
        "crewAdd": list(patch.get("crewAdd") or ()),
        "crewRemove": list(patch.get("crewRemove") or ()),
        "commercial": bool(patch.get("commercial")),
    }
    for key in OPTION_TITLES:
        body[key] = bool((patch.get("options") or {}).get(key))
    return body


def stage_for_artifacts(artifacts: Iterable[str] = (),
                        roles: Iterable[str] = ()) -> str:
    """人工打回时给个"从哪一步重做"的说明：取受影响阶段里**最早**的那个。

    只用于回报与展示；真正的重做是"同一请求 + 新随机数重开一个运行"，
    不按阶段回退（阶段顺序由流水线决定，回退会绕开门禁与检查点语义）。
    """
    order = {stage: i for i, stage in enumerate(STAGE_ORDER)}
    hits: set[str] = set()
    roles = {str(r) for r in roles}
    artifacts = {str(a) for a in artifacts}
    for spec in DEFAULT_ROSTER:
        if str(spec.agent_id) in roles:
            hits.add(str(getattr(spec.stage, "value", spec.stage) or "script"))
    if artifacts:
        for spec in DEFAULT_ROSTER:
            if artifacts & set(_outputs_of(spec)):
                hits.add(str(getattr(spec.stage, "value", spec.stage) or "script"))
    hits = {s for s in hits if s in order}
    return min(hits, key=lambda s: order[s]) if hits else "render"
