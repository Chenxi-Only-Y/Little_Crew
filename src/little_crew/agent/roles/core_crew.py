"""单集剧组职位和旧音频执行入口。"""

from dataclasses import replace

from little_crew.agent.crew_spec import AgentSpec
from little_crew.agent import previs_slot as previs
from little_crew.agent.roles.audio_music import ComposerAgent
from little_crew.agent.roles.audio_voice import DialogueEditorAgent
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
    prop_designer,
    continuity_supervisor,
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

EDITOR_SPEC = replace(
    post_production.SPEC,
    agent_id="film_editor", crew_title="剪辑师", crew_title_en="Film Editor",
    produces=("episode.master",), capabilities=("episode.master",),
    requires=("shot.video",),
    real_world_duty="把镜头、配音和配乐按后期方案或时间线合成为成片。",
    notes="画布执行器负责视频拼接、混流和字幕渲染。",
)
REVIEW_SPEC = replace(
    review_board.SPEC,
    requires=(),
    consumes=("shot.list", "shot.video", "episode.master", "continuity.check"),
)
TECHNICAL_REVIEW_SPEC = replace(
    REVIEW_SPEC,
    agent_id="technical_reviewer", crew_title="合成前检查员", crew_title_en="Technical Reviewer",
    produces=("review.precompose",), capabilities=("review.precompose",),
    requires=("shot.video",), consumes=("continuity.check",),
    real_world_duty="检查待合成片段，记录通过检查的视频版本。",
    notes="画布执行器负责媒体抽样和版本校验。",
)
DIALOGUE_SPEC = replace(
    audio_engineer.SPEC,
    agent_id="dialogue_editor", crew_title="对白剪辑师", crew_title_en="Dialogue Editor",
    produces=("shot.voice",), capabilities=("shot.voice",),
    real_world_duty="整理台词、断句与停顿，并输出对白音轨。", notes="",
)
COMPOSER_SPEC = replace(
    audio_engineer.SPEC,
    agent_id="composer", crew_title="作曲师", crew_title_en="Composer",
    produces=("shot.music",), capabilities=("shot.music",),
    requires=("shot.list",), consumes=(),
    real_world_duty="根据镜头节奏和氛围制作配乐。", notes="",
)

_ROLES = (
    producer,
    screenwriter,
    script_planner,
    production_designer,
    scene_designer,
    character_designer,
    prop_designer,
    storyboard_artist,
    previs,
    first_frame_designer,
    gaffer,
    camera_operator,
    post_production,
    cover_designer,
    continuity_supervisor,
    compliance_officer,
    review_board,
)

_SPEC_OVERRIDES = {
    "review_board": REVIEW_SPEC,
}

SPECS = (*(_SPEC_OVERRIDES.get(role.SPEC.agent_id, role.SPEC) for role in _ROLES),
         DIALOGUE_SPEC, COMPOSER_SPEC, TECHNICAL_REVIEW_SPEC, EDITOR_SPEC)

#: 剧本审读者：不是名册职位（画布无可连产物），但仍是执行路径。
SCRIPT_REVIEWERS = {role.SPEC.agent_id: role for role in (dramaturge, story_editor)}

#: 隐藏 provider：被合并职位的原实现，执行时按产物分派
LEGACY_PROVIDERS = (audio_engineer,)

#: 隐藏 provider 的 SPEC —— 仍是合法执行 agent_id（见模块 docstring）
PROVIDER_SPECS = tuple(role.SPEC for role in LEGACY_PROVIDERS)

#: 隐藏 provider -> 它服务的合并职位。
#:
#: 报告/画布/编制一律按**合并后的职位**归属；只有执行层的调用 id 保留旧名。
PROVIDER_OWNER: dict[str, str] = {
    "audio_engineer": "dialogue_editor",
}

_PROVIDER_SPEC_BY_ID = {spec.agent_id: spec for spec in PROVIDER_SPECS}


def provider_spec(agent_id: str) -> AgentSpec | None:
    """旧执行 id -> 它的 SPEC（**隐藏 provider**；不是名册职位时返回 None）。

    编排器 `_spec()` 用它恢复"这个调用产出哪些键"——
    否则隐藏 provider 的产物写不进黑板（`run_stage` 只写 `spec.produces`）。
    """
    return _PROVIDER_SPEC_BY_ID.get(str(agent_id))


def merged_owner(agent_id: str) -> str:
    """旧执行 id -> 合并后的职位 id；本身是职位时原样返回。"""
    return PROVIDER_OWNER.get(str(agent_id), str(agent_id))


_IMPLEMENTATIONS = {role.SPEC.agent_id: role.IMPLEMENTATIONS for role in _ROLES}
_IMPLEMENTATIONS.update(dialogue_editor={"rules": DialogueEditorAgent}, composer={"rules": ComposerAgent})
_PROVIDERS = {role.SPEC.agent_id: role.IMPLEMENTATIONS for role in LEGACY_PROVIDERS}

PLUGIN = PluginManifest(
    name="core_crew",
    version="0.3.0",
    description="单集剧组职位，按分镜、预演、音轨、后期与审查职责分工",
    provides={"crew.roster": lambda: SPECS},
    positions=SPECS,
    implementations=_IMPLEMENTATIONS,
    providers=_PROVIDERS,
    default_roster=True,
    optional=False,
)
