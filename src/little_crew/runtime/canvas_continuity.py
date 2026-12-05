"""Check a planned shot boundary against the generated frames."""

from __future__ import annotations

import base64
import json
from io import BytesIO
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory

from little_crew.agent.roles.continuity_supervisor import CROSS_PAIR_MAX, _json_of
from little_crew.agent.llm import LLMError
from little_crew.agent.shot_direction import HAND_NAMES, apply_opening_holdings, normalize_holdings
from little_crew.runtime.node_workflow_media import media_path, publish_image, sample_video_frames


def _hand_from_position(observation) -> str | None:
    if not isinstance(observation, dict):
        return None
    if observation.get("both") is True:
        return "both"
    facing = observation.get("facing")
    if observation.get("uncrossed") is not True or facing not in ("front", "back"):
        return None
    prop, torso = observation.get("propX"), observation.get("torsoX")
    if not all(type(value) in (int, float) and 0 <= value <= 1000 and isfinite(value) for value in (prop, torso)):
        return None
    offset = prop - torso
    if abs(offset) < 30:
        return None
    return "right" if (offset < 0) == (facing == "front") else "left"


def _unique_media(sources: list[dict], key: str) -> dict[str, dict]:
    by_shot: dict[str, list[dict]] = {}
    for row in sources:
        if row.get(key) and (shot_id := row.get("shotId") or (row.get("shot") or {}).get("shotId")):
            by_shot.setdefault(shot_id, []).append(row)
    return {shot_id: rows[0] for shot_id, rows in by_shot.items() if len(rows) == 1}


def _observations(client, samples: list[tuple[str, Path, float]], props: dict) -> dict:
    from PIL import Image, ImageDraw, ImageOps

    separate = getattr(client, "model_id", "") == "mimo-v2.6-flash"
    width, height = (640, 360) if separate else (448, 300)
    gutter, header = 12, 26
    panels = []

    def encode(picture):
        with BytesIO() as buffer:
            picture.save(buffer, "JPEG", quality=88)
            return base64.b64encode(buffer.getvalue()).decode("ascii")

    for index, (_, path, _) in enumerate(samples):
        panel = Image.new("RGB", (width, height + header), "#161616")
        with Image.open(path) as frame:
            panel.paste(ImageOps.pad(frame.convert("RGB"), (width, height), color="#161616"), (0, header))
        ImageDraw.Draw(panel).text((width // 2, header // 2), str(index + 1), fill="white", anchor="mm")
        panels.append(panel)

    options = {}
    if separate:
        image, *extra = [encode(panel) for panel in panels]
        options["additional_images"] = tuple((encoded, "image/jpeg") for encoded in extra)
        sequence = "图片按消息顺序编号"
    else:
        sheet = Image.new("RGB", ((width + gutter) * len(panels) - gutter, height + header), "#161616")
        for index, panel in enumerate(panels):
            sheet.paste(panel, (index * (width + gutter), 0))
        image = encode(sheet)
        sequence = "图片按从左到右排列"
    order = "、".join(f"{i + 1}={label}" for i, (label, _, _) in enumerate(samples))
    cast = {key: [row["character"], row["prop"]] for key, row in props.items()}
    prompt = (f"你是场记，只核对持物。{sequence}：{order}。"
              f"核查表（道具 ID 对应人物与道具）：{json.dumps(cast, ensure_ascii=False)}。"
              "沿编号逐张独立判断，手可能在不同画面互换。先找道具与手的接触，再沿手臂回到肩部判断。")
    if separate:
        prompt += (
            "不要输出左右手名称，只量每张图上看得见的位置。屏幕最左边 x=0，最右边 x=1000。"
            "propX 是道具中心的 x，torsoX 是人物躯干中心的 x。facing 取 front（看见正脸和胸前）、"
            "back（看见后脑和后背）或 null。只有手和肩之间的手臂可见且没有横过身体中线时，uncrossed 才是 true。"
            "只有两只手都确实接触道具时，both 才是 true。看不清、身份不明或道具在画外则该帧填 null。"
            "只输出 JSON 对象。每个道具 ID 对应一个数组，严格按图片编号一图一项。"
            '每项用 {"propX":0,"torsoX":0,"facing":null,"uncrossed":false,"both":false} 这个结构填实测值，或填 null。'
        )
    else:
        prompt += (
            "按人物自身的左右报告。人物正对镜头且手臂没有交叉时，画面左侧通常是人物的右手。"
            "侧身、背对或手臂交叉时按姿态判断。遮挡、画外、身份不确定或看不清接触时填 null。"
            "只输出 JSON 对象，每个道具 ID 对应一个数组，每张图一个值，依次为 left、right、both 或 null。"
        )
    reply = client.chat_image(prompt, image, mime="image/jpeg", what="镜头持物衔接", max_tokens=400,
                              temperature=0.2, json_mode=True, **options)
    result = _json_of(reply if isinstance(reply, str) else getattr(reply, "text", ""))
    if not isinstance(result, dict):
        return {}
    if separate:
        return {key: [_hand_from_position(item) for item in rows] for key, rows in result.items()
                if isinstance(rows, list)}
    return result


def _repair(kind: str, expected: dict, actual: dict, shot: dict, number: int,
            frame: dict | None, video: dict | None) -> dict:
    frame, video = frame or {}, video or {}
    target = video if kind == "video" else frame
    can_apply = (kind in ("plan", "frame") and expected["character"] in shot.get("characters", [])
                 and frame.get("frameSource") == "generated" and bool(frame.get("nodeId")))
    return {"kind": kind, "expected": expected, "actual": actual, "shotId": shot["shotId"], "shotNumber": number,
            "targetNodeId": target.get("nodeId"), "frameNodeId": frame.get("nodeId"), "videoNodeId": video.get("nodeId"),
            "canApply": can_apply}


def audit_holdings(shots, frames: list[dict], clips: list[dict], *, root: Path, ffmpeg: str | None,
                   vision=None, edits: dict | None = None, around: str | None = None,
                   plan_node: str | None = None) -> list[dict]:
    first_frames = _unique_media(frames, "image")
    videos = _unique_media(clips, "video")
    ordered = []
    for shot in shots:
        data = shot.as_dict()
        ordered.append(apply_opening_holdings(data, (edits or {}).get(shot.shot_id, [])))
    pairs = []
    visual_runs = 0
    for number, (left, right) in enumerate(zip(ordered, ordered[1:]), 1):
        a, b = left["shotId"], right["shotId"]
        if around and around not in (a, b):
            continue
        initial, final = right.get("direction") or {}, left.get("direction") or {}
        if left["sceneId"] != right["sceneId"] or initial.get("continuesPrevious") is False:
            continue
        expected = {r["propId"]: r for r in normalize_holdings(final.get("endHoldings"))}
        opening = {r["propId"]: r for r in normalize_holdings(initial.get("startHoldings"))}
        shared = {key: row for key, row in expected.items() if key in opening}
        left_video, right_video = videos.get(a), videos.get(b)
        right_frame = first_frames.get(b)
        if right_video and right_video.get("frameNodeId") != (right_frame or {}).get("nodeId"):
            right_frame = None
        pair = {"shotIds": [a, b], "shotNumbers": [number, number + 1], "status": "unverified", "issues": [], "evidence": [],
                "reason": "缺少可比对的结构化持物状态",
                "sources": {"previous": (left_video or {}).get("video"), "current": (right_video or {}).get("video"),
                            "firstFrame": (right_frame or {}).get("image")}}
        pairs.append(pair)
        if not shared:
            continue
        plan_issues = [
            _repair("plan", row, opening[key], right, number + 1, right_frame, right_video)
            for key, row in shared.items()
            if (row["characterId"], row["hand"]) != (opening[key]["characterId"], opening[key]["hand"])
        ]
        for issue in plan_issues:
            if not issue["canApply"]:
                issue["targetNodeId"] = plan_node
        pair["issues"] = plan_issues
        pair["status"] = "revise" if plan_issues else "unverified"
        pair["reason"] = ("分镜的持物状态不一致" if plan_issues else "分镜状态一致，画面待验证")
        if not (ffmpeg and left_video and right_video and (plan_issues or vision and visual_runs < CROSS_PAIR_MAX)):
            continue
        with TemporaryDirectory(dir=root) as directory:
            folder = Path(directory)
            samples = []
            for label, clip, fraction in (("上镜末段", left_video, .9), ("下镜开场", right_video, .08)):
                images, _ = sample_video_frames(root, ffmpeg, clip, folder, label, (fraction,))
                if images:
                    samples.append((label, Path(next(iter(images.values()))), round(clip["seconds"] * fraction, 2)))
            if len(samples) != 2:
                if not plan_issues:
                    pair["reason"] = "片段首尾无法解码"
                continue
            pair["evidence"] = [{"label": label, "image": publish_image(root, path), "seconds": seconds}
                                for label, path, seconds in samples]
            if plan_issues:
                continue
            if right_frame:
                samples.append(("下镜生成首帧", media_path(root, right_frame["image"]), 0))
            visual_runs += 1
            pair["visualAttempted"] = True
            try:
                observed = _observations(vision, samples, shared)
            except (LLMError, RuntimeError, OSError, TypeError, ValueError):
                pair["reason"] = "视觉检查没有返回可用结果"
                continue
            checked = 0
            for key, row in shared.items():
                hands = observed.get(key)
                if not isinstance(hands, list) or len(hands) != len(samples):
                    continue
                for index in (0, 1):
                    if not isinstance(hands[index], str) or hands[index] not in HAND_NAMES:
                        continue
                    checked += 1
                    if hands[index] == row["hand"]:
                        continue
                    if index == 0:
                        issue = _repair("video", row, {**row, "hand": hands[index]}, left, number, None, left_video)
                    else:
                        from_frame = bool(right_frame and hands[2] == hands[index])
                        issue = _repair("frame" if from_frame else "video", row, {**row, "hand": hands[index]},
                                        right, number + 1, right_frame, right_video)
                        if not from_frame and right_frame and hands[2] != row["hand"]:
                            issue.update(kind="unknown", targetNodeId=None, canApply=False)
                        if from_frame and len(pair["evidence"]) == 2:
                            pair["evidence"].append({"label": samples[2][0], "image": right_frame["image"], "seconds": 0})
                    pair["issues"].append(issue)
            if pair["issues"]:
                pair.update(status="revise", reason="画面持物与分镜约束不一致")
            elif checked == 2 * len(expected):
                pair.update(status="pass", reason="片段首尾持物一致")
            else:
                pair["reason"] = "画面看不清持物，待验证"
            pair["visualChecked"] = checked > 0
    return pairs
