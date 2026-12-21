"""Session scope, limits and lifecycle exceptions."""
from __future__ import annotations

import re
from little_crew.runtime import director_policy


_ID = re.compile(r"[A-Za-z0-9_-]{1,100}")
_PENDING_LIMIT = 32


def selected_director_mode(requested: str, message: str, prior: str | None) -> str:
    """自动模式选档（2026-12-06）：短跟进沿用上一轮的「编排」。

    ``白模呢`` / ``可以`` / ``继续`` 这类消息本身不含任务关键词，旧逻辑会判成
    「对话」——对话模式只有只读工具，小导就无法加节点或运行，只能反复问。
    用户显式选了模式时仍严格按用户的选择。
    """
    if requested != "auto":
        return requested
    inferred = director_policy.infer_model_mode(message)
    if inferred == "chat" and prior == "orchestration":
        return "orchestration"
    return inferred


class SessionConflict(ValueError):
    pass


class SessionMissing(ValueError):
    pass


class _Stopped(ValueError):
    pass
