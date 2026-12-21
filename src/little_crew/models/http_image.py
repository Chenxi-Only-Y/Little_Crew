"""Settings for the synchronous, user-configured HTTP image channel."""

import json
import os
import re
import sys
from urllib.parse import urlsplit

from little_crew.config import env_value, load_env, local_gen_endpoint
from little_crew.models.spec import Backend, BackendKind, TaskKind
from little_crew.models.template import render_body_template

PROFILE_KEY = "LOCAL_GEN_IMAGE_PROFILE"
SERVICES_KEY = "LOCAL_IMAGE_SERVICES"
LEGACY_SERVICE = "legacy"
SERVICE_ID = r"(?:legacy|[a-f0-9]{32})"
IMAGE_SELECTION = rf"http-image:({SERVICE_ID})(?::([a-f0-9]{{32}}))?"
DEFAULT_PROFILE = {
    "name": "出图服务",
    "path": "/v1/images/generations",
    "model": "z-image-turbo",
    "bodyTemplate": '{\n  "model": "{model}",\n  "prompt": "{prompt}",\n  "negative_prompt": "{negative_prompt}",\n'
                    '  "width": {width},\n  "height": {height},\n  "num_inference_steps": {steps},\n  "seed": {seed}\n}',
    "responsePath": "data.0.url",
    "responseB64Path": "data.0.b64_json",
    "authHeader": "Authorization",
    "authPrefix": "Bearer ",
}
_RESERVED_HEADERS = {"accept", "connection", "content-length", "content-type", "host", "proxy-authorization",
                     "transfer-encoding", "user-agent"}


def openai_image_backend(model_id: str, *, authorize: bool = True) -> Backend:
    """Resolve the registered Images API host used for both generation and edits."""
    from little_crew.models.registry import build_default_registry, require_model_execution

    spec = build_default_registry().get(model_id)
    if authorize and spec is None:
        require_model_execution(model_id)
    if spec and spec.task == TaskKind.IMAGE_T2I:
        for backend in spec.backends:
            if (backend.kind == BackendKind.HTTP and backend.artifact_kind == "image"
                    and backend.endpoint and backend.path.endswith("/images/generations")):
                if authorize:
                    from little_crew.models.routing import route_execution

                    return route_execution(spec, backend, TaskKind.IMAGE_T2I)
                return backend
    raise ValueError(f"{model_id} 没有配置兼容的 Images API 通道")


def route_local_image(backend: Backend) -> Backend:
    """The saved local service profile owns its endpoint. Keep the model's license metadata."""
    from dataclasses import replace
    from little_crew.models.registry import build_default_registry
    from little_crew.models.routing import route_execution
    from little_crew.models.spec import ModelSpec

    model_id = backend.request_model or "z-image-turbo"
    spec = build_default_registry().get(model_id)
    if spec is None:
        # User-defined local profiles have no registry record. Apply the same deployment rules.
        spec = ModelSpec(model_id, model_id, TaskKind.IMAGE_T2I, (backend,))
    return route_execution(replace(spec, backends=(backend,)), backend, TaskKind.IMAGE_T2I, channel="local")


def openai_image_key(backend: Backend) -> str:
    if key := env_value(backend.api_key_env).strip():
        return key
    # The existing artwork key can only be shared with the gateway it was issued for.
    endpoint = backend.endpoint.rstrip("/").removesuffix("/v1")
    fallback = env_value("SHENGTU_API_BASE_URL").strip().rstrip("/").removesuffix("/v1")
    if backend.api_key_env == "SUDORELAY_API_KEY" and endpoint == "https://api.sudorelay.com" and fallback in ("", endpoint):
        return env_value("SHENGTU_API_KEY").strip()
    return ""


def validate_image_profile(profile: object) -> dict[str, str]:
    if not isinstance(profile, dict) or profile.keys() != DEFAULT_PROFILE.keys():
        raise ValueError("出图服务的自定义配置不完整。")
    result = {}
    for key, value in profile.items():
        limit = 12000 if key == "bodyTemplate" else 256
        if not isinstance(value, str) or len(value) > limit or (key != "bodyTemplate" and any(ord(c) < 32 or ord(c) == 127 for c in value)):
            raise ValueError(f"出图配置字段 {key} 无效。")
        result[key] = value if key == "authPrefix" else value.strip()
    path = result["path"]
    parsed = urlsplit(path)
    if not path.startswith("/") or path.startswith("//") or parsed.fragment or any(c.isspace() or c == "\\" for c in path):
        raise ValueError("出图请求路径须以 / 开头，并位于服务地址下。")
    if not result["name"]:
        raise ValueError("请填写出图服务名称。")
    paths = [result[key] for key in ("responsePath", "responseB64Path") if result[key]]
    if not paths or any(not re.fullmatch(r"[\w-]+(?:\.[\w-]+)*", item) for item in paths):
        raise ValueError("请填写至少一个有效的图片响应路径，例如 data.0.url。")
    header = result["authHeader"]
    if header and (not re.fullmatch(r"[A-Za-z0-9!#$%&'*+.^_`|~-]+", header) or header.lower() in _RESERVED_HEADERS):
        raise ValueError("鉴权请求头名称无效。")
    if not result["authPrefix"].isascii() and result["authPrefix"]:
        raise ValueError("鉴权值前缀须使用 ASCII 字符。")
    render_body_template(result["bodyTemplate"], {
        "model": result["model"], "prompt": "测试提示", "negative_prompt": "", "width": 768,
        "height": 1024, "size": "768x1024", "steps": 8, "seed": 1, "reference_image": None, "reference_images": [],
    })
    return result


def image_profile_from_env() -> bool:
    return bool(os.environ.get(PROFILE_KEY, "").strip())


def read_image_profile() -> dict[str, str]:
    raw = os.environ.get(PROFILE_KEY, "").strip() or load_env().get(PROFILE_KEY, "")
    if not raw:
        return dict(DEFAULT_PROFILE)
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            parsed = {**DEFAULT_PROFILE, **parsed}
        return validate_image_profile(parsed)
    except (json.JSONDecodeError, ValueError, KeyError, TypeError) as exc:
        if sys.stderr:
            print(f"{PROFILE_KEY}: invalid profile ({type(exc).__name__}), using defaults", file=sys.stderr)
        return dict(DEFAULT_PROFILE)


def image_services() -> dict:
    raw = load_env().get(SERVICES_KEY)
    try:
        catalog = json.loads(raw) if raw else {"defaultId": "", "items": []}
        if not isinstance(catalog, dict) or not isinstance(catalog.get("items"), list):
            raise ValueError("服务目录格式无效")
        default_id = str(catalog.get("defaultId") or "")
        raw_items = [dict(item) for item in catalog["items"] if isinstance(item, dict) and item.get("id")]
    except (json.JSONDecodeError, ValueError, KeyError, TypeError) as exc:
        if sys.stderr:
            print(f"{SERVICES_KEY}: invalid service list ({type(exc).__name__}), ignored", file=sys.stderr)
        catalog = {"defaultId": "", "items": []}
        default_id = ""
        raw_items = []
    address = local_gen_endpoint()
    if address:
        default_id = default_id or LEGACY_SERVICE
        primary = {"id": default_id, "address": address, "profile": read_image_profile()}
        items = [{**item, **primary} if item["id"] == default_id else item for item in raw_items]
        if not any(item["id"] == default_id for item in items):
            items.insert(0, primary)
        return {"defaultId": default_id, "items": items}
    items = [item for item in raw_items if item["id"] != default_id or item.get("programPath")]
    return {"defaultId": default_id if any(item["id"] == default_id for item in items) else "", "items": items}


def image_service_key(service_id: str) -> str:
    return "LOCAL_GEN_API_KEY" if service_id == LEGACY_SERVICE else f"LOCAL_IMAGE_{service_id.upper()}_API_KEY"


def image_service_choices() -> list[dict[str, str]]:
    choices = []
    for item in image_services()["items"]:
        service = f"http-image:{item['id']}"
        name, model = item["profile"]["name"], item["profile"]["model"]
        choices.append({"id": service, "title": f"{name} · {model}" if model else name,
                        "provider": name, "menuTitle": model or name})
        choices.extend({"id": f"{service}:{entry['id']}", "title": f"{name} · {entry['model']}",
                        "provider": name, "menuTitle": entry["model"]}
                       for entry in item.get("models", []))
    return choices


def local_image_backend(service_id: str = "", model_id: str = "") -> Backend:
    catalog = image_services()
    address, profile = local_gen_endpoint(), read_image_profile()
    credential_id = catalog["defaultId"] or LEGACY_SERVICE
    if service_id:
        item = next((item for item in catalog["items"] if item["id"] == service_id), None)
        if item is None:
            raise ValueError("这个出图服务已移除，请在节点中重新选择。")
        address, profile = item["address"], item["profile"]
        credential_id = service_id
        if model_id:
            model = next((entry["model"] for entry in item.get("models", []) if entry["id"] == model_id), None)
            if model is None:
                raise ValueError("这个出图模型已移除，请在节点中重新选择。")
            profile = dict(profile, model=model)
    return Backend(kind=BackendKind.HTTP, endpoint=address, path=profile["path"],
                   api_key_env=image_service_key(credential_id) if profile["authHeader"] else "",
                   auth_header=profile["authHeader"], auth_prefix=profile["authPrefix"],
                   request_model=profile["model"], body_template=profile["bodyTemplate"],
                   response_path=profile["responsePath"], response_b64_path=profile["responseB64Path"],
                   is_local_by_default=True, notes=profile["name"])


def select_image_backend(model: object) -> Backend:
    selection = re.fullmatch(IMAGE_SELECTION, model) if isinstance(model, str) else None
    if selection:
        return local_image_backend(selection[1], selection[2] or "")
    if model not in (None, "", "z-image-turbo"):
        raise ValueError("请选择设置中登记的出图模型。")
    return local_image_backend()
