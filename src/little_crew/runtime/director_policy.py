"""Server-owned limits for the three director modes."""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class DirectorProfile:
    name: str
    rounds: int
    input_tokens: int
    output_tokens: int
    tools: tuple[str, ...]


_READ = ("read_state", "read_plan")
PROFILES = {
    "chat": DirectorProfile("对话", 2, 8000, 350, _READ),
    "orchestration": DirectorProfile("编排", 3, 22000, 1600,
                                     (*_READ, "read_artifact", "write_prompt", "replan", "dispatch", "rerun")),
    "analysis": DirectorProfile("重分析", 3, 48000, 3000, (*_READ, "read_artifact")),
}
READ_ACTIONS = frozenset({"inspect", "compare", "clarify"})
TOOL_ACTIONS = {
    "replan": frozenset({"plan", "production", "add", "edit", "link", "unlink", "clarify"}),
    "dispatch": frozenset({"run", "pause", "resume", "cancel", "clarify"}),
    "rerun": frozenset({"retry", "rework", "clarify"}),
}
_ANALYSIS = re.compile(r"分析|归纳|评估|推演|构思|权衡|几个(?:方向|方案)|多套.{0,4}方案|叙事角度|给.{0,6}改法")
_TASK = re.compile(r"改稿|编排|编剧|改.{0,8}(?:画风|风格|镜头|场次|提示词|参数)|写.{0,6}提示词|制作|帮我做|派活|重拍|重跑|运行|返工|分集")


def infer_model_mode(message: str) -> str:
    if _ANALYSIS.search(message):
        return "analysis"
    return "orchestration" if _TASK.search(message) else "chat"


_CREDENTIAL_FIELDS = re.compile(r"^(?:api[_-]?key|authorization|(?:access|refresh|auth|bearer)[_-]?token|token|credential|"
                                r"secret(?:[_-]?key)?|password|cookie)$", re.I)
_CREDENTIAL_TEXT = re.compile(
    r"(?i)(\bBearer\s+)[A-Za-z0-9._~+/-]{8,}|\b(?:sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9_]{12,}|"
    r"AIza[A-Za-z0-9_-]{20,}|AKIA[A-Z0-9]{16})|"
    r"((?:[A-Z][A-Z0-9_]*_)?(?:API[_-]?KEY|ACCESS[_-]?TOKEN|AUTHORIZATION|SECRET[_-]?KEY|PASSWORD)"
    r"\s*['\"]?\s*[:=]\s*['\"]?)[^\s'\";,}\]]{4,}|"
    r"(['\"]key['\"]\s*:\s*['\"])[^\s'\"]{8,}"
)


def redact(value, *, credential: str | None = None):
    """Keep supplied credentials out of model messages and context snapshots."""
    if isinstance(value, str):
        text = value.replace(credential, "[已隐藏]") if credential else value
        return _CREDENTIAL_TEXT.sub(lambda match: (match[1] or match[2] or match[3] or "") + "[已隐藏]", text)
    if isinstance(value, dict):
        return {key: "[已隐藏]" if _CREDENTIAL_FIELDS.fullmatch(str(key)) else redact(item, credential=credential)
                for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(item, credential=credential) for item in value]
    return value
