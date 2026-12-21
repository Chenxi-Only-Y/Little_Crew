"""Single-episode showrunner. It produces a plan outline without calling renderers."""

from __future__ import annotations

from little_crew.agent.production_limits import MAX_EPISODE_SCRIPT, MAX_SERIES_SCRIPT

import math
import re
from typing import Any

from little_crew.agent.roles.script_rules import _SCENE_MARK, _characters_of, _parse_scenes

MAX_SERIES_EPISODES = 30
AUTO_SPLIT_CHARS = 8_500
_MARKDOWN_SCENE = re.compile(r"(?m)^[ \t]*#{1,6}[ \t]+(?:第[ \t]*)?(\d+)[ \t]*(?:场)?[.：:]?[ \t]*")
_EPISODE_CODE = r"(?:第[ \t]*[0-9零〇一二两三四五六七八九十百]+[ \t]*集|E\d{1,3})"
_EPISODE_HEADING = re.compile(
    rf"^[ \t]*(?:#{{1,6}}[ \t]+)?(?:\[{_EPISODE_CODE}\]|{_EPISODE_CODE}(?=$|[ \t：:、.．—-]))"
    r"[ \t：:、.．—-]*(?P<title>.*)$", re.IGNORECASE,
)
_CHAPTER_HEADING = re.compile(
    r"^[ \t]*(?:#{1,6}[ \t]+)?(?:第[ \t]*[0-9零〇一二两三四五六七八九十百千]+[ \t]*[章回节卷]|Chapter[ \t]+\d+)"
    r"(?:[ \t：:、.．—-]+(?P<title>.*))?$",
    re.IGNORECASE,
)


def script_readiness(script: str, scenes: list[dict]) -> tuple[str, str]:
    """Choose whether submitted text is ready to shoot or benefits from an independent read."""
    from little_crew.agent.manuscript import long_prose
    if long_prose(script):
        return "direct", "长篇原文按段落保留，逐场分镜。需要压缩时请明确选择改写。"
    normalized = _MARKDOWN_SCENE.sub(r"[场\1] ", script)
    marked = any(_SCENE_MARK.match(line) for line in normalized.splitlines())
    has_dialogue = bool(re.search(r'(?m)^\s*[\w]{1,12}[：:]\s*[「“"]', script))
    if (marked and all(scene["text"].strip() for scene in scenes)) or (not marked and has_dialogue):
        return "direct", "剧本已有可制作的场次或对白，沿用原文"
    return "review", "原文未形成完整场次，安排独立审读"


def plan_episode_outline(script: str, episode_id: str, shot_count: int | None, *, split_prose: bool = True) -> dict[str, Any]:
    normalized = _MARKDOWN_SCENE.sub(r"[场\1] ", script)
    rows = _parse_scenes(normalized, episode_id)
    if split_prose and shot_count is None and not any(_SCENE_MARK.match(line) for line in normalized.splitlines()):
        from little_crew.agent.manuscript import split_opening
        rows = split_opening(rows, episode_id)
    indices = [row["index"] for row in rows]
    if len(indices) != len(set(indices)) or any(not 1 <= index <= 999 for index in indices):
        raise ValueError("请使用 1–999 内互不重复的场次号")
    if shot_count is not None and 2 * len(rows) > shot_count:
        raise ValueError(f"每场至少两镜，请将镜头数设为 {2 * len(rows)} 或以上，或拆为多个单集")

    per_scene, extra = divmod(shot_count, len(rows)) if shot_count is not None else (0, 0)
    scenes = []
    for index, row in enumerate(rows):
        names = list(_characters_of(row))
        scenes.append({**row, "characters": names, "shotCount": per_scene + (index < extra)})
    return {"scenes": scenes, "characters": list(dict.fromkeys(
        name for scene in scenes for name in scene["characters"]
    ))}


def _split_long_block(text: str, max_chars: int = 8000) -> list[str]:
    text = text.strip()
    if len(text) <= max_chars:
        return [text] if text else []
    chunks: list[str] = []
    current: list[str] = []
    cur_len = 0
    for para in re.split(r"\n\s*\n", text):
        para = para.strip()
        if not para:
            continue
        if len(para) > max_chars:
            if current:
                chunks.append("\n\n".join(current))
                current, cur_len = [], 0
            line_buf: list[str] = []
            line_len = 0
            for raw_line in para.splitlines():
                line = raw_line.strip()
                if not line:
                    continue
                if len(line) > max_chars:
                    if line_buf:
                        chunks.append("\n".join(line_buf))
                        line_buf, line_len = [], 0
                    for start in range(0, len(line), max_chars):
                        chunks.append(line[start:start + max_chars])
                elif line_len + len(line) + 1 > max_chars and line_buf:
                    chunks.append("\n".join(line_buf))
                    line_buf, line_len = [line], len(line)
                else:
                    line_buf.append(line)
                    line_len += len(line) + 1
            if line_buf:
                chunks.append("\n".join(line_buf))
        elif cur_len + len(para) + 2 > max_chars and current:
            chunks.append("\n\n".join(current))
            current, cur_len = [para], len(para)
        else:
            current.append(para)
            cur_len += len(para) + 2
    if current:
        chunks.append("\n\n".join(current))
    return chunks


def _pack_sections(sections: list[tuple[str, str]], target_count: int) -> list[tuple[str, str]]:
    """Split sections evenly into target_count chunks without breaking atomic paragraphs."""
    units: list[tuple[str, str]] = []
    unit_limit = max(2000, min(MAX_EPISODE_SCRIPT - 200, max(len(body) for _, body in sections) // 2 if len(sections) < target_count else 6000))
    for title, body in sections:
        parts = _split_long_block(body, max_chars=unit_limit)
        for idx, part in enumerate(parts):
            units.append((title if idx == 0 else "", part))
    if len(units) < target_count:
        # Subdivide the longest units until we have at least target_count pieces.
        while len(units) < target_count:
            longest_idx = max(range(len(units)), key=lambda i: len(units[i][1]))
            t, body = units[longest_idx]
            if len(body) < 4:
                break
            mid = len(body) // 2
            split_at = body.rfind("\n", 0, mid + 80)
            if split_at <= 0:
                split_at = max((body.rfind(sep, 0, mid + 80) + 1 for sep in ("。", "！", "？", ".", "!", "?")), default=0)
            if split_at <= 0 or split_at >= len(body) - 1:
                split_at = mid
            left, right = body[:split_at].strip(), body[split_at:].strip()
            if not left or not right:
                break
            units[longest_idx:longest_idx + 1] = [(t, left), ("", right)]
    if len(units) < target_count:
        raise ValueError("文本过短，无法拆分为指定集数。")

    total = sum(len(body) for _, body in units)
    grouped: list[tuple[str, str]] = []
    cursor = 0
    for slot in range(target_count):
        remaining_slots = target_count - slot
        remaining_units = len(units) - cursor
        if remaining_slots == 1:
            batch = units[cursor:]
        else:
            remaining_chars = sum(len(body) for _, body in units[cursor:])
            target_chars = remaining_chars / remaining_slots
            batch = []
            batch_len = 0
            while cursor < len(units) and (len(units) - cursor) >= remaining_slots:
                title, body = units[cursor]
                would_exceed_cap = batch and batch_len + len(body) + 2 > MAX_EPISODE_SCRIPT
                if would_exceed_cap:
                    break
                if batch and batch_len >= target_chars * 0.85 and (len(units) - cursor) > remaining_slots - 1:
                    if abs((batch_len + len(body)) - target_chars) >= abs(batch_len - target_chars):
                        break
                batch.append((title, body))
                batch_len += len(body) + (2 if batch_len else 0)
                cursor += 1
                if (len(units) - cursor) <= remaining_slots - 1:
                    break
        title = next((t for t, _ in batch if t), "")
        grouped.append((title, "\n\n".join(body for _, body in batch)))
    if len(grouped) < 2 and total > MAX_EPISODE_SCRIPT:
        raise ValueError("无法将超长文本拆分为多集。")
    return grouped


def split_episode_scripts(script: Any, count: Any = None) -> list[dict[str, Any]]:
    if not isinstance(script, str) or not 1 <= len(script.strip()) <= MAX_SERIES_SCRIPT:
        raise ValueError(f"请填写 1–{MAX_SERIES_SCRIPT} 字的系列剧本")
    if count is not None and (type(count) is not int or not 2 <= count <= MAX_SERIES_EPISODES):
        raise ValueError(f"分集数量须为 2–{MAX_SERIES_EPISODES} 集")

    trimmed = script.strip()
    lines = trimmed.splitlines(keepends=True)
    headings = [(index, match.group("title").strip()) for index, line in enumerate(lines)
                if (match := _EPISODE_HEADING.fullmatch(line.rstrip("\r\n")))]
    scene_starts = [i for i, line in enumerate(lines)
                    if _SCENE_MARK.match(_MARKDOWN_SCENE.sub(r"[场\1] ", line))]
    chapters = [(index, (match.group("title") or line.strip()).strip()) for index, line in enumerate(lines)
                if (match := _CHAPTER_HEADING.fullmatch(line.rstrip("\r\n")))]

    if headings:
        if count is not None and count != len(headings):
            raise ValueError(f"剧本标了 {len(headings)} 个集标题，请调整目标集数或留空")
        boundaries = [index for index, _ in headings] + [len(lines)]
        prefix = "".join(lines[:boundaries[0]])
        scripts = [(title, (prefix if i == 0 else "") + "".join(lines[start + 1:boundaries[i + 1]]))
                   for i, (start, title) in enumerate(headings)]
        if any(not "".join(lines[start + 1:boundaries[i + 1]]).strip() for i, (start, _) in enumerate(headings)):
            raise ValueError("每个集标题后都需要剧本正文")
    elif count is not None and scene_starts:
        if len(scene_starts) < count:
            raise ValueError(f"识别到 {len(scene_starts)} 个有编号的场次，无法按完整场次拆成 {count} 集")
        base, extra = divmod(len(scene_starts), count)
        boundaries = [0, *(scene_starts[i * base + min(i, extra)] for i in range(1, count)), len(lines)]
        scripts = [("", "".join(lines[start:end])) for start, end in zip(boundaries, boundaries[1:])]
    elif len(chapters) >= 2:
        boundaries = [index for index, _ in chapters] + [len(lines)]
        prefix = "".join(lines[:boundaries[0]])
        sections = [
            (title, ((prefix if i == 0 else "") + "".join(lines[start + 1:boundaries[i + 1]])).strip())
            for i, (start, title) in enumerate(chapters)
        ]
        sections = [(title, body) for title, body in sections if body]
        if len(sections) < 2:
            raise ValueError("章节后缺少正文，无法拆分为多集")
        if count is None and 2 <= len(sections) <= MAX_SERIES_EPISODES and all(
            len(body) <= MAX_EPISODE_SCRIPT for _, body in sections
        ):
            scripts = sections
        else:
            target = count if count is not None else max(
                2, min(MAX_SERIES_EPISODES, math.ceil(len(trimmed) / 8500)),
            )
            scripts = _pack_sections(sections, target)
    elif count is not None or len(trimmed) > AUTO_SPLIT_CHARS:
        target = count if count is not None else max(
            2, min(MAX_SERIES_EPISODES, math.ceil(len(trimmed) / 8000)),
        )
        scripts = _pack_sections([("", trimmed)], target)
    else:
        raise ValueError("请添加「[第1集]」等分集标题，或填写集数按场次/段落切分")

    if not 2 <= len(scripts) <= MAX_SERIES_EPISODES:
        raise ValueError(f"一次可创建 2–{MAX_SERIES_EPISODES} 集")
    episodes = []
    for number, (title, content) in enumerate(scripts, 1):
        content = content.strip()
        if len(content) > MAX_EPISODE_SCRIPT:
            raise ValueError(f"分集结果中第 {number} 集超过 {MAX_EPISODE_SCRIPT} 字，请增加集数")
        try:
            outline = plan_episode_outline(content, f"E{number:02d}", None)
        except ValueError as exc:
            raise ValueError(f"分集结果中第 {number} 集：{exc}") from exc
        episodes.append({"title": title[:80], "script": content, "sceneCount": len(outline["scenes"])})
    return episodes
