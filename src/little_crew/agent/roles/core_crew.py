"""默认单集剧组插件。职位声明和执行入口由各职位模块提供。"""

from little_crew.plugin import PluginManifest

from . import (
    producer,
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
    audio_engineer,
    post_production,
    compliance_officer,
    review_board,
    cover_designer,
)

_ROLES = (
    producer,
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
    audio_engineer,
    post_production,
    compliance_officer,
    review_board,
    cover_designer,
)
SPECS = tuple(role.SPEC for role in _ROLES)
#: **剧本审读者** —— 不是名册职位，但仍是执行路径的一部分：
#: `CrewOrchestrator.run_script_cycle` 用它们做"结构 + 文风"双维审查，
#: 再由 `script_planner` 合并成一份策划意见。
#:
#: 为什么不在名册里：名册是**画布可放置的职位**（有产物连线语义）；
#: 审读者只读草稿、不产出画布可连的产物，放进去会让画布多两个空节点。
#:
#: ⚠️ 别把它们当"旧兼容"删掉（2026-11-23 清理时专门确认过）：
#: `orchestrator._REVIEWERS_BY_ARTIFACT["script.draft"]` 指的就是这两个 id，
#: 删了剧本闭环会直接报"审核者未注册"。
SCRIPT_REVIEWERS = {role.SPEC.agent_id: role for role in (dramaturge, story_editor)}


PLUGIN = PluginManifest(
    name="core_crew",
    version="0.1.0",
    description="17 个核心剧组职位（默认名册）",
    provides={"crew.roster": lambda: SPECS},
    positions=SPECS,
    implementations={role.SPEC.agent_id: role.IMPLEMENTATIONS for role in _ROLES},
    default_roster=True,
    optional=False,
)
