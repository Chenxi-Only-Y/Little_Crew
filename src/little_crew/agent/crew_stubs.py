"""规则实现的兼容入口；默认单集职位由插件注册表装配。"""

from typing import Any

from little_crew.agent.roles import script_rules as _rules
from little_crew.agent.roles.core_crew import SCRIPT_REVIEWERS
from little_crew.agent.roles.script_planner import ScriptPlanner
from little_crew.agent.roles.script_rules import (
    DramaturgeRules,
    ReviewBoardRules,
    ScreenwriterRules,
    StoryboardArtistRules,
    StoryEditorRules,
)
from little_crew.plugin import ensure_default_plugins, get_registry

__all__ = [
    "DramaturgeRules", "ReviewBoardRules", "ScreenwriterRules",
    "StoryboardArtistRules", "StoryEditorRules", "CORE_CREW_STUBS",
    "default_crew_stubs",
]


ensure_default_plugins()
CORE_CREW_STUBS = get_registry().default_role_factories()
CORE_CREW_STUBS.update({agent: role.IMPLEMENTATIONS["default"] for agent, role in SCRIPT_REVIEWERS.items()})


def default_crew_stubs() -> dict[str, Any]:
    """构造默认剧组的规则实现，每次重新从注册表读取。"""
    ensure_default_plugins()
    factories = {**get_registry().default_role_factories(),
                 **{agent: role.IMPLEMENTATIONS["default"] for agent, role in SCRIPT_REVIEWERS.items()},
                 "script_planner": ScriptPlanner}
    return {agent_id: factory() for agent_id, factory in factories.items()}


def __getattr__(name):
    return getattr(_rules, name)
