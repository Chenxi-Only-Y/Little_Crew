"""请求体模板渲染与响应取值 —— HTTP 型 ``Backend`` 的**契约实现**。

为什么在 `models` 层而不是 `runtime`
-----------------------------------
这两个函数处理的是 ``Backend.body_template`` 与 ``Backend.response_path``
**这两个字段的语义**。而 ``Backend`` 定义在 `models` ——
**契约的实现在契约旁边**。

⚠️ 踩过的坑：它们最初写在 `runtime/channels/http.py`。当时只有 `runtime`
用它，没问题。后来 `agent/llm.py` 也需要（接 LLM 时必须渲染请求体、
按路径取响应），而 `agent`(层 6) **不能** import `runtime`(层 8) ——
守卫立刻报反向依赖。

**正确的反应不是把守卫放宽，而是把东西放到对的地方。**
`runtime/channels/http.py` 现在从这里导入并**再导出**，
所以既有调用方（`render.py`、测试）无需改动。

零第三方依赖
------------
只用标准库 ``json`` 与 ``re``。
"""

from __future__ import annotations

import json
import re
from typing import Any, Mapping

__all__ = ["TemplateError", "render_body_template", "extract_path"]


class TemplateError(ValueError):
    """模板渲染失败。``http.py` 会把它转成该层的 ``ChannelError``。

    为什么在这里定义一个自己的异常而不是复用 ``ChannelError``：
    那会造成 `models` -> `runtime` 的反向依赖 —— 正是本模块要解决的问题。
    """

    def __init__(self, code: str, message: str,
                 detail: Mapping[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = dict(detail or {})


#: 模板占位符。只认 ``{name}`` 形式（不匹配 JSON 的花括号，
#: 因为 JSON 的花括号后面跟的是引号或换行，不是标识符直接接右花括号）。
_PLACEHOLDER_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _string_mask(template: str) -> list[bool]:
    """Return a per-character mask indicating whether each index in `template` is inside a JSON string."""
    mask = [False] * len(template)
    in_str = False
    escaped = False
    for idx, ch in enumerate(template):
        mask[idx] = in_str
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
                mask[idx] = False
        elif ch == '"':
            in_str = True
    return mask


def render_body_template(template: str,
                         values: Mapping[str, Any]) -> dict[str, Any]:
    """把 ``body_template`` 里的占位符按单次扫描替换成实际值，返回可提交的 dict。

    单次扫描原模板（不重扫已填入的用户文本），因此：
      1. 用户文本里的 `{name}` 等字面量不会误报 `F-SUBMIT-TEMPLATE`；
      2. 用户文本里的 `{temperature}` 等不会被后续替换二阶篡改或注入双引号。
    """
    matches = list(_PLACEHOLDER_RE.finditer(template))
    missing = sorted({m.group(1) for m in matches if m.group(1) not in values})
    if missing:
        raise TemplateError(
            "F-SUBMIT-TEMPLATE",
            f"请求体模板里有未替换的占位符 {missing} —— "
            f"模板要求的入参与实际提供的不一致（拼写错误？）",
            detail={"missing": missing,
                    "provided": sorted(values),
                    "rendered": template[:400]},
        )

    in_str_mask = _string_mask(template)
    parts: list[str] = []
    cursor = 0
    for match in matches:
        parts.append(template[cursor:match.start()])
        key = match.group(1)
        val = values[key]
        if isinstance(val, bool):
            lit = "true" if val else "false"
        elif val is None:
            lit = "null"
        elif isinstance(val, (int, float)):
            lit = json.dumps(val)
        elif isinstance(val, (list, tuple, Mapping)):
            lit = json.dumps(list(val) if isinstance(val, tuple) else val,
                             ensure_ascii=False)
        else:
            encoded = json.dumps(str(val), ensure_ascii=False)
            lit = encoded[1:-1] if in_str_mask[match.start()] else encoded
        parts.append(lit)
        cursor = match.end()
    parts.append(template[cursor:])
    rendered = "".join(parts)

    try:
        obj = json.loads(rendered)
    except json.JSONDecodeError as e:
        raise TemplateError(
            "F-SUBMIT-VALID",
            f"请求体模板渲染后不是合法 JSON: {e}",
            detail={"rendered": rendered[:400]},
        ) from e
    if not isinstance(obj, dict):
        raise TemplateError("F-SUBMIT-VALID", "请求体模板渲染后不是 JSON 对象")
    return obj


def extract_path(obj: Any, path: str) -> Any:
    """按点号路径取值。支持 ``data.0.url`` 这类列表下标。

    取不到返回 ``None``（由调用方判定是否致命），不抛异常 ——
    某些接口在失败时返回结构不同，取不到值本身就是要判断的信息。
    """
    if not path:
        return obj
    cur = obj
    for seg in path.split("."):
        if isinstance(cur, Mapping):
            cur = cur.get(seg)
        elif isinstance(cur, (list, tuple)):
            try:
                cur = cur[int(seg)]
            except (ValueError, IndexError):
                return None
        else:
            return None
        if cur is None:
            return None
    return cur
