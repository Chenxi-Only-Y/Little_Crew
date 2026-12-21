"""Normalize official model directories. No media jobs are submitted here."""
from urllib.parse import urlencode

from little_crew.models.native_protocols import FAMILIES, IM, T, I, V, SPEECH


def _normalize(item, wire):
    if wire == "azure-speech.native":
        return {"id": item.get("ShortName", ""), "task": SPEECH}
    mid = item.get("model") or item.get("id") or item.get("model_id") or item.get("name")
    if not isinstance(mid, str) or not mid.strip():
        return None
    if wire == "replicate.native":
        mid = f"{item.get('owner')}/{item.get('name')}"
    info = item.get("inference_metadata") or {}
    if not isinstance(info, dict):
        info = {}
    features = item.get("capabilities") or []
    flags = {k for k in features if isinstance(k, str)} if isinstance(features, list) else set()
    inputs = info.get("request_modality") or item.get("input_modalities") or []
    outputs = info.get("response_modality") or item.get("output_modalities") or []
    inputs = [x.lower() for x in inputs if isinstance(x, str)] if isinstance(inputs, list) else []
    outputs = [x.lower() for x in outputs if isinstance(x, str)] if isinstance(outputs, list) else []
    row = dict(item, id=mid.strip().removeprefix("models/"), input_modalities=inputs, output_modalities=outputs)
    if "VG" in flags or "video" in outputs:
        modes = [mode for kind, mode in (("text", T), ("image", I), ("video", V))
                 if kind in inputs and mode in FAMILIES[wire].tasks]
        if modes:
            row.update(task=modes[0], video_modes=modes)
    elif "IG" in flags or "image" in outputs:
        row.update(task=IM)
    elif "TTS" in flags or item.get("can_do_text_to_speech") is True:
        row.update(task=SPEECH)
    elif flags & {"VU", "TG"} or "text" in outputs or wire == "openai.responses":
        row.update(task="text.complete")
        if "VU" in flags and "image" not in inputs:
            inputs.append("image")
    return row


def directory(wire, base, key, fetch):
    family = FAMILIES[wire]
    if not family.catalog:
        raise ValueError("当前协议未提供可用的模型目录，请手动添加服务端模型 ID 并选择任务。")
    headers = {"Accept": "application/json"}
    if key:
        if wire in ("google.native", "imagen.native"):
            headers["x-goog-api-key"] = key
        elif wire == "azure-speech.native":
            headers["Ocp-Apim-Subscription-Key"] = key
        elif wire == "elevenlabs.native":
            headers["xi-api-key"] = key
        else:
            headers["Authorization"] = f"Bearer {key}"
    seen = {}
    token = None
    for page in range(1, 101):
        params = {}
        if wire in ("bailian.native", "bailian-image.native"):
            params = {"page_no": page, "page_size": 50}
        elif wire in ("google.native", "imagen.native"):
            params = {"pageSize": 100, **({"pageToken": token} if token else {})}
        elif token:
            params = {"cursor": token}
        result = fetch(base + family.catalog + ("?" + urlencode(params) if params else ""), headers)
        if isinstance(result, list):
            result = {"models": result}
        if not isinstance(result, dict):
            raise ValueError("模型目录响应格式无效")
        data = result.get("output") if wire in ("bailian.native", "bailian-image.native") else result
        if not isinstance(data, dict):
            raise ValueError("百炼目录未返回模型数据，请核对地域、业务空间和密钥权限")
        rows = data.get("models", data.get("data", data.get("results")))
        if not isinstance(rows, list):
            raise ValueError("服务端未返回模型列表，请手动添加模型 ID。")
        before = len(seen)
        for item in rows:
            if isinstance(item, dict) and (row := _normalize(item, wire)):
                seen[row["id"]] = row
        if wire in ("bailian.native", "bailian-image.native"):
            total = data.get("total")
            if isinstance(total, str) and total.isdecimal():
                total = int(total)
            complete = len(seen) >= total if isinstance(total, int) else len(rows) < 50
            if complete:
                break
        elif wire in ("google.native", "imagen.native"):
            token = data.get("nextPageToken")
            if not token:
                break
        elif wire == "replicate.native" and data.get("next"):
            from urllib.parse import parse_qs, urlsplit
            token = parse_qs(urlsplit(data["next"]).query).get("cursor", [""])[0]
            if not token:
                raise ValueError("模型目录翻页标记无效")
        else:
            break
        if len(seen) == before or len(seen) > 5000:
            raise ValueError("模型目录过大或分页重复，请按模型 ID 手动添加。")
    else:
        raise ValueError("模型目录超过 100 页，请直接添加模型 ID。")
    return {"data": list(seen.values())}
