"""Cloud model dialogue with read-only tools and a shared proposal boundary."""

from __future__ import annotations

from contextlib import closing, contextmanager
from collections.abc import Mapping
from typing import Any

import json
import re
from urllib.request import Request

from little_crew import net
from little_crew.agent.llm import LlmClient, resolve_api_key
from little_crew.agent.workbench_director import AORA_STATES, PRIMARY_TOOLS, READ_TOOLS, TOOLS, messages_for_request
from little_crew.models.concurrency import backend_slot
from little_crew.models.template import render_body_template
from little_crew.runtime.backend_guard import is_allowed
from little_crew.runtime.canvas_models import canvas_model_names
from little_crew.runtime.director_context import fit_model_context, json_bytes
from little_crew.runtime.director_policy import MEMORY_TOOLS, PROFILES, redact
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
    if mode in {"analysis", "orchestration"}:
        order = ("deepseek-v4-pro", "qwen3-max", "gpt-6-astra", "deepseek-flash", "mimo-v2.6-flash")
        pattern = r"pro|max|astra|opus|reason"
    else:
        order = ("deepseek-flash", "mimo-v2.6-flash")
        pattern = r"flash|mini|lite|fast"
    return next((key for key in order if key in by_id), None) or next((key for key in by_id if re.search(pattern, key, re.I)),
                                                                      next(iter(by_id), None))


def select_client(model_id: str | None = None) -> LlmClient:
    by_id = {model.model_id: model for model in _configured_models()}
    if model_id is None:
        model_id = preferred_model(list(by_id.values()), "orchestration") or ""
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
    return {**body, "stream": True, "tools": [tool for tool in PRIMARY_TOOLS if tool["function"]["name"] in profile.tools]}


def reasoning_effort(model: str, value: object, *, mode: str = "orchestration") -> str:
    levels = ("none",)
    if model in {"deepseek-flash", "deepseek-v4-pro"}:
        levels = ("none", "low", "high", "max")
    elif model in {"mimo-v2.6-flash", "qwen3-max", "vlm-judge-cloud"}:
        levels = ("none", "high")
    if value is None:
        if mode == "analysis":
            return "high" if "high" in levels else levels[-1]
        if mode == "orchestration":
            return "low" if "low" in levels else "none"
        return "none"
    if not isinstance(value, str) or value not in levels:
        raise ValueError("当前小导模型不支持这个推理档位。")
    return value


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


def _stream(client: LlmClient, messages: list[dict], *, check=None, before_request=None,
            disabled_tools: set[str] | None = None):
    backend = client.spec.backends[0]
    body = _payload(client, messages)
    if disabled_tools and isinstance(body.get("tools"), list):
        body = {**body, "tools": [tool for tool in body["tools"]
                                  if (tool.get("function") or {}).get("name") not in disabled_tools]}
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
                if check is not None:
                    check()          # 流式等 token 的间隙也要能及时停下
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


def _validate_value(value: Any, rule: Mapping[str, Any], path: str) -> None:
    kind = rule.get("type", "string")
    if kind == "string":
        minimum, maximum = int(rule.get("minLength", 1)), int(rule.get("maxLength", 12000))
        if not isinstance(value, str) or not minimum <= len(value.strip()) <= maximum:
            raise ValueError(f"参数 {path} 必须是长度 {minimum}–{maximum} 的非空字符串。")
        if "enum" in rule and value not in rule["enum"]:
            raise ValueError(f"参数 {path} 的值 {value!r} 必须在 {rule['enum']} 中选择。")
    elif kind == "integer":
        minimum, maximum = rule.get("minimum", -(2 ** 31)), rule.get("maximum", 2 ** 31)
        if type(value) is not int or not minimum <= value <= maximum:
            raise ValueError(f"参数 {path} 必须是 {minimum}–{maximum} 之间的整数。")
    elif kind == "number":
        if type(value) not in (int, float):
            raise ValueError(f"参数 {path} 必须是数字。")
    elif kind == "boolean":
        if type(value) is not bool:
            raise ValueError(f"参数 {path} 必须是布尔值。")
    elif kind == "array":
        min_items, max_items = int(rule.get("minItems", 0)), int(rule.get("maxItems", 12))
        if not isinstance(value, list) or not min_items <= len(value) <= max_items:
            raise ValueError(f"参数 {path} 必须是 {min_items}–{max_items} 项的数组。")
        items = rule.get("items", {})
        for idx, item in enumerate(value):
            _validate_value(item, items, f"{path}[{idx}]")
    elif kind == "object":
        if not isinstance(value, dict):
            raise ValueError(f"参数 {path} 必须是 JSON 对象。")
        properties = rule.get("properties")
        if isinstance(properties, Mapping):
            required = set(rule.get("required", []))
            missing = required - set(value)
            if missing:
                raise ValueError(f"参数 {path} 缺少必填字段：{', '.join(sorted(missing))}。")
            if rule.get("additionalProperties") is False:
                extra = set(value) - set(properties)
                if extra:
                    raise ValueError(f"参数 {path} 包含未定义字段：{', '.join(sorted(extra))}。")
            for field, item in value.items():
                if field in properties:
                    _validate_value(item, properties[field], f"{path}.{field}")
    else:
        raise ValueError(f"参数 {path} 类型 {kind!r} 不受支持。")


def _valid_arguments(arguments: dict, parameters: dict) -> None:
    """递归按工具 JSON Schema 校验结构化参数，返回精确字段报错以支持模型自纠。"""
    if not isinstance(arguments, dict):
        raise ValueError("工具参数必须是 JSON 对象。")
    properties = parameters.get("properties", {})
    required = set(parameters.get("required", []))
    missing = required - set(arguments)
    if missing:
        raise ValueError(f"缺少必填参数：{', '.join(sorted(missing))}。")
    if parameters.get("additionalProperties", True) is False or properties:
        extra = set(arguments) - set(properties)
        if extra:
            raise ValueError(f"未知参数：{', '.join(sorted(extra))}。")
    for field, value in arguments.items():
        if field in properties:
            _validate_value(value, properties[field], field)


def run_dialogue(client: LlmClient, message: str, observe,
                 history: str, handlers: dict, emit, *, mode: str, check=None,
                 recent_turns: list[dict[str, str]] | None = None,
                 blocked_type: type[Exception] = ValueError,
                 disabled_tools: set[str] | None = None) -> None:
    exchange: list[dict] = []
    empty_rounds = 0
    consecutive_errors = 0
    blocked_count = 0
    memory_writes = 0
    profile = PROFILES[mode]
    blocked = disabled_tools or set()
    tools = [tool for tool in TOOLS if tool["function"]["name"] in profile.tools and tool["function"]["name"] not in blocked]
    specs = {tool["function"]["name"]: tool["function"]["parameters"] for tool in tools}
    credential = getattr(client, "api_key", None)
    tool_overhead = json_bytes([tool for tool in PRIMARY_TOOLS
                                if tool["function"]["name"] in profile.tools and tool["function"]["name"] not in blocked]) + 512
    for round_no in range(1, profile.rounds + 1):
        def request_messages(snapshot):
            return redact([*messages_for_request(message, snapshot, history, mode=profile.name, recent_turns=recent_turns),
                           *exchange],
                          credential=credential)

        def fits(snapshot):
            return json_bytes(request_messages(snapshot)) + tool_overhead <= profile.input_tokens

        def fit(snapshot):
            nonlocal history, recent_turns
            snapshot = redact(snapshot, credential=credential)
            if history and not fits(snapshot):
                history = ""
            if recent_turns and not fits(snapshot):
                recent_turns = recent_turns[-4:]
                if not fits(snapshot):
                    recent_turns = []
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
        tool_calls: dict[int, dict] = {}
        ignored_calls = 0

        def before_request():
            emit({"kind": "cost", "costCny": None, "pricing": "provider", "round": round_no})

        with closing(_stream(client, messages, check=check, before_request=before_request,
                             disabled_tools=disabled_tools)) as stream:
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
                    index = call.get("index", 0)
                    if not isinstance(index, int) or index < 0 or index > 8:
                        ignored_calls += 1
                        continue
                    entry = tool_calls.setdefault(index, {"id": "", "type": "function",
                                                          "function": {"name": "", "arguments": ""}})
                    entry["id"] += call.get("id") or ""
                    for key in ("name", "arguments"):
                        entry["function"][key] += (call.get("function") or {}).get(key) or ""
                    if len(entry["function"]["arguments"]) > 24000:
                        raise ValueError("模型提出的工具参数超过允许长度。")
        calls = [tool_calls[index] for index in sorted(tool_calls)]
        if not calls:
            reply = content.strip()
            if not reply:
                # 输出被 max_tokens 截断（常见于高推理档位）时，不再整轮报错；
                # 还有轮次就继续，没有轮次就由循环末尾给出可读的解释。
                empty_rounds += 1
                continue
            emit({"kind": "answer", "reply": reply, **({"expression": expression} if expression else {})})
            return

        def feedback_error(bad_calls: list[dict], error_payload: dict) -> None:
            assistant_calls = []
            tool_messages = []
            for idx, raw_call in enumerate(bad_calls):
                call_id = raw_call.get("id") or f"err-{round_no}-{idx}"
                safe_call = {**raw_call, "id": call_id}
                assistant_calls.append(redact(safe_call, credential=credential))
                tool_messages.append({
                    "role": "tool", "tool_call_id": call_id,
                    "content": json.dumps(redact(error_payload, credential=credential), ensure_ascii=False),
                })
            exchange.extend([
                {"role": "assistant", "content": content.strip() or None, "tool_calls": assistant_calls},
                *tool_messages,
            ])

        executed = []
        schema_error: ValueError | None = None
        for call in calls:
            name = call["function"]["name"]
            if name not in specs:
                raise ValueError(f"模型提出的工具 {name} 不在当前模式许可范围内。")
            try:
                arguments = json.loads(call["function"]["arguments"] or "{}")
            except json.JSONDecodeError as exc:
                schema_error = ValueError(f"工具 {name} 参数不是合法 JSON：{exc.msg}")
                break
            if not call["id"] or not isinstance(arguments, dict):
                schema_error = ValueError(f"工具 {name} 缺少调用标识或参数不是 JSON 对象。")
                break
            try:
                _valid_arguments(arguments, specs[name])
            except ValueError as exc:
                schema_error = exc
                break
            executed.append({"call": call, "name": name,
                             "arguments": redact(arguments, credential=credential)})
        if schema_error is not None:
            consecutive_errors += 1
            if consecutive_errors >= 3 or round_no == profile.rounds:
                raise schema_error
            feedback_error(calls, {
                "ok": False, "error": str(schema_error),
                "hint": "请根据报错检查并修正工具参数，或先调用 read_plan / read_state 确认节点 id 后重试。",
            })
            continue

        # 动作类工具（写画布/派发/重跑）仍然一次一个：一次确认只对应一个明确变更（批量改动用 propose_plan_changes）。
        # 只读工具与长期记忆（save_director_note）可在循环内非终结执行，以便模型记录后继续回复或出提案卡。
        actions = [item for item in executed if item["name"] not in READ_TOOLS and item["name"] not in MEMORY_TOOLS]
        if actions:
            action = actions[0]
            if check is not None:
                check()
            if len(executed) > 1:
                ignored_calls += len(executed) - 1
            emit({"kind": "tool", "tool": action["name"], "arguments": action["arguments"],
                  "argumentsHash": digest(action["arguments"])})
            try:
                result = handlers[action["name"]](**action["arguments"])
            except Exception as exc:
                if blocked_type is not ValueError and isinstance(exc, blocked_type):
                    blocked_count += 1
                    if blocked_count >= 2 or round_no == profile.rounds:
                        raise
                    feedback_error([action["call"]], {
                        "ok": False, "blocked": True, "error": str(exc),
                        "hint": "这是系统硬红线，无法绕过。请向用户坦诚说明边界并提出合规替代方案，不要再尝试绕过。",
                    })
                    continue
                if isinstance(exc, ValueError):
                    consecutive_errors += 1
                    if consecutive_errors >= 3 or round_no == profile.rounds:
                        raise
                    feedback_error([action["call"]], {
                        "ok": False, "error": str(exc),
                        "hint": "请根据报错修正参数（例如节点 id / 产物类型 / 参数范围），或先调 read_plan 确认后再试。",
                    })
                    continue
                raise
            consecutive_errors = 0
            if isinstance(result, dict) and content.strip() and not result.get("reply"):
                result["reply"] = content.strip()
            emit({"kind": "result", "value": result})
            return

        # 只读工具可以同轮批量执行：模型一次查状态+计划+产物+设定+检索，不必拆成多轮。
        consecutive_errors = 0
        live = snapshot.get("L2", snapshot)
        assistant_calls = []
        tool_messages = []
        for item in executed:
            if check is not None:
                check()          # 每个只读工具执行前检查，停止后不再发起新工具
            name, arguments = item["name"], item["arguments"]
            emit({"kind": "tool", "tool": name, "arguments": arguments, "argumentsHash": digest(arguments)})
            try:
                if name == "read_state":
                    failed_nodes = {
                        node_id: {"status": row.get("status"), "error": str(row.get("error") or "")[:400]}
                        for node_id, row in (live.get("nodes") or {}).items()
                        if row.get("status") == "failed"
                    }
                    active_nodes = [node_id for node_id, row in (live.get("nodes") or {}).items()
                                    if row.get("status") in {"running", "pending"}]
                    facts = {key: live[key] for key in (
                        "nodeCount", "readyCount", "retainedCount", "failedCount", "activeCount",
                        "sceneCount", "shotCount", "style", "budget", "runId",
                    ) if key in live}
                    facts["failedNodes"] = failed_nodes
                    facts["activeNodes"] = active_nodes
                elif name == "read_plan":
                    raw_plan = handlers["read_plan"]()
                    rows = raw_plan["nodes"] if isinstance(raw_plan, dict) else raw_plan
                    edges = raw_plan.get("edges", []) if isinstance(raw_plan, dict) else []
                    by_artifact = raw_plan.get("byArtifact") if isinstance(raw_plan, dict) else None
                    if by_artifact is None:
                        by_artifact = {}
                        for row in rows:
                            if isinstance(row, dict) and row.get("artifact"):
                                by_artifact[row["artifact"]] = by_artifact.get(row["artifact"], 0) + 1
                    facts = {
                        "plan": [], "edges": edges[:200], "byArtifact": by_artifact,
                        "nodeCount": live.get("nodeCount", len(rows)), "truncated": False,
                    }
                    budget = max(profile.input_tokens // 3, 4096)
                    for row in rows[:200]:
                        facts["plan"].append(row)
                        if json_bytes(facts) > budget:
                            facts["plan"].pop()
                            break
                    facts["truncated"] = len(facts["plan"]) < facts["nodeCount"]
                elif name == "read_artifact":
                    result = handlers[name](nodeId=arguments["nodeId"])
                    emit({"kind": "artifact", "nodeId": result["nodeId"], "runId": result.get("runId"),
                          **({"node": result["node"]} if "node" in result else {}),
                          **({"previousPlan": True} if result.get("previousPlan") else {})})
                    record = result.get("record", {})
                    raw = json.dumps(record.get("value"), ensure_ascii=False)
                    offset = int(arguments.get("offset") or 0)
                    limit = min(int(arguments.get("limit") or 6000), max(2000, profile.input_tokens // 4))
                    excerpt = raw[offset:offset + limit]
                    facts = {key: value for key, value in result.items() if key != "record"}
                    facts.update({key: record[key] for key in ("status", "type", "seconds", "costCny", "cacheHit") if key in record})
                    facts.update(
                        excerpt=excerpt, offset=offset, totalChars=len(raw),
                        truncated=(offset + len(excerpt)) < len(raw),
                        nextOffset=(offset + len(excerpt)) if (offset + len(excerpt)) < len(raw) else None,
                        error=str(record.get("error") or "")[:1500],
                    )
                elif name == "search_project":
                    facts = handlers[name](**arguments)
                    if isinstance(facts, dict) and facts.get("sources"):
                        emit({"kind": "sources", "sources": facts["sources"]})
                elif name == "save_director_note":
                    if memory_writes >= 3:
                        facts = {"ok": False, "error": "本轮记录的导演备忘过多，请合并表达后重试。"}
                    else:
                        facts = handlers[name](**arguments)
                        memory_writes += 1
                        if isinstance(facts, dict) and facts.get("ok"):
                            emit({"kind": "memory", **{k: v for k, v in facts.items() if k != "ok"}})
                else:
                    facts = handlers[name](**arguments)
            except Exception as exc:
                if blocked_type is not ValueError and isinstance(exc, blocked_type):
                    blocked_count += 1
                    if blocked_count >= 2 or round_no == profile.rounds:
                        raise
                    facts = {"ok": False, "blocked": True, "error": str(exc),
                             "hint": "这是系统硬红线，无法绕过。请向用户说明原因，不要尝试写入越权备忘。"}
                elif isinstance(exc, ValueError):
                    facts = {"ok": False, "error": str(exc), "hint": "请检查参数（如 nodeId 或备忘录字段）后重试。"}
                else:
                    raise
            if ignored_calls:
                facts["ignoredToolCalls"] = ignored_calls
            assistant_calls.append(redact(item["call"], credential=credential))
            tool_messages.append({"role": "tool", "tool_call_id": item["call"]["id"],
                                  "content": json.dumps(redact(facts, credential=credential), ensure_ascii=False)})
        exchange.extend([
            {"role": "assistant", "content": content.strip() or None, "tool_calls": assistant_calls},
            *tool_messages,
        ])
    if empty_rounds:
        emit({"kind": "answer", "reply": "这次模型没有返回可执行内容（可能达到输出上限被截断）。请重试，或把要求拆短一点再发。"})
        return
    emit({"kind": "answer", "reply": "已查阅现有记录。请指定最想处理的一个产物，我再给出下一步计划。"})
