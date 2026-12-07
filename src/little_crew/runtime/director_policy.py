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
    "chat": DirectorProfile("对话", 2, 9000, 350, _READ),
    "orchestration": DirectorProfile("编排", 3, 32000, 4096,
                                     (*_READ, "read_artifact", "write_prompt", "replan", "dispatch", "rerun")),
    "analysis": DirectorProfile("重分析", 3, 48000, 4096, (*_READ, "read_artifact")),
}
READ_ACTIONS = frozenset({"inspect", "compare", "clarify"})
TOOL_ACTIONS = {
    "replan": frozenset({"plan", "production", "add", "remove", "edit", "link", "unlink", "previs", "clarify"}),
    "dispatch": frozenset({"run", "pause", "resume", "cancel", "clarify"}),
    "rerun": frozenset({"retry", "rework", "clarify"}),
}
_ANALYSIS = re.compile(r"分析|归纳|评估|推演|构思|权衡|几个(?:方向|方案)|多套.{0,4}方案|叙事角度|给.{0,6}改法")
_TASK = re.compile(r"改稿|编排|编剧|改.{0,8}(?:画风|风格|镜头|场次|提示词|参数)|写.{0,6}提示词|制作|帮我做|派活|重拍|重跑|运行|返工|分集|白模|预演|分镜|镜头表|场景图|角色设定|成片|出图|跑.{0,4}节点|加.{0,4}节点|删.{0,4}节点|连.{0,2}线")
#: 用户对上一轮方案的短确认。这类消息必须留在「编排」模式——否则会被判成
#: 「对话」（没有写/派发工具），小导只能反复问“要不要提交”，永远出不了确认卡。
_CONTINUE = re.compile(
    r"^(?:可以|可以呀|可以啊|好|好的|好吧|好呀|行|嗯|嗯嗯|是|是的|对|对的|做|做吧|继续|开始|开工|走起|来吧|干|干吧|"
    r"提交|提交吧|派吧|确认|批准|没问题|都可以|你决定|听你的|按这个(?:来|办)?|按你说的(?:做|来)?|就这么办|"
    r"就这个|就按这个)[啊呀吧了呢啦。！!，,、\s]*$")


def infer_model_mode(message: str) -> str:
    text = message.strip()
    if len(text) <= 24 and _CONTINUE.match(text):
        return "orchestration"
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
