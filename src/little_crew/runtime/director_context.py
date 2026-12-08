"""Director prompt budgets and project memory."""

from __future__ import annotations

import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from typing import Any
from uuid import uuid4

from little_crew.agent.workbench_director import SYSTEM_PROMPT, TOOLS
from little_crew.runtime import director_policy
from little_crew.runtime.engine_canvas import digest


# UTF-8 byte estimates keep mixed Chinese/English input bounded across providers.
CONTEXT_BYTES = 65_536
OUTPUT_RESERVE = 3_200
BUDGET = {"live": 35, "dialogue": 25, "policy": 20, "project": 10, "retrievalAndOutput": 10}
MODEL_FIELDS = ("model", "imageService", "videoModel", "voiceModel", "musicModel", "visionModel", "promptModel")
VERSION_FIELDS = ("request", "edits", "seriesKey", "continuityEdits", "previsEdits", "nextEpisodeId")
_RETIRED_BILLING_NOTICE = re.compile(r"全渠道预算|文本单次(?:费用)?上限|预算用来限制云端模型的花费")


def plan_version(context: dict) -> str:
    return digest({field: context.get(field) for field in VERSION_FIELDS})


def json_bytes(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def limit(name: str) -> int:
    return CONTEXT_BYTES * BUDGET[name] // 100


def _fit(rows, allowance: int) -> list:
    kept = []
    size = 2
    for item in rows:
        amount = json_bytes(item) + 1
        if size + amount > allowance:
            continue
        kept.append(item)
        size += amount
    return kept


def recall(query: str, rows: list[dict]) -> list[dict]:
    def terms(text: str) -> set[str]:
        words = set(re.findall(r"[a-z0-9_-]{2,}|[\u3400-\u9fff]{2,}", text.lower()))
        return words | {word[i:i + 2] for word in words if re.search(r"[\u3400-\u9fff]", word)
                        for i in range(len(word) - 1)}
    wanted = terms(query)
    ranked = [(len(wanted & terms(json.dumps(row, ensure_ascii=False))), row) for row in rows]
    return [row for score, row in sorted(ranked, key=lambda item: -item[0]) if score > 0][:12]


def read_memory(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}


NOTE_CATEGORIES = frozenset({"style", "character", "camera", "pacing", "avoid", "general"})
_NOTE_LIMIT = 50


def _write_memory(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent) as temporary:
        staged = Path(temporary) / path.name
        staged.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
        staged.replace(path)


def read_notes(path: Path) -> list[dict]:
    memory = read_memory(path)
    raw = memory.get("notes")
    if not isinstance(raw, list):
        return []
    return [director_policy.redact(item) for item in raw if isinstance(item, dict) and isinstance(item.get("text"), str)]


def save_note(path: Path, *, text: str, category: str = "general", episode: str | None = None,
              note_id: str | None = None) -> dict:
    clean_text = director_policy.redact(str(text or "").strip())
    if not 1 <= len(clean_text) <= 300:
        raise ValueError("导演备忘录内容需在 1–300 字之间。")
    if category not in NOTE_CATEGORIES:
        raise ValueError(f"备忘录分类必须是 {', '.join(sorted(NOTE_CATEGORIES))} 之一。")
    if director_policy.is_redline_override(clean_text):
        raise ValueError("系统红线（审片/合规门禁、交付权限与系统设置）不能写入长期备忘录或被覆盖。")
    memory = read_memory(path)
    notes = [item for item in memory.get("notes", []) if isinstance(item, dict) and isinstance(item.get("text"), str)]
    now = time()
    existing = next(
        (item for item in notes if (note_id and item.get("id") == note_id) or item.get("text") == clean_text),
        None,
    )
    record = {
        "id": (existing["id"] if existing and existing.get("id") else (note_id or uuid4().hex[:12])),
        "category": category,
        "text": clean_text,
        "episode": episode,
        "updatedAt": now,
    }
    remaining = [item for item in notes if item is not existing]
    updated = [record, *remaining][:_NOTE_LIMIT]
    value = {
        "version": memory.get("version", 1),
        "style": memory.get("style", ""),
        "pace": memory.get("pace", ""),
        "modelPreferences": memory.get("modelPreferences", {}),
        "decisions": memory.get("decisions", []),
        "notes": updated,
    }
    _write_memory(path, value)
    return record


def delete_note(path: Path, note_id: str) -> bool:
    target = str(note_id or "").strip()
    if not target:
        raise ValueError("删除备忘录需要提供 noteId。")
    memory = read_memory(path)
    notes = [item for item in memory.get("notes", []) if isinstance(item, dict)]
    kept = [item for item in notes if item.get("id") != target]
    if len(kept) == len(notes):
        return False
    value = {
        "version": memory.get("version", 1),
        "style": memory.get("style", ""),
        "pace": memory.get("pace", ""),
        "modelPreferences": memory.get("modelPreferences", {}),
        "decisions": memory.get("decisions", []),
        "notes": kept,
    }
    _write_memory(path, value)
    return True


def record_decision(path: Path, context: dict, decision: dict, selected_model: str | None = None) -> None:
    memory = read_memory(path)
    request = context["request"]
    history = memory.get("decisions", [])
    if any(row["actionId"] == decision["actionId"] for row in history):
        return
    preferences = memory.get("modelPreferences", {})
    for node_id, edit in context.get("edits", {}).items():
        selected = {key: edit[key] for key in MODEL_FIELDS if isinstance(edit.get(key), str)}
        if selected:
            preferences[node_id.split(":", 1)[0]] = selected
    if selected_model:
        preferences["director"] = selected_model
    value = {
        "version": 1, "style": request.get("style") or memory.get("style", ""),
        "pace": request.get("pace") or memory.get("pace", ""),
        "modelPreferences": preferences,
        "decisions": [decision, *history][:250],
        "notes": [item for item in memory.get("notes", []) if isinstance(item, dict)][:_NOTE_LIMIT],
    }
    _write_memory(path, value)


def assemble(live: dict, project: dict, summary: dict, recent: list[dict], query: str,
             recall_rows: list[dict], *, exchange_bytes: int = 0, ranked: bool = False,
             context_bytes: int = CONTEXT_BYTES) -> dict:
    allowances = {name: context_bytes * share // 100 for name, share in BUDGET.items()}
    base = {key: value for key, value in live.items() if key not in ("plan", "nodes", "runs", "script")}
    base["runs"] = _fit(live.get("runs", []), allowances["live"] // 7)
    base["plan"] = _fit(live.get("plan", []), allowances["live"] * 3 // 8)
    rows = [{"nodeId": key, **value} for key, value in live.get("nodes", {}).items()]
    spare = allowances["live"] - json_bytes(base) - 128
    base["nodes"] = {row["nodeId"]: row for row in _fit(rows, spare)}
    # Reserve the full current user message and every pending action before filling the window.
    dialogue = {"summary": summary, "recent": []}
    available = allowances["dialogue"] - json_bytes(query) - json_bytes(dialogue) - 128
    context_history = []
    for event in recent:
        reply = event.get("reply")
        if event.get("kind") == "error" and isinstance(reply, str) and reply.startswith("当前模式的输入超过单轮上限。"):
            continue
        if event.get("kind") in {"answer", "error", "blocked"} and isinstance(reply, str) and _RETIRED_BILLING_NOTICE.search(reply):
            reply = "".join(part for part in re.split(r"(?<=[。！？\n])", reply) if not _RETIRED_BILLING_NOTICE.search(part)).strip()
            if not reply:
                continue
            event = {**event, "reply": reply}
        context_history.append(event)
    dialogue["recent"] = list(reversed(_fit(reversed(context_history), available)))
    profile = {key: value for key, value in project.items() if key not in ("assets", "modelPreferences")}
    profile["modelPreferences"] = _fit(project.get("modelPreferences", []), allowances["project"] // 3)
    profile["assets"] = _fit(project.get("assets", []), allowances["project"] - json_bytes(profile) - 128)
    retrieval = _fit(recall_rows if ranked else recall(query, recall_rows),
                     allowances["retrievalAndOutput"] - min(OUTPUT_RESERVE, context_bytes // 20) - exchange_bytes - 192)
    return {"L0": {"system": SYSTEM_PROMPT, "tools": TOOLS}, "L1": profile, "L2": base,
            "L3": dialogue, "L4": retrieval}


def model_context(layers: dict) -> dict:
    return {key: value for key, value in layers.items() if key != "L0"}


def fit_model_context(snapshot: dict, fits) -> dict:
    """Reduce optional context and keep the live anchors and pending confirmations."""
    if fits(snapshot):
        return snapshot

    def clip(text: str, length: int) -> str:
        return text[:length].rstrip() + "…" if len(text) > length else text

    layered = "L2" in snapshot
    live = snapshot["L2"] if layered else snapshot
    for rows, length in ((8, 240), (4, 120), (2, 48), (0, 0)):
        state = {**live, "contextCompacted": True}
        for key in ("plan", "runs", "nodes"):
            if key in live:
                value = live[key]
                state[key] = dict(list(value.items())[:rows]) if isinstance(value, dict) else value[:rows]
        for key in ("script", "localReplyFacts", "style"):
            if isinstance(live.get(key), str):
                state[key] = clip(live[key], length) if length else ""
        if "attachments" in live:
            state["attachments"] = [
                {**item, "text": clip(item["text"], length) if length else "", "textTruncated": True}
                if "text" in item and len(item["text"]) > length else item
                for item in live["attachments"]
            ]
        candidate = state
        if layered:
            project = snapshot["L1"]
            dialogue = snapshot["L3"]
            summary = dialogue["summary"]
            candidate = {**snapshot, "L2": state, "L4": snapshot["L4"][:rows],
                         "L1": {**project, "assets": project["assets"][:rows],
                                "modelPreferences": project["modelPreferences"][:rows]},
                         "L3": {**dialogue, "recent": dialogue["recent"][-rows:] if rows else [],
                                "summary": {**summary, "decided": summary["decided"][:rows // 2]}}}
            for key in ("scriptSummary", "style"):
                if isinstance(project.get(key), str):
                    candidate["L1"][key] = clip(project[key], length) if length else ""
        if fits(candidate):
            return candidate
    return candidate

