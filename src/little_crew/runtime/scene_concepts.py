"""独立交付逐场终稿概念图。已有空景图可作为构图参考。"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Mapping

from little_crew import net
from little_crew.agent.shot_direction import SCENE_IMAGE_RULES
from little_crew.runtime import scene_views
from little_crew.runtime.series_budget import BudgetExceeded

_MODEL = "gpt-image-2.6-sunburst"
_ID = re.compile(r"[\w-]{1,128}")


def is_concept_asset(name: str) -> bool:
    parts = name.split("/")
    return (len(parts) == 3 and parts[0] == "scenes" and parts[2] == "concept.png"
            and _ID.fullmatch(parts[1]) is not None)


def concept_assets(delivery: Path) -> list[str]:
    try:
        report = json.loads((delivery / "scene_concepts.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    scenes = report.get("scenes") if isinstance(report, Mapping) else None
    if not isinstance(scenes, Mapping):
        return []
    return [f"scenes/{sid}/concept.png" for sid, row in scenes.items()
            if isinstance(row, Mapping) and row.get("status") in {"generated", "reused"}
            and _ID.fullmatch(sid)]


def _scenes(script, shots):
    scenes = script.get("scenes") if isinstance(script, Mapping) else getattr(script, "scenes", ())
    indexed = {}
    for scene in scenes or ():
        if isinstance(scene, Mapping):
            sid = str(scene.get("scene_id") or scene.get("sceneId") or scene.get("id") or "")
            if sid:
                indexed[sid] = scene
    if not indexed:
        indexed = {shot.scene_id: {} for shot in shots if getattr(shot, "scene_id", "")}
    return indexed


def _reference(views: Mapping, scene_id: str) -> Path | None:
    rows = (views.get(scene_id) or {}).get("images") or ()
    for row in rows:
        if row.get("ok") and row.get("view") in {"base", "front_wide"}:
            file = Path(str(row.get("out") or ""))
            if file.is_file():
                return file
    return None


def _prompt(scene: Mapping, card: Mapping, style: str, *, has_reference: bool) -> str:
    heading = str(scene.get("heading") or scene.get("location") or "").strip()
    beat = str(scene.get("summary") or scene.get("text") or "").strip()[:420]
    facts = "、".join(scene_views.anchor_facts(card, limit=14))
    return (
        f"为漫剧创作一张可直接交付的场景概念终稿，单幅电影画面。场景：{heading or '按场景卡'}。"
        f"空间与陈设：{facts or heading}。年代：{card.get('era') or '随剧本'}。"
        f"当场叙事与气氛：{beat or '以空间本身交代故事'}。"
        f"画风：{style or '高精度 3D 半写实国漫 CG'}。"
        "用有叙事焦点的前中后景、主辅灯和细致材质表现现场气氛；画面完整、可作宣发环境图。"
        "环境主导，保持视觉一致性，禁止文字、标志、水印、分格、图纸或测量标注。"
        + ("保留参考图的空间布局、主要陈设和材质，以最终构图、灯光和氛围重新完成画面。"
           if has_reference else "")
        + "\n" + SCENE_IMAGE_RULES
    )


def _is_png(path: Path) -> bool:
    from PIL import Image

    try:
        with Image.open(path) as image:
            image.verify()
            return image.format == "PNG"
    except (OSError, ValueError):
        return False


def _make(workdir, scene_id, heading, prompt, reference, t2i, edit, budget, credentials):
    row = {"sceneId": scene_id, "heading": heading, "model": _MODEL, "status": "failed", "costCny": 0.0}
    if not _ID.fullmatch(scene_id) or scene_id in {".", ".."}:
        return {**row, "reason": "场次 ID 无法用作交付目录"}
    directory = workdir / "delivery" / "scenes" / scene_id
    try:
        from PIL import Image

        if not directory.resolve().is_relative_to((workdir / "delivery").resolve()):
            raise ValueError("概念图目录超出交付目录")
        directory.mkdir(parents=True, exist_ok=True)
        out = directory / "concept.png"
        metadata = directory / "concept.json"
        ref_hash = hashlib.sha256(reference.read_bytes()).hexdigest() if reference else ""
        identity = json.dumps([_MODEL, scene_views.DEFAULT_SIZE, prompt, ref_hash], ensure_ascii=False)
        key = hashlib.sha256(identity.encode("utf-8")).hexdigest()
        row.update(promptHash=key, reference=str(reference or ""))
        try:
            old = json.loads(metadata.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            old = {}
        if isinstance(old, dict) and old.get("promptHash") == key and _is_png(out):
            return {**row, "status": "reused", "out": out.relative_to(workdir).as_posix()}
        if not credentials:
            return {**row, "reason": "缺少 SUDORELAY_API_KEY"}
        with TemporaryDirectory(prefix=".concept-", dir=directory) as temporary:
            source = Path(temporary) / "render.png"
            if budget:
                budget.charge("concept")
            row["costCny"] = scene_views.COST_PER_IMAGE_CNY
            with net.request_budget(None):
                result = edit(reference, prompt, source) if reference else t2i(prompt, source)
            if not result.get("ok"):
                return {**row, "reason": str(result.get("error") or "供应商未生成图像")}
            normalized = Path(temporary) / "concept.png"
            with Image.open(source) as image:
                image.convert("RGB").save(normalized, "PNG")
            pending_meta = Path(temporary) / "concept.json"
            pending_meta.write_text(json.dumps({"promptHash": key, "model": _MODEL}), encoding="utf-8")
            normalized.replace(out)
            pending_meta.replace(metadata)
        return {**row, "status": "generated", "out": out.relative_to(workdir).as_posix()}
    except BudgetExceeded as exc:
        return {**row, "status": "skipped", "reason": str(exc)}
    except (OSError, ValueError, ImportError) as exc:
        return {**row, "reason": f"{type(exc).__name__}: {exc}"}


def generate(workdir, *, script, shots, card_for, style="", scene_views: Mapping | None = None,
             budget=None, t2i=None, edit=None) -> dict:
    from little_crew.runtime import scene_views as renderer

    workdir = Path(workdir)
    credentials = bool(t2i or edit or renderer._cloud_key())
    t2i = t2i or renderer._default_t2i
    edit = edit or renderer._default_edit
    views = (scene_views or {}).get("scenes") or {}
    scenes = {}
    for sid, scene in _scenes(script, shots).items():
        shot = next((shot for shot in shots if shot.scene_id == sid), SimpleNamespace(scene_id=sid))
        card = card_for(shot) or {}
        reference = _reference(views, sid)
        prompt = _prompt(scene, card, style, has_reference=reference is not None)
        scenes[sid] = _make(workdir, sid, str(scene.get("heading") or ""), prompt, reference,
                            t2i, edit, budget, credentials)
    report = {"kind": "scene.concepts", "scenes": scenes,
              "ready": sum(row["status"] in {"generated", "reused"} for row in scenes.values()),
              "costCny": round(sum(row["costCny"] for row in scenes.values()), 2)}
    delivery = workdir / "delivery"
    delivery.mkdir(parents=True, exist_ok=True)
    (delivery / "scene_concepts.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report
