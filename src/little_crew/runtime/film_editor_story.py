"""Map narrative intent to measurable shot holds and edit constraints."""
from __future__ import annotations

LABELS = {"establish": "交代环境", "dialogue": "对白", "reaction": "情绪反应",
          "action": "动作推进", "resolve": "收束", "neutral": "过渡"}
PROMPT = (
    "为 cuts 中每项增加 role 字段。结合剧本和实际画面判断本镜叙事作用。"
    "role 只能是 establish（环境）、dialogue（对白）、reaction（反应）、action（动作）、"
    "resolve（收束）或 neutral（过渡）。反应镜头留足表情变化，收束镜头留余韵，"
    "动作镜头可收紧入点和出点。reason 写出画面依据，不推断未出现的情节。"
)


def role(state, clip, index, total, protected):
    mode = state["opts"].get("story", "off")
    if mode == "off":
        return None
    start, stop = clip["at"], clip["at"] + clip["end"] - clip["start"]
    speaking = any(a < stop and b > start for a, b in protected)
    if speaking:
        return "dialogue"
    cid = clip["id"]
    if cid in state["roles"]:
        return state["roles"][cid]
    if mode == "hold":
        return "reaction"
    if mode == "drive":
        return "action"
    # Without a model, infer timing from the ordered sequence, not a guessed plot.
    motion = state["motion"][cid]
    if motion >= 7:
        return "action"
    if index == total - 1:
        return "resolve"
    if index == 0:
        return "establish"
    return "reaction" if motion < 2 else "neutral"


def adjust(state, clip, role, decision, protected):
    head, tail, why = decision
    span = clip["end"] - clip["start"]
    if role is None:
        return decision
    black, fast = state.get("bounds", {}).get(clip["id"], ((0, 0), (0, 0)))
    mode = state["opts"]["story"]
    if role == "dialogue":
        start, end = clip["at"], clip["at"] + span
        # Leave a breath after the last line, longer in a contemplative scene.
        last = max((b for a, b in protected if a < end and b > start), default=None)
        hold = {"hold": .7, "drive": .18, "auto": .4}[mode]
        if last is not None:
            tail = min(tail, max(black[1], end - last - hold))
            why += f" · 句尾预留至多 {hold:g} 秒"
        else:
            tail = max(black[1], tail - hold)
            why += " · 保留对白停顿"
    elif mode == "hold" or (mode == "auto" and role in {"reaction", "resolve", "establish"}):
        # Preserve expressions and the last beat. Never restore detected black.
        head, tail = max(black[0], head - .18), max(black[1], tail - .55)
        why += " · 保留表情或环境停顿"
    elif (mode == "drive" or role == "action") and state["pace"] != "preserve" and not state["roles"]:
        if fast != (head, tail):
            head, tail = fast
            why = "按动作节奏收紧静止段"
    if head + tail > span * .35 or max(head, tail) > 2:
        return decision
    return round(head, 6), round(tail, 6), why


def beat_window(role, mode):
    if role is None:
        return .16
    if role == "dialogue" or mode == "hold":
        return 0
    if role == "action" or mode == "drive":
        return .22
    return .12 if role == "neutral" else 0
