"""Validate and execute typed episode canvas graphs."""

from __future__ import annotations

import json
from collections import defaultdict, deque
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable, Mapping

from little_crew.agent.orchestrator import CrewOrchestrator
from little_crew.agent.roles import role_implementation
from little_crew.agent.roster import build_registry
from little_crew.runtime.node_workflow_media import DEMO_FRAMES, FRAME_ID, frame_path, media_path
from little_crew.runtime.node_workflow_roles import ROLE_RUNNERS, RoleRun, as_data
from little_crew.runtime.video import find_ffmpeg

SCRIPT = "script.final"
FRAME = "shot.image"
SOURCE = "source.novel"


def load_role_contracts() -> dict[str, Any]:
    """读画布"职业 → 产物"契约。**唯一真源在仓库根 `contracts/`。**

    这是前后端之间**唯一**的共享面：
      · 后端（本模块）在运行期读它；
      · 前端 `frontend/src/features/canvas/workflowContracts.ts` 在构建期读它。
    两边读**同一份文件**，所以不存在"两套契约漂移"。

    为什么不再放在 `runtime/` 里：放在后端包里，前端就只能用
    `../../../../src/little_crew/runtime/...` 这种相对路径伸手进来 ——
    那是 0.9.0 之前"前后端分离"唯一没断开的地方。移到 `contracts/` 之后
    边界是**结构性的**，并由 `tests/test_architecture.py` 的前后端边界守卫强制。

    打包说明：wheel 由 `pyproject.toml` 的 `force-include` 把这份文件投进
    `little_crew/runtime/`，安装后仍从包内读到；源码树（editable / 直接运行）
    读仓库根的 `contracts/`。
    """
    packaged = Path(__file__).with_name("workflow_contracts.json")
    if packaged.is_file():
        return json.loads(packaged.read_text(encoding="utf-8"))
    from little_crew.config import repo_root

    return json.loads((repo_root() / "contracts" / "workflow_contracts.json").read_text(encoding="utf-8"))


ROLE_CONTRACTS = load_role_contracts()
PARAM_TEXT = {"text": 12000, "title": 200, "model": 100, "prompt": 5000, "voice": 100,
              "negativePrompt": 5000, "imageService": 100}
PARAM_NUMBERS = {"shotBudget": (2, 80), "maxLine": (10, 200), "temperature": (0, 2),
                 "width": (256, 1536), "height": (256, 1536), "steps": (1, 32), "seed": (0, 4294967295),
                 "shotNumber": (1, 200)}


def _contract(node: dict) -> dict:
    spec = ROLE_CONTRACTS.get(node.get("role"), {})
    return spec | spec.get("variants", {}).get(node["output"], {})


def _validate_node(node: Any, by_id: dict) -> str:
    if not isinstance(node, dict):
        raise ValueError("节点格式无效")
    node_id = node.get("id")
    if not isinstance(node_id, str) or not node_id.strip() or len(node_id) > 100 or node_id in by_id:
        raise ValueError("节点 ID 无效或重复")
    role, output = node.get("role"), node.get("output")
    if output == FRAME:
        frame = node.get("frame", "")
        if not isinstance(frame, str) or (frame and frame not in DEMO_FRAMES and not FRAME_ID.fullmatch(frame)):
            raise ValueError("首帧引用无效")
    if role is None:
        if output != FRAME and (output not in (SOURCE, SCRIPT) or not isinstance(node.get("text"), str) or len(node["text"]) > 12000):
            raise ValueError("文本来源须提供不超过 12000 字的原始故事或终稿剧本")
        return node_id
    spec = ROLE_CONTRACTS.get(role, {}) if isinstance(role, str) else {}
    # 2026-11-23：`legacyOutputs`（分镜师直接出首帧那一代）已随旧画布删除，
    # 现在只认契约声明的 `outputs`。
    if not spec or output not in spec["outputs"]:
        raise ValueError(f"节点 {node_id} 的职业或产物不受支持")
    scene = node.get("scene")
    if scene is not None and (type(scene) is not int or not 1 <= scene <= 999):
        raise ValueError("场次号须为 1–999 之间的整数")
    params = node.get("params", {})
    if not isinstance(params, dict):
        raise ValueError(f"节点 {node_id} 的参数必须为对象")
    for key, value in params.items():
        if key in PARAM_TEXT and isinstance(value, str) and len(value) <= PARAM_TEXT[key]:
            continue
        if key in PARAM_NUMBERS:
            low, high = PARAM_NUMBERS[key]
            accepted = (int, float) if key == "temperature" else (int,)
            if type(value) in accepted and low <= value <= high:
                continue
        raise ValueError(f"节点 {node_id} 的参数 {key} 无效")
    if params.get("model") and not ROLE_CONTRACTS[role].get("model"):
        raise ValueError(f"节点 {node_id} 不支持文本模型")
    if params.get("imageService") and output not in ("scene.image", FRAME, "character.anchor_set"):
        raise ValueError(f"节点 {node_id} 不支持出图服务")
    if "previsEdits" in node:
        edits = node["previsEdits"]
        if role != "previs" or not isinstance(edits, dict) or len(edits) > 500 or not all(isinstance(edit, dict) for edit in edits.values()):
            raise ValueError(f"节点 {node_id} 的白模编辑参数无效")
    if role == "camera_operator":
        seconds, fps = node.get("seconds", 2), node.get("fps", 24)
        if type(seconds) not in (float, int) or not 1 <= seconds <= 6:
            raise ValueError("视频时长须在 1–6 秒之间")
        if type(fps) is not int or fps not in (12, 24, 30):
            raise ValueError("视频帧率须为 12、24 或 30 FPS")
    return node_id


def _graph(by_id: dict, edges: list) -> tuple[dict, dict, list]:
    incoming = {key: defaultdict(list) for key in by_id}
    successors = defaultdict(list)
    seen = set()
    for edge in edges:
        if not isinstance(edge, dict):
            raise ValueError("连线格式无效")
        source, target = edge.get("from"), edge.get("to")
        if not isinstance(source, str) or not isinstance(target, str) or source not in by_id or target not in by_id:
            raise ValueError("连线引用了不存在的节点")
        contract = _contract(by_id[target])
        artifact = by_id[source]["output"]
        if not contract or artifact not in contract["required"] + contract["optional"]:
            raise ValueError(f"节点 {target} 无法接收 {artifact}")
        if (source, target) in seen or (incoming[target][artifact] and artifact not in contract.get("many", [])):
            raise ValueError(f"节点 {target} 的 {artifact} 输入只能连接一份产物或存在重复连线")
        seen.add((source, target))
        incoming[target][artifact].append(source)
        successors[source].append(target)
    counts = {node_id: sum(map(len, edges_by_type.values())) for node_id, edges_by_type in incoming.items()}
    ready = deque(node_id for node_id, count in counts.items() if count == 0)
    order = []
    while ready:
        node_id = ready.popleft()
        order.append(node_id)
        for target in successors[node_id]:
            counts[target] -= 1
            if counts[target] == 0:
                ready.append(target)
    if len(order) != len(by_id):
        raise ValueError("工作流包含循环连线")
    return incoming, successors, order


def _scope(body: Mapping[str, Any], incoming: dict, successors: dict, order: list) -> list:
    target = body.get("target")
    if target is None:
        return order
    if not isinstance(target, str) or target not in incoming:
        raise ValueError("要运行的节点不存在")
    needed = {target}
    if body.get("downstream") is True:
        for node_id in order:
            if node_id in needed:
                needed.update(successors.get(node_id, []))
    for node_id in reversed(order):
        if node_id in needed:
            needed.update(source for ids in incoming[node_id].values() for source in ids)
    return [node_id for node_id in order if node_id in needed]


def _source(node: dict, engine: CrewOrchestrator, media_root: Path | None) -> Any:
    if node["output"] == FRAME:
        path = frame_path(media_root, node.get("frame", "")) if media_root is not None else None
        if path is None:
            raise ValueError("请上传可用的镜头首帧")
        return path
    text = node["text"].strip()
    if not text:
        raise ValueError("请填写文本")
    if node["output"] == SOURCE:
        return text
    engine.bind("screenwriter", role_implementation("screenwriter", "default")(introduce_flaw=False))
    stage = engine.run_stage("screenwriter", "script.draft", {"source.novel": text, "episodeId": "E01"})
    if not stage.ok:
        raise ValueError(stage.error)
    return engine.blackboard.value("script.draft")


def _role(run: RoleRun, contract: dict) -> Any:
    draft = run.payload.get(SCRIPT)
    if draft is not None and run.node.get("scene") is not None:
        rows = tuple(row for row in draft.scenes if row.get("index") == run.node["scene"])
        if not rows:
            raise ValueError(f"剧本中没有场次 {run.node['scene']}")
        draft = replace(draft, scenes=rows)
    if draft is not None:
        run.payload.update({SCRIPT: draft, "script.draft": draft})
    role = run.node["role"]
    if role in ROLE_RUNNERS:
        return ROLE_RUNNERS[role](run)
    return run.run(contract["capability"], run.output)


def _input_value(artifact: str, value: Any, root: Path | None) -> Any:
    if artifact == FRAME and isinstance(value, dict) and root is not None:
        return media_path(root, value["image"])
    return value


def execute_node_workflow(body: Mapping[str, Any], *, media_root: Path | None = None,
                          render_image: Callable[[dict], Path] | None = None) -> dict[str, Any]:
    nodes, edges = body.get("nodes"), body.get("edges", [])
    if not isinstance(nodes, list) or not 1 <= len(nodes) <= 128:
        raise ValueError("工作流支持 1–128 个节点")
    if not isinstance(edges, list) or len(edges) > 512:
        raise ValueError("工作流支持最多 512 条连线")
    by_id: dict[str, dict] = {}
    for node in nodes:
        by_id[_validate_node(node, by_id)] = node
    if sum(node["output"] == "shot.list" for node in by_id.values()) > 1:
        raise ValueError("一集只使用一张镜头表。请把首帧设计师接到同一张表。")

    incoming, successors, order = _graph(by_id, edges)
    order = _scope(body, incoming, successors, order)
    registry = build_registry()
    ffmpeg = find_ffmpeg() if any(by_id[key]["output"] in {"shot.video", "episode.master", "shot.music"}
                                  for key in order) else None
    values: dict[str, Any] = {}
    results: dict[str, Any] = {}
    for node_id in order:
        node = by_id[node_id]
        contract = _contract(node)
        wiring = incoming[node_id]
        missing = [key for key in contract.get("required", []) if not wiring.get(key)]
        alternatives = contract.get("any", [])
        if alternatives and not any(wiring.get(key) for key in alternatives):
            missing.append(" 或 ".join(alternatives))
        failed = [source for ids in wiring.values() for source in ids if source not in values]
        if missing or failed:
            reason = "缺少输入：" + "、".join(missing) if missing else "上游产物待就绪：" + "、".join(failed)
            results[node_id] = {"status": "blocked", "error": reason}
            continue
        engine = CrewOrchestrator(registry=registry)
        try:
            if contract:
                many = contract.get("many", [])
                payload = {}
                for key, ids in wiring.items():
                    entries = [_input_value(key, values[source], media_root) for source in ids]
                    payload[key] = entries if key in many else entries[0]
                for key, value in payload.items():
                    engine.blackboard.put(key, value, owner=wiring[key][0])
                if node["role"] == "camera_operator":
                    frame_id = wiring[FRAME][0]
                    original = values[frame_id]
                    payload["workflow.frame"] = original if isinstance(original, dict) else {}
                value = _role(RoleRun(engine, node, payload, media_root, ffmpeg, render_image), contract)
            else:
                value = _source(node, engine, media_root)
        except ValueError as exc:
            results[node_id] = {"status": "failed", "error": str(exc)[:350]}
            continue
        except Exception as exc:  # keep failures isolated to dependent branches
            results[node_id] = {"status": "failed", "error": f"节点执行失败（{type(exc).__name__}）"}
            continue
        values[node_id] = value
        result = {"status": "ready", "type": node["output"]}
        if not isinstance(value, Path):
            result["value"] = as_data(value)
        results[node_id] = result
    return {"nodes": results}
