"""Apply explicit workbench settings to registered episode role implementations."""

from __future__ import annotations

from math import isfinite
from typing import Any, Mapping

from little_crew.agent.llm import DEFAULT_MODEL_ID, LlmClient, resolve_api_key
from little_crew.agent.roles import role_implementation
from little_crew.agent.roles.script_planner import REVIEW_CAPABILITIES
from little_crew.agent.roster import DEFAULT_ROSTER
from little_crew.models.registry import build_default_registry
from little_crew.plugin import PluginError
from little_crew.runtime.backend_guard import assert_allowed
from little_crew.runtime.canvas_models import canvas_model_names
from little_crew.runtime.model_family import cross_family, family_of
from little_crew.runtime.llm_crew import DEFAULT_CRITIC, DEFAULT_REVIEWER

_CORE = ("screenwriter", "storyboard_artist", "dramaturge")
_REVIEW = ("dramaturge", "story_editor", "review_board")
_CANVAS_TEXT_ROLES = {"character_designer", "post_production"}


def _factory(role_id: str):
    try:
        return role_implementation(role_id, "llm")
    except PluginError:
        return None


def configurable_roles() -> set[str]:
    return {role.agent_id for role in DEFAULT_ROSTER if _factory(role.agent_id) is not None} | {"script_planner"}


def text_models() -> list[Any]:
    return [model for model in build_default_registry().all()
            if model.task.domain == "text" and model.backends]


def model_choices() -> list[dict[str, Any]]:
    return [{"id": model.model_id, "title": model.display_name,
             **canvas_model_names(model, model.backends[0]),
             "configured": bool(resolve_api_key(model))}
            for model in text_models()]


def _number(value: Any, key: str, low: float, high: float, *, integer: bool = False) -> None:
    if (type(value) not in (int, float) or not low <= value <= high
            or not isfinite(value) or (integer and not isinstance(value, int))):
        raise ValueError(f"{key} 必须为 {low}–{high} 范围内的{'整数' if integer else '数字'}")


def parse_role_settings(value: Any, *, canvas: bool = False) -> dict[str, dict[str, Any]]:
    if value is None or value == {}:
        return {}
    if not isinstance(value, Mapping):
        raise ValueError("crewLlm 必须是按职业 ID 索引的对象")
    supported = configurable_roles() | REVIEW_CAPABILITIES.keys()
    if canvas:
        supported |= _CANVAS_TEXT_ROLES
    models = {model.model_id for model in text_models()}
    parsed: dict[str, dict[str, Any]] = {}
    for role_id, settings in value.items():
        if role_id not in supported or not isinstance(settings, Mapping):
            raise ValueError(f"职业 {role_id} 没有可配置的单集 LLM 实现")
        unknown = set(settings) - {"model", "prompt", "temperature", "timeout", "retries", "reasoningEffort", "maxTokens"}
        if unknown:
            raise ValueError(f"{role_id} 不支持这些参数：{', '.join(sorted(unknown))}")
        if "model" in settings and (not isinstance(settings["model"], str) or settings["model"] not in models):
            raise ValueError(f"{role_id} 请选择已注册的文本模型")
        if "prompt" in settings and (not isinstance(settings["prompt"], str) or len(settings["prompt"]) > 5000):
            raise ValueError(f"{role_id} 附加提示词最多 5000 字")
        if "reasoningEffort" in settings and settings["reasoningEffort"] not in ("none", "low", "medium", "high", "max"):
            raise ValueError(f"{role_id} 的推理等级无效")
        for key, lower, upper in (("temperature", 0, 2), ("timeout", 10, 600), ("retries", 0, 5), ("maxTokens", 512, 65536)):
            if key in settings:
                _number(settings[key], f"{role_id}.{key}", lower, upper, integer=(key != "temperature"))
        parsed[role_id] = dict(settings)
    return parsed


class _RoleClient(LlmClient):
    """Keep the registered role's prompt and JSON contract while applying its overrides."""

    def __init__(self, model_id: str, settings: Mapping[str, Any]) -> None:
        super().__init__(model_id, timeout_s=settings.get("timeout", 120),
                         max_retries=settings.get("retries", 2))
        self.role_prompt = str(settings.get("prompt", "")).strip()
        self.production_brief = ""
        self.role_temperature = settings.get("temperature")
        self.model_parameters = {key: settings[key] for key in ("maxTokens", "reasoningEffort") if key in settings}

    def chat(self, prompt: str, **options: Any):
        if self.production_brief:
            prompt += "\n【制作数据】" + self.production_brief
        if self.role_prompt:
            prompt += "\n\n本职业本次追加要求（遵循上面的输出结构与审查要求）：\n" + self.role_prompt
        if self.role_temperature is not None:
            options["temperature"] = self.role_temperature
        return super().chat(prompt, **options)


def workflow_role_client(role: str, settings: Mapping[str, Any]) -> LlmClient:
    params = parse_role_settings({role: settings}, canvas=True)[role]
    client = _RoleClient(params["model"], params)
    assert_allowed(client.spec.backends[0], role)
    if not client.configured:
        raise ValueError(f"{client.model_id} 尚未配置密钥")
    return client


def bind_role_settings(stubs: dict[str, Any], settings: Mapping[str, dict[str, Any]], *,
                       active: set[str]) -> dict[str, str]:
    if not settings:
        return {}
    requested = dict(settings)
    if "script_planner" in requested:
        if "script_planner" not in active:
            raise ValueError("当前剧组编制未启用剧本策划")
        shared = requested.pop("script_planner")
        for role in REVIEW_CAPABILITIES:
            requested[role] = {**shared, **requested.get(role, {})}
    if "script_planner" in active:
        active = active | REVIEW_CAPABILITIES.keys()
    if any(role in settings for role in _CORE):
        for role in _CORE:
            requested.setdefault(role, {})
    for role in requested:
        if role not in active:
            raise ValueError(f"当前剧组编制未启用职业 {role}")

    resolved = {
        role: params.get("model") or (DEFAULT_CRITIC if role == "story_editor"
                                    else DEFAULT_REVIEWER if role in _REVIEW else DEFAULT_MODEL_ID)
        for role, params in requested.items()
    }
    creators = {model for role, model in resolved.items() if role not in _REVIEW}
    for role in _REVIEW:
        if role in resolved and any(not cross_family(model, resolved[role])["independent"] for model in creators):
            raise ValueError(f"{role} 的审查模型需要与创作模型来自不同模型族")

    clients = {role: _RoleClient(model, requested[role]) for role, model in resolved.items()}
    for role, client in clients.items():
        assert_allowed(client.spec.backends[0], role)
        if not client.configured:
            raise ValueError(f"{role} 的 {client.model_id} 尚未配置密钥")
    stubs.update({role: _factory(role)(client=client) for role, client in clients.items()})
    return {role: family_of(model) for role, model in resolved.items()}
