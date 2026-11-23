"""内置剧组职位，以及按插件注册表查找职位实现的入口。"""

from typing import Any, Callable

from little_crew.plugin import ensure_default_plugins, get_registry


def role_implementation(agent_id: str, variant: str) -> Callable[..., Any]:
    """取角色执行入口；仅确保默认剧组已加载。"""
    from .core_crew import LEGACY_REVIEWERS

    legacy = LEGACY_REVIEWERS.get(agent_id)
    if legacy and variant in legacy.IMPLEMENTATIONS:
        return legacy.IMPLEMENTATIONS[variant]
    ensure_default_plugins()
    return get_registry().role_implementation(agent_id, variant)
