"""Keep voice cues on the edit clock, including paired shots and mixed silent sources."""
from __future__ import annotations

import wave

from little_crew.agent.shot_flow import lead_seconds


def plan_sound(first, beats, *, native, silent=False):
    lines = [{k: b[k] for k in ("startSec", "endSec", "speaker", "line")} for b in beats if b.get("line")]
    return dict(lines=lines, mode="silent" if silent else "native" if native else "external",
                leadSec=lead_seconds(first, beats) if native and not silent else 0)


def voice_ranges(paths, lines):
    """Offsets in join_wavs output, including its exact inter-line silence."""
    at = 0
    ranges = []
    for path, row in zip(paths, lines):
        with wave.open(str(path), "rb") as source:
            rate, frames = source.getframerate(), source.getnframes()
        ranges.append(dict(speaker=str(row.get("character") or "").lstrip("@").strip(), line=row["text"],
                           start=round(at / rate, 6), end=round((at + frames) / rate, 6)))
        at += frames + round(.2 * rate)
    return ranges


def _aligned_lines(clip):
    """Only move external cues as a set. Abandon retiming if a line would overlap or cross the cut."""
    from little_crew.runtime.motion_timeline import map_time

    plan = clip.get("soundPlan") or {}
    lines = plan.get("lines", [])
    cut = (clip.get("motionAudit") or {}).get("alignedCutSec")
    if plan.get("mode") != "external" or not cut or not clip.get("plannedCutSec"):
        return lines
    result = []
    for line in lines:
        a, b = line["startSec"], line["endSec"]
        start = map_time(clip, a)
        end = round(start + b - a, 3)
        limit = clip["seconds"] if b > clip["plannedCutSec"] else cut
        if (a < clip["plannedCutSec"] < b or end > limit + .001
                or result and start < result[-1]["endSec"]):
            return lines
        result.append(dict(line, startSec=start, endSec=end))
    return result


def edit_clock(clips, kinds, fade):
    from little_crew.runtime.motion_timeline import handoff, previous_observation

    timeline, dialogue = [], []
    offset = 0.
    for i, clip in enumerate(clips):
        start = round(offset, 3)
        end = round(start + float(clip["seconds"]), 3)
        lines = _aligned_lines(clip)
        for line in lines:
            a, b = line["startSec"], line["endSec"]
            dialogue.append(dict(line, startSec=round(start + a, 3), endSec=round(start + b, 3)))
        kind = kinds[i] if i < len(kinds) else "cut"
        if kind in ("fade", "dissolve", "wipe"):
            upcoming = _aligned_lines(clips[i+1])
            if (min(float(clip["seconds"]), float(clips[i+1]["seconds"])) <= fade
                    or any(b["endSec"] > clip["seconds"] - fade for b in lines)
                    or any(b["startSec"] < fade for b in upcoming) or clip.get("cutOnAction")):
                kind = kinds[i] = "cut"
        row = {k: clip.get(k) for k in ("shotId", "shotNumber", "sceneId")}
        row.update({k: clip[k] for k in ("shotIds", "sceneIds", "plannedCutSec") if k in clip})
        row.update(start=start, end=end, transition=kind)
        if i and (prior := previous_observation(clips[i-1], clip)):
            row["previousObservation"] = prior
        if timing := handoff(clip):
            row["motion"] = timing
            if "alignedCutSec" in timing:
                row["cutAtSec"] = round(start + timing["alignedCutSec"], 3)
        if clip.get("cutOnAction"):
            row["cutOnAction"] = True
        timeline.append(row)
        offset = end - (fade if kind in ("fade", "dissolve", "wipe") else 0)
    return timeline, dialogue


def voice_placement(voice, dialogue):
    """Use the whole supplied track for legacy imports. Never guess partial matches."""
    ranges = voice.get("lineRanges", [])
    if not ranges or not dialogue:
        return []
    def key(row):
        return row["speaker"].strip().casefold(), row["line"].strip()
    if list(map(key, ranges)) != list(map(key, dialogue)):
        raise ValueError("独立配音与镜头对白的角色、台词或顺序不同，请核对后再合成，或用剪辑台手动对齐")
    spans = []
    for row, beat in zip(ranges, dialogue):
        start, end = float(row["start"]), float(row["end"])
        if not 0 <= start < end or end - start > beat["endSec"] - beat["startSec"] + .001:
            raise ValueError(f"「{beat['speaker']}」的配音超出分镜时间，请调整语速或用剪辑台对齐")
        spans.append((start, end, beat["startSec"]))
    return spans


def mix_sources(filters, clips, timeline, present, voice, dialogue, fade):
    """Build one stream per audible source. Silence occupies clock time without a fake input."""
    inputs = []
    for i, (clip, row, has_audio) in enumerate(zip(clips, timeline, present)):
        plan = clip.get("soundPlan")
        if not has_audio or (plan and plan["mode"] == "silent"):
            continue
        if voice and (not plan or plan["lines"] or plan["mode"] != "native"):
            continue
        start, duration = row["start"], round(row["end"] - row["start"], 3)
        chain = f"[{i}:a:0]aresample=48000,aformat=channel_layouts=stereo,asetpts=PTS-STARTPTS,apad,atrim=duration={duration}"
        previous = timeline[i-1] if i else None
        lead = float((plan or {}).get("leadSec") or 0)
        if (previous and previous["transition"] == "cut"
                and (previous.get("sceneIds") or [previous["sceneId"]])[-1] == row["sceneId"]
                and row["sceneId"] and .05 <= lead <= min(.4, start, duration / 2)
                and not any(b["startSec"] < start + lead * 2 and b["endSec"] > start - lead for b in dialogue)):
            # Stretch only the first ambient handle. The rest stays sample-aligned to picture.
            handle = round(lead * 2, 3)
            span = round(lead * 3, 3)
            filters.extend([chain + f",asplit[pre{i}][body{i}]",
                            f"[pre{i}]atrim=end={handle},atempo=0.66666667,apad,atrim=end={span},afade=in:d={lead}[head{i}]",
                            f"[body{i}]atrim=start={handle},asetpts=PTS-STARTPTS[rest{i}]"])
            chain = f"[head{i}][rest{i}]concat=n=2:v=0:a=1"
            row["soundLeadSec"] = lead
            start -= lead
        if previous and previous["transition"] in ("fade", "dissolve", "wipe"):
            chain += f",afade=in:d={fade}"
        if row["transition"] in ("fade", "dissolve", "wipe"):
            chain += f",afade=out:st={round(row['end'] - start - fade, 3)}:d={fade}"
        filters.append(chain + f",adelay={round(start * 1000)}:all=1[src{i}]")
        inputs.append(f"[src{i}]")
    return inputs
