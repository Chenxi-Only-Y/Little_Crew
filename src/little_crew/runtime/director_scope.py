"""Work-wide resources, season-wide conversation and board-local execution."""
from __future__ import annotations

import json
import re

from little_crew.runtime import director_policy

FIRST = "S01"
SCOPES = {"auto", "work", "season", "episode", "node"}


def validate(context):
    season = context.get("seasonId", FIRST)
    if not isinstance(season, str) or not re.fullmatch(r"S\d{2,8}", season):
        raise ValueError("季编号无效。")
    scope = context.get("directorScope", "auto")
    if not isinstance(scope, str) or scope not in SCOPES:
        raise ValueError("小导操作范围无效。")
    if season != FIRST and not context.get("seriesKey"):
        raise ValueError("请先选择作品。")
    index = context.get("workIndex")
    if index is None:
        return
    if (not isinstance(index, dict) or not context.get("seriesKey") or not isinstance(index.get("title"), str)
            or len(index["title"]) > 250):
        raise ValueError("作品目录无效。")
    for key, limit in (("seasons", 500), ("episodes", 1000)):
        rows = index.get(key)
        if not isinstance(rows, list) or len(rows) > limit:
            raise ValueError("作品目录过大或格式无效。")
        known = set()
        for row in rows:
            if (not isinstance(row, dict) or not isinstance(row.get("id"), str)
                    or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", row["id"]) or row["id"] in known
                    or not isinstance(row.get("title"), str) or len(row["title"]) > 250):
                raise ValueError("作品目录有重复或无效的条目。")
            known.add(row["id"])
            if key == "episodes" and (not isinstance(row.get("code"), str) or len(row["code"]) > 32):
                raise ValueError("分集编号无效。")
            if "planId" in row and (not isinstance(row["planId"], str)
                                    or not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", row["planId"])):
                raise ValueError("分集计划编号无效。")
            if "progress" in row:
                progress = row["progress"]
                if (not isinstance(progress, dict) or set(progress) != {"total", "failed", "ready"}
                        or any(type(v) is not int or v < 0 for v in progress.values())
                        or progress["ready"] + progress["failed"] > progress["total"]):
                    raise ValueError("分集进度摘要无效。")
            if key == "seasons" and (type(row.get("count")) is not int or row["count"] < 0):
                raise ValueError("季的集数无效。")
        if (season if key == "seasons" else context.get("boardId")) not in known:
            raise ValueError("当前画布不属于所选作品和季，请刷新目录。")
    if season != FIRST and any(not e["code"].startswith(season + "-") for e in index["episodes"]):
        raise ValueError("本季目录中包含其他季的集号。")
    require_board(context, context)
    if season != FIRST and context.get("nextEpisodeId") and not str(context["nextEpisodeId"]).startswith(season + "-"):
        raise ValueError("下一集编号与当前季不一致。")


def require_board(owner, target):
    if owner.get("seasonId", FIRST) != target.get("seasonId", FIRST):
        raise ValueError("整季操作不能跨季，请重新选择本季画布。")
    if index := owner.get("workIndex"):
        episode = next((row for row in index["episodes"] if row["id"] == target.get("boardId")), None)
        code = episode and (episode.get("planId") or episode["code"])
        if not code or (code.isascii() and code != target["request"].get("episodeId")):
            raise ValueError("画布不在本季目录中，或集号已变化。")


def season_turns(db, session, context, limit=32):
    """Read prose only. Never project actionable cards, tools or attachments across boards."""
    index = context.get("workIndex")
    if not index or not context.get("seriesKey"):
        return []
    boards = {e["id"]: e["code"] for e in index["episodes"] if e["id"] != context["boardId"]}
    if not boards:
        return []
    records = db.execute("""
        SELECT e.seq, e.kind, e.payload, json_extract(s.context,'$.boardId') AS board
        FROM events e JOIN sessions s ON s.id=e.session
        WHERE s.project=? AND json_extract(s.context,'$.seriesKey')=?
        AND coalesce(json_extract(s.context,'$.seasonId'),'S01')=?
        AND json_extract(s.context,'$.boardId') IN (SELECT value FROM json_each(?))
        AND (e.kind IN ('user','answer') OR
          (e.kind='result' AND json_extract(e.payload,'$.value.kind') IN ('clarification','proposal')))
        ORDER BY e.seq DESC LIMIT ?""", (session["project"], session["project"],
        context.get("seasonId", FIRST), json.dumps(list(boards)), limit))
    turns = []
    for row in records:
        payload = json.loads(row["payload"])
        user = row["kind"] == "user"
        text = payload.get("message") if user else (payload.get("value") or payload).get("reply")
        if isinstance(text, str) and text.strip():
            field = "message" if user else "reply"
            turns.append({"seq": row["seq"], "kind": "user" if user else "answer",
                          "originBoard": row["board"], "originEpisode": boards[row["board"]],
                          field: director_policy.redact(text[:1600]) + ("…" if len(text) > 1600 else "")})
    return list(reversed(turns))


def model_scope(db, session, context):
    index = context.get("workIndex")
    if not index:
        return {}
    season = context.get("seasonId", FIRST)
    scope = context.get("directorScope", "auto")
    current = next(s["title"] for s in index["seasons"] if s["id"] == season)
    result = {"scope": scope, "work": index["title"][:120], "season": current, "seasonId": season,
              "currentBoard": context["boardId"], "episode": session["episode"],
              "seasons": [{"id": s["id"], "title": s["title"][:40], "count": s["count"]}
                          for s in index["seasons"][:24]],
              "episodes": [{"code": e["code"], "title": e["title"][:40], "savedProgress": e.get("progress")}
                           for e in index["episodes"][:60]]}
    if scope in ("season", "auto", "work"):
        result["seasonHistory"] = [{"episode": item["originEpisode"], "kind": item["kind"],
                                    "text": item.get("message", item.get("reply", ""))[:240]}
                                   for item in season_turns(db, session, context, limit=8)]
    return result


def guard(context, proposal):
    scope = context.get("directorScope", "auto")
    change = proposal.change
    op = change["op"]
    if scope == "auto" or op == "model-dialogue":
        return
    if scope == "work" and op != "register-asset":
        raise ValueError("作品范围用于设定、记忆和共享资产。修改画布请切换至本集。")
    if scope == "season" and op != "production" and not (
            op == "plan" and not context["request"].get("script") and not context["request"].get("additions")):
        raise ValueError("整季任务请在整季统筹中选集、预览并确认。单集变更请切换至本集。")
    if scope == "episode" and op in ("production", "register-asset"):
        raise ValueError("这项操作超出当前集，请切换到本季或作品范围。")
    if scope == "node":
        selected = context.get("selected")
        if (not selected or op not in {"edit", "retry", "run", "rework"}
                or change.get("target") != selected
                or (proposal.workflow and (proposal.workflow.get("downstream")
                    or set(proposal.steps) - {selected}))):
            raise ValueError("当前仅操作选中节点。需要修改多个节点或补跑上游时，请切换到本集。")
