"""Local workbench configuration, backed by the existing dotenv files."""

from __future__ import annotations

import hashlib
import json
import os
import re
import socket
import tempfile
import threading
import urllib.error
import urllib.request
from ipaddress import ip_address
from pathlib import Path
from time import monotonic
from typing import Any, Mapping
from urllib.parse import urlsplit

from little_crew.api.local_services import (
    COMFY_HOME, SPEECH_ARGS, SPEECH_PROGRAM, Program, RunningService, can_launch, launch, listening_ports, local_host,
    local_port_free, open_editor, running_service, validate_args, validate_path,
)
from little_crew.config import describe, env_path, local_service_setting, repo_root, secrets_path
from little_crew.models.custom_providers import load_custom_providers
from little_crew.models.http_image import (PROFILE_KEY, SERVICES_KEY, SERVICE_ID, image_profile_from_env, image_service_key,
                                          image_services, read_image_profile, validate_image_profile)

_SERVICES = {
    "LOCAL_GEN_ENDPOINT": ("出图服务", "", "", ("/health", "/")),
    "COMFYUI_ENDPOINT": ("ComfyUI", "节点图、白模和 ControlNet", "http://127.0.0.1:8188", ("/system_stats",)),
    "BREEZE_TTS_ENDPOINT": ("配音服务", "兼容 /v1/audio/speech，返回 WAV", "", ("/health", "/")),
    "BLENDER_EXECUTABLE": ("Blender", "白模预演 · 本机程序", "", ()),
    "BLENDER_ENDPOINT": ("Blender 白模", "HTTP 白模预演", "", ("/v1/previs/health",)),
}
_LOCAL_GEN_ALIAS = "LITTLE_CREW_IMAGE_ENDPOINT"
_CONNECTION_KEYS = {"comfy": "COMFYUI_ENDPOINT", "speech": "BREEZE_TTS_ENDPOINT", "previs": "BLENDER_ENDPOINT"}
_KEYS = {
    "DEEPSEEK_API_KEY": ("DeepSeek", "剧本、分镜与其他文本任务"),
    "GLM_API_KEY": ("智谱 GLM", "文本推理与审读"),
    "MIMO_API_KEY": ("小米 MiMo", "文本推理与审读"),
    "DASHSCOPE_API_KEY": ("阿里云百炼", "千问文本、视觉判图、Wan 口型"),
    "SUDORELAY_API_KEY": ("Sudorelay", "云端出图"),
    "LOCAL_GEN_API_KEY": ("出图服务密钥", "服务端启用密钥验证时填写"),
    "BLENDER_API_KEY": ("Blender 白模密钥", "HTTP 白模服务启用 Bearer 鉴权时填写"),
}
_LOCK = threading.Lock()


def _keys() -> dict[str, tuple[str, str]]:
    from little_crew.models.providers_builtin import VENDORS
    result = dict(_KEYS)
    for vendor in VENDORS.values():
        if vendor.key_env:
            result.setdefault(vendor.key_env, (vendor.display_name, "供应商密钥"))
    specs, _ = load_custom_providers()
    for spec in specs:
        for backend in spec.backends:
            name = backend.api_key_env
            if re.fullmatch(r"[A-Z][A-Z0-9_]{0,80}_API_KEY", name or ""):
                result.setdefault(name, (spec.display_name, "自定义供应商"))
    for item in image_services()["items"]:
        if item["profile"]["authHeader"]:
            result[image_service_key(item["id"])] = (item["profile"]["name"], "填写该出图服务的鉴权密钥")
    return result


def _address(value: str) -> str:
    if not value:
        return ""
    try:
        parsed = urlsplit(value)
        if (parsed.scheme in ("http", "https") and parsed.hostname and parsed.port != 0
                and "@" not in parsed.netloc and not parsed.query and not parsed.fragment
                and not any(character.isspace() or character in "\\?#" for character in value)):
            return value.rstrip("/")
    except ValueError:
        pass
    raise ValueError("请输入 HTTP 或 HTTPS 服务地址，地址中不得包含账号、查询参数或片段。")


def _safe_address(value: str) -> str:
    try:
        return _address(value)
    except ValueError:
        return ""


def _blender_path(value: str) -> str:
    if value:
        path = Path(validate_path(value))
        if path.is_dir():
            path = path / ("blender.exe" if os.name == "nt" else "blender")
        if (not path.is_absolute() or value.startswith(("\\\\", "//")) or '"' in value
                or path.name.lower() not in {"blender", "blender.exe"}):
            raise ValueError("请输入本机 Blender 可执行文件的绝对路径。")
        return str(path)
    return ""


def _can_start(key: str, program: Program, address: str) -> bool:
    if key == "BLENDER_ENDPOINT":
        try:
            return not address and bool(program.path) and Path(_blender_path(program.path)).is_file()
        except ValueError:
            return False
    try:
        return (not address or local_host(urlsplit(address).hostname or "")) and can_launch(key, program)
    except ValueError:
        return False


def _comfy_home(value: str) -> str:
    return validate_path(value)


def _argument_string(value: str) -> str:
    try:
        return json.dumps(validate_args(json.loads(value)), ensure_ascii=True) if value else ""
    except json.JSONDecodeError as error:
        raise ValueError("启动参数须为字符串列表。") from error


def _program(key: str, item: dict | None = None) -> Program:
    if key == "COMFYUI_ENDPOINT":
        return Program(local_service_setting(COMFY_HOME, "")[2])
    if key == "BREEZE_TTS_ENDPOINT":
        path = local_service_setting(SPEECH_PROGRAM, "")[2]
        args = json.loads(local_service_setting(SPEECH_ARGS, "[]")[2])
        return Program(path, tuple(args))
    if key == "BLENDER_ENDPOINT":
        return Program(local_service_setting("BLENDER_EXECUTABLE", "")[2])
    item = item or next((row for row in image_services()["items"] if row["id"] == key), {})
    return Program(item.get("programPath", ""), tuple(item.get("launchArgs", ())))


def _image_catalog(raw: Any) -> dict:
    if not isinstance(raw, dict) or not isinstance(raw.get("items"), list) or not isinstance(raw.get("defaultId"), str):
        raise ValueError("出图服务列表格式无效。")
    items = []
    ids = set()
    for item in raw["items"]:
        if not isinstance(item, dict):
            raise ValueError("出图服务格式无效。")
        key, address = item.get("id"), item.get("address")
        if not isinstance(key, str) or not re.fullmatch(SERVICE_ID, key) or key in ids:
            raise ValueError("出图服务编号无效或重复。")
        program = validate_path(item.get("programPath", ""))
        args = validate_args(item.get("launchArgs", []))
        if not isinstance(address, str) or len(address) > 4096 or not (address or program):
            raise ValueError("请填写出图程序路径。")
        ids.add(key)
        profile = validate_image_profile(item.get("profile"))
        models = item.get("models", [])
        if not isinstance(models, list):
            raise ValueError("出图模型列表无效。")
        if models and "{model}" not in profile["bodyTemplate"]:
            raise ValueError("同一连接登记多个模型时，请在 JSON 请求体中使用 {model}。")
        model_ids, model_names, extra = set(), {profile["model"]}, []
        for model in models:
            if not isinstance(model, dict):
                raise ValueError("出图模型格式无效。")
            model_id, name = model.get("id"), model.get("model")
            if not isinstance(model_id, str) or not re.fullmatch(r"[a-f0-9]{32}", model_id) or model_id in model_ids:
                raise ValueError("出图模型编号无效或重复。")
            name = name.strip() if isinstance(name, str) else ""
            if not name or len(name) > 256 or name in model_names or any(ord(c) < 32 or ord(c) == 127 for c in name):
                raise ValueError("请填写不同的出图模型名称。")
            model_ids.add(model_id)
            model_names.add(name)
            extra.append({"id": model_id, "model": name})
        items.append({"id": key, "address": _address(address), "profile": profile, "models": extra,
                      **({"programPath": program, "launchArgs": list(args)} if program else {})})
    default_id = raw["defaultId"]
    if (items and default_id not in ids) or (not items and default_id):
        raise ValueError("请选择默认出图服务。")
    return {"defaultId": default_id, "items": items}


def _catalog_revision(catalog: dict) -> str:
    return hashlib.sha256(json.dumps(catalog, sort_keys=True).encode()).hexdigest()


def _service_rows() -> list[dict[str, Any]]:
    rows = []
    for key, (title, description, default, _) in _SERVICES.items():
        aliases = (_LOCAL_GEN_ALIAS,) if key == "LOCAL_GEN_ENDPOINT" else ()
        source, setting, value = local_service_setting(key, default, *aliases)
        if source == "default" and not default:
            source = "unset"
        rows.append({"key": key, "title": title, "description": description, "default": default,
                     "value": value if key == "BLENDER_EXECUTABLE" else _safe_address(value),
                     "source": source, "setting": setting})
    return rows


def read_settings() -> dict[str, Any]:
    from little_crew.runtime.role_overrides import model_choices
    from little_crew.version import VERSION, desktop_build_id

    specs = _keys()
    catalog = image_services()
    credentials = [
        {"key": entry["key"], "title": specs[entry["key"]][0], "description": specs[entry["key"]][1],
         "source": entry["source"] if entry["value"] else "unset", "configured": bool(entry["value"])}
        for entry in describe(specs)
    ]
    rows = _service_rows()
    by_key = {row["key"]: row for row in rows}
    connections = [
        {"id": key, "kind": kind, "title": by_key[key]["title"], "address": by_key[key]["value"],
         "source": by_key[key]["source"], "locked": by_key[key]["source"] == "env"}
        for kind, key in _CONNECTION_KEYS.items() if by_key[key]["value"] or _program(key).path
    ]
    credential_by_key = {entry["key"]: entry for entry in credentials}
    for connection in connections:
        key = connection["id"]
        program = _program(key)
        path_key = {"comfy": COMFY_HOME, "speech": SPEECH_PROGRAM, "previs": "BLENDER_EXECUTABLE"}[connection["kind"]]
        connection.update(programPath=program.path, launchArgs=list(program.args),
                          programLocked=local_service_setting(path_key, "")[0] == "env",
                          canStart=not connection["locked"] and _can_start(key, program, connection["address"]))
        if connection["kind"] == "previs" and connection["address"]:
            connection["credential"] = credential_by_key["BLENDER_API_KEY"]
    for item in catalog["items"]:
        default = item["id"] == catalog["defaultId"]
        source = by_key["LOCAL_GEN_ENDPOINT"]["source"] if default else "file"
        program = _program(item["id"], item)
        connections.append({**item, "kind": "image", "title": item["profile"]["name"],
                            "source": source, "default": default,
                            "locked": default and (source == "env" or image_profile_from_env()),
                            "canStart": not (default and source == "env") and _can_start(item["id"], program, item["address"]),
                            "credential": credential_by_key.get(image_service_key(item["id"])) if item["profile"]["authHeader"] else None})
    build = desktop_build_id()
    return {
        **({"desktop": {"version": VERSION, "build": build}} if build else {}),
        "credentials": credentials,
        "services": rows,
        "connections": connections,
        "imageProfile": read_image_profile(),
        "imageProfileLocked": image_profile_from_env(),
        "imageServices": catalog,
        "imageServicesRevision": _catalog_revision(catalog),
        "textModels": model_choices(),
    }


def _write_env(path: Path, changes: Mapping[str, str]) -> None:
    content = path.read_text(encoding="utf-8-sig") if path.exists() else ""
    lines = content.splitlines()
    entries: dict[str, list[int]] = {key: [] for key in changes}
    for index, line in enumerate(lines):
        match = re.match(r"\s*(?:export\s+)?([A-Z][A-Z0-9_]*)\s*=", line)
        if match and match[1] in entries:
            entries[match[1]].append(index)
    for key, value in changes.items():
        line = f"{key}={value}" if key in {PROFILE_KEY, SERVICES_KEY, SPEECH_ARGS} else (f'{key}="{value}"' if value else f"{key}=")
        if entries[key]:
            lines[entries[key][-1]] = line
        else:
            lines.append(line)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=".little-crew-", suffix=".tmp", delete=False) as file:
            temporary = Path(file.name)
            file.write("\n".join(lines) + "\n")
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _save_connection(body: Mapping[str, Any]) -> dict[str, Any]:
    change = body.get("connection")
    if not isinstance(change, dict):
        raise ValueError("请选择要保存的连接。")
    kind, key = change.get("kind"), change.get("id")
    remove = body.get("remove") is True
    if kind == "image" and isinstance(key, str) and re.fullmatch(SERVICE_ID, key):
        catalog = image_services()
        items = [item for item in catalog["items"] if item["id"] != key]
        if not remove:
            old = next((row for row in catalog["items"] if row["id"] == key), {})
            item = {field: change.get(field) for field in ("id", "address", "profile")}
            if "programPath" in change:
                program = Program(validate_path(change["programPath"]), validate_args(change.get("launchArgs", [])))
                item.update(programPath=program.path, launchArgs=list(program.args),
                            address=old.get("address", "") if (not program.path or program == _program(key, old)) else "")
            elif old.get("programPath"):
                item.update(programPath=old["programPath"], launchArgs=old.get("launchArgs", []))
            item["models"] = change.get("models", [])
            index = next((i for i, row in enumerate(catalog["items"]) if row["id"] == key), len(items))
            items.insert(index, item)
        default_id = key if change.get("default") is True and not remove else catalog["defaultId"]
        if not any(item["id"] == default_id for item in items):
            default_id = items[0]["id"] if items else ""
        return save_settings({"section": "services", "values": {}, "imageServices": {"defaultId": default_id, "items": items},
                              "imageServicesRevision": body.get("imageServicesRevision")})
    if isinstance(kind, str) and kind in _CONNECTION_KEYS and key == _CONNECTION_KEYS[kind]:
        address = change.get("address")
        managed = "programPath" in change
        if not remove and not managed and (not isinstance(address, str) or not address.strip()):
            raise ValueError("请填写服务地址。")
        if remove and kind == "comfy":
            raise ValueError("ComfyUI 保留默认连接，可编辑程序路径。")
        values = {key: "" if remove else address} if not managed or remove else {}
        if managed or remove:
            path = "" if remove else validate_path(change["programPath"])
            args = () if remove else validate_args(change.get("launchArgs", []))
            program = Program(path, args if kind == "speech" else ())
            if not path and not remove and not _program(key).path and not (kind == "comfy" and address):
                raise ValueError("请填写程序路径。")
            if kind == "comfy":
                values[COMFY_HOME] = path
            elif kind == "speech":
                values.update({SPEECH_PROGRAM: path, SPEECH_ARGS: json.dumps(args)})
            else:
                values["BLENDER_EXECUTABLE"] = path
            if kind == "comfy":
                # Editing a launch path must not erase a separately configured server.
                if address != local_service_setting(key, _SERVICES[key][2])[2]:
                    values[key] = address
            elif program != _program(key) or (kind == "previs" and path) or remove:
                values[key] = ""
        if kind == "comfy" and "comfyHome" in change:
            values[COMFY_HOME] = change["comfyHome"]
        return save_settings({"section": "services", "values": values})
    raise ValueError("连接类型或编号无效。")


def save_settings(body: Mapping[str, Any], *, resolved_program: tuple[str, Program] | None = None) -> dict[str, Any]:
    section = body.get("section")
    if section == "connections":
        return _save_connection(body)
    changes = body.get("values")
    if section not in ("credentials", "services") or not isinstance(changes, Mapping):
        raise ValueError("请选择要保存的设置及其字段。")
    keys = _keys() if section == "credentials" else _SERVICES.keys() | {COMFY_HOME, SPEECH_PROGRAM, SPEECH_ARGS}
    normalized: dict[str, str] = {}
    for key, raw in changes.items():
        if key not in keys or not isinstance(raw, str) or len(raw) > 4096 or any(ord(ch) < 32 for ch in raw):
            raise ValueError("存在不支持的设置字段或值。")
        value = raw.strip()
        if section == "credentials":
            if value:
                normalized[key] = value
        else:
            validators = {"BLENDER_EXECUTABLE": _blender_path, COMFY_HOME: _comfy_home,
                          SPEECH_PROGRAM: validate_path, SPEECH_ARGS: _argument_string}
            normalized[key] = validators.get(key, _address)(value)

    if "imageProfile" in body:
        if section != "services":
            raise ValueError("出图配置须随 HTTP 服务保存。")
        normalized[PROFILE_KEY] = json.dumps(validate_image_profile(body["imageProfile"]), ensure_ascii=True)

    catalog = None
    if "imageServices" in body:
        if section != "services" or PROFILE_KEY in normalized or "LOCAL_GEN_ENDPOINT" in normalized:
            raise ValueError("请使用同一个入口保存出图服务。")
        catalog = _image_catalog(body["imageServices"])

    if normalized or catalog is not None:
        with _LOCK:
            if section == "credentials":
                location = secrets_path()
                path = location.resolve()
                if not location.is_absolute() or path.is_relative_to(repo_root().resolve()):
                    raise ValueError("凭据文件须为仓库外的绝对路径。请检查 LC_SECRETS_FILE。")
                locked = {entry["key"] for entry in describe(normalized)
                          if entry["source"] in ("env", "file") and entry["value"]}
            else:
                path = env_path().resolve()
                allowed_roots = [repo_root().resolve()]
                custom_dir = str(os.environ.get("LITTLE_CREW_CONFIG_DIR") or "").strip()
                if custom_dir:
                    allowed_roots.append(Path(custom_dir).expanduser().resolve())
                if not any(path.is_relative_to(root) for root in allowed_roots):
                    raise ValueError("服务配置须保存在项目配置目录。")
                locked = {row["key"] for row in _service_rows() if row["source"] == "env"}
                locked.update(key for key in (COMFY_HOME, SPEECH_PROGRAM, SPEECH_ARGS) if local_service_setting(key, "")[0] == "env")
                if resolved_program:
                    key, program = resolved_program
                    if _program(key) != program:
                        raise ValueError("程序路径已修改，请重新启动。")
                if image_profile_from_env():
                    locked.add(PROFILE_KEY)
                if catalog is not None:
                    current = image_services()
                    # A stale settings tab must not overwrite another edit.
                    if "imageServicesRevision" in body and body["imageServicesRevision"] != _catalog_revision(current):
                        raise ValueError("出图服务已在别处修改，请刷新设置后重试。")
                    current_default = next((item for item in current["items"] if item["id"] == current["defaultId"]), None)
                    selected = next((item for item in catalog["items"] if item["id"] == catalog["defaultId"]), None)
                    # Secondary models do not alter the legacy project default or its environment lock.
                    default_fields = lambda row: (row["id"], row["address"], row["profile"]) if row else None
                    if default_fields(selected) != default_fields(current_default):
                        if {PROFILE_KEY, "LOCAL_GEN_ENDPOINT"} & locked:
                            raise ValueError("默认出图服务由进程环境指定，请在配置来源中修改。")
                        normalized["LOCAL_GEN_ENDPOINT"] = selected["address"] if selected else ""
                        normalized[PROFILE_KEY] = json.dumps(selected["profile"], ensure_ascii=True) if selected else ""
                    normalized[SERVICES_KEY] = json.dumps(catalog, ensure_ascii=True)
                secret = secrets_path().resolve()
                if path == secret or (path.is_file() and secret.is_file() and path.samefile(secret)):
                    raise ValueError("服务配置和凭据文件需要使用独立路径。")
                # Keep reading legacy files without letting a stale alias mask a UI reset.
                if "LOCAL_GEN_ENDPOINT" in normalized and not normalized["LOCAL_GEN_ENDPOINT"]:
                    normalized[_LOCAL_GEN_ALIAS] = ""
            if locked.intersection(normalized):
                raise ValueError("所选字段由优先级更高的配置覆盖，请在配置来源中修改。")
            try:
                _write_env(path, normalized)
            except (OSError, UnicodeError) as error:
                raise ValueError("无法保存设置，请检查配置文件权限和编码。") from error
    return read_settings()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _probe(status: str, message: str) -> dict[str, Any]:
    return {"status": status, "reachable": status in {"ready", "http_only"}, "message": message}


def _probe_errors(key: str, address: str, codes: list[int], refused: bool, resolution_failed: bool) -> dict:
    if any(code in (401, 403) for code in codes):
        return _probe("unauthorized", "服务已响应，但鉴权未通过。请检查服务密钥或访问权限。")
    if key == "BLENDER_ENDPOINT" and 503 in codes:
        return _probe("unready", "白模接口已响应，Blender 渲染端当前未就绪。")
    if any(code >= 500 for code in codes):
        return _probe("unready", f"服务已响应，但健康检查失败（HTTP {next(code for code in codes if code >= 500)}）。")
    if codes:
        return _probe("wrong_service", "地址上有 HTTP 响应，但预期的服务接口不可用。")
    if resolution_failed:
        return _probe("unreachable", "无法解析服务主机名，请检查填写的地址。")
    if refused or local_port_free(address):
        if local_host(urlsplit(address).hostname or ""):
            return _probe("offline", "本机这个地址暂时没有服务监听。请启动服务后再测试。")
        return _probe("offline", "目标地址拒绝连接。请检查服务是否已启动。")
    return _probe("unreachable", "连接超时或无法建立连接，请检查网络和服务状态。")


def _connection(key: Any) -> tuple[str, Program, dict]:
    if not isinstance(key, str):
        raise ValueError("请选择已登记的外置服务。")
    if key in _SERVICES:
        row = next(row for row in _service_rows() if row["key"] == key)
        program = _program(key)
        return row["value"], program, {}
    item = next((item for item in image_services()["items"] if item["id"] == key), None)
    if item is None:
        raise ValueError("请选择已登记的外置服务。")
    return _safe_address(item["address"]), _program(key, item), item


def _probe_address(key: str, value: str, item: dict) -> dict[str, Any]:
    from little_crew.config import env_value

    paths = _SERVICES[key][3] if key in _SERVICES else _SERVICES["LOCAL_GEN_ENDPOINT"][3]
    protocol = item.get("profile", {}).get("path") or ("/v1/audio/speech" if key == "BREEZE_TTS_ENDPOINT" else "")
    paths = tuple(path for path in paths if path != "/") + ((protocol,) if protocol else ()) + tuple(path for path in paths if path == "/")
    from little_crew.runtime import probe_http
    opener = probe_http.opener()
    headers = {}
    if key == "BLENDER_ENDPOINT" and (token := env_value("BLENDER_API_KEY")):
        headers["Authorization"] = f"Bearer {token}"
    if item and (header := item["profile"]["authHeader"]) and (token := env_value(image_service_key(key))):
        headers[header] = item["profile"]["authPrefix"] + token
    codes: list[int] = []
    refused = False
    resolution_failed = False
    for path in paths:
        try:
            with opener.open(urllib.request.Request(value + path, headers=headers), timeout=2) as response:
                if key in {"COMFYUI_ENDPOINT", "BLENDER_ENDPOINT"}:
                    data = json.loads(response.read(256 * 1024))
                    if key == "COMFYUI_ENDPOINT" and isinstance(data, dict) and isinstance(data.get("system"), dict) and isinstance(data.get("devices"), list):
                        return _probe("ready", "ComfyUI 已连接。")
                    if key == "BLENDER_ENDPOINT" and isinstance(data, dict) and data.get("ready") is True:
                        return _probe("ready", "白模接口已就绪，渲染时会调用 Blender。")
                    codes.append(response.status)
                elif path == "/":
                    return _probe("http_only", "HTTP 地址可访问，尚未确认生成接口。")
                else:
                    return _probe("ready", "服务已连接。")
        except urllib.error.HTTPError as error:
            if path == protocol and error.code == 405 and "POST" in error.headers.get("Allow", "").upper():
                return _probe("ready", "服务接口已连接。")
            codes.append(error.code)
        except urllib.error.URLError as error:
            refused |= isinstance(error.reason, ConnectionRefusedError)
            resolution_failed |= isinstance(error.reason, socket.gaierror)
        except (json.JSONDecodeError, UnicodeError):
            codes.append(200)
        except (OSError, ValueError):
            continue
    return _probe_errors(key, value, codes, refused, resolution_failed)


def comfy_settings(body=None):
    from little_crew.api.local_services import stop
    from little_crew.api.plugin_packages import plugin_request, plugin_status
    from little_crew.runtime import comfy_plugin as plugin, comfy_jobs
    managed = running_service(plugin.KEY)
    owned = bool(managed and managed.process.poll() is None)
    if body == {"action": "stop"}:
        if not owned:
            raise ValueError("此 ComfyUI 并非由小剧组启动，请在原程序中管理。")
        if plugin.status()["busy"] or not managed.address:
            raise ValueError("程序正在启动或处理任务，请稍后停止。")
        if managed.address != plugin.endpoint():
            raise ValueError("服务地址已变化，请先核对小剧组启动的进程。")
        queue = comfy_jobs._request(managed.address, "/queue")
        if queue.get("queue_running") != [] or queue.get("queue_pending") != []:
            raise ValueError("ComfyUI 队列还有工作，未停止服务。")
        stop(plugin.KEY)
        owned = managed.process.poll() is None
        if owned:
            raise ValueError("进程尚未退出，请检查本机程序。")
    elif body is not None:
        plugin.configure(plugin_request("comfy", body, plugin.status))
    return {**plugin_status("comfy", plugin.status()), "managed": owned,
            "programAvailable": owned or can_launch(plugin.KEY, _program(plugin.KEY))}


def director_service_ready(key: str) -> bool:
    """Read-only, loopback-only probe. An HTTP landing page is insufficient."""
    from little_crew.runtime.director_capabilities import local_endpoint
    from little_crew.runtime import comfy_workflows
    if key.startswith("comfyui:") and "/" in key:
        from little_crew.runtime.comfy_jobs import probe
        choice, mode = key.rsplit("/", 1)
        probe(choice, mode)
        return True
    if key.startswith(comfy_workflows.PREFIX):
        from little_crew.runtime.comfy_jobs import probe
        probe(key)
        return True
    if key == "COMFYUI_ENDPOINT":
        from little_crew.runtime.comfy_jobs import probe
        probe()
        return True
    if key == "h3":
        from little_crew.runtime.video_operator import _h3_url
        address, item, key = _h3_url(), {}, "LOCAL_GEN_ENDPOINT"
    else:
        address, _, item = _connection(key)
    return local_endpoint(address) and _probe_address(key, address, item)["status"] == "ready"


def test_service(key: Any) -> dict[str, Any]:
    value, program, item = _connection(key)
    if key == "BLENDER_EXECUTABLE" or (key == "BLENDER_ENDPOINT" and program.path and not value):
        path = _blender_path(value if key == "BLENDER_EXECUTABLE" else program.path)
        if path and Path(path).is_file():
            return _probe("ready", "已找到 Blender 程序。")
        return _probe("invalid", "找不到 Blender，请检查程序路径。")
    managed = running_service(key)
    if managed and managed.program == program and not managed.address:
        if managed.failure:
            return _probe("start_failed", managed.failure)
        return _probe("starting", "程序正在启动，等待识别服务接口。")
    if value:
        result = _probe_address(key, value, item)
        if key == "COMFYUI_ENDPOINT" and result["status"] == "ready":
            from little_crew.runtime import comfy_jobs, comfy_plugin
            if not comfy_plugin.enabled():
                return _probe("ready", "服务已连接，启用插件后可检测文生图工作流。")
            try:
                comfy_jobs.probe()
            except (ValueError, OSError) as exc:
                if len(comfy_plugin.choices()) > 1:
                    return _probe("ready", f"服务已连接。内置 SDXL 不可用，请在工作流列表检查已导入的模型。{exc}")
                return _probe("workflow_unavailable", f"服务已连接。{exc}")
            return _probe("ready", "服务已连接，SDXL 文生图工作流可用。")
        return result
    if program.path:
        return _probe("offline", "程序尚未连接，请点「启动」。")
    return _probe("invalid", "请先填写本机程序路径。")


def _save_resolved_address(key: str, program: Program, address: str) -> None:
    if key in _SERVICES:
        save_settings({"section": "services", "values": {key: address}}, resolved_program=(key, program))
        return
    catalog = image_services()
    item = next((row for row in catalog["items"] if row["id"] == key), None)
    if item is None:
        raise ValueError("出图连接已移除。")
    updated = {**catalog, "items": [dict(row, address=address) if row["id"] == key else row for row in catalog["items"]]}
    save_settings({"section": "services", "values": {}, "imageServices": updated,
                   "imageServicesRevision": _catalog_revision(catalog)}, resolved_program=(key, program))


def _await_connection(key: str, service: RunningService) -> None:
    from time import sleep

    failed_at = None
    try:
        while running_service(key) is service and _program(key) == service.program and monotonic() < service.deadline:
            _, _, item = _connection(key)
            ports = listening_ports(service.process.pid)
            if key == "COMFYUI_ENDPOINT" or os.name != "nt":
                ports.add(service.assigned_port)
            ports = sorted(ports, key=lambda p: (p != service.assigned_port, p))
            for port in ports:
                for host in ("127.0.0.1", "[::1]"):
                    address = f"http://{host}:{port}"
                    if local_port_free(address):
                        continue
                    result = _probe_address(key, address, item)
                    if result["status"] == "ready":
                        _save_resolved_address(key, service.program, address)
                        service.address = address
                        return
                    if result["status"] == "unauthorized":
                        service.failure = result["message"]
                        return
            if service.process.poll() is not None:
                # A script may hand off to a child server before it starts listening.
                failed_at = failed_at or monotonic()
                if monotonic() - failed_at > 8:
                    break
            sleep(0.8)
    except (OSError, ValueError) as error:
        service.failure = str(error)
        return
    service.failure = "启动后未发现可用服务接口，请查看 out/_service_logs 中的启动日志。"


def start_service(key: Any, out: Path) -> dict[str, Any]:
    if key in ("OPENFILM_DESKTOP", "BLENDER_DESKTOP"):
        if key == "OPENFILM_DESKTOP":
            from little_crew.runtime.openfilm_plugin import _desktop
            name, path = "OpenFilm", _desktop()
        else:
            from little_crew.agent.blender_plugin import executable
            name, path = "Blender", executable()
        if not path:
            raise ValueError(f"未检测到 {name} 桌面程序。")
        opened = open_editor(name, Path(path))
        return _probe("ready", f"已请求打开 {name}。" if opened else f"{name} 已在运行。")
    value, program, _ = _connection(key)
    if key == "BLENDER_ENDPOINT" and not value and program.path:
        if local_service_setting(key, "")[0] == "env":
            raise ValueError("此连接由部署环境管理。")
        opened = open_editor("Blender", Path(_blender_path(program.path)))
        return _probe("ready", "已请求打开 Blender。" if opened else "Blender 已在运行。")
    response = test_service(key)
    if response["status"] in {"ready", "starting", "unauthorized", "workflow_unavailable"}:
        return response
    if key == "BLENDER_ENDPOINT" or not program.path:
        raise ValueError("请先配置本机程序路径。")
    endpoint_key = key if key in _SERVICES else "LOCAL_GEN_ENDPOINT" if key == image_services()["defaultId"] else ""
    if endpoint_key and any(row["key"] == endpoint_key and row["source"] == "env" for row in _service_rows()):
        raise ValueError("当前连接地址由部署环境管理。")
    if value and not local_host(urlsplit(value).hostname or ""):
        raise ValueError("本机程序路径不能接管部署配置中的外部地址。")
    if key == "COMFYUI_ENDPOINT" and value and not local_port_free(value):
        raise ValueError("端口正在使用，未重复启动。请先确认 ComfyUI 地址。")
    service = launch(key, program, out)
    if service.failure:
        return _probe("start_failed", service.failure)
    threading.Thread(target=_await_connection, args=(key, service), name="local-service-discovery", daemon=True).start()
    return _probe("starting", "程序正在启动，等待识别服务接口。")

def _loopback(address: str) -> bool:
    try:
        value = ip_address(address)
        return value.is_loopback or bool(getattr(value, "ipv4_mapped", None) and value.ipv4_mapped.is_loopback)
    except ValueError:
        return False


def allow_api_origin(server: str, client: str, headers: Mapping[str, str], *, local_only: bool = False,
                     scheme: str = "http") -> bool:
    local = _loopback(server)
    if (local_only and not local) or (local and not _loopback(client)):
        return False
    authority = headers.get("Host", "")
    try:
        target = urlsplit("//" + authority)
        hostname = target.hostname or ""
        if (not hostname or target.netloc != authority or target.username is not None or target.port == 0
                or (local and hostname != "localhost" and not _loopback(hostname))):
            return False
        origin = headers.get("Origin")
        if origin:
            source = urlsplit(origin)
            if (source.scheme != scheme or source.netloc.lower() != authority.lower()
                    or source.path or source.query or source.fragment):
                return False
    except ValueError:
        return False
    if (headers.get("Sec-Fetch-Site") not in (None, "none", "same-origin")
            or headers.get("Forwarded") or headers.get("X-Forwarded-For")
            or headers.get("X-Forwarded-Host")):
        return False
    return True


def allow_settings_request(server: str, client: str, headers: Mapping[str, str], *, write: bool,
                           write_header: str = "X-Little-Crew-Settings",
                           local_only: bool = True, scheme: str = "http") -> bool:
    if not allow_api_origin(server, client, headers, local_only=local_only, scheme=scheme):
        return False
    if write:
        media_type = headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        return media_type == "application/json" and headers.get(write_header) == "1"
    return True
