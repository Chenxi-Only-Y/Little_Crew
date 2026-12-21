"""Model choices with an execution path on the engine canvas."""
from __future__ import annotations

from little_crew.agent.native_text import STRUCTURED
from little_crew.models.native_protocols import FAMILIES

from dataclasses import replace
from os import environ
from pathlib import Path
from sys import platform
from urllib.parse import urlparse

from little_crew.config import env_value
from little_crew.compiler.router import route_execution
from little_crew.models.http_image import openai_image_key
from little_crew.runtime.model_gateway import video_adapter, video_adapters
from little_crew.models.registry import build_default_registry
from little_crew.models.spec import Backend, BackendKind, ModelSpec, TaskKind
from little_crew.runtime.backend_guard import is_allowed
from little_crew.runtime.sudorelay_edits import EDIT_MODELS, MULTIPART_EDIT_HOSTS

REGISTRY_IMAGE = "registry-image:"
REGISTRY_VIDEO = "registry-video:"
REFERENCE_PROMPT_PRODUCTS = {"character.anchor_set", "scene.image", "prop.image"}
WORKFLOW_VISION_ROLES = {"shot.image": "review_board", "shot.video": "review_board", "previs.layouts": "previs"}
DEFAULT_VISION_MODEL = "vlm-judge-cloud"
DEFAULT_REVIEW_MODEL = "deepseek-flash"
REVIEW_VISION_MODELS = {DEFAULT_VISION_MODEL, "mimo-v2.6-flash"}
MEDIA_CHOICES = {
    "videoModel": {"h3": "MiniMax H3 · 本机"},
    "voiceModel": {"sapi": "Windows SAPI", "tts-http": "百炼 · Qwen3 TTS Flash"},
    "musicModel": {"assets": "仅用本地音乐素材", "ambient": "FFmpeg 和弦垫音", "cloud": "已配置的云端配乐服务"},
}
_MUSIC_ENDPOINT = "LITTLE_CREW_CLOUD_MUSIC_ENDPOINT"
_CANVAS_PROVIDERS = {
    "api.deepseek.com": "DeepSeek API",
    "api.xiaomimimo.com": "小米 MiMo",
    "dashscope.aliyuncs.com": "阿里云百炼",
    "open.bigmodel.cn": "智谱 AI",
    "api.openai.com": "OpenAI",
    "api.sudorelay.com": "Sudorelay",
    "api.sudocode.chat": "SudoCode",
}


def canvas_model_names(model: ModelSpec, backend: Backend) -> dict[str, str]:
    known_provider = _CANVAS_PROVIDERS.get(urlparse(backend.endpoint).hostname)
    if model.provider_name:
        provider = known_provider or model.provider_name.partition("（")[0].partition(" (")[0].strip()
        return {"provider": provider or model.provider_name, "menuTitle": backend.request_model if getattr(backend, "wire_protocol", "") in FAMILIES else model.model_id}
    provider = known_provider or ("本地" if model.supports_local else "其他服务")
    title = model.display_name.partition("（")[0].split(" · ")[-1]
    return {"provider": provider, "menuTitle": title}


def _image_backends():
    for model in build_default_registry().all():
        if model.task != TaskKind.IMAGE_T2I or model.model_id == "z-image-turbo":
            continue
        for backend in model.backends:
            if backend.kind == BackendKind.HTTP and backend.artifact_kind == "image" and backend.endpoint and backend.body_template:
                if (urlparse(backend.endpoint).hostname == "api.sudorelay.com"
                        and backend.api_key_env == "SUDORELAY_API_KEY"
                        and not env_value(backend.api_key_env) and openai_image_key(backend)):
                    backend = replace(backend, api_key_env="SHENGTU_API_KEY")
                backend = replace(backend, request_model=backend.request_model or model.model_id)
                yield replace(model, backends=(backend,)), backend
                break


def _image_actor(role: str) -> str:
    return "render" if role in {"scene_designer", "prop_designer", "first_frame_designer", "post_production",
                                "cover_designer", "camera_operator"} else role


def _image_configured(backend) -> bool:
    return not backend.api_key_env or bool(env_value(backend.api_key_env))


def supports_multipart_edit(backend: Backend) -> bool:
    return (backend.request_model in EDIT_MODELS and urlparse(backend.endpoint).hostname in MULTIPART_EDIT_HOSTS)


def frame_reference_limit(backend) -> int:
    """A list input supports the canvas limit. Pairwise consistency has a separate limit."""
    from little_crew.runtime.node_workflow_media import MAX_IMAGE_REFERENCES
    if family := FAMILIES.get(getattr(backend, "wire_protocol", "")):
        return family.refs
    if supports_multipart_edit(backend) or "{reference_images}" in (backend.body_template or ""):
        return MAX_IMAGE_REFERENCES
    return image_reference_limit(backend)


def image_reference_limit(backend) -> int:
    if family := FAMILIES.get(getattr(backend, "wire_protocol", "")):
        return min(2, family.refs)
    template = backend.body_template or ""
    if "{reference_images}" in template or supports_multipart_edit(backend):
        return 2  # The consistency flow passes at most A and B together.
    return int("{reference_image}" in template)


def image_model_choices() -> list[dict]:
    roles = ("scene_designer", "prop_designer", "first_frame_designer", "post_production",
             "camera_operator", "character_designer", "cover_designer")
    return [{"id": REGISTRY_IMAGE + model.model_id, "title": model.display_name,
             **canvas_model_names(model, backend),
             **({"local": True} if model.supports_local else {}),
             **({"sceneReferenceEdits": True, "maxReferences": limit}
                if (limit := frame_reference_limit(backend)) else {}),
             **({"multipartReferenceEdits": True} if supports_multipart_edit(backend) else {}),
             "configured": _image_configured(backend),
             "roles": [role for role in roles if is_allowed(backend, _image_actor(role)) or is_allowed(backend, role)]}
            for model, backend in _image_backends()]


def registered_image_backend(selection: str, role: str, references: int = 0):
    for model, backend in _image_backends():
        if selection != REGISTRY_IMAGE + model.model_id:
            continue
        if not (is_allowed(backend, role) or is_allowed(backend, _image_actor(role))):
            raise ValueError("此出图模型未授权给当前职业")
        backend = route_execution(model, backend, TaskKind.IMAGE_T2I)
        if references > 1 and image_reference_limit(backend) == 1:
            raise ValueError(f"{model.display_name} 只支持一张参考图，请切换到支持多图的模型")
        if references and not image_reference_limit(backend):
            raise ValueError(f"{model.display_name} 当前通道不支持参考图，请切换支持参考图的出图模型")
        if not _image_configured(backend):
            raise ValueError(f"{model.display_name} 尚未配置 API 密钥")
        return backend
    raise ValueError("此出图模型已移除或没有可用的画布通道")


_VIDEO_TASKS = {TaskKind.VIDEO_T2V: "video.t2v", TaskKind.VIDEO_I2V: "video.i2v", TaskKind.VIDEO_REF2V: "video.r2v"}


def enabled_video_modes(model, adapter):
    """Both the selected connection and the protocol must support a source."""
    declared = {_VIDEO_TASKS.get(getattr(model, "task", None)), *(getattr(model.capability, "video_modes", ()) or ())}
    available = adapter.modes if hasattr(adapter, "modes") else adapter.PROFILES[model.model_id][2]
    return [mode for mode in available if mode in declared]


def _video_backends():
    from little_crew.models.custom_providers import load_custom_providers
    models, _ = load_custom_providers()
    for model in models:
        if model.task not in _VIDEO_TASKS:
            continue
        backend = model.backends[0]
        if backend.kind != BackendKind.HTTP or not is_allowed(backend, "camera_operator"):
            continue
        try:
            adapter = video_adapter(model, backend)
        except ValueError:
            continue
        modes = enabled_video_modes(model, adapter)
        if modes:
            yield model, backend, modes


def registered_video_backend(selection: str, *, has_images: bool = False, has_video: bool = False):
    for model, backend, modes in _video_backends():
        if selection == REGISTRY_VIDEO + model.model_id:
            video_adapter(model, backend).validate_inputs(model.display_name, modes, has_images=has_images, has_video=has_video)
            task = TaskKind.VIDEO_REF2V if has_video else TaskKind.VIDEO_I2V if has_images else TaskKind.VIDEO_T2V
            backend = route_execution(model, backend, task, channel="api")
            if not backend.api_key_env or not env_value(backend.api_key_env):
                raise ValueError(f"{model.display_name} 尚未配置 API 密钥")
            return model, backend, modes
    raise ValueError("此视频模型已移除或没有可用的画布通道")


PLATFORM_MIN_DURATION_S = 4.0
#: **仅用于识别不了模型时长的情况**：回退 4–15s。识别到的模型按它自己的
#: 最短/最长，不再套平台范围（模型最短可以是 3s 等）。
FALLBACK_DURATION_S = (4.0, 15.0)
#: 云端 88api 请求会把时长向上取整并下限 4s（`video_88api._request_body`）。
CLOUD_MIN_DURATION_S = 4.0


def video_duration_range(model) -> tuple[float, float]:
    """某个视频模型的**可用时长区间**（秒）。

    规则（2026-12-06 最终版）：模型识别到就完全按模型自己的最短/最长，
    **不套平台 4–15 范围**（例如模型最短 3s，区间就是 3–X）；只有模型完全
    识别不了时才回退 4–15s。
    """
    model_id = str(getattr(model, "model_id", ""))
    capability = getattr(model, "capability", None)
    for backend in getattr(model, "backends", ()):
        if getattr(backend, "wire_protocol", "") in FAMILIES:
            adapter = video_adapter(model, backend)
            return float(adapter.low), float(adapter.high)
    declared_lo = getattr(capability, "min_duration_s", None)
    declared_hi = getattr(capability, "max_duration_s", None)
    profile = next((a.PROFILES[model_id] for a in video_adapters() if model_id in a.PROFILES), None)
    native_hi = float(profile[0]) if profile else None
    if declared_lo is None and declared_hi is None and native_hi is None:
        return FALLBACK_DURATION_S
    limits_hi = [float(value) for value in (declared_hi, native_hi) if value]
    if not limits_hi:
        return FALLBACK_DURATION_S
    hi = min(limits_hi)
    lo = float(declared_lo) if declared_lo is not None else float(CLOUD_MIN_DURATION_S if profile else 1.0)
    if hi < lo:
        return FALLBACK_DURATION_S
    return lo, hi


def video_pairing_profile(selection: str):
    """Read duration rules without authorizing a run or requiring a credential."""
    if not selection.startswith(REGISTRY_VIDEO):
        return None
    key = selection.removeprefix(REGISTRY_VIDEO)
    for model, backend, modes in _video_backends():
        if model.model_id == key:
            if "video.t2v" not in modes:
                return None
            return (*video_duration_range(model), video_adapter(model, backend).submission_duration)
    # Known profiles are also usable for offline storyboard previews.
    for adapter in video_adapters():
        profile = adapter.PROFILES.get(key)
        if profile and "video.t2v" in profile[2]:
            return CLOUD_MIN_DURATION_S, profile[0], adapter.submission_duration
    return None


def video_duration_limit(model) -> float | None:
    """单段上限；识别不了时回退范围的上限。"""
    return video_duration_range(model)[1]


def registered_video_choices() -> list[dict]:
    return [{"id": REGISTRY_VIDEO + model.model_id, "title": model.display_name,
             **canvas_model_names(model, backend), "videoModes": modes,
             "nativeAudio": model.capability.native_audio is True,
             "minDurationS": video_duration_range(model)[0],
             "maxDurationS": video_duration_range(model)[1],
             "configured": bool(backend.api_key_env and env_value(backend.api_key_env))}
            for model, backend, modes in _video_backends()]


def local_video_reference_error(image_count: int, has_video: bool) -> str:
    if image_count and has_video:
        return "图片和视频混合参考需要同时支持图生视频和参考视频的模型，例如 88api Seedance。"
    if image_count > 1:
        return "本机视频通道只使用一张起始图。使用多张参考图时，请选择支持多图的视频模型。"
    return ""


AUDIO_PREFIX = "registry-audio:"


def _audio_backends():
    for model in build_default_registry().all():
        if model.task not in (TaskKind.AUDIO_TTS, TaskKind.AUDIO_MUSIC) or not model.backends:
            continue
        backend = model.backends[0]
        actor = "composer" if model.task == TaskKind.AUDIO_MUSIC else "dialogue_editor"
        if getattr(backend, "wire_protocol", "") in FAMILIES and is_allowed(backend, actor):
            yield model, backend


def audio_backend(selection, music=False):
    task = TaskKind.AUDIO_MUSIC if music else TaskKind.AUDIO_TTS
    for model, backend in _audio_backends():
        if model.task == task and AUDIO_PREFIX + model.model_id == selection:
            backend = route_execution(model, backend, task, channel="api")
            if not env_value(backend.api_key_env):
                raise ValueError("请配置所选音频模型的密钥")
            return backend
    raise ValueError("所选音频模型不可用，请核对连接与职业权限")


def canvas_media_choices() -> dict:
    configured = {"sapi": platform == "win32", "tts-http": bool(env_value("DASHSCOPE_API_KEY")),
                  "cloud": bool(environ.get(_MUSIC_ENDPOINT))}
    modes = {"h3": ["video.i2v"]}
    providers = {"h3": "MiniMax · 本机", "tts-http": "阿里云百炼", "cloud": "云端配乐"}
    titles = {"h3": "H3", "tts-http": "Qwen3 TTS Flash"}
    result = {field: [{"id": model, "title": title, "configured": configured.get(model, True),
                     "provider": providers.get(model, "本地"), "menuTitle": titles.get(model, title),
                     **({"videoModes": modes[model]} if model in modes else {})}
                    for model, title in choices.items()] for field, choices in MEDIA_CHOICES.items()}
    result["videoModel"].extend(registered_video_choices())
    for model, backend in _audio_backends():
        field = "musicModel" if model.task == TaskKind.AUDIO_MUSIC else "voiceModel"
        result[field].append(dict(id=AUDIO_PREFIX + model.model_id, title=model.display_name,
                                  configured=bool(env_value(backend.api_key_env)), **canvas_model_names(model, backend)))
    return result


def vision_models_for_role(registry, role):
    for model in registry.all():
        if not model.backends or model.task.domain not in {"text", "vlm"}:
            continue
        if model.task != TaskKind.VLM_JUDGE and model.capability.supports_reference_image is not True:
            continue
        backend = model.backends[0]
        if (backend.kind == BackendKind.HTTP and (backend.path.rstrip("/").endswith("/chat/completions")
                                               or getattr(backend, "wire_protocol", "") in STRUCTURED)
                and is_allowed(backend, role)):
            yield model


def canvas_vision_choices() -> dict:
    from little_crew.agent.llm import resolve_api_key

    registry = build_default_registry()

    def choice(model):
        return {"id": model.model_id, "title": model.display_name, "configured": bool(resolve_api_key(model)),
                **({"local": True} if model.supports_local else {}),
                **canvas_model_names(model, model.backends[0])}

    return {
        "referencePrompt": [choice(model) for model in vision_models_for_role(registry, "character_designer")],
        "sceneReferencePrompt": [choice(model) for model in vision_models_for_role(registry, "scene_designer")],
        "propReferencePrompt": [choice(model) for model in vision_models_for_role(registry, "prop_designer")],
        "editor": [choice(model) for model in vision_models_for_role(registry, "film_editor")],
        "verdict": [choice(model) for model in vision_models_for_role(registry, "review_board")],
        "previs": [choice(model) for model in vision_models_for_role(registry, "previs")],
        "review": [choice(model) for model in registry.all() if model.model_id in REVIEW_VISION_MODELS],
    }


def canvas_music(seconds: float, out_dir, *, mood: str = "", **_) -> dict:
    from little_crew.runtime.channel_local import CloudChannel

    channel = CloudChannel("music", name="cloud-music", endpoint_env=_MUSIC_ENDPOINT, key_env="LITTLE_CREW_CLOUD_MUSIC_KEY",
                           model=env_value("LITTLE_CREW_CLOUD_MUSIC_MODEL"))
    path = Path(out_dir) / "generated-music"
    result = channel.call({"prompt": mood or "适合对白下方的纯音乐", "seconds": seconds, "path": str(path)})
    if not result.get("ok") or not path.is_file() or not path.stat().st_size:
        return {"ok": False, "error": result.get("error") or "云端配乐服务未返回音频"}
    return {**result, "source": result.get("servedModel") or channel.name}


def canvas_tts():
    from little_crew.runtime.backend_select import make_channel
    from little_crew.runtime.cached_render import artifact_fetcher_for
    from little_crew.runtime.render import RenderSession
    from little_crew.runtime.tts_sapi import wav_seconds

    model = build_default_registry().get("tts-http")
    backend = route_execution(model, model.backends[0], TaskKind.AUDIO_TTS, channel="api")
    if not env_value(backend.api_key_env):
        raise ValueError("百炼语音模型尚未配置 API 密钥")
    channel = make_channel(backend, timeout_s=90)
    session = RenderSession(channel, None)
    fetch = artifact_fetcher_for(channel)

    def synth(text, path, *, voice="", **_):
        outcome = session.render_http({"text": text, "voice": voice or "Cherry"}, backend, job_id=path.stem)
        if not outcome.ok or not outcome.artifacts:
            return {"ok": False, "error": outcome.reason or "百炼语音未返回音频"}
        path.write_bytes(fetch(outcome.artifacts[0]))
        seconds = wav_seconds(path)
        return {"ok": bool(seconds), "seconds": seconds, "error": "" if seconds else "百炼返回了无法读取的 WAV 音频"}

    return synth
