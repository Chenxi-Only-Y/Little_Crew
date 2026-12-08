"""默认单集剧组插件（15 个职位，含 prop_designer；2026-11-24 第一批合并）。

第一批合并：
· 白模预演师 → 分镜师（产物 previs.layouts 归分镜）
· 封面设计师 → 后期统筹（cover.image 归后期）
· 场记 → 审片（continuity.report 归审片）

被合并的 3 个实现模块**仍是 provider**：不进职位声明/画布/编制，
但保留在 `PluginManifest.providers` 里，由合并后的职位按节点产物分派执行。
这样"画布只认职位=产物"的口径不变，执行代码也不需要重写。

隐藏 provider 的 SPEC 仍导出（`PROVIDER_SPECS`）：它们是**合法的执行 agent_id**
（旧路径如 `run_stage("continuity_supervisor", ...)` 仍可跑），
`agent.roster.build_registry` 会把它们注册成"不可按能力路由"的内部 agent，
保证调用树/黑板/证据照常工作；而**职位**口径里不出现它们。
"""

from dataclasses import replace

from little_crew.agent.crew_spec import AgentSpec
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

#: 合并后的三个职位（produces/capabilities 取并集）
STORYBOARD_SPEC = replace(
    storyboard_artist.SPEC,
    produces=("shot.list", "shot.breakdown", "previs.layouts"),
    capabilities=("shot.list", "previs.layouts"),
)
POST_SPEC = replace(
    post_production.SPEC,
    produces=("post.plan", "episode.master", "cover.image"),
    capabilities=("post.plan", "cover.select", "cover.generate"),
    requires=("shot.video",),
)
REVIEW_SPEC = replace(
    review_board.SPEC,
    produces=("review.verdict", "review.precompose", "continuity.report", "continuity.sheet", "qc.report"),
    capabilities=("review.board", "continuity.check", "shot.qc"),
    requires=("shot.image",),
)

#: 15 个职位（声明顺序即编制/报告的默认顺序）
_ROLES = (
    producer,
    screenwriter,
    script_planner,
    production_designer,
    scene_designer,
    character_designer,
    prop_designer,
    storyboard_artist,
    first_frame_designer,
    gaffer,
    camera_operator,
    audio_engineer,
    post_production,
    compliance_officer,
    review_board,
)

_SPEC_OVERRIDES = {
    "storyboard_artist": STORYBOARD_SPEC,
    "post_production": POST_SPEC,
    "review_board": REVIEW_SPEC,
}

SPECS = tuple(_SPEC_OVERRIDES.get(role.SPEC.agent_id, role.SPEC) for role in _ROLES)

#: 剧本审读者：不是名册职位（画布无可连产物），但仍是执行路径。
SCRIPT_REVIEWERS = {role.SPEC.agent_id: role for role in (dramaturge, story_editor)}

#: 隐藏 provider：被合并职位的原实现，执行时按产物分派
LEGACY_PROVIDERS = (previs, cover_designer, continuity_supervisor)

#: 隐藏 provider 的 SPEC —— 仍是合法执行 agent_id（见模块 docstring）
PROVIDER_SPECS = tuple(role.SPEC for role in LEGACY_PROVIDERS)

#: 隐藏 provider -> 它服务的合并职位。
#:
#: 报告/画布/编制一律按**合并后的职位**归属；只有执行层的调用 id 保留旧名。
PROVIDER_OWNER: dict[str, str] = {
    "previs": "storyboard_artist",
    "cover_designer": "post_production",
    "continuity_supervisor": "review_board",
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


#: 14 个职位的实现入口
_IMPLEMENTATIONS = {role.SPEC.agent_id: role.IMPLEMENTATIONS for role in _ROLES}
#: 被合并职位的原实现 = 隐藏 provider（不占职位、不进画布）
_PROVIDERS = {role.SPEC.agent_id: role.IMPLEMENTATIONS for role in LEGACY_PROVIDERS}

PLUGIN = PluginManifest(
    name="core_crew",
    version="0.2.0",
    description="15 个核心剧组职位（默认名册；3 个旧职位已合并为隐藏 provider）",
    provides={"crew.roster": lambda: SPECS},
    positions=SPECS,
    implementations=_IMPLEMENTATIONS,
    providers=_PROVIDERS,
    default_roster=True,
    optional=False,
)
