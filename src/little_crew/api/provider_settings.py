"""模型供应商设置 API（2026-11-25）：**内置目录 + 自定义模型 API** 的后端。

对应设置页「模型 API」：第三方模型提供商（内置目录，含 20+ 家 OpenAI 兼容厂商）
与自定义模型 API（任意兼容厂商 / 本机推理服务）。

四条边界：
1 **只登记凭据变量名**：`apiKeyEnv` 写进用户供应商配置，
   key 值写入仓库外的凭据文件（复用 `/v1/settings` 的 credentials 机制）；
2 **不猜字段**：缺 baseUrl/protocol/模型 → 明确报错，不静默补默认值；
3 **探测不越权**：拉取模型列表只允许 http/https，拒绝云元数据地址与重定向，
   读取上限 1 MB、超时 6 秒；
4 **坏条目不影响文件**：保存先整体校验，再原子写；失败不改原文件。
"""
from __future__ import annotations

from little_crew.runtime import probe_http
from little_crew.models.native_protocols import FAMILIES, checked_base, check_model, REGIONS
import json
import re
import socket
import ssl
import tempfile
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlsplit

from little_crew.config import env_value
from little_crew.models.custom_providers import TASK_ALIASES, read_path, resolve_path
from little_crew.models.providers_builtin import PROTOCOLS, VENDORS, api_88_origin, describe_vendors, provider_base_url, vendor as _vendor

__all__ = ["read_providers", "save_provider", "probe_models"]

_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_KEY_ENV = re.compile(r"[A-Z][A-Z0-9_]{0,80}_API_KEY")
_MAX_READ = 1024 * 1024
_LOCK = threading.Lock()
_MODEL_OVERRIDES = {
    "size", "capability", "bodyTemplate", "responsePath", "responseB64Path",
    "path", "method", "asyncTask", "statusPath", "artifactKind", "kind",
    "isLocal", "serialOnly", "insecureTls", "userAgent", "notes", "license",
}


def _url(value: Any, *, field: str = "API 地址") -> str:
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"请填写{field}。")
    try:
        parsed = urlsplit(text)
    except ValueError as exc:
        raise ValueError(f"{field}格式无效。") from exc
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"{field}须为 http/https 地址。")
    if parsed.port == 0 or "@" in parsed.netloc or parsed.query or parsed.fragment:
        raise ValueError(f"{field}中不能包含账号、查询参数或片段。")
    return text.rstrip("/")


def _credential_matches(name: str, base: str, protocol: str, providers) -> bool:
    """An existing secret is usable only at its configured provider endpoint."""
    def matches(url, scheme):
        if origin := api_88_origin(base):
            return api_88_origin(url) == origin
        return provider_base_url(url.rstrip("/"), scheme) == provider_base_url(base, protocol)

    bound = False
    for row in providers:
        vendor = _vendor(row.get("vendor")) if row.get("vendor") else None
        if (row.get("apiKeyEnv") or (vendor.key_env if vendor else None)) != name:
            continue
        bound = True
        if matches(row.get("baseUrl") or (vendor.base_url if vendor else ""),
                   row.get("protocol") or (vendor.protocol if vendor else "")):
            return True
    return not bound and any(v.key_env == name and v.base_url and matches(v.base_url, v.protocol)
                             for v in VENDORS.values())


def _file() -> tuple[Path, dict[str, Any]]:
    path = resolve_path()
    source = read_path()
    if not source.is_file():
        return path, {"version": 2, "providers": []}
    try:
        data = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"供应商配置文件不可读：{type(exc).__name__}") from exc
    if not isinstance(data, dict):
        raise ValueError("供应商配置文件顶层必须是对象。")
    if not isinstance(data.get("providers"), list):
        raise ValueError("供应商配置文件缺少 providers 数组。")
    return path, data


def _atomic_write(path: Path, data: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=".providers-", suffix=".tmp", delete=False) as file:
            temporary = Path(file.name)
            json.dump(data, file, ensure_ascii=False, indent=2)
            file.write("\n")
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _normalize(raw: Mapping[str, Any], *, providers: list[Mapping[str, Any]]) -> dict[str, Any]:
    pid = str(raw.get("id") or "").strip()
    if not _ID.fullmatch(pid):
        raise ValueError("供应商 id 只能是小写字母/数字/短横线，长度 1–64。")
    if any(str(item.get("id")) == pid for item in providers):
        # 更新而非新增：允许同 id（在原位置替换）
        pass
    vid = str(raw.get("vendor") or "").strip()
    vendor = _vendor(vid) if vid else None
    if vid and vendor is None:
        raise ValueError(f"未知内置供应商 vendor={vid!r}（可留空，走自定义）。")
    display = str(raw.get("displayName") or (vendor.display_name if vendor else pid)).strip()
    base = str(raw.get("baseUrl") or (vendor.base_url if vendor else "")).strip()
    if not base:
        raise ValueError(f"请填写 API 地址（供应商 {display} 没有默认地址）。")
    base = _url(base)
    protocol = str(raw.get("protocol") or (vendor.protocol if vendor else "")).strip()
    if protocol not in PROTOCOLS:
        raise ValueError(f"不支持的协议 {protocol!r}；可用：{sorted(PROTOCOLS)}")
    base = checked_base(protocol, provider_base_url(base, protocol))
    if protocol in FAMILIES and (raw.get("insecureTls") or raw.get("isLocal")):
        raise ValueError("原生协议只允许安全云端连接")
    key_env = str(raw.get("apiKeyEnv") or (vendor.key_env if vendor else "")
                  or f"CUSTOM_{re.sub(r'[^A-Z0-9]', '_', pid.upper())}_API_KEY").strip()
    if not _KEY_ENV.fullmatch(key_env) and not (vendor and key_env == vendor.key_env):
        raise ValueError("凭据变量名须形如 XXX_API_KEY（大写字母/数字/下划线）。")
    models_raw = raw.get("models")
    if not isinstance(models_raw, list) or not models_raw:
        raise ValueError("请至少添加一个模型。")
    models: list[dict[str, Any]] = []
    for item in models_raw:
        if not isinstance(item, Mapping) or not str(item.get("id") or "").strip():
            raise ValueError("每个模型都要有 id。")
        mid = str(item["id"]).strip()
        task = str(item.get("task") or "").strip().lower()
        from little_crew.models.custom_providers import _task_kind

        try:
            _task_kind(task)
        except ValueError as exc:
            raise ValueError(f"模型 {mid}：{exc}") from exc
        if protocol in FAMILIES:
            check_model(protocol, mid, task)
            if len(pid) + len(mid) > 144:
                raise ValueError("供应商和模型 ID 过长")
            if protocol.startswith("bailian") and task.startswith("video.") and ".maas.aliyuncs.com/" not in base:
                raise ValueError("百炼视频需要业务空间专属地址")
            cap = item.get("capability", {})
            if not isinstance(cap, dict):
                raise ValueError("模型能力格式无效")
            lo, hi = FAMILIES[protocol].duration
            minimum, maximum = cap.get("min_duration_s", lo), cap.get("max_duration_s", hi)
            if task.startswith("video.") and (type(minimum) is not int or type(maximum) is not int or
                                                not lo <= minimum <= maximum <= hi):
                raise ValueError(f"视频时长需在 {lo}–{hi} 秒范围内")
            if task.startswith("video.") and (not isinstance(cap.get("video_modes", []), list) or
                    any(m not in FAMILIES[protocol].tasks for m in cap.get("video_modes", []))):
                raise ValueError("该厂商协议不支持选中的视频模式")
            if any(key in item for key in _MODEL_OVERRIDES - {"capability", "serialOnly", "notes"}):
                raise ValueError("原生模型不能覆盖地址、认证或请求模板")
            if any(entry["id"] == mid for entry in models):
                raise ValueError("同一连接的模型 ID 重复")
        model = {"id": mid, "task": task}
        for key in _MODEL_OVERRIDES:
            if key in item:
                model[key] = item[key]
        if "insecureTls" in model and type(model["insecureTls"]) is not bool:
            raise ValueError("insecureTls 须为布尔值")
        if "serialOnly" in model and type(model["serialOnly"]) is not bool:
            raise ValueError(f"模型 {mid} 的 serialOnly 须为布尔值")
        capability = model.get("capability")
        if isinstance(capability, Mapping):
            for field in ("context_tokens","max_input_tokens","max_output_tokens"):
                if field in capability and (type(capability[field]) is not int or not 1 <= capability[field] <= 10_000_000):
                    raise ValueError("模型上下文和输入输出上限须为正整数，最多 1000 万")
        if isinstance(capability, Mapping) and "native_audio" in capability and type(capability["native_audio"]) is not bool:
            raise ValueError(f"模型 {mid} 的原生音频能力须为布尔值")
        if isinstance(capability, Mapping) and "video_modes" in capability:
            modes = capability["video_modes"]
            if not isinstance(modes, list) or any(mode not in _VIDEO_MODES for mode in modes):
                raise ValueError(f"模型 {mid} 的视频能力类型无效")
        if protocol == "custom.request":
            missing = [key for key in ("path", "bodyTemplate", "responsePath")
                       if not str(model.get(key) or "").strip()]
            if missing:
                raise ValueError(
                    f"模型 {mid} 走自定义请求，需要填写端口字段：{', '.join(missing)}")
        models.append(model)
    allowed = raw.get("allowedAgents") or []
    if not isinstance(allowed, list) or not all(isinstance(x, str) for x in allowed):
        raise ValueError("allowedAgents 必须是字符串数组。")
    provider: dict[str, Any] = {
        "id": pid,
        "displayName": display,
        "baseUrl": base,
        "protocol": protocol,
        "apiKeyEnv": key_env,
        "allowedAgents": allowed,
        "models": models,
    }
    if "insecureTls" in raw and type(raw["insecureTls"]) is not bool:
        raise ValueError("insecureTls 须为布尔值")
    if vid:
        provider["vendor"] = vid
    for key in ("notes", "insecureTls", "userAgent", "responseB64Path", "license"):
        if key in raw and raw[key] not in (None, "", {}, []):
            provider[key] = raw[key]
    return provider


def _models_seen(providers: list[Mapping[str, Any]], *, skip_id: str = "") -> dict[str, str]:
    out: dict[str, str] = {}
    for provider in providers:
        if provider.get("protocol") in FAMILIES:
            continue
        if str(provider.get("id")) == skip_id:
            continue
        for model in provider.get("models") or ():
            if isinstance(model, Mapping) and model.get("id"):
                out[str(model["id"])] = str(provider.get("id"))
    return out


_TASK_SETTINGS_ALIASES = {
    "image.text_to_image": "image.t2i", "video.image_to_video": "video.i2v",
    "video.text_to_video": "video.t2v", "video.reference_to_video": "video.r2v",
}
_VIDEO_MODES = ("video.t2v", "video.i2v", "video.r2v")


def _model_catalog(*, with_custom: bool = False) -> list[dict[str, Any]]:
    from little_crew.models.registry import build_default_registry

    rows = []
    for spec in build_default_registry(with_custom=with_custom).all():
        task = _TASK_SETTINGS_ALIASES.get(spec.task.value, spec.task.value)
        row = {"id": spec.model_id, "displayName": spec.display_name, "task": task,
               "supportsVision": spec.task.domain == "vlm" or (spec.task.domain == "text" and spec.capability.supports_reference_image is True)}
        if task in _VIDEO_MODES:
            row["videoModes"] = [mode for mode in _VIDEO_MODES if mode == task or mode in (spec.capability.video_modes or ())]
        rows.append(row)
    if with_custom:
        from little_crew.runtime.canvas_models import registered_video_choices

        by_title = {row["displayName"]: row for row in rows}
        for choice in registered_video_choices():
            modes = choice["videoModes"]
            row = by_title.get(choice["title"])
            if row:
                row["videoModes"] = modes
            else:
                rows.append({"id": choice["menuTitle"], "displayName": choice["title"],
                             "task": modes[0], "videoModes": modes, "supportsVision": False})
    return rows


def _custom_rows() -> list[dict[str, Any]]:
    _, data = _file()
    rows = []
    for item in data.get("providers") or ():
        if not isinstance(item, Mapping):
            continue
        key_env = str(item.get("apiKeyEnv") or "")
        configured = bool(key_env and str(env_value(key_env, "") or "").strip())
        missing = []
        if api_88_origin(item.get("baseUrl") or ""):
            from little_crew.runtime.video_88api import PROFILES
            missing = [m["id"] for m in item.get("models", []) if isinstance(m, dict)
                       and str(m.get("task", "")).startswith("video.") and m.get("id") and m["id"] not in PROFILES]
        rows.append({key: value for key, value in item.items() if key != "apiKey"}
                    | {"keyConfigured": configured, "unsupportedVideo": missing})
    return rows


def read_providers() -> dict[str, Any]:
    path, data = _file()
    vendors = describe_vendors()
    for row in vendors:
        if family := FAMILIES.get(row["protocol"]):
            row.update(tasks=family.tasks, discovery=bool(family.catalog), duration=family.duration)
            if row["protocol"] in ("bailian.native", "bailian-image.native"):
                row.update(regions=REGIONS)
        row["keyConfigured"] = bool(row.get("keyEnv") and str(env_value(row["keyEnv"], "") or "").strip())
    order = lambda row: (str(row.get("displayName") or "").lower(), str(row.get("id") or ""))
    vendors = sorted(vendors, key=order)
    official = sorted([row for row in vendors if row.get("category") == "official"], key=order)
    return {
        "kind": "providers",
        "vendors": vendors,
        "officialVendors": official,
        "protocols": [{"id": key, "path": value.get("path", ""),
                       "task": value.get("task", ""),
                       "tasks": FAMILIES[key].tasks if key in FAMILIES else None,
                       **({"discovery": bool(FAMILIES[key].catalog), "duration": FAMILIES[key].duration}
                          if key in FAMILIES else {}),
                       "label": FAMILIES[key].label + " · 原生" if key in FAMILIES else {"openai.chat": "OpenAI 兼容 · 对话",
                                 "openai.images": "OpenAI 兼容 · 图像",
                                 "anthropic.messages": "Anthropic Messages",
                                 "gemini.generate": "Google Gemini",
                                 "custom.request": "自定义请求（图像/视频/音频）"}.get(key, key)}
                      for key, value in PROTOCOLS.items()],
        "tasks": sorted(TASK_ALIASES.keys()),
        "custom": _custom_rows(),
        "customPath": str(path),
        "models": _model_catalog(with_custom=True),
        "version": data.get("version", 2),
    }


def save_provider(body: Mapping[str, Any]) -> dict[str, Any]:
    raw = body.get("provider")
    remove = body.get("remove") is True
    if not isinstance(raw, Mapping):
        raise ValueError("缺少 provider 对象。")
    pid = str(raw.get("id") or "").strip()
    with _LOCK:
        path, data = _file()
        providers = [item for item in data.get("providers") or () if isinstance(item, Mapping)]
        if remove:
            kept = [item for item in providers if str(item.get("id")) != pid]
            if len(kept) == len(providers):
                raise ValueError(f"没有找到供应商 {pid!r}。")
            data["providers"] = kept
            _atomic_write(path, data)
            return read_providers()
        provider = _normalize(raw, providers=providers)
        name = provider["apiKeyEnv"]
        if (env_value(name, "") and not _credential_matches(name, provider["baseUrl"], provider["protocol"], providers)):
            raise ValueError("该密钥已绑定其他服务。请使用独立的凭据变量名。")
        seen = _models_seen(providers, skip_id=provider["id"])
        duplicated = [m["id"] for m in provider["models"] if m["id"] in seen]
        if duplicated and provider["protocol"] not in FAMILIES:
            raise ValueError(f"模型 id 已被其他供应商占用：{duplicated[0]!r}")
        replaced = False
        for index, item in enumerate(providers):
            if str(item.get("id")) == provider["id"]:
                providers[index] = provider
                replaced = True
                break
        if not replaced:
            providers.append(provider)
        data["providers"] = providers
        if not isinstance(data.get("version"), int):
            data["version"] = 2
        _atomic_write(path, data)

    key_saved = False
    key_error = ""
    api_key = str(body.get("apiKey") or "").strip()
    if api_key:
        try:
            from little_crew.api.settings import save_settings

            save_settings({"section": "credentials", "values": {provider["apiKeyEnv"]: api_key}})
            key_saved = True
        except Exception as exc:                            # noqa: BLE001
            key_error = str(exc)
    result = read_providers()
    result.update({"saved": provider, "keySaved": key_saved, "keyError": key_error})
    return result


def _fetch(url: str, headers: Mapping[str, str]) -> dict[str, Any]:
    parsed = urlsplit(url)
    hostname = parsed.hostname or ""
    if probe_http.blocked(hostname):
        raise ValueError("拒绝访问云元数据地址。")
    opener = probe_http.opener()
    try:
        with opener.open(urllib.request.Request(url, headers=dict(headers)), timeout=6) as response:
            payload = response.read(_MAX_READ + 1)
    except urllib.error.HTTPError as error:
        raise ValueError(f"接口返回 HTTP {error.code}（鉴权或路径可能不正确）。") from error
    except urllib.error.URLError as error:
        if isinstance(error.reason, socket.gaierror):
            raise ValueError("无法解析服务地址。") from error
        if isinstance(error.reason, ssl.SSLCertVerificationError):
            raise ValueError("服务 TLS 证书校验失败。") from error
        if isinstance(error.reason, PermissionError):
            raise ValueError("当前小剧组进程没有访问该服务的网络权限。") from error
        raise ValueError("无法连接服务地址。") from error
    except probe_http.AddressRejected:
        raise
    except (OSError, ValueError) as error:
        raise ValueError(f"请求失败：{type(error).__name__}") from error
    if len(payload) > _MAX_READ:
        raise ValueError("模型列表响应过大。")
    try:
        return json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("接口返回的不是 JSON（可能不是兼容服务）。") from error


def _detected_model(item: Mapping[str, Any], known: Mapping[str, Any]) -> dict[str, Any]:
    architecture = item.get("architecture")
    metadata = architecture if isinstance(architecture, Mapping) else {}
    capabilities = item.get("capabilities")
    capabilities = capabilities if isinstance(capabilities, Mapping) else {}

    def modalities(field: str) -> set[str]:
        values = item.get(field, metadata.get(field))
        return {value.lower() for value in values if isinstance(value, str)} if isinstance(values, list) else set()

    inputs, outputs = modalities("input_modalities"), modalities("output_modalities")
    reports_vision = "image" in inputs or capabilities.get("vision") is True or capabilities.get("image_input") is True
    task = str(item.get("task") or "").strip().lower()
    task = _TASK_SETTINGS_ALIASES.get(task, task)
    supplied_modes = item.get("video_modes") or item.get("tasks") or ()
    modes = {_TASK_SETTINGS_ALIASES.get(mode, mode) for mode in supplied_modes
             if isinstance(mode, str)} if isinstance(supplied_modes, (list, tuple)) else set()
    modes.update(mode for mode, flag in zip(_VIDEO_MODES, ("text_to_video", "image_to_video", "reference_to_video"))
                 if capabilities.get(flag) is True)
    modes = [mode for mode in _VIDEO_MODES if mode in modes]
    if task not in TASK_ALIASES:
        known_task = known.get("task", "")
        task = ""
        if "text" in outputs or reports_vision and not outputs:
            task = known_task if known_task.startswith(("text", "vlm")) else "text.complete"
        elif "image" in outputs:
            task = "image.edit" if inputs == {"image"} else "image.t2i"
        elif modes:
            task = known_task if known_task in modes else modes[0]
        elif "video" in outputs:
            task = "video.r2v" if "video" in inputs else "video.i2v" if "image" in inputs else "video.t2v"
        elif "audio" in outputs and capabilities.get("text_to_speech") is True:
            task = "audio.tts"
        elif "audio" in outputs and capabilities.get("music_generation") is True:
            task = "audio.music"
        elif not outputs or "audio" in outputs and known_task.startswith("audio"):
            task = known_task
    vision = task == "vlm.judge" or (task.startswith("text") and (reports_vision or (not inputs and known.get("supportsVision"))))
    result = {"task": task, "supportsVision": bool(vision)}
    info = item.get("model_info") if isinstance(item.get("model_info"),dict) else {}
    for field, names in {"contextTokens":("context_window","context_length","context_tokens"),
                         "maxInputTokens":("max_input_tokens","inputTokenLimit"),
                         "maxOutputTokens":("max_output_tokens","outputTokenLimit","max_completion_tokens")}.items():
        size = next((src[k] for src in (info,item,metadata) for k in names
                     if type(src.get(k)) is int and 0 < src[k] <= 10_000_000),None)
        if size:
            result[field]=size
    if task in _VIDEO_MODES:
        result["videoModes"] = [mode for mode in _VIDEO_MODES if mode == task or mode in modes or mode in known.get("videoModes", ())]
    return result


def probe_models(body: Mapping[str, Any]) -> dict[str, Any]:
    """拉取可用模型列表（只读；不写配置）。"""
    protocol = str(body.get("protocol") or "").strip()
    if protocol not in PROTOCOLS:
        return {"ok": False, "error": f"不支持的协议 {protocol!r}"}
    try:
        base = checked_base(protocol, _url(body.get("baseUrl")))
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    key_env = str(body.get("apiKeyEnv") or "").strip()
    key = str(body.get("apiKey") or "").strip()
    if key_env and not key:
        valid_name = _KEY_ENV.fullmatch(key_env) or any(v.key_env == key_env for v in VENDORS.values())
        if not valid_name:
            return {"ok": False, "error": "无效的供应商凭据变量。"}
        if _credential_matches(key_env, base, protocol, _file()[1].get("providers", [])):
            key = str(env_value(key_env, "") or "").strip()
        elif env_value(key_env, ""):
            return {"ok": False, "error": "当前地址未绑定此密钥，请检查服务地址或直接填写新密钥。"}
    headers: dict[str, str] = {"Accept": "application/json"}
    if protocol in FAMILIES:
        from little_crew.api.native_catalog import directory
        try:
            data = directory(protocol, base, key, _fetch)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
    elif origin := api_88_origin(base):
        url = origin + "/v1/models"
        if key:
            headers["Authorization"] = f"Bearer {key}"
    elif protocol.startswith("openai"):
        url = base + "/models"
        if key:
            headers["Authorization"] = f"Bearer {key}"
    elif protocol == "anthropic.messages":
        url = base.removesuffix("/v1") + "/v1/models"
        headers["anthropic-version"] = "2023-06-01"
        if key:
            headers["x-api-key"] = key
    elif protocol == "gemini.generate":
        url = base + "/v1beta/models"
        if key:
            headers["x-goog-api-key"] = key
    else:
        return {"ok": False, "error": "该协议暂不支持拉取模型列表。"}
    try:
        if protocol not in FAMILIES:
            data = _fetch(url, headers)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    rows = data.get("data") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        rows = data.get("models") if isinstance(data, dict) else None
    known = {row["id"]: row for row in _model_catalog(with_custom=True)}
    if api_88_origin(base) and "88api-minimax-h3" in known:
        known["minimax-h3"] = known["88api-minimax-h3"]
    detected: dict[str, dict[str, Any]] = {}
    for item in rows or ():
        if not isinstance(item, Mapping):
            continue
        mid = str(item.get("id") or item.get("name") or "").strip()
        if mid.startswith("models/"):
            mid = mid.split("/", 1)[1]
        if mid and mid not in detected:
            detected[mid] = _detected_model(item, known.get(mid, {}))
            if api_88_origin(base) and mid == "minimax-h3":
                detected[mid]["videoModes"] = ["video.t2v", "video.i2v"]
                if detected[mid]["task"] not in detected[mid]["videoModes"]:
                    detected[mid]["task"] = "video.t2v"
    ids = list(detected) if protocol in FAMILIES else list(detected)[:500]
    return {"ok": True, "models": ids, "details": {mid: detected[mid] for mid in ids}, "count": len(detected)}
