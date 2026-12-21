"""Translate chat turns and tool results at the model boundary."""
from __future__ import annotations

import json
from uuid import uuid4

GOOGLE = ("google.native", "gemini.generate")
ANTHROPIC = "anthropic.messages"
RESPONSES = "openai.responses"
BEDROCK = "bedrock.native"
STRUCTURED = (*GOOGLE, ANTHROPIC, RESPONSES, BEDROCK)


def headers(wire, key):
    if wire == ANTHROPIC:
        return {"x-api-key": key, "anthropic-version": "2023-06-01"}
    if wire in GOOGLE:
        return {"x-goog-api-key": key}
    return {"Authorization": "Bearer " + key}


def _blocks(content, wire):
    result = []
    for item in content if isinstance(content, list) else [{"type": "text", "text": content or ""}]:
        if item.get("type") == "text":
            text = item["text"]
            result.append({"text": text} if wire in GOOGLE else
                          {"type": "input_text" if wire == RESPONSES else "text", "text": text})
        elif item.get("type") == "image_url":
            url = item["image_url"]["url"]
            if not url.startswith("data:image/") or ";base64," not in url:
                raise ValueError("视觉模型只接收已导入的图片")
            mime, data = url[5:].split(";base64,", 1)
            if wire in GOOGLE:
                result.append({"inlineData": {"mimeType": mime, "data": data}})
            elif wire == ANTHROPIC:
                result.append({"type": "image", "source": {"type": "base64", "media_type": mime, "data": data}})
            else:
                result.append({"type": "input_image", "image_url": url})
        else:
            raise ValueError("当前协议无法传输该内容类型")
    return result


def _converse(body, model):
    request = encode(ANTHROPIC, body, model)
    messages = []
    for msg in request["messages"]:
        content = []
        for item in msg["content"]:
            if item["type"] == "text":
                content.append({"text": item["text"]})
            elif item["type"] == "image":
                source = item["source"]
                content.append({"image": {"format": source["media_type"].split("/")[-1],
                                          "source": {"bytes": source["data"]}}})
            elif item["type"] == "tool_use":
                content.append({"toolUse": {"toolUseId": item["id"], "name": item["name"], "input": item["input"]}})
            else:
                content.append({"toolResult": {"toolUseId": item["tool_use_id"], "content": [{"text": item["content"]}]}})
        messages.append(dict(role=msg["role"], content=content))
    data = {"messages": messages, "inferenceConfig": {"maxTokens": request["max_tokens"]}}
    if request.get("system"):
        data["system"] = [{"text": request["system"]}]
    if request.get("tools"):
        data["toolConfig"] = {"tools": [{"toolSpec": {"name": tool["name"], "description": tool["description"],
            "inputSchema": {"json": tool["input_schema"]}}} for tool in request["tools"]]}
    return data


def encode(wire, body, model):
    if wire == BEDROCK:
        return _converse(body, model)
    if wire not in STRUCTURED:
        return body
    messages = body["messages"]
    system = "\n".join(str(m["content"]) for m in messages if m["role"] in ("system", "developer"))
    schema = body.get("response_format", {}).get("type") == "json_object"
    tools = [x["function"] for x in body.get("tools", [])]
    tokens = body.get("max_completion_tokens") or body.get("max_tokens") or 4096
    turns, names = [], {}
    for m in messages:
        role, content = m["role"], m.get("content")
        if role in ("system", "developer"):
            continue
        if role == "tool":
            call_id = m["tool_call_id"]
            if wire == RESPONSES:
                turns.append(dict(type="function_call_output", call_id=call_id, output=content))
                continue
            role = "user"
            parts = ([dict(functionResponse=dict(name=names[call_id], response={"result": content}))]
                     if wire in GOOGLE else [dict(type="tool_result", tool_use_id=call_id, content=content)])
        else:
            parts = _blocks(content, wire) if content else []
        if wire == RESPONSES and parts:
            turns.append(dict(role=role, content=content if role == "assistant" else parts))
        for call in m.get("tool_calls") or ():
            fn, call_id = call["function"], call["id"]
            name = names[call_id] = fn["name"]
            if wire == RESPONSES:
                turns.append(dict(type="function_call", call_id=call_id, name=name, arguments=fn["arguments"]))
            elif wire == ANTHROPIC:
                parts.append(dict(type="tool_use", id=call_id, name=name, input=json.loads(fn["arguments"])))
            else:
                part = dict(functionCall=dict(name=name, args=json.loads(fn["arguments"])))
                if call.get("thoughtSignature"):
                    part["thoughtSignature"] = call["thoughtSignature"]
                parts.append(part)
        if wire == RESPONSES or not parts:
            continue
        field = "parts" if wire in GOOGLE else "content"
        role = "model" if wire in GOOGLE and role == "assistant" else role
        if turns and turns[-1]["role"] == role:
            turns[-1][field].extend(parts)
        else:
            turns.append({"role": role, field: parts})
    if wire == RESPONSES:
        result = dict(model=model, input=turns, store=False, max_output_tokens=tokens)
        if system:
            result["instructions"] = system
        if schema:
            result["text"] = {"format": {"type": "json_object"}}
        if tools:
            result["tools"] = [dict(type="function", **fn, strict=False) for fn in tools]
    elif wire == ANTHROPIC:
        result = dict(model=model, messages=turns, max_tokens=tokens)
        if schema:
            system += "\nReturn one valid JSON object only."
        if system:
            result["system"] = system
        if tools:
            result["tools"] = [dict(name=f["name"], description=f.get("description", ""),
                                    input_schema=f["parameters"]) for f in tools]
    else:
        cfg = {"maxOutputTokens": tokens}
        if "temperature" in body:
            cfg["temperature"] = body["temperature"]
        if schema:
            cfg["responseMimeType"] = "application/json"
        result = dict(contents=turns, generationConfig=cfg)
        if system:
            result["systemInstruction"] = {"parts": [{"text": system}]}
        if tools:
            result["tools"] = [{"functionDeclarations": [
                dict(name=f["name"], description=f.get("description", ""), parametersJsonSchema=f["parameters"])
                for f in tools]}]
    return result


def decode(wire, response):
    if not isinstance(response, dict) or response.get("error"):
        raise ValueError("模型未返回有效结果")
    usage = response.get("usage") or response.get("usageMetadata") or {}
    sent = usage.get("input_tokens", usage.get("promptTokenCount", 0))
    received = usage.get("output_tokens", usage.get("candidatesTokenCount", 0))
    if wire == BEDROCK:
        parts = []
        for item in response["output"]["message"]["content"]:
            if "text" in item:
                parts.append(item)
            if "toolUse" in item:
                call = item["toolUse"]
                parts.append(dict(type="tool_use", id=call["toolUseId"], name=call["name"], input=call["input"]))
        sent, received = usage.get("inputTokens", 0), usage.get("outputTokens", 0)
        stop = response.get("stopReason")
    elif wire == RESPONSES:
        parts = [part for item in response.get("output", []) for part in
                 (item.get("content", []) if item.get("type") == "message" else [item])]
        stop = response.get("status")
    elif wire == ANTHROPIC:
        parts = response.get("content") or []
        stop = response.get("stop_reason")
    else:
        first = next(iter(response.get("candidates") or []), {})
        parts = first.get("content", {}).get("parts", [])
        stop = first.get("finishReason")
    text, calls = [], []
    for part in parts:
        if part.get("thought") or part.get("type") in ("reasoning", "thinking", "redacted_thinking"):
            continue
        if isinstance(part.get("text"), str):
            text.append(part["text"])
        if part.get("type") in ("tool_use", "function_call") or "functionCall" in part:
            fn = part.get("functionCall", part)
            args = fn.get("arguments", fn.get("input", fn.get("args", {})))
            calls.append({"index": len(calls), "type": "function",
                          "id": fn.get("call_id") or fn.get("id") or "call_" + uuid4().hex,
                          "function": {"name": fn["name"], "arguments": args if isinstance(args, str)
                                       else json.dumps(args, ensure_ascii=False)},
                          **({"thoughtSignature": part["thoughtSignature"]} if "thoughtSignature" in part else {})})
    if not calls and not text:
        raise ValueError("模型没有返回正文或工具调用，请核对模型能力和输出上限")
    if stop in ("MAX_TOKENS", "max_tokens", "incomplete"):
        raise ValueError("模型输出被截断，请调整输出上限")
    return {"model": response.get("model") or response.get("modelVersion"),
            "usage": {"prompt_tokens": sent, "completion_tokens": received,
                      "total_tokens": usage.get("totalTokenCount", sent + received)},
            "choices": [{"finish_reason": "tool_calls" if calls else "stop",
                         "message": {"content": "".join(text), **({"tool_calls": calls} if calls else {})}}]}
