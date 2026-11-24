"""Adapt registered crew roles and local media tools to single canvas outputs."""

from __future__ import annotations

from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Callable

from little_crew.agent.orchestrator import CrewOrchestrator
from little_crew.agent.roles import role_implementation
from little_crew.agent.roles.producer_plan import normalize_plan
from little_crew.agent.roles.first_frame_designer import CAPABILITY as FIRST_FRAME_CAPABILITY
from little_crew.agent.roles.gaffer import normalize_lighting
from little_crew.agent.roles.producer_schedule import normalize_schedule
from little_crew.agent.roles.previs import normalize_layout
from little_crew.agent.roles.production_designer import normalize_art
from little_crew.agent.roles.script_planner import REVIEW_CAPABILITIES, merge_feedback
from little_crew.runtime import music_bed
from little_crew.runtime.node_workflow_media import DEMO_FRAMES, assemble_clips, camera_payload, ffmpeg_run, frame_path, publish_image, publish_media
from little_crew.runtime.role_overrides import workflow_role_client
from little_crew.runtime.video_operator import render


def as_data(value: Any) -> Any:
    return value.as_dict() if hasattr(value, "as_dict") else value


def script_source(draft: Any) -> str:
    return "\n".join(f"[场{row.get('index', i)}] {row.get('heading', '')}\n{row.get('text', '')}"
                     for i, row in enumerate(draft.scenes, 1))


@dataclass
class RoleRun:
    engine: CrewOrchestrator
    node: dict
    payload: dict
    media_root: Path | None
    ffmpeg: str | None
    render_image: Callable[[dict], Path] | None

    @property
    def output(self) -> str:
        return self.node["output"]

    @property
    def params(self) -> dict:
        return self.node.get("params", {})

    def run(self, capability: str, key: str, *, variant: str = "default",
            actor: str | None = None, use_model: bool = True, **options: Any) -> Any:
        role = actor or self.node["role"]
        if use_model and self.params.get("model"):
            settings = {key: self.params[key] for key in ("model", "prompt", "temperature") if key in self.params}
            variant = "llm"
            options = {"client": workflow_role_client(role, settings), **options.pop("llm_options", {})}
        else:
            options.pop("llm_options", None)
        self.engine.bind(role, role_implementation(role, variant)(**options))
        stage = self.engine.run_stage(role, capability, self.payload)
        if not stage.ok:
            raise ValueError(stage.error)
        value = self.engine.blackboard.value(key)
        if value is None:
            raise ValueError(f"没有生成 {key}")
        return value

    def directory(self, *, encode: bool = False) -> Path:
        if self.media_root is None:
            raise ValueError("工作流产物目录不可用")
        if encode and not self.ffmpeg:
            raise ValueError("找不到本地 FFmpeg，请配置 FFMPEG_BIN")
        self.media_root.mkdir(parents=True, exist_ok=True)
        return self.media_root

    def image(self, prompt: str) -> Path:
        if self.render_image is None:
            raise ValueError("当前实例没有配置本地出图通道")
        prompt = "\n".join(part for part in (prompt, self.params.get("prompt", "").strip()) if part)
        settings = {key: self.params[key] for key in ("width", "height", "steps", "seed", "negativePrompt") if key in self.params}
        return self.render_image({"prompt": prompt, "model": self.params.get("imageService"), **settings})


def _screenwriter(run: RoleRun) -> Any:
    draft = run.payload.get("script.draft")
    source = run.payload.get("source.novel") or (script_source(draft) if draft else run.params.get("text", ""))
    if not source.strip():
        raise ValueError("请连接原始故事、剧本草稿，或填写原始故事")
    run.payload.update({"source.novel": source, "title": run.params.get("title", "") or "未命名"})
    planning = run.payload.get("script.planning")
    if planning is not None:
        run.payload["script.critique"] = merge_feedback(planning)
    else:
        review = as_data(run.payload.get("script.critique")) or {}
        style = as_data(run.payload.get("style.guard")) or {}
        if review or style:
            run.payload["script.critique"] = {**review, **merge_feedback(review, style)}
    result = run.run("script.revise" if run.output == "script.final" else "script.draft",
                     "script.draft", introduce_flaw=False)
    # The rule writer keeps script lines in scene text. Populate the same dialogue
    # field that the model writer produces, for the downstream dialogue editor.
    if not run.params.get("model"):
        from little_crew.runtime.voice_track import parse_dialogue

        scenes = tuple({**row, "dialogue": [
            {"character": line["character"], "line": line["text"]}
            for line in parse_dialogue(row.get("text", ""))
        ]} for row in result.scenes)
        result = replace(result, scenes=scenes)
    return result


def _script_planner(run: RoleRun) -> dict:
    checks = {key: run.run(key, key, actor=role) for role, key in REVIEW_CAPABILITIES.items()}
    run.payload.update(checks)
    return run.run("script.planning", "script.planning", variant="report", use_model=False)


def _director(run: RoleRun) -> dict:
    if run.params.get("model"):
        return run.run("episode.direct", "episode.plan", llm_options={"total_shots": run.params.get("shotBudget", 20)})
    rows = run.payload["script.final"].scenes
    budget = run.params.get("shotBudget", 20)
    per_scene = max(2, min(4, budget // max(1, len(rows))))
    return normalize_plan({"scenes": [{"sceneId": row["id"], "shotBudget": per_scene, "focus": row.get("heading", "")}
                                      for row in rows]}, total_shots=budget)


def _production_designer(run: RoleRun) -> dict:
    if run.params.get("model"):
        return run.run("art.direction", "art.bible")
    plan = run.payload.get("episode.plan") or {}
    return normalize_art({"throughLine": plan.get("tone", ""),
                          "scenes": [{"sceneId": row["id"], "space": row.get("heading") or row.get("text", ""),
                                      "era": "架空"} for row in run.payload["script.final"].scenes]})


def _scene_designer(run: RoleRun) -> Any:
    library = run.run("scene.design", "scene.library")
    art = {row["sceneId"]: row for row in (run.payload.get("art.bible") or {}).get("scenes", [])}
    if art:
        library = {**library, "scenes": [{**row, "artDirection": art.get(row.get("sceneId") or row.get("scene_id"), {})}
                                         for row in library.get("scenes", [])]}
    if run.output == "scene.library":
        return library
    scenes = library.get("scenes") or []
    if not scenes:
        raise ValueError("剧本中没有可用于概念图的场景")
    scene = scenes[0]
    prompt = "场景概念图，无人，全景。 " + ", ".join(str(scene[k]) for k in ("space", "mood", "palette") if scene.get(k))
    return {"image": publish_image(run.directory(), run.image(prompt)), "scene": scene}


def _characters(run: RoleRun) -> Any:
    designer = role_implementation("character_designer", "rules")(seed=run.params.get("text", ""))
    library = designer.design(run.payload["script.final"], episode_id=run.payload["script.final"].episode_id)
    if run.output == "character.sheet":
        return library
    name = run.params.get("title", "").strip()
    sheet = library.by_name(name) if name else next(iter(library.sheets), None)
    if sheet is None:
        raise ValueError("剧本中找不到指定角色，请填写剧本中出现的角色名")
    brief = (run.payload.get("art.bible") or {}).get("throughLine", "")
    prompt = f"角色设定参考图，正面全身与面部特写。{sheet.name}。{sheet.prompt_fragment}。{brief}"
    return {"image": publish_image(run.directory(), run.image(prompt)), "sheet": sheet.as_dict()}


def _gaffer(run: RoleRun) -> Any:
    if run.params.get("model"):
        if "script.final" not in run.payload:
            raise ValueError("模型灯光设计需要连入终稿剧本")
        return run.run("lighting.plan", "lighting.plan", llm_options={"plan": run.payload.get("episode.plan")})
    rows = run.payload["scene.library"].get("scenes", [])
    scenes = []
    for row in rows:
        space = str(row.get("space", ""))
        night = any(word in space for word in ("夜", "暗", "月"))
        scenes.append({"sceneId": row.get("sceneId") or row.get("scene_id") or row.get("id"),
                       "timeOfDay": "夜间" if night else "日间", "keyLight": "冷色侧光" if night else "柔和自然光",
                       "colorTemp": "4300K" if night else "5600K", "contrast": "高" if night else "中"})
    return normalize_lighting({"scenes": scenes})


def _shot_characters(run: RoleRun) -> list[dict]:
    preferred = as_data(run.payload.get("character.sheet"))
    anchor = run.payload.get("character.anchor_set") or {}
    return (preferred or {}).get("sheets", []) + ([anchor["sheet"]] if "sheet" in anchor else [])


def _storyboard(run: RoleRun) -> Any:
    sheets = _shot_characters(run)
    if sheets:
        run.payload["scene.subjects"] = [sheet["name"] for sheet in sheets]
    llm_options = {
        "plan": run.payload.get("episode.plan"), "lighting": run.payload.get("lighting.plan"),
        "art": run.payload.get("art.bible"),
    }
    if run.output != "shot.image":
        if run.params.get("model"):
            return run.run("shot.list", run.output, llm_options=llm_options)
        shots = run.run("shot.list", "shot.list")
        return _apply_local_shot_context(shots, run, sheets)
    # Old saved canvases could use a storyboard node to produce a frame directly from a script.
    shots = run.payload.get("shot.list") or run.run("shot.list", "shot.list", llm_options=llm_options)
    return _render_first_frame(run, shots, sheets)


def _first_frame(run: RoleRun) -> dict:
    sheets = _shot_characters(run)
    return run.run(FIRST_FRAME_CAPABILITY, "shot.image", variant="render",
                   render=partial(_render_first_frame, run, sheets=sheets))


def _render_first_frame(run: RoleRun, shots: Any, sheets: list[dict]) -> dict:
    shot_index = run.params.get("shotNumber", 1) - 1
    if shot_index >= len(shots.shots):
        raise ValueError("镜头表中没有指定序号的镜头")
    shot = shots.shots[shot_index]
    root = run.directory()
    reference = run.payload.get("shot.image")
    source = "linked" if reference is not None else "generated"
    if run.node.get("frame"):
        reference = frame_path(root, run.node["frame"])
        if reference is None:
            raise ValueError("上传的首帧已不存在，请重新上传")
        source = "sample" if run.node["frame"] in DEMO_FRAMES else "uploaded"
    if reference is not None:
        return {"image": publish_image(root, reference), "shot": shot.as_dict(), "shotNumber": shot_index + 1, "frameSource": source}
    context = [shot.description, shot.shot_size, "、".join(shot.characters)]
    concept = (run.payload.get("scene.image") or {}).get("scene") or {}
    if shot.scene_id in (concept.get("sceneId"), concept.get("id")):
        context.extend(str(concept[key]) for key in ("space", "materials", "palette") if concept.get(key))
    for key in ("scene.library", "art.bible", "lighting.plan"):
        rows = (run.payload.get(key) or {}).get("scenes", [])
        scene = next((row for row in rows if shot.scene_id in (row.get("sceneId"), row.get("id"), row.get("scene_id"))), None)
        if scene:
            context.extend(str(scene[field]) for field in ("space", "keyLight", "colorTemp", "palette") if scene.get(field))
    context.extend(sheet["promptFragment"] for sheet in sheets if sheet["name"] in shot.characters)
    layout = next((row for row in run.payload.get("previs.layouts", []) if row.get("shotId") == shot.shot_id), None)
    if layout and layout.get("verdict") == "keep":
        context.append(f"镜头焦距 {layout['shot']['lens_mm']} mm")
    image = publish_image(root, run.image("分镜首帧。 " + "，".join(filter(None, context))))
    return {"image": image, "shot": shot.as_dict(), "shotNumber": shot_index + 1, "frameSource": source}


def _apply_local_shot_context(shots: Any, run: RoleRun, sheets: list[dict]) -> Any:
    from little_crew.agent.roles.storyboard_artist import _breakdown

    def by_scene(key: str) -> dict:
        return {row["sceneId"]: row for row in (run.payload.get(key) or {}).get("scenes", []) if row.get("sceneId")}

    budgets = by_scene("episode.plan")
    spaces = by_scene("scene.library")
    lights = by_scene("lighting.plan")
    art = by_scene("art.bible")
    count_by_scene: dict[str, int] = {}
    result = []
    for shot in shots.shots:
        sid = shot.scene_id
        count_by_scene[sid] = count_by_scene.get(sid, 0) + 1
        if count_by_scene[sid] > max(2, budgets.get(sid, {}).get("shotBudget", 4)):
            continue
        names = tuple(sheet["name"] for sheet in sheets if sheet["name"] in shot.description)
        setting = art.get(sid, {}).get("space") or spaces.get(sid, {}).get("space", "")
        if len(setting) > 32 or shot.description in setting:
            setting = ""
        light = lights.get(sid, {}).get("keyLight")
        description = " · ".join(dict.fromkeys(part for part in (shot.description, setting, light) if part))
        result.append(replace(shot, characters=names or shot.characters, description=description[:280]))
    listing = replace(shots, shots=tuple(result), total_seconds=round(sum(shot.duration_sec for shot in result), 2))
    return listing if run.output == "shot.list" else _breakdown(listing, result)


def _previs(run: RoleRun) -> Any:
    from little_crew.runtime.workflow_previs import edit_layout

    if run.params.get("model"):
        layouts = [entry["layout"] for entry in run.run("previs.layouts", "previs.layouts")]
    else:
        layouts = []
        for shot in run.payload["shot.list"].shots:
            subjects = [{"who": name, "x": (i - (len(shot.characters) - 1) / 2) * 0.35, "z": 0.0}
                        for i, name in enumerate(shot.characters)]
            layouts.append(normalize_layout(shot.as_dict(), {"subjects": subjects, "reason": "按分镜景别和人物分布建立初始机位"}))
    edits = run.node.get("previsEdits", {})
    return [edit_layout(layout, edits.get(layout["shotId"], {})) for layout in layouts]


def _camera(run: RoleRun) -> dict:
    root = run.directory(encode=True)
    image = run.payload["shot.image"]
    shot_list = run.payload.get("shot.list")
    frame = run.payload.get("workflow.frame") or {}
    shot_number = run.params.get("shotNumber") or frame.get("shotNumber") or 1
    shot_index = shot_number - 1
    if shot_list and shot_index >= len(shot_list.shots):
        raise ValueError("镜头表中没有指定序号的镜头")
    shot = frame.get("shot") or (shot_list.shots[shot_index].as_dict() if shot_list else {})
    if shot_list and frame.get("shot") and shot_list.shots[shot_index].shot_id != shot["shotId"]:
        raise ValueError("镜头表选中的镜头与接入的首帧不一致")
    seconds = run.node.get("seconds", min(6, shot.get("durationSec") or 2))
    # 运镜参数（P0）：留空跟随镜头表；static 固定机位，zoom 缓慢推近。
    motion = str(run.params.get("motion") or "")
    if motion == "static":
        zoom = 1.0
    elif motion == "zoom":
        zoom = 1.12
    else:
        zoom = 1.0 if shot.get("cameraMovement") == "static" else 1.12
    run.payload, name = camera_payload(root, image, seconds)
    fps = run.node.get("fps", 24)
    try:
        batch = run.run("shot.video", "shot.video", variant="rules",
                        render_clip=partial(render, zoom_max=zoom), ffmpeg=run.ffmpeg, size=(640, 360), fps=fps)
        if batch.get("clipCount") != 1:
            raise ValueError("摄影片段生成失败，请检查首帧和 FFmpeg")
    except Exception:
        (root / name).unlink(missing_ok=True)
        raise
    return {"video": f"/v1/workflow-media/{name}", "seconds": batch["clips"][0]["seconds"], "fps": fps,
            **({"shotId": shot["shotId"], "sceneId": shot["sceneId"], "shotNumber": shot_number} if shot else {})}


def _continuity(run: RoleRun) -> dict:
    from PIL import Image

    items = []
    for path in run.payload["shot.image"]:
        with Image.open(path) as image:
            items.append({"width": image.width, "height": image.height, "format": image.format})
            image.verify()
    characters = as_data(run.payload.get("character.sheet") or run.payload.get("character.anchor_set")) or {}
    return {"scope": "首帧文件和角色资料登记", "visualJudgment": "unverified",
            "frames": items, "characterCount": len(characters.get("characters") or characters.get("sheets") or []),
            "shotCount": len(run.payload["shot.list"].shots) if "shot.list" in run.payload else None}


def _dialogue(run: RoleRun) -> dict:
    plan = run.payload.get("dialogue.plan") or run.run(
        "shot.voice", "shot.voice", variant="rules", max_line=run.params.get("maxLine", 60))
    if not plan["lines"]:
        raise ValueError("剧本没有对白，请在剧本里加入「角色：对白」")
    from little_crew.runtime.tts_breeze import synth_server
    from little_crew.runtime.voice_track import join_wavs, synth_with_pauses

    root = run.directory()
    if len(plan["lines"]) > 20:
        raise ValueError("单个对白节点最多合成 20 句，请按场拆分")
    with TemporaryDirectory(dir=root) as directory:
        clips = []
        # 音频参数（2026-11-24 P0）：情绪/语气与合成种子都传给 TTS。
        # `synth_with_pauses` 已支持 instruction/seed，不额外发明通道。
        _instruction = str(run.params.get("instruction") or "")
        _seed = run.params.get("seed")
        try:
            _seed_int = int(_seed) if _seed not in (None, "") else None
        except (TypeError, ValueError):
            _seed_int = None
        for i, line in enumerate(plan["lines"]):
            clip = Path(directory) / f"{i}.wav"
            result = synth_with_pauses(line["text"], clip, synth=synth_server,
                                       voice=run.params.get("voice", ""),
                                       instruction=_instruction, seed=_seed_int)
            if not result.get("ok"):
                raise ValueError(result.get("error") or "请检查 Breeze TTS 服务")
            clips.append(clip)
        joined = Path(directory) / "dialogue.wav"
        if len(clips) == 1:
            joined = clips[0]
        else:
            result = join_wavs(clips, joined, [0.2] * len(clips))
            if not result.get("ok"):
                raise ValueError(result.get("error") or "对白拼接失败")
        return {"audio": publish_media(root, joined, ".wav"), "lineCount": len(clips)}


def _composer(run: RoleRun) -> dict:
    root = run.directory(encode=True)
    run.payload["shot.list"] = run.payload["shot.list"].shots
    with TemporaryDirectory(dir=root) as directory:
        run.payload.update({"outDir": directory, "mood": run.params.get("text", "")})
        track = run.run("shot.music", "shot.music", variant="rules", resolve_music=music_bed.resolve, ffmpeg=run.ffmpeg)
        if not track.get("ok"):
            raise ValueError(track.get("error") or "生成音乐音轨失败")
        audio = Path(directory) / "music.wav"
        _seconds = run.params.get("seconds")
        try:
            _seconds = float(_seconds) if _seconds not in (None, "") else 180.0
        except (TypeError, ValueError):
            _seconds = 180.0
        ffmpeg_run(run.ffmpeg, ["-i", track["path"], "-t", str(_seconds), "-ar", "48000", "-ac", "1", str(audio)])
        return {"audio": publish_media(root, audio, ".wav"), "source": track["source"], "seconds": track["seconds"]}


def _post_production(run: RoleRun) -> dict:
    if run.output == "episode.master":
        if not run.payload.get("shot.video"):
            raise ValueError("合成成片前请连接镜头视频")
        verdict = run.payload.get("review.verdict") or {}
        if (verdict.get("effectiveVerdict") or verdict.get("verdict")) == "reject":
            raise ValueError("上游审片已退回，处理意见后再合成")
        return assemble_clips(run.directory(encode=True), run.ffmpeg, run.payload["shot.video"],
                              run.payload.get("shot.music"), run.payload.get("shot.voice"),
                              (run.payload.get("post.plan") or {}).get("bgm"),
                              transition=str(run.params.get("transition") or ""))
    if not run.payload.get("shot.list") or not run.payload.get("script.final"):
        raise ValueError("后期方案需要连接镜头表和终稿剧本")
    run.payload["shot.list"] = run.payload["shot.list"].shots
    plan = run.run("post.plan", "post.plan", variant="rules")
    review = run.payload.get("review.verdict")
    return {**plan, "reviewIssues": review.get("issues", [])} if review else plan


def _line_producer(run: RoleRun) -> dict:
    if run.params.get("model"):
        return run.run("production.schedule", "production.schedule")
    return normalize_schedule({"note": "按单镜耗时估算，费用以实际账单为准"},
                              shots=[shot.as_dict() for shot in run.payload["shot.list"].shots])


def _compliance(run: RoleRun) -> dict:
    run.payload["shot.image"] = {str(i + 1): str(path) for i, path in enumerate(run.payload.get("shot.image", []))}
    audit = run.run("compliance.check", "compliance.report")
    return {**audit, "reviewedSeconds": run.payload["episode.master"]["seconds"]}


def _review(run: RoleRun) -> dict:
    report = {}
    if run.payload.get("shot.list"):
        report = as_data(run.run("review.board", "review.verdict"))
        if not run.params.get("model"):
            report.pop("reviewerModel", None)
            report.pop("generatorModel", None)
    elif run.params.get("model"):
        raise ValueError("模型审片需要连入镜头表")
    frames = run.payload.get("shot.image", [])
    clips = run.payload.get("shot.video", [])
    master = run.payload.get("episode.master")
    continuity = run.payload.get("continuity.report")
    breakdown = run.payload.get("shot.breakdown")
    if not report and not (frames or clips or master or continuity or breakdown):
        raise ValueError("请连接镜头表、首帧、视频、成片或场记报告")
    return {**report, "frameCount": len(frames), "clipCount": len(clips),
            "masterSeconds": master["seconds"] if master else None,
            "continuity": continuity, "breakdown": breakdown, "mediaJudgment": "unverified",
            "scope": "分镜规则和媒体清点" if not run.params.get("model") else "分镜文本审核和媒体清点"}


def _cover(run: RoleRun) -> dict:
    root = run.directory()
    shots = {f"镜头 {i + 1}": str(path) for i, path in enumerate(run.payload["shot.image"])}
    with TemporaryDirectory(dir=root) as directory:
        report = role_implementation("cover_designer", "build")(
            (), shots, directory, title=run.params.get("title", ""), local_only=True,
        )
        if not report.get("ok"):
            raise ValueError(report.get("error") or "首帧选封面失败")
        return {"image": publish_image(root, Path(report["cover"])), "candidateCount": len(shots),
                "reason": report["reason"]}


def _producer(run: RoleRun) -> Any:
    """制片主任：一个职业两个产物，按节点选的产物分派（2026-11-23 合并）。"""
    if run.output == "production.schedule":
        return _line_producer(run)
    return _director(run)


def _audio(run: RoleRun) -> Any:
    """音频师：一个职业两个产物，按节点选的产物分派（2026-11-23 合并）。"""
    if run.output == "shot.music":
        return _composer(run)
    return _dialogue(run)


ROLE_RUNNERS = {
    "screenwriter": _screenwriter,
    "script_planner": _script_planner,
    "production_designer": _production_designer,
    "scene_designer": _scene_designer,
    "character_designer": _characters,
    "gaffer": _gaffer,
    "storyboard_artist": _storyboard,
    "first_frame_designer": _first_frame,
    "previs": _previs,
    "camera_operator": _camera,
    "continuity_supervisor": _continuity,
    "audio_engineer": _audio,
    "post_production": _post_production,
    "producer": _producer,
    "compliance_officer": _compliance,
    "review_board": _review,
    "cover_designer": _cover,
}
