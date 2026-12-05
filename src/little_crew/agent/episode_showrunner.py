"""Single-episode showrunner. It produces a plan outline without calling renderers."""

from __future__ import annotations

import re
from typing import Any

from little_crew.agent.roles.script_rules import _SCENE_MARK, _characters_of, _parse_scenes

MAX_SERIES_EPISODES = 12
MAX_EPISODE_SCRIPT = 12000
MAX_SERIES_SCRIPT = 120000
_MARKDOWN_SCENE = re.compile(r"(?m)^[ \t]*#{1,6}[ \t]+(?:第[ \t]*)?(\d+)[ \t]*(?:场)?[.：:]?[ \t]*")
_EPISODE_CODE = r"(?:第[ \t]*[0-9零〇一二两三四五六七八九十百]+[ \t]*集|E\d{1,3})"
_EPISODE_HEADING = re.compile(
    rf"^[ \t]*(?:#{{1,6}}[ \t]+)?(?:\[{_EPISODE_CODE}\]|{_EPISODE_CODE}(?=$|[ \t：:、.．—-]))"
    r"[ \t：:、.．—-]*(?P<title>.*)$", re.IGNORECASE,
)


def script_readiness(script: str, scenes: list[dict]) -> tuple[str, str]:
    """Choose whether submitted text is ready to shoot or benefits from an independent read."""
    normalized = _MARKDOWN_SCENE.sub(r"[场\1] ", script)
    marked = any(_SCENE_MARK.match(line) for line in normalized.splitlines())
    has_dialogue = bool(re.search(r'(?m)^\s*[\w]{1,12}[：:]\s*[「“"]', script))
    if (marked and all(scene["text"].strip() for scene in scenes)) or (not marked and has_dialogue):
        return "direct", "剧本已有可制作的场次或对白，沿用原文"
    return "review", "原文未形成完整场次，安排独立审读"


def plan_episode_outline(script: str, episode_id: str, shot_count: int | None) -> dict[str, Any]:
    normalized = _MARKDOWN_SCENE.sub(r"[场\1] ", script)
    rows = _parse_scenes(normalized, episode_id)
    indices = [row["index"] for row in rows]
    if len(indices) != len(set(indices)) or any(not 1 <= index <= 999 for index in indices):
        raise ValueError("请使用 1–999 内互不重复的场次号")
    if shot_count is not None and 2 * len(rows) > shot_count:
        raise ValueError(f"每场至少两镜，请将镜头数设为 {2 * len(rows)} 或以上，或拆为多个单集")

    per_scene, extra = divmod(shot_count, len(rows)) if shot_count is not None else (0, 0)
    scenes = []
    for index, row in enumerate(rows):
        names = set(_characters_of(row))
        names.update(re.findall(r'(?m)^\s*([\w]{1,12})[：:]\s*[「“"]', row["text"]))
        scenes.append({**row, "characters": sorted(names), "shotCount": per_scene + (index < extra)})
    return {"scenes": scenes, "characters": list(dict.fromkeys(
        name for scene in scenes for name in scene["characters"]
    ))}


def split_episode_scripts(script: Any, count: Any = None) -> list[dict[str, Any]]:
    if not isinstance(script, str) or not 1 <= len(script.strip()) <= MAX_SERIES_SCRIPT:
        raise ValueError(f"请填写 1–{MAX_SERIES_SCRIPT} 字的系列剧本")
    if count is not None and (type(count) is not int or not 2 <= count <= MAX_SERIES_EPISODES):
        raise ValueError(f"分集数量须为 2–{MAX_SERIES_EPISODES} 集")

    lines = script.strip().splitlines(keepends=True)
    headings = [(index, match.group("title").strip()) for index, line in enumerate(lines)
                if (match := _EPISODE_HEADING.fullmatch(line.rstrip("\r\n")))]
    if headings:
        if count is not None and count != len(headings):
            raise ValueError(f"剧本标了 {len(headings)} 个集标题，请调整目标集数或留空")
        boundaries = [index for index, _ in headings] + [len(lines)]
        prefix = "".join(lines[:boundaries[0]])
        scripts = [(title, (prefix if i == 0 else "") + "".join(lines[start + 1:boundaries[i + 1]]))
                   for i, (start, title) in enumerate(headings)]
        if any(not "".join(lines[start + 1:boundaries[i + 1]]).strip() for i, (start, _) in enumerate(headings)):
            raise ValueError("每个集标题后都需要剧本正文")
    else:
        if count is None:
            raise ValueError("请添加「[第1集]」等分集标题，或填写集数按场次切分")
        scene_starts = [i for i, line in enumerate(lines)
                        if _SCENE_MARK.match(_MARKDOWN_SCENE.sub(r"[场\1] ", line))]
        if len(scene_starts) < count:
            raise ValueError(f"识别到 {len(scene_starts)} 个有编号的场次，无法按完整场次拆成 {count} 集")
        base, extra = divmod(len(scene_starts), count)
        boundaries = [0, *(scene_starts[i * base + min(i, extra)] for i in range(1, count)), len(lines)]
        scripts = [("", "".join(lines[start:end])) for start, end in zip(boundaries, boundaries[1:])]

    if not 2 <= len(scripts) <= MAX_SERIES_EPISODES:
        raise ValueError(f"一次可创建 2–{MAX_SERIES_EPISODES} 集")
    episodes = []
    for number, (title, content) in enumerate(scripts, 1):
        content = content.strip()
        if len(content) > MAX_EPISODE_SCRIPT:
            raise ValueError(f"分集结果中第 {number} 集超过 {MAX_EPISODE_SCRIPT} 字")
        try:
            outline = plan_episode_outline(content, f"E{number:02d}", None)
        except ValueError as exc:
            raise ValueError(f"分集结果中第 {number} 集：{exc}") from exc
        episodes.append({"title": title[:80], "script": content, "sceneCount": len(outline["scenes"])})
    return episodes
