"""LLM 调用层 —— 把 ``models`` 注册表与 HTTP 通道接起来。

这一层此前**不存在**，而它的缺失正是"18 个职位真实 LLM 实现 = 0"的根因
--------------------------------------------------------------------
`models/registry.py` 里 6 个模型条目都声明了 ``api_key_env``（如
``DEEPSEEK_API_KEY``），而**全项目没有任何地方读它**：

    registry.py:116    api_key_env="DEEPSEEK_API_KEY",     ← 声明
    （无任何使用点）                                        ← 从没被读取

`runtime/channels/http.py` 能发请求、能渲染模板、能取响应路径 ——
但**没人告诉它用哪个模型、密钥在哪、提示词从哪来**。
于是"接真模型"这件事在架构上一直是断的：**协议齐备，只缺中间那一段**。

本模块就是那一段。

设计要点
--------
**零第三方依赖**：标准库 ``urllib``，与 ``HttpChannel`` 同源。

**只重试传输层失败，不重试语义失败**
重试"提示词有问题"没有意义 —— 重试一万次也是同一份账单。
但重试**网络抖动**是必须的，否则一次抖动就会让一整轮判定作废
（实测：C 组 5 次里 2 次整轮作废、分数 0.0，根因就是调用失败）。

区分靠 `LLMError.retryable`：它只对 **429 / 5xx / 网络异常**为真，
对 **4xx 请求错误**为假。`_post_with_retry` 只对前者退避重试。

**失败必须可分辨**：`LLMError` 带 ``retryable`` 与 ``kind``，
让上层能区分"网络抖了一下"（可重试）与"提示词/额度问题"（重试无意义）。
**重试次数进 `call_log`** —— 那是可靠性指标，藏起来就等于宣称"我们从不失败"。

**结构化输出要宽容但可核**：模型会在 JSON 外面套 ```json 围栏、
加解释性前言。`extract_json` 容忍这些，但**取不到就报错**，
不返回空 dict 装作成功 —— 那会让上层把"没产出"当成"产出了空的"。
"""

from __future__ import annotations

from little_crew import net as _net
from little_crew.agent import cancellation

import json
import os
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
import re
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Mapping

from little_crew.models.concurrency import backend_slot

__all__ = ["LLMError", "LLMReply", "LlmClient", "extract_json",
           "resolve_api_key", "model_spec_for", "DEFAULT_MODEL_ID",
           "QWEN_TOP_P", "QWEN_TOP_P_THINKING"]


#: 本机默认使用的模型条目（`models/registry.py` 的 model_id）。
#:
#: 选它而不是另建一条：注册表已经声明了它的端点、路径、模板、响应路径、
#: 上下文长度与结构化输出评分 —— **重复声明会产生第二份真相**，
#: 而两份真相迟早会不一致。
DEFAULT_MODEL_ID = "deepseek-flash"

#: **Qwen3 论文评测设置**（用户提供，2026-11-16）：
#: 思考 0.6 / top-p 0.95；非思考 0.7 / 0.8。
#: 我们没有"思考模式"开关 → 默认按**非思考**走：top_p = 0.8。
#: 温度由各职位显式给出（见 `docs/01 §9.11`）；这里只管 top_p。
QWEN_TOP_P = 0.8
QWEN_TOP_P_THINKING = 0.95



class LLMError(RuntimeError):
    """LLM 调用失败。**带可分辨的原因**，不是一句"失败了"。"""

    def __init__(self, kind: str, message: str, *,
                 retryable: bool = False,
                 detail: Mapping[str, Any] | None = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.retryable = retryable
        self.detail = dict(detail or {})

    def __str__(self) -> str:                                  # pragma: no cover
        return f"[{self.kind}] {super().__str__()}"


@dataclass
class LLMReply:
    """一次成功调用的结果。"""

    text: str
    model: str = ""
    #: 服务端实际服务的模型。
    #:
    #: ⚠️ 与 `model` **可能不同** —— 厂商会用别名路由
    #: （实测：请求 `deepseek-chat`，实际是 `deepseek-flash`）。
    #: 记下来是因为**跨模型族盲读需要知道真实族属**：
    #: 若审核方与生成方请求了不同名字却被路由到同一个模型，
    #: "不同族"就是假的，判定应当作废。
    served_model: str = ""
    usage: Mapping[str, Any] = field(default_factory=dict)
    elapsed_s: float = 0.0
    raw: Mapping[str, Any] = field(default_factory=dict)


# ==========================================================================
# 用量账本（2026-11-13，B2 成本测算）
# ==========================================================================
#
# 为什么要有它：成本表不能靠"估"。厂商返回的 `usage` 里就有 token 用量，
# 但此前只在 `LLMReply.usage` 上停了一下就丢了 —— 于是"这一集花了多少钱"
# 只能拍脑袋。正式运行按任务累计，独立调用仍可用于工具测量。
_USAGE_LOG: list[dict] = []

_RUN_USAGE: ContextVar[list[dict] | None] = ContextVar("little_crew_run_usage", default=None)


@contextmanager
def collect_episode_usage():
    """为本集建立用量账本，退出时恢复调用者上下文。"""
    token = _RUN_USAGE.set([])
    try:
        yield
    finally:
        _RUN_USAGE.reset(token)


@contextmanager
def collect_node_usage():
    """Keep parallel canvas calls separate; retain an enclosing episode ledger."""
    parent = _RUN_USAGE.get()
    rows = []
    token = _RUN_USAGE.set(rows)
    try:
        yield rows
    finally:
        _RUN_USAGE.reset(token)
        if parent is not None:
            parent.extend(rows)


def map_with_usage(executor, function, items):
    """让每个工作线程继承当前任务的用量账本。"""
    futures = [executor.submit(copy_context().run, function, item) for item in items]
    return [future.result() for future in futures]


def note_usage(model: str, usage: Mapping[str, Any], kind: str = "llm") -> None:
    """记一次调用的 token 用量（**只记数字，不记 prompt 明文**）。"""
    if not isinstance(usage, Mapping):
        return
    try:
        row = {
            "model": str(model or ""),
            "kind": str(kind or "llm"),
            "input": int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0),
            "output": int(usage.get("completion_tokens") or usage.get("output_tokens") or 0),
            "cached": int(usage.get("prompt_cache_hit_tokens")
                          or usage.get("cached_tokens") or 0),
        }
        amount = usage.get("cost_cny", usage.get("costCny"))
        if amount is None and usage.get("currency") in ("CNY", "RMB"):
            amount = usage.get("cost")
        if type(amount) in (int, float) and 0 <= amount < float("inf"):
            row["costCny"] = amount
        scope = _RUN_USAGE.get()
        if scope is not None:
            scope.append(row)
        else:
            _USAGE_LOG.append(row)
    except Exception:                                         # noqa: BLE001
        pass


def usage_totals() -> dict:
    """按模型汇总当前任务的用量。任务外保留独立的手工测量账本。"""
    from collections import Counter

    scope = _RUN_USAGE.get()
    rows = list(scope if scope is not None else _USAGE_LOG)
    per: dict[str, dict] = {}
    for row in rows:
        k = row["model"] or "?"
        d = per.setdefault(k, {"calls": 0, "input": 0, "output": 0,
                               "cached": 0, "kinds": Counter()})
        d["calls"] += 1
        d["input"] += row["input"]
        d["output"] += row["output"]
        d["cached"] += row["cached"]
        d["kinds"][row["kind"]] += 1
    return {"kind": "token.usage", "models": per,
            "totalCalls": len(rows),
            "totalInput": sum(r["input"] for r in rows),
            "totalOutput": sum(r["output"] for r in rows)}


def reset_usage() -> None:
    _USAGE_LOG.clear()


# ==========================================================================
# 模型与密钥
# ==========================================================================

def _provider_of(backend: Any) -> str:
    """从 backend 推 provider 名：优先显式字段，否则从 endpoint 取域名。"""
    for attr in ("provider", "provider_id", "name", "vendor"):
        v = getattr(backend, attr, "")
        if v:
            return str(v)
    url = str(getattr(backend, "endpoint", "") or "")
    try:
        from urllib.parse import urlparse

        host = urlparse(url).netloc
        return host.split(":")[0] if host else ""
    except Exception:                                       # noqa: BLE001
        return ""


def model_spec_for(model_id: str = DEFAULT_MODEL_ID) -> Any:
    """从注册表取模型条目。取不到时抛 `LLMError`（**不静默退回默认**）。"""
    from little_crew.models.registry import build_default_registry

    reg = build_default_registry()
    spec = reg.get(model_id)
    if spec is None:
        raise LLMError(
            "model-not-found",
            f"注册表里没有模型 {model_id!r}（可选："
            f"{', '.join(sorted(m.model_id for m in reg.all()))}）",
        )
    return spec


def resolve_api_key(spec: Any) -> str:
    """按模型条目声明的 ``api_key_env`` 取密钥。

    顺序：**进程环境变量 > 项目外秘密文件 > `config/.env`**
    （与 `config.env_value` 一致 —— 复用同一套优先级，
    避免"这里读得到、那里读不到"这种分裂）。
    """
    from little_crew.config import env_value

    if not spec.backends:
        return ""
    env_name = str(getattr(spec.backends[0], "api_key_env", "") or "")
    if not env_name:
        return ""
    return env_value(env_name)


# ==========================================================================
# 结构化输出提取
# ==========================================================================

#: ```json ... ``` 围栏
_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.S)


def extract_json(text: str, *, what: str = "输出") -> dict[str, Any]:
    """从模型回复里取出 JSON 对象。

    容忍三种常见包装：```json 围栏、解释性前言、尾随说明。
    ⚠️ **取不到就抛 `LLMError`** —— 绝不返回空 dict 装作成功。
    把"模型没按格式产出"当成"产出了一个空对象"，
    是这类集成里最会骗人的失败模式。
    """
    s = (text or "").strip()
    if not s:
        raise LLMError("empty-output", f"模型{what}为空")

    # ① 直接就是 JSON
    try:
        obj = json.loads(s)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass

    # ② 代码围栏
    for m in _FENCE.finditer(s):
        try:
            obj = json.loads(m.group(1).strip())
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            continue

    # ③ 第一个 { 到最后一个 } —— 处理"前言 + JSON + 后记"
    i, j = s.find("{"), s.rfind("}")
    if 0 <= i < j:
        candidate = s[i:j + 1]
        try:
            obj = json.loads(candidate)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass
        # ④ 轻量修复：去掉闭合括号前多余的尾部逗号后再解析一次
        repaired = re.sub(r",\s*([}\]])", r"\1", candidate)
        if repaired != candidate:
            try:
                obj = json.loads(repaired)
                if isinstance(obj, dict):
                    return obj
            except json.JSONDecodeError:
                pass

    # ⑤ 检查是否为输出截断导致的未闭合 JSON（从首个 { 起括号或字符串未闭合）
    if i >= 0:
        depth = 0
        in_str = False
        escaped = False
        for ch in s[i:]:
            if in_str:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == '"':
                    in_str = False
            elif ch == '"':
                in_str = True
            elif ch in "{[":
                depth += 1
            elif ch in "}]":
                depth -= 1
                if depth == 0:
                    break
        if in_str or depth > 0:
            raise LLMError(
                "output-limit",
                f"模型{what}达到输出上限或输出被截断，JSON 未闭合（前 200 字：{s[:200]!r}）",
                detail={"head": s[:400]},
            )

    raise LLMError(
        "bad-json",
        f"模型{what}里找不到合法 JSON 对象（前 200 字：{s[:200]!r}）",
        detail={"head": s[:400]},
    )


# ==========================================================================
# 客户端
# ==========================================================================

#: 输出上限。**不设就吃服务商默认值**，而默认值会截断长输出
#: （实测：分镜一次写 6~8 场时输出被截断 -> JSON 不闭合 / 后几场 0 镜）。
MAX_OUTPUT_TOKENS = 8192


def role_output(client: Any, tokens: int) -> dict[str, int]:
    """Pass per-call defaults without mutating a shared client or requiring custom clients to support them."""
    return {"output_tokens": tokens} if isinstance(client, LlmClient) else {}


class LlmClient:
    """按注册表条目调用 LLM。**同步、无重试、零依赖**。

    用法::

        c = LlmClient()
        reply = c.chat("用一句话介绍自己", system="你是编剧")
        data  = c.chat_json("产出分镜，JSON 格式…")

    `call_log` 记录每次调用（模型、耗时、token）—— 供证据链与成本核算用。
    """

    def __init__(self, model_id: str = DEFAULT_MODEL_ID, *,
                 api_key: str | None = None, timeout_s: int = 120,
                 temperature: float = 0.7,
                 top_p: float | None = None,
                 max_retries: int = 2, backoff_s: float = 0.8) -> None:
        self.spec = model_spec_for(model_id)
        self.model_id = model_id
        self.timeout_s = timeout_s
        self.temperature = temperature
        self.model_parameters: dict[str, Any] = {}
        #: top_p（None = 用模型族默认；Qwen3 非思考 0.8，其它厂商不传）
        self.top_p = top_p
        #: **仅对 `retryable=True` 的失败**重试这么多次（0 = 不重试）。
        #:
        #: ## 为什么必须重试（2026-10-17 实测）
        #:
        #: 条件对比实验里，C 组（都市悬疑）**5 次中有 2 次整轮判定作废**、
        #: 分数 0.0。查下去不是"剧本写得差"，而是**评审调用失败** ——
        #: 而 `review_artifact` 遇到任一审核者失败就中止整轮：
        #:
        #:     if not out.ok:
        #:         return (), f"审核者 {rid} 执行失败：{out.error}"
        #:
        #: **一次网络抖动 = 一整轮判定作废 = 浪费掉这一轮的全部 token。**
        #:
        #: ## 这与"本层不重试"的设计说明不冲突
        #:
        #: 那句话的原意是：**重试"语义"失败没有意义**（提示词有问题，
        #: 重试一万次也一样）。而 `retryable` 字段恰好编码的就是这个区分 ——
        #: 它只对 **429 / 5xx / 网络异常**为真，对 **4xx 请求错误**为假。
        #:
        #: 所以现在：**传输层失败重试，语义失败不重试。**
        #: 那正是当初想做而没做的那一刀。
        self.max_retries = max(0, int(max_retries))
        self.backoff_s = max(0.0, float(backoff_s))
        #: 显式传入优先（测试注入用）；否则按 `api_key_env` 解析
        self.api_key = (api_key if api_key is not None
                        else resolve_api_key(self.spec))
        self._lock = threading.Lock()
        self.call_log: list[dict[str, Any]] = []
        self.calls = 0
        #: 累计重试次数（进证据链用：能看出"这次跑得不顺"）
        self.retries = 0

    # ---- 能力自述 ------------------------------------------------------

    @property
    def configured(self) -> bool:
        """密钥是否就位。**让调用方能区分"没配"与"配错了"。**"""
        return bool(self.api_key)

    def describe(self) -> dict[str, Any]:
        key = self.api_key
        return {
            "modelId": self.model_id,
            "displayName": self.spec.display_name,
            "endpoint": (self.spec.backends[0].endpoint
                         if self.spec.backends else ""),
            "apiKeyEnv": (self.spec.backends[0].api_key_env
                          if self.spec.backends else ""),
            "configured": self.configured,
            "apiKeyMasked": (f"{key[:6]}…{key[-4:]}（{len(key)} 字符）"
                             if key else "（未配置）"),
        }

    # ---- 调用 ----------------------------------------------------------

    def require_license(self, *, vision: bool = False) -> None:
        from little_crew.models.routing import ModelRouteError, route_execution
        from little_crew.models.spec import BackendKind, TaskKind

        if (not self.spec.backends or self.spec.backends[0].kind is not BackendKind.HTTP
                or self.spec.task.domain not in {"text", "vlm"}):
            raise LLMError("no-backend", f"{self.model_id} 没有可用的对话通道")
        try:
            must = {"supports_reference_image": True} if vision and self.spec.task != TaskKind.VLM_JUDGE else {}
            route_execution(self.spec, self.spec.backends[0], self.spec.task, must=must)
        except ModelRouteError as exc:
            kind = "license-denied" if exc.stage == "license" else "model-route"
            raise LLMError(kind, str(exc)) from exc

    def chat(self, prompt: str, *, system: str = "",
             temperature: float | None = None,
             top_p: float | None = None,
             timeout_s: int | None = None,
             json_mode: bool = False,
             reasoning_effort: str | None = None,
             output_tokens: int | None = None) -> LLMReply:
        """发一次 chat completion。

        `json_mode=True` 时启用厂商的严格 JSON 模式（若该模型声明了
        `body_template_json`）。**默认关闭** —— 因为某些厂商在开启它时
        强制要求提示词里出现 "json" 字样，纯文本调用会直接 400。

        ⚠️ **失败抛 `LLMError`，不返回空串。** 调用方必须显式处理 ——
        否则"模型没答"会静默变成"模型答了空"。
        """
        if not self.configured:
            envn = (self.spec.backends[0].api_key_env
                    if self.spec.backends else "?")
            raise LLMError(
                "no-api-key",
                f"模型 {self.model_id!r} 需要密钥 {envn}，但三处都取不到"
                f"（进程环境 / 项目外秘密文件 / config/.env）",
            )

        self.require_license()
        backend = self.spec.backends[0]
        # 复用模板渲染 —— 它已处理引号感知、转义、容器序列化，
        # 以及**未替换占位符必须报错**（那个检查救过一次静默失败）。
        #
        # 从 `models.template` 导入而非 `runtime.channels.http`：
        # 后者只是**再导出**，而 `agent`(层 6) 不能 import `runtime`(层 8)。
        from little_crew.models.template import render_body_template

        messages: list[dict[str, str]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})

        # top_p：显式参数 > 实例值 > Qwen 族默认（非思考 0.8）；其它厂商 no-op
        resolved_top_p = self.top_p if top_p is None else top_p
        if resolved_top_p is None and "qwen" in self.model_id.lower():
            resolved_top_p = QWEN_TOP_P
        values = {
            "messages": messages,
            "prompt": prompt,
            "temperature": (
                temperature if temperature is not None
                else self.model_parameters.get("temperature", self.temperature)
            ),
            "top_p": (1.0 if resolved_top_p is None else resolved_top_p),
            # 输出上限：不设就吃服务商默认值，而默认值会截断长输出
            # （实测：分镜一次写 6~8 场时 JSON 不闭合 / 后几场 0 镜）
            "max_tokens": self.model_parameters.get("maxTokens", output_tokens or MAX_OUTPUT_TOKENS),
            "model_name": self.model_id,
        }

        template = ""
        if json_mode:
            template = str(getattr(backend, "body_template_json", "") or "")
        if not template:
            template = backend.body_template
        if json_mode and not getattr(backend, "body_template_json", ""):
            # 如实说明：不静默降级 —— 调用方以为拿到严格 JSON，
            # 实际只是"提示词里求了 JSON"，两者的可靠性差一个量级。
            raise LLMError(
                "json-mode-unsupported",
                f"模型 {self.model_id!r} 未声明 body_template_json，"
                f"无法启用严格 JSON 模式（不要静默降级）",
            )

        try:
            body = render_body_template(template, values)
        except Exception as e:                                  # noqa: BLE001
            raise LLMError("template", f"请求体模板渲染失败: {e}") from e

        self._apply_model_parameters(body, backend.path, reasoning_effort=reasoning_effort,
                                     output_tokens=output_tokens)
        url = backend.endpoint.rstrip("/") + backend.path
        from little_crew.agent.native_text import STRUCTURED
        if cancellation.current() is not None and getattr(backend, "wire_protocol", "") not in STRUCTURED:
            # P1（2026-12-06）：有取消上下文时改走流式请求 —— 每收到一个
            # chunk 检查一次，取消后立即断开，而不是等整段生成完。
            try:
                reply = self._stream_chat(url, body, timeout_s or self.timeout_s)
            except LLMError as exc:
                status = (exc.detail or {}).get("status") if isinstance(exc.detail, Mapping) else None
                if exc.kind == "http" and status in {400, 404, 405, 415, 422}:
                    # 极少数供应商不支持 SSE：回退非流式，别让整条链路因此失败。
                    reply = self._post_with_retry(url, body, timeout_s or self.timeout_s)
                else:
                    raise
        else:
            reply = self._post_with_retry(url, body, timeout_s or self.timeout_s)
        with self._lock:
            self.calls += 1
        note_usage(self.model_id, getattr(reply, "usage", {}) or {},
                   "llm.json" if json_mode else "llm")

        # ---- provider 指纹（2026-11-06，§4.6.6 第 22 条）----
        #
        # 接云 API 之前必须有的东西：模型会静默升级、厂商会用别名路由。
        # 不记下来就"能生成、但没法证明这一版是怎么来的"。
        # **只记请求 hash，不落明文 prompt。**
        try:
            from little_crew.governance.provider_fingerprint import note_reply

            _b = body if isinstance(body, dict) else {}
            note_reply(
                kind="llm" if not json_mode else "llm.json",
                # 后端没有 `provider` 字段 —— 从 endpoint 取域名当 provider
                # （"?" 不是错误，但能取到就该取到；见 provider_fingerprint 汇总）
                provider=_provider_of(backend),
                model=self.model_id,
                served_model=str(getattr(reply, "served_model", "") or ""),
                params={k: _b.get(k) for k in
                        ("temperature", "max_tokens", "max_completion_tokens", "reasoning_effort", "thinking", "enable_thinking", "top_p", "seed")
                        if k in _b},
                request=f"{system}\n\n{prompt}",
                response_id=str((getattr(reply, "raw", {}) or {}).get("id", "")),
            )
        except Exception:                                   # noqa: BLE001
            pass

        return reply

    def _apply_model_parameters(self, body: dict, path: str, *, reasoning_effort: str | None = None,
                                output_tokens: int | None = None) -> None:
        """Apply workbench settings using the selected model's API dialect."""
        from little_crew.agent.native_text import STRUCTURED
        if not path.endswith("/chat/completions") and getattr(self.spec.backends[0], "wire_protocol", "") not in STRUCTURED:
            return
        model = str(body.get("model") or self.model_id).lower()
        limit = self.model_parameters.get("maxTokens", output_tokens)
        if limit is None:
            limit = body.get("max_completion_tokens", body.get("max_tokens"))
        effort = self.model_parameters.get("reasoningEffort")
        mimo = model == "mimo-v2.6-flash"
        uses_thinking = model in {"deepseek-flash", "deepseek-v4-pro"} or mimo
        uses_enable_thinking = "enable_thinking" in body or model.startswith(("qwen3-vl", "qwen3-max"))
        if limit is not None:
            capability = getattr(getattr(self, "spec", None), "capability", None)
            if maximum := getattr(capability, "max_output_tokens", None):
                limit = min(limit, maximum)
            if context := getattr(capability, "context_tokens", None):
                # Reserve input space for short-context models. Do not count embedded media as text.
                input_bytes = sum(len(m["content"].encode("utf-8")) for m in body.get("messages", ())
                                  if isinstance(m, dict) and isinstance(m.get("content"), str))
                if getattr(self,"director_mode",None):
                    from little_crew.models.token_budget import request_tokens
                    input_bytes = request_tokens(body.get("messages",[]))
                available = context - input_bytes - 256
                if available < min(512, limit):
                    raise LLMError("context-limit", "按保守估算，当前模型上下文不足，请分批提交或缩短输入。")
                limit = min(limit, available)
            token_key = "max_completion_tokens" if mimo or "max_completion_tokens" in body else "max_tokens"
            if token_key == "max_completion_tokens":
                body.pop("max_tokens", None)
            body[token_key] = limit
        if reasoning_effort and (uses_thinking or uses_enable_thinking):
            effort = reasoning_effort
        if not effort:
            return
        if uses_thinking:
            thinking = effort != "none"
            body["thinking"] = {"type": "enabled" if thinking else "disabled"}
            if thinking:
                body.pop("temperature", None)
                body.pop("top_p", None)
                if not mimo:
                    body["reasoning_effort"] = "high" if effort == "medium" else effort
            else:
                body.pop("reasoning_effort", None)
        elif "reasoning_effort" in body and not (uses_enable_thinking and reasoning_effort):
            body["reasoning_effort"] = effort
        elif uses_enable_thinking:
            body["enable_thinking"] = effort != "none"

    def _auth_headers(self, backend: Any, *, accept: str) -> dict[str, str]:
        headers: dict[str, str] = {
            "Content-Type": "application/json",
            "Accept": accept,
        }
        auth_header = str(
            getattr(backend, "auth_header", "Authorization") or "Authorization"
        ).strip()
        auth_prefix = getattr(backend, "auth_prefix", None)
        if auth_prefix is None:
            auth_prefix = "Bearer " if auth_header.lower() == "authorization" else ""
        else:
            auth_prefix = str(auth_prefix)
        if self.api_key:
            if auth_prefix:
                sep = "" if auth_prefix.endswith(" ") else " "
                headers[auth_header] = f"{auth_prefix}{sep}{self.api_key}"
            else:
                headers[auth_header] = self.api_key
        ua = str(getattr(backend, "user_agent", "") or "").strip()
        if ua:
            headers["User-Agent"] = ua
        return headers

    @staticmethod
    def _parse_retry_after(headers: Any) -> float | None:
        if not headers:
            return None
        raw = None
        try:
            raw = headers.get("Retry-After")
        except Exception:                                     # noqa: BLE001
            return None
        if raw is None:
            return None
        try:
            val = float(str(raw).strip())
            if val > 0:
                return min(val, 60.0)
        except (TypeError, ValueError):
            return None
        return None

    def _retry_delay(self, exc: LLMError, attempt: int) -> float:
        ra = (exc.detail or {}).get("retryAfterS") if isinstance(exc.detail, Mapping) else None
        if isinstance(ra, (int, float)) and ra > 0:
            return float(ra)
        return self.backoff_s * (2 ** (attempt - 1))

    @staticmethod
    def _sleep_cancel_aware(delay: float) -> None:
        if cancellation.cancelled():
            raise LLMError("cancelled", "模型调用已被用户取消", retryable=False)
        if delay <= 0:
            return
        deadline = time.monotonic() + delay
        while True:
            rem = deadline - time.monotonic()
            if rem <= 0:
                break
            time.sleep(min(0.1, rem))
            if cancellation.cancelled():
                raise LLMError("cancelled", "模型调用已被用户取消", retryable=False)

    def _post_with_retry(self, url: str, body: Mapping[str, Any],
                         timeout_s: int) -> "LLMReply":
        """**只重试 `retryable=True` 的失败**（429 / 5xx / 网络异常）。

        语义失败（4xx、JSON 结构不对、没有 key）**一次都不重试** ——
        重试它们只是把同一份账单再交一遍。

        退避是 `backoff_s × 2**第几次` —— 第二次失败等得更久一点。
        不做无限重试：`max_retries` 默认 2，总共最多 3 次尝试。
        """
        attempt = 0
        backend = self.spec.backends[0]
        model = str(body.get("model") or self.model_id)
        while True:
            if cancellation.cancelled():
                raise LLMError("cancelled", "模型调用已被用户取消", retryable=False)
            try:
                with backend_slot(backend, model):
                    return self._post(url, body, timeout_s)
            except LLMError as e:
                if not e.retryable or attempt >= self.max_retries:
                    raise
                attempt += 1
                delay = self._retry_delay(e, attempt)
                #: 记进账本 —— 证据链能看出"这次跑得不顺"。
                #: **不记成成功**：重试次数是**可靠性指标**，藏起来就等于
                #: 宣称"我们的调用从不失败"。
                with self._lock:
                    self.retries += 1
                    self.call_log.append({
                        "modelId": self.model_id, "servedModel": "",
                        "elapsedS": 0.0, "chars": 0,
                        "retry": attempt, "retryAfterS": round(delay, 2),
                        "retryKind": e.kind, "retryReason": str(e)[:120]})
                self._sleep_cancel_aware(delay)

    def chat_image(self, prompt: str, image_b64: str, *, mime: str = "image/png",
                   what: str = "看图", temperature: float | None = None,
                   max_tokens: int = 400, json_mode: bool = False,
                   additional_images: tuple[tuple[str, str], ...] = ()) -> str:
        """**带图**的一次调用（多模态）。返回文本。

        2026-11-08 实测：`deepseek-flash` 接受 `image_url` 形式的 base64，
        纯红/纯蓝图能正确回答颜色 —— 所以视觉闸不需要额外云服务。

        ⚠️ 不是所有模型都吃图：不支持时会返回 **[llm-error]** 之类的失败，
        **调用方必须把它当成"未审"，不能当成"通过"**。
        """
        if not self.configured:
            envn = (self.spec.backends[0].api_key_env
                    if self.spec.backends else "?")
            raise LLMError(
                "no-api-key",
                f"模型 {self.model_id!r} 需要密钥 {envn}，但三处都取不到"
                f"（进程环境 / 项目外秘密文件 / config/.env）",
            )
        self.require_license(vision=True)
        backend = (getattr(self.spec, "backends", None) or [None])[0]
        if backend is None:
            raise LLMError("no-backend", f"模型 {self.model_id!r} 没有后端")
        url = backend.endpoint.rstrip("/") + backend.path
        # 服务端要的是**真实模型名**（如 qwen3-vl-max），不是 registry 别名。
        # 模板里已经写死了真实名，这里从模板取；取不到才退回 model_id。
        api_model = self.model_id
        tpl_text = str(getattr(backend, "body_template", "") or "")
        m = re.search(r'"model"\s*:\s*"([^"]+)"', tpl_text)
        if m:
            api_model = m.group(1)
        images = ((image_b64, mime), *additional_images)
        content = [{"type": "text", "text": prompt}]
        for number, (encoded, image_type) in enumerate(images, 1):
            if additional_images:
                content.append({"type": "text", "text": f"图片 {number}"})
            content.append({"type": "image_url", "image_url": {"url": f"data:{image_type};base64,{encoded}"}})
        body = {
            "model": api_model,
            "max_tokens": int(max_tokens),
            "messages": [{"role": "user", "content": content}],
        }
        if json_mode and self.model_id in {"mimo-v2.6-flash", "deepseek-flash"}:
            if self.model_id == "mimo-v2.6-flash":
                body["max_completion_tokens"] = body.pop("max_tokens")
            body["thinking"] = {"type": "disabled"}
            body["response_format"] = {"type": "json_object"}
        # 温度：显式 > 实例模型参数 > 实例默认
        body["temperature"] = float(
            temperature if temperature is not None
            else self.model_parameters.get("temperature", self.temperature)
        )
        # top_p：Qwen3 视觉模型按非思考 0.8；其它族不发
        resolved_top_p = self.top_p
        if resolved_top_p is None and "qwen" in self.model_id.lower():
            resolved_top_p = QWEN_TOP_P
        if resolved_top_p is not None:
            body["top_p"] = float(resolved_top_p)
        self._apply_model_parameters(
            body, backend.path,
            reasoning_effort=(
                "none"
                if (json_mode and self.model_id in {"mimo-v2.6-flash", "deepseek-flash"}
                    and not self.model_parameters.get("reasoningEffort"))
                else None
            ),
        )
        reply = self._post_with_retry(url, body, self.timeout_s)
        with self._lock:
            self.calls += 1
        note_usage(self.model_id, getattr(reply, "usage", {}) or {},
                   f"vision:{what}")
        try:
            from little_crew.governance.provider_fingerprint import note_reply

            note_reply(kind=f"vision:{what}",
                       provider=_provider_of(backend), model=self.model_id,
                       served_model=str(getattr(reply, "served_model", "") or ""),
                       params={key: body[key] for key in ("max_tokens", "max_completion_tokens", "temperature",
                               "top_p", "thinking", "enable_thinking", "reasoning_effort") if key in body},
                       request=prompt + "|" + image_b64[:64])
        except Exception:                                       # noqa: BLE001
            pass
        # Only the public answer may supply a verdict. Some gateways split it into text blocks.
        raw = getattr(reply, "raw", None)
        choices = raw.get("choices") if isinstance(raw, dict) else None
        if isinstance(choices, list) and choices and isinstance(choices[0], dict):
            choice = choices[0]
            message = choice.get("message")
            if isinstance(message, dict):
                if json_mode and (message.get("refusal") or choice.get("finish_reason") in ("content_filter", "refusal")):
                    raise LLMError("content-blocked", "视觉模型未提供审片内容")
                if json_mode and choice.get("finish_reason") == "length":
                    raise LLMError("output-limit", "视觉模型回复超过输出上限")
                blocks = message.get("content")
                if isinstance(blocks, list):
                    if any(not isinstance(part, dict) or part.get("type") not in ("text", "output_text")
                           or not isinstance(part.get("text"), str) for part in blocks):
                        raise LLMError("bad-response", "无法识别视觉模型的正文格式")
                    return "".join(part["text"] for part in blocks)
        return str(getattr(reply, "text", "") or "")

    def chat_json(self, prompt: str, *, system: str = "",
                  temperature: float | None = None,
                  what: str = "输出",
                  reasoning_effort: str | None = None,
                  output_tokens: int | None = None,
                  retry: bool = True) -> dict[str, Any]:
        """`chat` + `extract_json`。**启用严格 JSON 模式**。

        ⚠️ 严格模式要求提示词里出现 "json" 字样（部分厂商的硬性要求）。
        本方法会**自动补一句**，免得每个调用方都要记得 ——
        但**模板里仍要明确说明要什么 JSON 结构**，
        否则模型会返回一个合法但无用的 `{}`。
        """
        hint = "" if "json" in prompt.lower() else "\n\n请以 JSON 格式输出。"
        from little_crew.models.template import extract_path
        def once(text: str, *, effort: str | None, temperature: float | None) -> dict[str, Any]:
            extra = {"reasoning_effort": effort} if effort is not None else {}
            if output_tokens is not None:
                extra["output_tokens"] = output_tokens
            reply = self.chat(text, system=system, temperature=temperature, json_mode=True, **extra)
            stop = extract_path(reply.raw, "choices.0.finish_reason") or reply.raw.get("stop_reason")
            if stop in ("content_filter", "refusal") or extract_path(reply.raw, "choices.0.message.refusal"):
                raise LLMError("content-blocked", f"模型服务拦截或拒绝输出{what}")
            try:
                return extract_json(reply.text, what=what)
            except LLMError as exc:
                if stop in ("length", "max_tokens"):
                    raise LLMError("output-limit", f"模型{what}达到输出上限，未返回完整 JSON",
                                   detail={"finishReason": stop}) from exc
                raise

        try:
            return once(prompt + hint, effort=reasoning_effort, temperature=temperature)
        except LLMError as exc:
            # 所有岗位通用的兜底：一次降载重试（关推理、降温、要求省略可选字段）。
            # 避免每个角色各自实现，导致有的岗位 JSON 截断后直接失败。
            if not retry or exc.kind not in {"bad-json", "output-limit"}:
                raise
            compact = ("\n\n上一次输出不完整或不是合法 JSON。请直接输出一个完整、可解析的 JSON 对象："
                       "省略可选字段，缩短每项描述，不要输出分析/Markdown，并确保所有括号闭合。")
            try:
                return once(prompt + hint + compact, effort="none",
                            temperature=0.2 if temperature is None else min(float(temperature), 0.2))
            except LLMError as retry_exc:
                if retry_exc.kind in {"cancelled", "no-api-key", "content-blocked",
                                      "http", "timeout", "network"}:
                    raise retry_exc
                raise exc

    # ---- 内部 ----------------------------------------------------------

    def _stream_chat(self, url: str, body: Mapping[str, Any], timeout_s: int) -> LLMReply:
        """SSE 流式请求；每个 chunk 检查取消上下文。"""
        payload = json.dumps({**body, "stream": True}, ensure_ascii=False).encode("utf-8")
        requested = body.get("max_completion_tokens") or body.get("max_tokens") or MAX_OUTPUT_TOKENS
        byte_limit = 8 * min(65536, max(MAX_OUTPUT_TOKENS, int(requested)))
        backend = self.spec.backends[0]
        headers = self._auth_headers(backend, accept="text/event-stream")
        insecure = bool(getattr(backend, "insecure_tls", False))
        model = str(body.get("model") or self.model_id)
        attempt = 0

        while True:
            if cancellation.cancelled():
                raise LLMError("cancelled", "模型调用已被用户取消", retryable=False)
            started = time.perf_counter()
            text = ""
            received_bytes = 0
            finish = ""
            refusal = ""
            resp_id = ""
            usage: dict[str, Any] = {}
            served = ""
            try:
                req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
                req.native_service = bool(getattr(backend, "wire_protocol", ""))
                with backend_slot(backend, model):
                    with _net.urlopen(req, timeout=timeout_s, insecure=insecure) as resp:
                        for raw in resp:
                            if cancellation.cancelled():
                                raise LLMError("cancelled", "模型调用已被用户取消", retryable=False)
                            line = raw.decode("utf-8", errors="replace").strip()
                            if not line.startswith("data:"):
                                continue
                            data = line[5:].strip()
                            if data == "[DONE]":
                                break
                            try:
                                packet = json.loads(data)
                            except json.JSONDecodeError:
                                continue
                            if packet.get("id"):
                                resp_id = str(packet["id"])
                            if isinstance(packet.get("usage"), dict):
                                usage = packet["usage"]
                            if packet.get("model"):
                                served = str(packet["model"])
                            if "error" in packet:
                                raise LLMError("http", f"流式响应错误：{str(packet['error'])[:200]}", retryable=False)
                            for choice in packet.get("choices") or []:
                                delta = choice.get("delta") or {}
                                part = delta.get("content")
                                ref_part = delta.get("refusal")
                                received_bytes += sum(len(s.encode("utf-8")) for s in (part, ref_part) if isinstance(s, str))
                                if received_bytes > byte_limit:
                                    raise LLMError("output-limit", "流式模型输出超过允许长度", retryable=False)
                                if isinstance(part, str):
                                    text += part
                                if isinstance(ref_part, str):
                                    refusal += ref_part
                                if choice.get("finish_reason"):
                                    finish = str(choice["finish_reason"])
                break
            except LLMError as exc:
                if not exc.retryable or text or attempt >= self.max_retries:
                    raise
                attempt += 1
                delay = self._retry_delay(exc, attempt)
                with self._lock:
                    self.retries += 1
                    self.call_log.append({
                        "modelId": self.model_id, "servedModel": "",
                        "elapsedS": 0.0, "chars": 0,
                        "retry": attempt, "retryAfterS": round(delay, 2),
                        "retryKind": exc.kind, "retryReason": str(exc)[:120]})
                self._sleep_cancel_aware(delay)
            except urllib.error.HTTPError as e:
                raw = ""
                try:
                    raw = e.read().decode("utf-8", errors="replace")
                except Exception:                                  # noqa: BLE001
                    pass
                detail: dict[str, Any] = {"status": e.code, "url": url, "body": raw[:600]}
                ra = self._parse_retry_after(getattr(e, "headers", None))
                if ra is not None:
                    detail["retryAfterS"] = ra
                exc = LLMError("http", f"HTTP {e.code} {e.reason} —— {_brief(raw)}",
                               retryable=(e.code == 429 or 500 <= e.code < 600),
                               detail=detail)
                if not exc.retryable or text or attempt >= self.max_retries:
                    raise exc from e
                attempt += 1
                delay = self._retry_delay(exc, attempt)
                with self._lock:
                    self.retries += 1
                    self.call_log.append({
                        "modelId": self.model_id, "servedModel": "",
                        "elapsedS": 0.0, "chars": 0,
                        "retry": attempt, "retryAfterS": round(delay, 2),
                        "retryKind": exc.kind, "retryReason": str(exc)[:120]})
                self._sleep_cancel_aware(delay)
            except Exception as e:                                  # noqa: BLE001
                low = str(e).lower()
                exc = LLMError("timeout" if "timed out" in low else "network",
                               f"{type(e).__name__}: {e}", retryable=True, detail={"url": url})
                if text or attempt >= self.max_retries:
                    raise exc from e
                attempt += 1
                delay = self._retry_delay(exc, attempt)
                with self._lock:
                    self.retries += 1
                    self.call_log.append({
                        "modelId": self.model_id, "servedModel": "",
                        "elapsedS": 0.0, "chars": 0,
                        "retry": attempt, "retryAfterS": round(delay, 2),
                        "retryKind": exc.kind, "retryReason": str(exc)[:120]})
                self._sleep_cancel_aware(delay)

        elapsed = round(time.perf_counter() - started, 2)
        msg: dict[str, Any] = {"content": text}
        if refusal:
            msg["refusal"] = refusal
        obj: dict[str, Any] = {
            "id": resp_id,
            "choices": [{"message": msg, "finish_reason": finish}],
            "usage": usage,
            "model": served,
        }
        entry = {
            "modelId": self.model_id,
            "servedModel": served,
            "elapsedS": elapsed,
            "usage": usage,
            "chars": len(text),
        }
        with self._lock:
            self.call_log.append(entry)
        return LLMReply(text=text, model=self.model_id, served_model=served,
                        usage=usage, elapsed_s=elapsed, raw=obj)

    def _post(self, url: str, body: Mapping[str, Any],
              timeout_s: int) -> LLMReply:
        from little_crew.agent import native_text
        backend = self.spec.backends[0] if getattr(self.spec, "backends", None) else None
        wire = getattr(backend, "wire_protocol", "")
        if wire in native_text.STRUCTURED:
            body = native_text.encode(wire, body, backend.request_model)
            headers = {"Content-Type": "application/json", "Accept": "application/json",
                       **native_text.headers(wire, self.api_key)}
        else:
            headers = self._auth_headers(backend, accept="application/json")
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers,
                                     method="POST")
        req.native_service = bool(wire)
        # 证书：只对**显式声明 insecure_tls 的供应商**关闭校验
        # （2026-11-14：智谱 GLM 端点证书链缺中间证书，实测间歇 CERTIFICATE_VERIFY_FAILED）
        _insecure = bool(getattr(backend, "insecure_tls", False)) if backend else False
        t0 = time.perf_counter()
        try:
            with _net.urlopen(req, timeout=timeout_s, insecure=_insecure) as resp:
                raw_payload = resp.read(16 * 1024**2 + 1) if wire else resp.read()
                if len(raw_payload) > 16 * 1024**2:
                    raise LLMError("bad-response", "模型返回的正文超过接收上限")
                payload = raw_payload.decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            raw = ""
            try:
                raw = e.read().decode("utf-8", errors="replace")
            except Exception:                                   # noqa: BLE001
                pass
            detail: dict[str, Any] = {"status": e.code, "url": url, "body": raw[:600]}
            ra = self._parse_retry_after(getattr(e, "headers", None))
            if ra is not None:
                detail["retryAfterS"] = ra
            # 429/5xx 是服务端侧，可重试；4xx（除 429）是请求本身的问题
            raise LLMError(
                "http",
                f"HTTP {e.code} {e.reason} —— {_brief(raw)}",
                retryable=(e.code == 429 or 500 <= e.code < 600),
                detail=detail,
            ) from e
        except Exception as e:                                  # noqa: BLE001
            low = str(e).lower()
            raise LLMError(
                "timeout" if "timed out" in low else "network",
                f"{type(e).__name__}: {e}",
                retryable=True, detail={"url": url},
            ) from e
        elapsed = time.perf_counter() - t0

        try:
            obj = json.loads(payload)
        except json.JSONDecodeError as e:
            raise LLMError("bad-response", f"响应不是合法 JSON: {e}",
                           detail={"body": payload[:400]}) from e

        if wire in native_text.STRUCTURED:
            try:
                obj = native_text.decode(wire, obj)
            except (KeyError, TypeError, ValueError, AttributeError) as exc:
                raise LLMError("bad-response", "原生模型响应不完整或输出已截断") from exc
        # 取内容 —— 用 `extract_path`，路径来自注册表（同层，不跨层）
        from little_crew.models.template import extract_path

        text = extract_path(obj, self.spec.backends[0].response_path)
        if text is None:
            # 有些服务把错误放在 200 响应里（配额、内容过滤）
            err = extract_path(obj, "error.message") or extract_path(obj, "error")
            has_reply = (extract_path(obj, "choices.0.message") is not None
                         or extract_path(obj, "choices.0.finish_reason") or extract_path(obj, "stop_reason"))
            if err or not has_reply:
                raise LLMError(
                    "no-content",
                    f"响应里取不到 {self.spec.backends[0].response_path!r}"
                    + (f"（服务端消息：{err}）" if err else ""),
                    detail={"raw": str(obj)[:400]},
                )
            text = ""

        entry = {
            "modelId": self.model_id,
            "servedModel": str(obj.get("model", "")),
            "elapsedS": round(elapsed, 2),
            "usage": obj.get("usage") or {},
            "chars": len(str(text)),
        }
        with self._lock:
            self.call_log.append(entry)
        return LLMReply(
            text=str(text),
            model=self.model_id,
            served_model=str(obj.get("model", "")),
            usage=obj.get("usage") or {},
            elapsed_s=elapsed,
            raw=obj if isinstance(obj, dict) else {},
        )


def _brief(raw: str, limit: int = 160) -> str:
    """从错误响应里抠出可读的一句话（厂商格式各不相同）。"""
    try:
        obj = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return (raw or "")[:limit]
    if isinstance(obj, dict):
        err = obj.get("error")
        if isinstance(err, dict):
            return str(err.get("message") or err)[:limit]
        if err:
            return str(err)[:limit]
        if obj.get("message"):
            return str(obj["message"])[:limit]
    return str(obj)[:limit]
