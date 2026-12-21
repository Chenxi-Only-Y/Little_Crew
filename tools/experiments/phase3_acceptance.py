"""P3.4 offline replay. Uses archived outputs only. No credentials or provider transport."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
from html import escape
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from little_crew.agent.messages import ScriptDraft
from little_crew.agent.roles.storyboard_artist import StoryboardArtistLlm
from little_crew.runtime import (
    canvas_models, crew_handoff, engine_canvas, generation_preview, model_gateway,
    motion_timeline, node_workflow_media, shot_execution, video_88api, video_repair,
)
from little_crew.runtime.shot_sound import edit_clock
from little_crew.runtime.engine_node_cache import _restore
from little_crew.runtime.workflow_engines import video

ROOT = Path(__file__).resolve().parents[2] / "outputs" / "acceptance"
MODEL = "doubao-seedance-2.0"
MODEL_ID = "registry-video:" + MODEL
MODES = ["video.t2v", "video.i2v", "video.r2v"]
PROFILE = dict(id=MODEL_ID, title="offline", configured=True, minDurationS=4, maxDurationS=10, videoModes=MODES)
BACKEND = (NS(model_id=MODEL, display_name="offline", capability=NS(
    native_audio=True, min_duration_s=4, max_duration_s=10, video_modes=tuple(MODES))), object(), MODES)
CASES = {"romance": ("末班车", 3, 12), "action": ("雨后", 2, 10), "suspense": ("楼上", 3, 12)}


def check(condition, message):
    if not condition:
        raise ValueError(message)


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Captured(Exception):
    """Terminate at the gateway boundary before any upload or generation."""


def capture(listing, plan, request, entry, index, folder, *, motion=None):
    rows = listing.as_dict()["shots"]
    target = entry["id"]
    body = dict(plan=request, confirmedHash=plan["hash"], target=target,
                edits={target: {"videoResolution": "720p", "audioPolicy": "native"}},
                shot=rows[index], previousShot=rows[index - 1] if index else None)
    if motion:
        sync = read(motion.parent / "seedance-preview.json")["reference"]["sync"]
        body["edits"][target].update(referenceVideo=motion.name, adoptReference=False,
            motionReference={k: sync[k] for k in ("mode", "startMs", "endMs", "beatMs")})
    preview = generation_preview.generation_preview(body)
    _, graph = engine_canvas.engine_workflow(body, validate_dispatch=False)
    links = [edge["label"] for edge in graph["edges"] if edge["to"] == target]
    node = next(n for n in graph["nodes"] if n["id"] == target)
    payload = {"shot.list": listing}
    if "shot.image" in links:
        payload["shot.image"] = folder / "placeholder.png"
    run = NS(node=node, params=node["params"], directory=lambda **kw: motion.parent if motion else folder, payload=payload,
             reference_images=lambda: [], validate_mentions=lambda *_: None, vision=False,
             creative_prompt=lambda text: text, generation_details=[], providers=[], ffmpeg=None)
    with patch.object(model_gateway, "render_video", side_effect=Captured) as submit:
        try:
            video._camera(run)
        except Captured:
            pass
    submit.assert_called_once()
    sent = submit.call_args.kwargs
    wire = video_88api.request_body(MODEL, sent["prompt"], sent["request_seconds"], sent["size"],
                                    image_count=len(sent["images"]), generate_audio=preview["generateAudio"])
    check(sent["prompt"] == preview["prompt"] and sent["identity"]["shotId"] == rows[index]["shotId"],
          "预览与镜头请求不一致")
    check(hashlib.sha256(sent["prompt"].encode()).hexdigest() == preview["compilation"]["sha256"], "提示词指纹不匹配")
    check(wire["duration"] == rows[index]["durationSec"] and wire["resolution"] == "720p"
          and sent["fps"] == 24 and not sent["silent"] and wire.get("generate_audio") is True, "规格或原声请求不一致")
    route = {"method": "motion"} if motion else entry.get("videoStrategy") or {"method": "text"}
    check("shot.list" in links and len(sent["images"]) == int(route["method"] == "frame")
          and sent["video"] == motion, "上游取材不匹配")
    if motion:
        check(preview["compilation"]["modelPlan"]["source"] == "动作参考" and motion.name not in sent["prompt"],
              "动作参考未生效或文件名流入提示词")
    return dict(shotId=rows[index]["shotId"], route=route, links=links, wire=wire,
                source=preview["compilation"]["modelPlan"]["source"], sound=preview["soundPlan"],
                warnings=preview["warnings"], promptHash=preview["compilation"]["sha256"])


def archived_case(genre):
    if genre == "station":
        path = ROOT / "p31-final-01/E02-4.json"
        nodes = read(path)["result"]["nodes"]
        listing = _restore("shot.list", nodes["shot.list:E02"]["value"])
        return "站台来信 E02", 3, 15, listing, nodes["script.final:E02"]["value"]["scenes"], digest(path)
    title, count, seconds = CASES[genre]
    source = ROOT / "artist-genres-32k-01" / genre
    args = read(source / "input.json")
    scenes = [dict(s, id=s["scene_id"]) for s in args["script"]["scenes"]]
    draft = ScriptDraft(frm="screenwriter", to="*", episode_id="E01", scenes=tuple(scenes))
    reply = Mock(return_value=read(source / "raw.json"))
    artist = StoryboardArtistLlm(client=NS(chat_json=reply, call_log=[]), **args["options"])
    result = artist(runtime=None, envelope=NS(payload={"script.final": draft}))
    check(result.ok and reply.call_count == 1, title + "分镜归档无法重放")
    listing = result.output["shot.list"]
    return title, count, seconds, listing, scenes, digest(source / "raw.json")


def storyboard_case(genre, folder, mode="smart"):
    title, count, seconds, listing, scenes, original = archived_case(genre)
    board = listing.as_dict()
    rows = board["shots"]
    check(len(rows) == len({s["shotId"] for s in rows}) == count and
          sum(s["durationSec"] for s in rows) == seconds and {s["sceneId"] for s in rows} == {"S01"}, "镜数、场次或时长错误")
    request = dict(script="[场1] " + scenes[0]["heading"] + "\n" + scenes[0]["text"], shotMode="storyboard",
                   episodeId=board["episodeId"], videoModel=MODEL_ID, videoInput=mode,
                   products=["shot.image", "shot.video"] if mode == "smart" else ["shot.video"],
                   productionScenes=scenes, productionSeconds=seconds, productionShotTarget=count)
    handoff = crew_handoff.describe(dict(id="board", role="storyboard_artist", output="shot.list"),
        dict(status="ready", value=board), [dict(id="final", role="screenwriter", output="script.final")],
        {"final": dict(status="ready", value=dict(scenes=scenes))}, {"board": "offline"}, {}, "offline", goal=request)
    check(not any(r["needsDecision"] for r in handoff.get("coordination", [])), "存在未解决的配额冲突")
    with patch.object(canvas_models, "registered_video_choices", return_value=[PROFILE]), \
            patch.object(generation_preview, "registered_video_backend", return_value=BACKEND), \
            patch.object(video, "registered_video_backend", return_value=BACKEND), \
            patch.object(model_gateway, "video_adapter", return_value=video_88api), \
            patch.object(video_88api, "upload_spec", return_value=None):
        update = engine_canvas.reconcile_storyboard(request, engine_canvas.build_engine_plan(request), {"value": board})
        plan, request = update["plan"], update["request"]
        check(engine_canvas.reconcile_storyboard(request, plan, {"value": board}) is None, "重放重复建图")
        clips = [n for n in plan["nodes"] if n["artifact"] == "shot.video"]
        calls = [capture(listing, plan, request, entry, i, folder) for i, entry in enumerate(clips)]
        if genre == "action" and mode == "smart":
            reference = ROOT / "rain-p1-reference/291f6c3fa7d9477096a49628c5d327d4.mp4"
            check(reference.is_file(), "缺少原动作参考")
            calls[0]["motionVariant"] = capture(listing, plan, request, clips[0], 0, folder, motion=reference)
            calls[0]["motionVariant"]["referenceHash"] = digest(reference)
            check(capture(listing, plan, request, clips[0], 0, folder) == {
                k: v for k, v in calls[0].items() if k != "motionVariant"}, "移除动作参考后未恢复原请求")
    check([c["shotId"] for c in calls] == [s["shotId"] for s in rows], "分镜与请求未一一对应")
    spoken = [(l["character"], l["line"]) for s in scenes for l in s["dialogue"]]
    check(spoken == [(l["speaker"], l["line"]) for c in calls for l in c["sound"]["lines"]], "台词或说话人变化")
    prompts = [c["wire"]["prompt"] for c in calls]
    check(all(sum(p.count(line) for p in prompts) == 1 for _, line in spoken), "提交提示词遗漏或重复对白")
    if genre == "romance":
        check("左手" in prompts[1] and "右手" in prompts[1] and "站起" in prompts[2], "牵手起身缺失")
        check("后方机位" not in str([c["warnings"] for c in calls]), "灯光被误识别为机位")
    if genre == "action":
        check("格挡" in prompts[0] and "半步" in prompts[1], "缺少格挡或动作延续")
    if genre == "suspense":
        check(not any("鞋影" in p for p in prompts[:2]) and "鞋影" in prompts[2], "揭示时点错误")
    if genre == "station":
        check("抬" in prompts[2] and "那就等。" in prompts[2], "缺少读信后的动作或决定")
    return dict(title=title, seconds=seconds, original=original, calls=calls,
                handoff=handoff.get("coordination", []), execution=shot_execution.storyboard(rows))


def replay_clip(label, saved, dest, ffmpeg):
    folder = ROOT / saved["source"]
    src = folder / saved["file"]
    check(src.parent == folder and src.is_file() and digest(src) == saved["sha256"], label + " 原片指纹不匹配")
    seconds = 6 if label in ("guoman", "shoulder") else 5
    length, picture, audio = node_workflow_media.probe_media(ffmpeg, src, formats="mov,mp4,m4a,3gp,3g2,mj2")
    check(picture and abs(length - seconds) <= .1, label + " 原片时长不符")
    plan, sync, extra = {}, None, {}
    if label in ("guoman", "shoulder", "hands"):
        current = read(folder / "submitted.json")["body"]
        check("2 秒直接切换" in current["prompt"] and current["duration"] == seconds, "合镜规格变化")
        archived = read(ROOT / "body-motion-p0-p2-01" / ("09.json" if label == "hands" else "05.json"))
        plan = archived["compilation"]
        ids = [s["shot"]["shotId"] for s in plan["task"]["segments"]]
        extra.update(plannedCutSec=2, shotId=ids[0], shotIds=ids, soundPlan=archived["soundPlan"])
    elif label in ("duel", "duel-ref"):
        row = read(ROOT / "rain-p1-reference/seedance-preview.json")["text" if label == "duel" else "reference"]
        segment = dict(shot=dict(shotId=label, actionIntent="contact", shotSize="full"),
                       startSec=0, endSec=seconds, taskBeats=row["beats"])
        plan = dict(task=dict(segments=[segment]))
        extra["shotId"] = label
        sync = (row.get("sync") or {}).get("targetSec")
    elif label == "station":
        approved = read(folder.parent / "verified.json")["E02-3"]["frame"]["wire"]["prompt"]
        check(hashlib.sha256(approved.encode()).hexdigest() == read(folder / "submitted.json")["prompt"]
              and "那就等。" in approved and "3–5 秒" in approved, "站台对白回执不匹配")
        extra.update(shotId=read(folder.parent / "verified.json")["E02-3"]["frame"]["shotId"],
                     soundPlan=dict(mode="native", lines=[dict(startSec=3, endSec=5, speaker="林夏", line="那就等。")]))
    run = NS(directory=lambda **kw: folder, vision=False, node={}, ffmpeg=ffmpeg)
    clip = dict(video=src.name, seconds=seconds, fps=24,
                motionPlan=video._receipt_plan(plan, {}, seconds, 24, sync), **extra)
    data = video._review_video(run, clip, "", compilation=plan, sync=sync)
    signals = data["motionAudit"]
    recovered = motion_timeline.refresh(folder, ffmpeg, clip)["motionAudit"]
    for field in ("positions", "cuts", "dialogue", "alignedCutSec"):
        check(recovered.get(field) == signals.get(field), label + " 恢复前后不一致 " + field)
    if clip.get("soundPlan", {}).get("lines"):
        check(audio and signals.get("dialogue"), label + " 对白时段未完成检测")
    if "plannedCutSec" in clip:
        check(abs(signals["alignedCutSec"] - (2.375 if label == "guoman" else 1.708)) < 1/24, "切点偏移变化")
    frames_folder = dest / label
    frames_folder.mkdir()
    frames, errors = node_workflow_media.sample_video_frames(
        folder, ffmpeg, clip, frames_folder, "镜头样本", tuple(signals["positions"]))
    check(not errors and 2 <= len(frames) == len(signals["positions"]) <= 8, label + " 抽样不足")
    if saved.get("samples"):
        check(list(frames) == [s.replace("frame ", "镜头样本 ") for s in saved["samples"]], label + " 抽样时钟变化")
    check(digest(src) == saved["sha256"], label + " 文件发生变化")
    return dict(file="../" + saved["source"] + "/" + src.name, sha256=saved["sha256"],
                seconds=length, audio=audio, signals=signals, advice=video_repair.guidance(data),
                frames={stamp: Path(path).relative_to(dest).as_posix() for stamp, path in frames.items()},
                timeline=edit_clock([data], [], 0)[0])


TITLES = {"guoman": "晚风 · 国漫搂肩", "shoulder": "晚风 · 搂肩", "hands": "晚风 · 牵手",
          "duel": "雨廊 · 文字", "duel-ref": "雨廊 · 动作参考", "station": "站台来信 · 读信"}


def page(report):
    blocks = ["""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1">
    <title>小剧组 · 第三阶段离线验收</title>
    <style>
    body{margin:0 auto;padding:28px 5%;max-width:1060px;background:#111416;color:#f6f5ee;font:16px/1.7 system-ui,sans-serif}
    h1,h2,h3{line-height:1.3}h2{margin:44px 0 12px}h3{margin:24px 0 8px}
    a,summary{color:#bde6d4}summary{cursor:pointer;padding:8px 0}p,figcaption{color:#bec9cf}
    section{border-top:1px solid #394146;margin:18px 0 36px}video{width:min(100%,580px);display:block;margin:12px auto}
    .strip{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(165px,100%),1fr));gap:8px}
    figure{margin:0}img{width:100%;display:block}pre{white-space:pre-wrap;overflow-wrap:anywhere;font:inherit}
    small{color:#edc284}details{border-bottom:1px solid #313737}
    </style><main><h1>小剧组 · 第三阶段离线验收</h1>
    <p>两组证据独立。下方首组为历史实拍，核对文件、抽样、时间轴与恢复。第二组重放存档分镜，检查当前编排和模拟请求。没有新增云端制作或视觉审片。</p>
    <a href="#requests">查看当前各镜的完整提示词</a> · <a href="report.json">原始记录</a>"""]
    cases, clips = report["cases"], report["clips"]
    blocks.append(f'<h2>分镜回放 · {sum(len(c["calls"]) for c in cases.values())} 镜 / '
                  f'{sum(c["seconds"] for c in cases.values())} 秒</h2>')
    for case in cases.values():
        frames = sum(c["source"] == "首帧" for c in case["calls"])
        blocks.append(f'<p>{case["title"]} · {len(case["calls"])} 镜 · {case["seconds"]} 秒 · '
                      f'逐镜取材选中 {frames} 张首帧 · 另测手动文生'
                      + ('和动作参考' if case["calls"][0].get("motionVariant") else '') + '</p>')
    blocks.append(f'<h2>历史原片 · {len(clips)} 条 / {sum(c["seconds"] for c in clips.values()):g} 秒 · '
                  f'{sum(len(c["frames"]) for c in clips.values())} 帧</h2>')
    blocks.append("""
    <p>点击帧图查看原尺寸。切点为本机估算，音量信号不能证明台词内容，转写匹配不能证明口型同步。</p>""")
    for key, clip in report["clips"].items():
        src = escape(clip["file"])
        blocks.append(f'<section><h3>{TITLES[key]}</h3><p>{clip["seconds"]:g} 秒 · {len(clip["frames"])} 个抽样点 · '
                      f'{"有音轨" if clip["audio"] else "无音轨"} · 指纹与恢复核对通过</p>')
        blocks.append(f'<video controls preload="none" poster="{next(iter(clip["frames"].values()))}" src="{src}"></video>')
        blocks.append('<div class="strip">')
        for stamp, path in clip["frames"].items():
            blocks.append(f'<figure><a href="{path}"><img loading="lazy" src="{path}" alt="{stamp}"></a>'
                          f'<figcaption>{stamp}</figcaption></figure>')
        blocks.append('</div>')
        for hint in clip["advice"]:
            blocks.append('<p>' + escape(hint["action"]) + '</p>')
        for line in clip["signals"].get("dialogue", []):
            blocks.append(f'<p>{line["startSec"]:g}–{line["endSec"]:g} 秒 · {"检测到声音" if line["signal"] else "未检测到明显声音"}</p>')
            if 'matched' in line:
                blocks.append('<p>离线转写 · ' + escape(line["heard"] or "未识别") +
                              (' · 匹配原句' if line["matched"] else ' · 需试听') + '</p>')
        blocks.append('</section>')
    blocks.append('<h2 id="requests">当前分镜与请求</h2><p>云端模型能力以离线固定配置模拟。首帧为占位输入，未生图或上传。</p>')
    for case in report["cases"].values():
        blocks.append(f'<h3>{case["title"]} · {case["seconds"]} 秒</h3>')
        for i, item in enumerate(case["calls"], 1):
            wire = item["wire"]
            blocks.append(f'<details><summary>第 {i} 镜 · {wire["duration"]} 秒 · {item["source"]} · {wire["resolution"]}</summary>')
            if item["warnings"]:
                blocks.append('<small>' + escape('、'.join(item["warnings"])) + '</small>')
            blocks.append('<pre>' + escape(wire["prompt"]) + '</pre><h4>手动文生对照</h4><pre>' +
                          escape(case["textOnly"][i - 1]["wire"]["prompt"]) + '</pre>')
            if variant := item.get("motionVariant"):
                blocks.append('<h4>动作参考对照</h4><pre>' + escape(variant["wire"]["prompt"]) + '</pre>')
            blocks.append('</details>')
    return '\n'.join(blocks) + '</main></html>'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default="phase3-replay", help="New subdirectory in outputs/acceptance")
    parser.add_argument("--asr-dir", type=Path, help="Optional local faster-whisper model directory")
    args = parser.parse_args()
    label = args.out
    if not label or Path(label).name != label or label in (".", ".."):
        parser.error("请指定新的单层目录名")
    dest = ROOT / label
    dest.mkdir(exist_ok=False)
    os.environ.pop("LITTLE_CREW_ASR_DIR", None)
    if args.asr_dir:
        os.environ["LITTLE_CREW_ASR_DIR"] = str(args.asr_dir.resolve(strict=True))
    ffmpeg = shutil.which("ffmpeg")
    check(ffmpeg, "请将 FFmpeg 加入 PATH")
    cases = {}
    for key in (*CASES, "station"):
        case = storyboard_case(key, dest)
        alternate = storyboard_case(key, dest, "text")
        check(case["execution"] == alternate["execution"], "切换取材改变了分镜")
        case["textOnly"] = alternate["calls"]
        cases[key] = case
    saved = read(ROOT / "phase3-handoff-01/replay.json")
    station = "phase3-station-video-01/frame"
    saved["station"] = dict(read(ROOT / station / "result.json"), source=station)
    clips = {key: replay_clip(key, saved[key], dest, ffmpeg) for key in TITLES}
    if args.asr_dir:
        for key in ("hands", "station"):
            check("matched" in clips[key]["signals"]["dialogue"][0], key + " 离线转写不可用")
    report = dict(mode="offline", localASR=args.asr_dir is not None, cases=cases, clips=clips)
    (dest / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8")
    (dest / "index.html").write_text(page(report), encoding="utf8")
    print(f"{len(cases)} cases, {len(clips)} archived clips, {sum(len(c['frames']) for c in clips.values())} samples")
    print(dest / "index.html")


if __name__ == "__main__":
    main()
