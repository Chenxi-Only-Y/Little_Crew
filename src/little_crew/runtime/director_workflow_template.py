"""Build a reviewable episode graph without inventing story or dispatching production."""
from __future__ import annotations

import json
import re

from pathlib import Path

from little_crew.config import repo_root
from little_crew.runtime import director_batch
from little_crew.runtime.director_creation import _ask
from little_crew.runtime.engine_canvas import _selection


def definition(name: str) -> dict:
    path = Path(__file__).with_name("director_workflows.json")
    if not path.is_file():
        path = repo_root() / "contracts" / "director_workflows.json"
    item = json.loads(path.read_text(encoding="utf-8"))["templates"].get(name)
    if not item:
        raise ValueError("制作模板不存在。")
    return item


def structure_only(message: str) -> bool:
    """Protect a bare graph command if a tool call expands it into authored content.

    Match the whole command. Queries, named assets, specific stages, quoted content,
    instructions to run, ComfyUI recipes and creative briefs stay with the planner.
    """
    text = "".join(message.split()).rstrip("。！!，,")
    text = re.sub(r"[，,。；;]?(?:暂时|先)?(?:别|不|不要)(?:运行|执行|生成|派活)$", "", text)
    return bool(re.fullmatch(
        r"(?:请|麻烦|帮我|给我|替我|为我|先|只|直接|在|给|这集|本集|当前集|当前画布|这个项目|这个作品|从零)*"
        r"(?:搭建|构建|建立|创建|新建|搭|建|生成|做|编排|规划|设计|铺|补齐|补全)"
        r"(?:一下|好|一个|一套|个|套|本集|这一集|这集|的|完整|标准|基础|空白|默认|漫剧|短剧|制作|分集制作)*"
        r"(?:工作流|工作流程|制作流程|节点流程)(?:吧|。)?", text))


def episode_graph(harness, context, plan, attachments, targets, publish):
    if targets or context.get("directorScope", "auto") not in ("auto", "episode"):
        return _ask("本集工作流需要编辑多个节点。请切到「本集」并解除 @ 限定，或告诉我要接在哪个节点后面。")
    spec = definition("episode_workflow")
    request = context["request"]
    nodes = plan["nodes"]
    stages = spec["checkpoints"]
    files = [a for a in attachments if a.get("kind") == "text" and a.get("text", "").strip()]
    has_script = bool(request.get("script", "").strip())
    if len(files) > 1 or (files and (nodes or has_script)):
        return _ask("有多个剧本来源，先确认要沿用哪份，已有画布会保留。",
                    [("沿用本集", "沿用本集现有剧本，补齐到分镜的流程"),
                     ("使用附件", "预览用上传的剧本编排，保留原画布")])
    if len(attachments) > len(files):
        return _ask("这次还带了参考素材。它要用作角色、场景，还是某一镜的参考？")
    positions = {}
    if has_script and nodes and request.get("manual"):
        return _ask("本集同时有剧本文字和手动节点。要接续哪个剧本节点？已有内容会保留。")
    if files or has_script:
        selected = [] if files else request.get("products") or sorted(_selection(
            request, plan.get("scriptDecision", {}).get("mode")))
        products = list(dict.fromkeys([*selected, *stages]))
        if not files and not request.get("manual") and set(stages).issubset(n["artifact"] for n in nodes):
            return _next_step()
        step = {"op": "plan", "products": products}
        if files:
            step.update(useUploadedScript=True, scriptMode="direct")
        operations = [step]
        summary = "沿用上传的剧本原文。" if files else "沿用本集剧本和已有制作设置。"
    else:
        current = {}
        for node in nodes:
            product = node["artifact"]
            if product not in stages or node.get("freeCreation"):
                continue
            if product in current:
                return _ask(f"画布上有多个「{node['title']}」，请指定需要接续的节点。")
            current[product] = node["id"]
        if nodes and "script.final" not in current:
            return _ask("现有画布没有终稿节点。要从哪个已有节点接着搭？请指定剧本来源，我会保留其他节点。")
        operations = []
        refs = dict(current)
        if not nodes:
            positions = dict(zip(stages, ({"x": 80, "y": 265}, {"x": 460, "y": 90},
                                          {"x": 460, "y": 440}, {"x": 840, "y": 265})))
        for i, product in enumerate(stages):
            if product not in refs:
                alias = f"stage{i}"
                refs[product] = "$" + alias
                operations.append({"op": "add", "artifact": product, "ref": alias})
        existing = {(e["from"], e["to"]) for e in plan["edges"]}
        excluded = {(e["from"], e["to"]) for e in request.get("excludedLinks", [])}
        if any((refs[source], refs[target]) in excluded for source, target in spec["links"]):
            return _ask("之前断开过部分工作流连线。要保留当前接法，还是恢复从剧本到镜头表的连线？")
        for source, target in spec["links"]:
            if (refs[source], refs[target]) not in existing:
                operations.append({"op": "link", "sourceId": refs[source], "targetId": refs[target]})
        if not operations:
            return _next_step()
        summary = ("保留现有终稿和节点，只补缺少的部分。" if nodes else
                   "本集还没有剧本。先把节点接好，之后在「终稿剧本」粘贴或上传原文。")
    publish({"kind": "template", "template": "episode_workflow", "checkpoints": stages})
    card = director_batch.propose_batch_changes(
        harness, context, operations, attachments=files, preserve_existing=True, template_positions=positions,
        summary=summary + "角色设定和场景设定可以并行，汇入镜头表。此次只搭建，不运行。")
    card.update(workflowOnly=True, continueGoal=False, autoApply=False, autoRun=False,
                requiresAuthorization=True, risk="confirm")
    card["diff"].insert(0, {"label": "制作路径", "after": "终稿剧本 → 角色设定、场景设定 → 镜头表"})
    card.pop("needsRerun", None)
    return card


def _next_step():
    return _ask("本集已有从剧本到镜头表的工作流。接下来想补哪一步？",
                [("角色与场景参考", "保留已有节点，补齐角色和场景参考图节点，先不运行"),
                 ("逐镜首帧", "沿用镜头表，补齐首帧节点，先不运行"),
                 ("镜头视频", "沿用镜头表，补齐视频节点，先不运行")])
