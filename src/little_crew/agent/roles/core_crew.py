"""默认单集剧组插件。职位声明和执行入口由各职位模块提供。"""

from little_crew.plugin import PluginManifest

from . import (
    director,
    screenwriter,
    dramaturge,
    story_editor,
    script_planner,
    production_designer,
    scene_designer,
    character_designer,
    continuity_supervisor,
    previs,
    storyboard_artist,
    first_frame_designer,
    gaffer,
    camera_operator,
    dialogue_editor,
    composer,
    post_production,
    line_producer,
    compliance_officer,
    review_board,
    cover_designer,
)

_ROLES = (
    director,
    screenwriter,
    script_planner,
    production_designer,
    scene_designer,
    character_designer,
    continuity_supervisor,
    previs,
    storyboard_artist,
    first_frame_designer,
    gaffer,
    camera_operator,
    dialogue_editor,
    composer,
    post_production,
    line_producer,
    compliance_officer,
    review_board,
    cover_designer,
)
SPECS = tuple(role.SPEC for role in _ROLES)
LEGACY_REVIEWERS = {role.SPEC.agent_id: role for role in (dramaturge, story_editor)}


PLUGIN = PluginManifest(
    name="core_crew",
    version="0.1.0",
    description="19 个核心剧组职位（默认名册）",
    provides={"crew.roster": lambda: SPECS},
    positions=SPECS,
    implementations={role.SPEC.agent_id: role.IMPLEMENTATIONS for role in _ROLES},
    default_roster=True,
    optional=False,
)
