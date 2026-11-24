"""内置剧组职位，以及按插件注册表查找职位实现的入口。"""

from typing import Any, Callable

from little_crew.plugin import ensure_default_plugins, get_registry


def role_implementation(agent_id: str, variant: str) -> Callable[..., Any]:
    """取角色执行入口；仅确保默认剧组已加载。

    先查**剧本审读者**（`SCRIPT_REVIEWERS`：它们不是名册职位，但属执行路径），
    再查插件注册表里的职位实现。
    """
    from .core_crew import SCRIPT_REVIEWERS

    reviewer = SCRIPT_REVIEWERS.get(agent_id)
    if reviewer and variant in reviewer.IMPLEMENTATIONS:
        return reviewer.IMPLEMENTATIONS[variant]
    ensure_default_plugins()
    return get_registry().role_implementation(agent_id, variant)
