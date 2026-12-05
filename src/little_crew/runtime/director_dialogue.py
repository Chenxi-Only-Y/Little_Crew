"""Cloud model dialogue with read-only tools and a shared proposal boundary."""

from __future__ import annotations

from contextlib import closing, contextmanager

import json
import re
from urllib.request import Request

from little_crew import net
from little_crew.agent.llm import LlmClient, resolve_api_key
from little_crew.agent.workbench_director import AORA_STATES, TOOLS, messages_for_request
from little_crew.models.concurrency import backend_slot
from little_crew.models.template import render_body_template
from little_crew.runtime.backend_guard import is_allowed
from little_crew.runtime.canvas_models import canvas_model_names
from little_crew.runtime.director_context import fit_model_context, json_bytes
from little_crew.runtime.director_policy import PROFILES, redact
from little_crew.runtime.engine_canvas import digest
from little_crew.runtime.role_overrides import text_models


def _configured_models():
    return [model for model in text_models() if model.backends[0].path.endswith("/chat/completions")
            and not model.backends[0].is_local and is_allowed(model.backends[0], "showrunner")
            and resolve_api_key(model)]


def available_models() -> list[dict]:
    configured = _configured_models()
    modes = {mode: preferred_model(configured, mode) for mode in PROFILES}
    return [{"id": model.model_id, "title": model.display_name, **canvas_model_names(model, model.backends[0]),
             "directorDefaults": [mode for mode, default in modes.items() if default == model.model_id]}
            for model in configured]


def preferred_model(configured, mode: str) -> str | None:
    by_id = {model.model_id: model for model in configured}
    order = ("deepseek-v4-pro", "qwen3-max", "gpt-6-astra") if mode == "analysis" else ("deepseek-flash", "mimo-v2.6-flash")
    pattern = r"pro|max|astra|opus" if mode == "analysis" else r"flash|mini|lite|fast"
    return next((key for key in order if key in by_id), None) or next((key for key in by_id if re.search(pattern, key, re.I)),
                                                                      next(iter(by_id), None))


def select_client(model_id: str | None = None) -> LlmClient:
    by_id = {model.model_id: model for model in _configured_models()}
    if model_id is None:
        model_id = next((name for name in ("deepseek-flash", "mimo-v2.6-flash") if name in by_id),
                        next(iter(by_id), ""))
    if model_id not in by_id:
        raise ValueError("请选择已配置的流式对话模型。")
    return LlmClient(model_id, timeout_s=35, max_retries=0)


def _payload(client: LlmClient, messages: list[dict]) -> dict:
    backend = client.spec.backends[0]
    profile = PROFILES[getattr(client, "director_mode", "orchestration")]
    values = {"messages": messages, "prompt": "", "temperature": .2, "top_p": 1,
              "max_tokens": profile.output_tokens, "model_name": client.model_id}
    body = render_body_template(backend.body_template, values)
    client.model_parameters = {**client.model_parameters, "maxTokens": profile.output_tokens}
    client._apply_model_parameters(body, backend.path)
    return {**body, "stream": True, "tools": [tool for tool in TOOLS if tool["function"]["name"] in profile.tools]}


def reasoning_effort(model: str, value: object) -> str:
    selected = "none" if value is None else value
    levels = ("none",)
    if model in {"deepseek-flash", "deepseek-v4-pro"}:
        levels = ("none", "low", "high", "max")
    elif model in {"mimo-v2.6-flash", "qwen3-max", "vlm-judge-cloud"}:
        levels = ("none", "high")
    if not isinstance(selected, str) or selected not in levels:
        raise ValueError("当前小导模型不支持这个推理档位。")
    return selected


def model_name(client: LlmClient) -> str:
    return str(_payload(client, [])["model"])


def provider_hash(client: LlmClient) -> str:
    backend = client.spec.backends[0]
    return digest([backend.endpoint, backend.path, model_name(client)])


@contextmanager
def _request_slot(slot, check=None):
    if check is None or not hasattr(slot, "acquire"):
        with slot:
            if check is not None:
                check()
            yield
        return
    check()
    while not slot.acquire(timeout=0.1):
        check()
    try:
        check()
        yield
    finally:
        slot.release()


def _stream(client: LlmClient, messages: list[dict], *, check=None, before_request=None):
    backend = client.spec.backends[0]
    body = _payload(client, messages)
    request = Request(backend.endpoint.rstrip("/") + backend.path,
                      data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                      headers={"Authorization": f"Bearer {client.api_key}", "Content-Type": "application/json",
                               "Accept": "text/event-stream"}, method="POST")
    with _request_slot(backend_slot(backend, client.model_id), check):
        if before_request is not None:
            before_request()
        with net.urlopen(
            request, timeout=client.timeout_s, insecure=backend.insecure_tls,
        ) as response:
            for line in response:
                if not line.startswith(b"data:"):
                    continue
                data = line[5:].strip()
                if data == b"[DONE]":
                    return
                packet = json.loads(data)
                if "error" in packet:
                    raise ValueError("模型流式接口返回错误。")
                if isinstance(usage := packet.get("usage"), dict):
                    yield {"directorUsage": {key: usage[key] for key in ("prompt_tokens", "completion_tokens", "total_tokens")
                                             if type(usage.get(key)) is int and usage[key] >= 0}}
                for choice in packet.get("choices") or []:
                    yield choice.get("delta") or {}


def run_dialogue(client: LlmClient, message: str, observe,
                 history: str, handlers: dict, emit, *, mode: str, check=None) -> None:
    exchange: list[dict] = []
    profile = PROFILES[mode]
    tools = [tool for tool in TOOLS if tool["function"]["name"] in profile.tools]
    specs = {tool["function"]["name"]: tool["function"]["parameters"] for tool in tools}
    credential = getattr(client, "api_key", None)
    tool_overhead = json_bytes(tools) + 512
    for round_no in range(1, profile.rounds + 1):
        def request_messages(snapshot):
            return redact([*messages_for_request(message, snapshot, history, mode=profile.name), *exchange],
                          credential=credential)

        def fits(snapshot):
            return json_bytes(request_messages(snapshot)) + tool_overhead <= profile.input_tokens

        def fit(snapshot):
            nonlocal history
            snapshot = redact(snapshot, credential=credential)
            if history and not fits(snapshot):
                history = ""
            fitted = fit_model_context(snapshot, fits)
            if not fits(fitted):
                if not fits({}) and round_no == 1:
                    raise ValueError("这条消息太长。可以把长文本作为附件发送，或切换到「重分析」。")
                raise ValueError("这轮引用的项目资料太多。可以保留最相关的素材，或切换到「重分析」。")
            return fitted

        snapshot = observe(exchange, fit)
        messages = request_messages(snapshot)
        input_size = json_bytes(messages) + tool_overhead
        emit({"kind": "round", "round": round_no, "mode": mode, "inputBytes": input_size,
              "maxInputTokens": profile.input_tokens, "maxOutputTokens": profile.output_tokens})
        content = ""
        header = ""
        expression = None
        at_start = True
        tool = {"id": "", "type": "function", "function": {"name": "", "arguments": ""}}

        def before_request():
            emit({"kind": "cost", "costCny": None, "pricing": "provider", "round": round_no})

        with closing(_stream(client, messages, check=check, before_request=before_request)) as stream:
            for delta in stream:
                if delta.get("directorUsage"):
                    emit({"kind": "usage", "tokens": delta["directorUsage"], "round": round_no})
                if isinstance(part := delta.get("content"), str) and part:
                    if at_start:
                        header += part
                        start = header.lstrip()
                        prefix = "[[aora:"
                        if len(header) < 64 and (prefix.startswith(start) or start.startswith(prefix) and "]]" not in start and "\n" not in start):
                            part = ""
                        else:
                            match = re.match(r"\[\[aora:([a-z-]+)\]\][ \t]*(?:\r?\n)?", start)
                            if match:
                                expression = match[1] if match[1] in AORA_STATES else None
                                part = start[match.end():]
                            else:
                                part = header
                            at_start = False
                    content += part
                    if len(content.encode("utf-8")) > profile.output_tokens * 5:
                        raise ValueError("模型回复超过允许长度。")
                    if part:
                        emit({"kind": "token", "text": part})
                for call in delta.get("tool_calls") or []:
                    if call.get("index", 0) != 0:
                        raise ValueError("每轮只能提出一个工具调用。")
                    tool["id"] += call.get("id") or ""
                    for key in ("name", "arguments"):
                        tool["function"][key] += (call.get("function") or {}).get(key) or ""
                    if len(tool["function"]["arguments"]) > 8000:
                        raise ValueError("模型提出的工具参数超过允许长度。")
        name = tool["function"]["name"]
        if not name:
            reply = content.strip()
            if not reply:
                raise ValueError("模型未返回可用回复。")
            emit({"kind": "answer", "reply": reply, **({"expression": expression} if expression else {})})
            return
        arguments = json.loads(tool["function"]["arguments"])
        schema = specs.get(name, {}).get("properties", {})
        if (name not in specs or not tool["id"] or not isinstance(arguments, dict) or set(arguments) != set(schema)
                or any(not isinstance(value, str) or not 1 <= len(value.strip()) <= schema[field]["maxLength"]
                       for field, value in arguments.items())):
            raise ValueError("模型提出的工具或参数不在许可范围内。")
        arguments = redact(arguments, credential=credential)
        emit({"kind": "tool", "tool": name, "arguments": arguments, "argumentsHash": digest(arguments)})
        if not name.startswith("read_"):
            result = handlers[name](*(arguments[field].strip() for field in schema))
            emit({"kind": "result", "value": result})
            return
        live = snapshot.get("L2", snapshot)
        if name == "read_state":
            facts = {key: live[key] for key in ("nodeCount", "readyCount", "retainedCount", "failedCount", "activeCount", "budget", "runId")
                     if key in live}
        elif name == "read_plan":
            rows = handlers["read_plan"]()[:12]
            facts = {"plan": [], "nodeCount": live.get("nodeCount", 0), "truncated": False}
            for row in rows:
                facts["plan"].append(row)
                if json_bytes(facts) > profile.input_tokens // 8:
                    facts["plan"].pop()
                    break
            facts["truncated"] = len(facts["plan"]) < facts["nodeCount"]
        else:
            result = handlers[name](arguments["nodeId"].strip())
            emit({"kind": "artifact", "nodeId": result["nodeId"], "runId": result.get("runId"),
                  **({"node": result["node"]} if "node" in result else {}),
                  **({"previousPlan": True} if result.get("previousPlan") else {})})
            record = result.get("record", {})
            raw = json.dumps(record.get("value"), ensure_ascii=False)
            allowance = profile.input_tokens // 35
            excerpt = raw.encode("utf-8")[:allowance].decode("utf-8", errors="ignore")
            facts = {key: value for key, value in result.items() if key != "record"}
            facts.update({key: record[key] for key in ("status", "type", "seconds", "costCny", "cacheHit") if key in record})
            facts.update(excerpt=excerpt, truncated=len(excerpt) < len(raw), error=str(record.get("error") or "")[:250])
        exchange.extend([
            {"role": "assistant", "content": None, "tool_calls": [redact(tool, credential=credential)]},
            {"role": "tool", "tool_call_id": tool["id"], "content": json.dumps(redact(facts, credential=credential), ensure_ascii=False)},
        ])
    emit({"kind": "answer", "reply": "已查阅现有记录。请指定最想处理的一个产物，我再给出下一步计划。"})
