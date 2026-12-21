"""跑通一集 —— 从剧本素材到成片清单与交付证据。

这是 **M3「一集成片」** 的落点。

用法
----
    # 真实出图（Z-Image / local-gen，需服务在 8100）
    python -m little_crew.runtime.episode_demo

    # 只跑前 3 镜（省时间）
    python -m little_crew.runtime.episode_demo --limit 3

    # 不出图，只验证到分镜（快）
    python -m little_crew.runtime.episode_demo --dry-run
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from typing import Any

from little_crew.agent.roles import role_implementation

from little_crew.agent.crew_demo import DEMO_SOURCE_LAVENDER
from little_crew.agent.crew_stubs import default_crew_stubs
from little_crew.agent.orchestrator import FAILURE_ACTIONS, CrewOrchestrator
from little_crew.models.spec import BackendKind
from little_crew.models.registry import build_default_registry
from little_crew.runtime.cache import ContentCache
from little_crew.runtime.cache_measure import _null_compiler
from little_crew.runtime.channels.base import ArtifactRef, JobHandle, JobStatus
from little_crew.runtime.channels.http import HttpChannel
from little_crew.runtime.cached_render import CachingRenderer, artifact_fetcher_for
from little_crew.runtime.checkpoint import RenderCheckpoint
from little_crew.runtime.episode import (
    EpisodeRunner,
    StopRequested,
    artifact_resolver,
    check_workdir_episode,
    write_delivery,
)
from little_crew.runtime.render import RenderSession

# ==========================================================================
# 剧本素材 —— 普罗旺斯薰衣草传说
# ==========================================================================
#
# 结构化规则（与 `crew_stubs._parse_scenes` 一致）：
#   · `[场N]` 切分场次
#   · `@角色名` 标记出场人物（**不是画面内容**，桥接时会清掉）
#   · 每场最好含「冲突 / 代价 / 转折」三类信号，否则剧本顾问会打回
#
# 剧本夹具已移到 `agent/crew_demo.py`（与 DEMO_SOURCE 同类）。
# 别名保留，避免改动本文件其余部分与既有调用方。
LAVENDER_LEGEND = DEMO_SOURCE_LAVENDER


def _print_advisory(res: Any) -> None:
    """打印**顾问意见**（不进裁定）。dry-run 与完整跑都要看到。"""
    adv = getattr(res, "advisory", ()) or ()
    if not adv:
        return
    print()
    print("  顾问意见（**不进裁定**，仅供人判断）：")
    for a in adv:
        mark = {"PASS": "·", "REVISE": "!"}.get(str(a.get("verdict")), "X")
        print(f"    [{mark}] {a.get('position')}: {a.get('verdict')}"
              f"  总分 {a.get('total')}"
              + (f"  ({a.get('reason')})" if a.get("reason") else ""))
        for i in (a.get("issues") or [])[:3]:
            print(f"         [{i.get('severity')}] {str(i.get('problem'))[:88]}")



def _print_clips(runner: Any, enabled: bool) -> None:
    """打印**真片段第二段**的结果。

    ⚠️ 为什么必须有这个打印：`alpha.68` 第一次真机跑时，第二段因为
    "静帧路径没解析出来"而**立刻失败**，但它只是返回了一个 `ok=False` 的
    dict —— **屏幕上什么都没显示**。表现是"视频模式开了，但成片还是 Ken Burns"，
    而人会以为"视频模式没生效"。

    **失败不说话，等于没失败** —— 只是把问题推给下一次。
    """
    if not enabled:
        return
    info = getattr(runner, "_clip_info", None) or {}
    print()
    if info.get("ok"):
        print(f"  真片段成片：{info.get('path')}")
        print(f"    片段 {len(info.get('clips') or [])} 个")
        return
    print(f"  ⚠️ 真片段没出来：{info.get('reason') or '（未进入第二段）'}")
    for f in (info.get("failures") or [])[:4]:
        print(f"      ✗ {f}")
    return


def _print_audio(runner: Any, enabled: bool) -> None:
    """打印**片段音轨检查**（V3）。缺音轨 = M3 没达成，必须看得见。"""
    if not enabled:
        return
    rep = getattr(runner, "_clip_audio", None) or {}
    if not rep:
        return
    print()
    print(f"  音轨检查：{'✅ 全部通过' if rep.get('ok') else '❌ 有片段缺音轨'}"
          f"  ({rep.get('passed')}/{rep.get('passed', 0) + rep.get('failed', 0)})")
    for r in (rep.get("clips") or []):
        mark = "✓" if r.get("passed") else "✗"
        print(f"      [{mark}] {r.get('clip')}  容器 {r.get('container')}"
              f"  音轨 {r.get('hasAudio')}")
    if not rep.get("ok"):
        print(f"      {rep.get('reason')}")


#: Z-Image 通路的模型名 + 控制网 patch。
#: ⚠️ `default_model_patch` **必须给** —— `ZImageFunControlnet` 的 required 输入是
#: `model / model_patch / vae / strength`，缺 `model_patch` 会在提交前被拦下。
ZIMAGE_UNET = "z_image_turbo_int8_convrot.safetensors"
ZIMAGE_PATCH = ("Z-Image-Turbo-Fun-Controlnet-Union-2.1-lite-2601-8steps"
                ".safetensors")


def _comfy_compiler(ch, endpoint: str):
    """按 ComfyUI 的**真实能力**构造编译器（探测 `/object_info`）。

    为什么必须探测而不是写死规则表：**这台机器上有没有某个节点，决定了哪些算子能编译**。
    写死会在缺节点时「编译通过、提交失败」，而那时已经离故障点很远了。
    """
    from little_crew.capability.capability import probe_from_object_info
    from little_crew.compiler.compiler import ComfyCompiler

    mat = probe_from_object_info(ch.probe_catalog(), endpoint=endpoint,
                                 comfy_version="0.39.0")
    return ComfyCompiler(mat, default_checkpoint=ZIMAGE_UNET,
                         default_model_patch=ZIMAGE_PATCH,
                         model_source_kind="model.source_zimage")


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    except (AttributeError, OSError, ValueError):
        pass

    ap = argparse.ArgumentParser(description="跑通一集")
    ap.add_argument("--limit", type=int, default=None,
                    help="只跑前 N 镜（默认全跑）")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--steps", type=int, default=8)
    ap.add_argument("--final", action="store_true",
                    help="跑完后把静帧+音轨+字幕合成 mp4（需 --voice 才有音轨）")
    ap.add_argument("--human-gate", action="store_true",
                    help="成片前请人确认一次（跳过 ≠ 通过，产物里会标明）")
    ap.add_argument("--gate-auto", default="",
                    choices=["", "approve", "reject", "skip"],
                    help="非交互时的人工决定（用于回归验证）")
    ap.add_argument("--from", dest="from_stage", default="",
                    choices=["", "script", "storyboard", "render", "voice",
                             "mix", "final"],
                    help="从 checkpoint 续跑（剧本/分镜被回放，不重新生成）")
    ap.add_argument("--vision-review", action="store_true", default=True,
                    help="渲染后用视觉模型逐镜判「崩没崩」（默认开）")
    ap.add_argument("--no-vision-review", action="store_true",
                    help="关闭视觉闸（赶时间/省调用时用，产物会标「未审」）")
    ap.add_argument("--char-sheets", action="store_true",
                    help="生成角色设定图集（按张计费；默认关）")
    ap.add_argument("--char-sheet-limit", type=int, default=6,
                    help="一次最多画几个角色（默认 6）")
    ap.add_argument("--char-sheet-qc-strict", action="store_true",
                    help="质检重复 2 次取 fail 并集（更严但耗时×2）")
    ap.add_argument("--cover", action="store_true",
                    help="生成封面（默认从成片选帧；--cover-mode generate 则用图生图生成）")
    ap.add_argument("--cover-title", default="",
                    help="封面标题（默认用 --title）；overlay 由 ffmpeg 叠加，draw 让模型直接写")
    ap.add_argument("--cover-title-style", default="banner",
                    choices=("banner", "brush", "seal", "display", "classic"),
                    help="标题艺术字风格（默认 banner：横排粗体+金描边+缎带；brush=竖排行楷）")
    ap.add_argument("--cover-subtitle", default="",
                    help="封面英文副标题（字距自动拉开，如 THE LAST TRAIN）")
    ap.add_argument("--camera-focal", default="",
                    choices=("", "14mm", "24mm", "35mm", "50mm", "85mm", "135mm"),
                    dest="camera_focal", help="全片默认焦距（查表→提示词）")
    ap.add_argument("--camera-aperture", default="",
                    choices=("", "f1.4", "f2", "f2.8", "f4", "f8", "f11"),
                    dest="camera_aperture")
    ap.add_argument("--camera-body", default="",
                    choices=("", "digital8k", "70mm", "16mm", "s35"),
                    dest="camera_body", help="成像格式（8K数字/70mm胶片/16mm/S35）")
    ap.add_argument("--camera-lens", default="",
                    choices=("", "anamorphic", "macro", "vintage",
                             "tilt_shift", "swirl", "clinical"),
                    dest="camera_lens")
    ap.add_argument("--camera-angle", default="",
                    choices=("", "eye_level", "low", "high", "dutch", "overhead"),
                    dest="camera_angle")
    ap.add_argument("--costume-map", default="", dest="costume_map",
                    help="造型覆盖 JSON（{shotId 或 sceneId: outfits/<variant>}）；"
                         "资产放 assets/characters/<角色>/outfits/<variant>/")
    ap.add_argument("--episode-brief", default="", dest="episode_brief",
                    help="本章 brief（chapter_plan.build_brief 产出的 JSON 文件）")
    ap.add_argument("--series-dir", default="", dest="series_dir",
                    help="系列台账目录（启用跨集复用/升档）；如 outputs/_series/某剧")
    ap.add_argument("--scene-views-hero-max", type=int, default=2,
                    dest="scene_views_hero_max",
                    help="每集 Tier3（九宫格+平面图）上限，默认 2 场")
    ap.add_argument("--scene-views-tiers", default="", dest="scene_views_tiers",
                    help="人工档位覆盖，如 --scene-views-tiers SC1=3,SC2=2")
    ap.add_argument("--scene-views-no-llm", action="store_true",
                    dest="scene_views_no_llm",
                    help="档位决策不用 LLM（退回频率启发式）")
    ap.add_argument("--scene-views", action="store_true", dest="scene_views",
                    help="场景空间视图（Tier1 空景锚点 / Tier2 四视图；按上游信号自动选档）")
    ap.add_argument("--scene-concepts", action="store_true",
                    help="显式启用云端逐场终稿概念图（每场一张）")
    ap.add_argument("--scene-cards", default="", dest="scene_cards",
                    help="场景卡文件（{sceneId:{space,materials,props,palette,era}}）；"
                         "跨集复用/手工固定场景用")
    ap.add_argument("--camera-map", default="", dest="camera_map",
                    help="按镜头/场次覆盖的相机 JSON（{shotId: {focal:...}}）")
    ap.add_argument("--lipsync", action="store_true",
                    help="口型视频通道：给「静帧+对白」的镜头生成说话视频（¥0.5/秒 @480P）")
    ap.add_argument("--lipsync-resolution", default="480P", choices=("480P", "720P"),
                    dest="lipsync_resolution")
    ap.add_argument("--lipsync-max-shots", type=int, default=0, dest="lipsync_max_shots",
                    help="最多做几镜口型（0=不限；控成本用）")
    ap.add_argument("--lipsync-all-shots", action="store_true", dest="lipsync_all_shots",
                    help="所有有对白/有图的镜头都做（默认只做特写/近景）")
    ap.add_argument("--lipsync-style", default="", choices=("", "speech", "sing", "perform"),
                    dest="lipsync_style")
    ap.add_argument("--cover-badge", default="",
                    help="封面角标（如「第 1 季」）")
    ap.add_argument("--cover-title-mode", default="overlay",
                    choices=["overlay", "draw", "none"],
                    help="标题方式：overlay=后期叠字（推荐，字形可控）/ draw=模型画 / none=不加")
    ap.add_argument("--cover-variants", type=int, default=2,
                    help="生成式海报的变体数（每张 ¥0.05；默认 2）")
    ap.add_argument("--cover-mode", default="poster", choices=["select", "generate"],
                    help="封面模式：select=从成片选帧 / generate=用角色设定图生成")
    ap.add_argument("--char-sheet-qc", action="store_true",
                    help="用 VLM 对设定板逐条判质检表（12 条，不通过/未确认会记录）")
    ap.add_argument("--char-sheet-refine", action="store_true",
                    help="生成后用 2.6 图生图做保图微调（只修细节，不改人物）")
    ap.add_argument("--char-sheet-proportion", default="adult",
                    choices=["adult", "cute"],
                    help="脸型比例：adult=标准成人 / cute=幼态（中庭短、眼大、脸圆）")
    ap.add_argument("--char-sheet-style", default="",
                    help="设定板画风：3d-guoman（默认）/ 2.5d-film / painting-cg / stylized-real / nextgen-game，也可直接填画风")
    ap.add_argument("--no-forge-voices", action="store_true",
                    help="不自动为缺音色的角色造音色（默认会造）")
    ap.add_argument("--voice", action="store_true",
                    help="启用配音轨（本机 breeze-tts-2，每句约 3~4 秒）")
    ap.add_argument("--dry-run", action="store_true",
                    help="不出图，只跑到分镜与桥接")
    ap.add_argument("--story-file", default="",
                    help="剧本源文件（UTF-8，[场N] 格式）；不给则用内置传说")
    ap.add_argument("--shots-target", type=int, default=0,
                    help="目标镜数（0=不约束）；60s 短片建议 12")
    ap.add_argument("--script-threshold", type=float, default=0.0,
                    help="剧本通过阈值（0=默认 65）；60s 无对白短片建议 55")
    ap.add_argument("--vision-max", type=int, default=12,
                    help="视觉闸最多抽检几镜（默认 12；时间紧可降到 6）")
    ap.add_argument("--qc-model", default="mimo-v2.6-flash",
                    help="质检视觉模型（默认 mimo：非推理、快；deepseek-flash 是推理模型会慢很多）")
    ap.add_argument("--target-seconds", type=float, default=0.0,
                    help="目标总时长（秒）；分镜排长了会成比例缩到它（60=一分钟短片）")
    ap.add_argument("--cast-anchor", action="append", default=[],
                    metavar="NAME=PATH",
                    help="角色名=锚点图路径（可重复）；配 --render-model 选云端模型时用于锁脸")
    ap.add_argument("--compare-local", action="store_true",
                    help="云端整集跑完后，用同一批 IR 本地再渲一遍做同镜对照（B3）")
    ap.add_argument("--style-hint", default="",
                    help="统一画风提示（拼进每镜云端提示词，保证一集风格一致）")
    ap.add_argument("--crew-profile", default="standard", dest="crew_profile",
                    choices=("minimal", "standard", "full", "custom"),
                    help="剧组编制模板：minimal/standard/full/custom（职业可选）")
    ap.add_argument("--crew-add", default="", dest="crew_add",
                    help="逗号分隔：额外启用的职位")
    ap.add_argument("--crew-remove", default="", dest="crew_remove",
                    help="逗号分隔：要移除的职位（核心/商用合规不可移）")
    ap.add_argument("--commercial", action="store_true", dest="commercial",
                    help="商用模式：强制启用合规官（版权/授权/标识）")
    ap.add_argument("--render-path", default="local",
                    choices=("local", "cloud"),
                    help="渲染路径（用户显式选）：local=本地；cloud=整集云端图生图（需 --cast-anchor 锁脸）")
    ap.add_argument("--render-model", default="",
                    help="主链路渲染模型（默认 z-image-turbo；填云端模型如 "
                         "gpt-image-2.6-sunburst 即「整集用云端跑」）")
    ap.add_argument("--backend", default="localgen",
                    choices=["localgen", "comfyui"],
                    help="出图后端（默认 localgen）。comfyui 才能编译控制图节点")
    ap.add_argument("--llm", action="store_true",
                    help="编剧与剧评人改用**真实 LLM**（其余职位仍用规则桩）——"
                         "需要 API key；产出不是确定性的")
    ap.add_argument("--llm-model", default="deepseek-flash",
                    help="`--llm` 时**生成方**（编剧）用哪个注册表模型")
    ap.add_argument("--llm-reviewer", default="mimo-v2.6-flash",
                    help="`--llm` 时**审核方**（剧评人）用哪个模型 —— "
                         "⚠️ 必须与 --llm-model 不同族（跨模型族盲读的硬要求）")
    ap.add_argument("--llm-critic-model", default="GLM-5.3-flash",
                    help="文风编辑用哪个模型（默认 GLM —— **第三个族**，"
                         "让两个审核职位不再同源）")
    ap.add_argument("--llm-critics", action="store_true",
                    help="把 `story_editor` 换成**真实 LLM 批评家**"
                         "（A 类审查职位的通用实现）。"
                         "它是 `script.draft` 的**门禁审核者**之一，"
                         "所以意见直接影响裁定。需要 --llm 的 key")
    ap.add_argument("--video-mode", action="store_true",
                    help="**真片段**模式：静帧之后把每镜动画化再拼成片。"
                         "⚠️ 实测 331s/镜 —— 2 镜 ≈11 分钟，24 镜 ≈2.3 小时")
    ap.add_argument("--video-mode-seconds", type=float, default=2.0,
                    help="每镜片段秒数（H3 上限 10 秒，2 秒最稳）")
    ap.add_argument("--llm-director", action="store_true",
                    help="先跑**导演**产出 `episode.plan`，"
                         "并按它的 shotBudget 给分镜师派活。"
                         "需要 --llm")
    ap.add_argument("--llm-previs", action="store_true",
                    help="跑**白模预演师**：每镜判断布局 -> Blender 出白模"
                         "（圆柱给人看 / 人形喂 ControlNet）。需要 --llm")
    ap.add_argument("--blender", default="",
                    help="Blender 可执行文件（配 --llm-previs）")
    ap.add_argument("--use-white-model", action="store_true",
                    help="把白模控制图注入出图（需要 ComfyUI + ControlNet）")
    ap.add_argument("--comfy-input", default="",
                    help="ComfyUI 的 input/ 目录 —— 控制图必须投放进去")
    ap.add_argument("--llm-art", action="store_true",
                    help="跑**美术指导**产出 `art.bible`，把每场的空间/材质/道具"
                         "写进分镜提示词。需要 --llm")
    ap.add_argument("--llm-compliance", action="store_true",
                    help="合规官内容初审用视觉模型（默认只做授权+交付审计）")
    ap.add_argument("--llm-scene", action="store_true",
                    help="跑**场景设计师**产出 `scene.library`（默认规则桩："
                         "从剧本原文逐字取场景，保证跨镜一致）。需要 --llm")
    ap.add_argument("--llm-schedule", action="store_true",
                    help="跑**制片主任**产出 `production.schedule`"
                         "（排期 + 风险镜）。需要 --llm")
    ap.add_argument("--llm-gaffer", action="store_true",
                    help="跑**灯光师**产出 `lighting.plan`，"
                         "把每场的光写进分镜提示词。需要 --llm")
    ap.add_argument("--llm-advisory", action="store_true",
                    help="额外跑 3 个**顾问批评家**"
                         "（连贯性 / 合规 / 节奏）。"
                         "它们**不进裁定**，只把意见写进报告 —— "
                         "先量命中率，再决定要不要升门禁。需要 --llm")
    ap.add_argument("--accept-script", action="store_true",
                    help="⚠️ **调试用**：无视剧本门禁裁定，强行进入分镜与渲染。"
                         "只用于验证**下游链路**（桥接/渲染/合成）——"
                         "正式跑不要加，它会让不合格剧本也出片")
    ap.add_argument("--workdir", default="outputs/episode_E100")
    ap.add_argument("--fresh", action="store_true", help="清空工作目录")
    ap.add_argument("--episode-id", default="E100",
                    help="集号，写进 shotId 与报告（默认 E100）。"
                         "**开新一集必须换它**，否则镜头号会重名")
    ap.add_argument("--title", default="薰衣草",
                    help="集标题（默认 薰衣草）")
    ap.add_argument("--allow-reuse", action="store_true",
                    help="允许往已有**别的集**的工作目录里写（默认拒绝）")
    ap.add_argument("--stop-after", default="",
                    choices=["", "script", "producer", "storyboard",
                             "previs", "render_start", "assemble"],
                    help="跑到这个阶段就停下，并写半成品报告（默认不停）")
    ap.add_argument("--no-video", action="store_true",
                    help="只出图，不合成 MP4")
    args = ap.parse_args(argv)

    root = Path(__file__).resolve().parents[3]
    work = root / args.workdir
    source = LAVENDER_LEGEND
    if args.story_file:
        story_path = Path(args.story_file)
        try:
            source = story_path.read_text(encoding="utf-8")
        except (OSError, ValueError) as exc:
            print(f"剧本读取失败：{exc}", file=sys.stderr)
            return 1
        print(f"  剧本来源：{story_path}（{len(source)} 字，{source.count('[场')} 场）")

    from little_crew.runtime.stage_checkpoint import input_hash

    options = {key: value for key, value in vars(args).items()
               if key not in {"from_stage", "workdir", "fresh", "stop_after", "allow_reuse", "story_file"}}
    for key in ("episode_brief", "scene_cards", "camera_map", "costume_map"):
        value = options.get(key)
        if value:
            try:
                options[key] = Path(value).read_text(encoding="utf-8")
            except (OSError, ValueError):
                pass
    stage_inputs = {"episodeId": args.episode_id, "inputHash": input_hash(source, options)}

    # ---- 防串集（2026-10-20 加；判据抽到 `runtime.episode`，与 CLI 共用）----
    #
    # 最常见的出错方式不是"写错代码"，是**把新的一集写进老目录** ——
    # 然后两集的 shotId 会重名（`SH-E100-S01-001`），缓存也会串，
    # 而报告看起来一切正常。
    old_id, conflict = check_workdir_episode(work, args.episode_id)
    if conflict and not args.fresh and not args.allow_reuse:
        print(f"  [X] {conflict}")
        print("      换一个 --workdir（推荐），或加 --fresh 清空，"
              "或加 --allow-reuse 强行覆盖")
        return 2
    print(f"  集号 {args.episode_id} · 标题 {args.title}")
    if args.fresh:
        import shutil

        shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True, exist_ok=True)

    print("=" * 78)
    print("跑通一集 —— 薰衣草传说")
    print("=" * 78)
    print(f"  工作目录 {work}")
    print(f"  引擎 {'dry-run（不出图）' if args.dry_run else 'Z-Image / local-gen'}")
    print()

    # ---------- 装配剧组 ----------
    #
    # `--llm` 时**只换编剧**，其余职位仍用规则桩。
    # 为什么一次只换一个：接真模型的问题几乎都出在提示词与输出结构上，
    # 而"五个一起换"会让归因变成猜 —— 出了问题不知道是谁的。
    stubs = default_crew_stubs()

    # ---- 剧组编制（2026-11-16）：职业可选 + 依赖闭包 ----
    from little_crew.runtime import crew_profile as _cp

    _crew = _cp.resolve(
        feature_roles=[role for enabled, role in (
            (args.voice, "dialogue_editor"), (args.llm_previs, "previs"),
            (getattr(args, "cover", False), "cover_designer")) if enabled],
        profile=str(getattr(args, "crew_profile", "standard") or "standard"),
        add=[x for x in str(getattr(args, "crew_add", "") or "").split(",")
             if x.strip()],
        remove=[x for x in str(getattr(args, "crew_remove", "") or "").split(",")
                if x.strip()],
        commercial=bool(getattr(args, "commercial", False)))
    if not _crew["ok"]:
        print("  ❌ 编制不可用：" + "；".join(_crew["errors"]))
        raise SystemExit(2)
    print(f"  剧组编制：{_crew['preset']} · 启用 {len(_crew['active'])} 位"
          + (f" · 自动补齐 {','.join(_crew['autoAdded'])}" if _crew["autoAdded"] else "")
          + f" · 验证级别 {_crew['level']}")
    if _crew["unverified"]:
        print("  ⚠️ 未验证项：" + ",".join(_crew["unverified"])
              + "（报告标 unverified，不当通过）")
    # 功能开关与编制联动：职位没选，对应功能也关（不许"偷偷跑"）
    if not _cp.feature_allowed(_crew, "character_designer"):
        args.char_sheets = False
    # 2026-11-24 合并：封面归后期统筹（标准编制已含它，--cover 才真正可用）
    if not _cp.feature_allowed(_crew, "cover_designer"):
        args.cover = False
    if args.voice and not _cp.feature_allowed(_crew, "dialogue_editor"):
        print("运行选项无效：--voice 需要启用 dialogue_editor", file=sys.stderr)
        return 3
    if not _cp.feature_allowed(_crew, "camera_operator"):
        args.video_mode = False
    # 2026-11-24 合并：白模预演归分镜师（分镜是核心职位，始终在编制里）
    if not _cp.feature_allowed(_crew, "previs"):
        args.llm_previs = False

    from little_crew.runtime.run_options import apply_media_options, media_options

    try:
        media = media_options(voice=args.voice, vision_review=args.vision_review and not args.no_vision_review,
                              vision_max=args.vision_max, lipsync=args.lipsync)
    except ValueError as exc:
        print(f"运行选项无效：{exc}", file=sys.stderr)
        return 3

    if args.llm:
        from little_crew.agent.llm import LlmClient

        writer = LlmClient(args.llm_model)
        reviewer = LlmClient(args.llm_reviewer)
        for label, cl in (("编剧", writer), ("剧评人", reviewer)):
            d = cl.describe()
            print(f"  {label}：**真实 LLM**（{d['displayName']} / "
                  f"{d['apiKeyMasked']}）")
            if not d["configured"]:
                print(f"  ❌ {label}未配置密钥（{d['apiKeyEnv']}）—— "
                      f"三处都取不到。见 STRUCTURE.md §2.0")
                return 1
        # ⚠️ 两者必须不同族 —— 同族会让门禁退化成自我签收（且不报错）
        if writer.model_id == reviewer.model_id:
            print(f"  ❌ 编剧与剧评人用了同一个模型（{writer.model_id}）—— "
                  f"跨模型族盲读要求两者不同族")
            return 1
        stubs["screenwriter"] = role_implementation("screenwriter", "llm")(client=writer)
        stubs["dramaturge"] = role_implementation("dramaturge", "llm")(client=reviewer)
        # ⚠️ **换实现要成对换**：分镜师按规则桩的产出形态（正则解析
        # `[场N]`/`@角色`）设计的，而 LLM 编剧产出的是 `scenes` 结构化
        # 数组 —— 桩读不懂，结果是"跑满 3 轮但分镜 0 个"。
        # 分镜师是**创作**职位，用生成方同族即可（它不是审核方）
        #
        # ---- 导演（若启用）----
        #
        # ⚠️ **导演先定预算，分镜在预算内分配** —— 这是"导演"这个职位
        # 真正进入协作链的方式。没这一步，`episode.plan` 只是一份没人看的文档。
        #
        # 注意：导演要看**剧本**，而剧本此刻还没产出。
        # 所以这里只绑定实现；由 `EpisodeRunner._run_director()` 在剧本定稿后
        # 调它、并把拿到的 plan 交给分镜师。
        if args.llm_director:
            stubs["producer"] = role_implementation("producer", "llm")(client=writer)
            print("  导演：**真实 LLM**（定基调与每场镜头预算）")
        if args.llm_previs:
            # 隐藏 provider：白模预演师已并入分镜师（2026-11-24），
            # 执行入口仍用 `previs/llm`，证据/报告归 storyboard_artist。
            stubs["previs"] = role_implementation("previs", "llm")(client=writer)
            print("  分镜师·白模预演：**真实 LLM**（原白模预演师并入；判断每镜机位与站位，交 Blender 出白模）")
        if args.llm_art:
            stubs["production_designer"] = role_implementation("production_designer", "llm")(client=writer)
            print("  美术指导：**真实 LLM**（定总体基调与美术 bible）")
        if args.llm_scene:
            stubs["scene_designer"] = role_implementation("scene_designer", "llm")(client=writer)
            print("  场景设计师：**真实 LLM**（逐场场景卡：空间/材质/道具/色板/年代）")
        if args.llm_schedule:
            stubs["producer"] = role_implementation("producer", "llm")(client=writer)
            print("  制片主任：**真实 LLM**（按实测单价排期 + 标风险镜）")
        if getattr(args, "llm_compliance", False):
            stubs["compliance_officer"] = role_implementation("compliance_officer", "vision")(
                client=reviewer)
            print("  合规官：**视觉初审已启用**（授权+交付审计照常，终审仍交人工/法务）")
        if args.llm_gaffer:
            stubs["gaffer"] = role_implementation("gaffer", "llm")(client=writer)
            print("  灯光师：**真实 LLM**（定每场的光与影调）")

        stubs["storyboard_artist"] = role_implementation("storyboard_artist", "llm")(client=writer)
    # ---- A 类审查职位：通用批评家（2026-10-18）----
    #
    # ⚠️ **`story_editor` 是 `script.draft` 的门禁审核者之一**
    # （`_REVIEWERS_BY_ARTIFACT["script.draft"] = (dramaturge, story_editor)`），
    # 所以换它**真的会影响裁定** —— 不是摆设。
    #
    # 另外 4 个批评家（`continuity_supervisor` / `compliance_officer` /
    # `review_board`）**已实现但还没有对应的审查阶段**：
    # `shot.image` 的审片流程目前不在这一集的流水线里。所以这里只换
    # `story_editor`，其余保持未绑定 —— **不假装它们在工作**。
    if args.llm_critics:
        if not args.llm:
            print("  ⚠️ --llm-critics 需要 --llm（否则没有客户端），已忽略")
        else:
            # ⚠️ **文风编辑用第三个模型族**（2026-10-19 加入 GLM）。
            #
            # 在此之前 `dramaturge` 与 `story_editor` 都是 MiMo ——
            # 所谓「双维审查」实际是同一模型的两个提示词，
            # 独立性弱于跨族（docs/00 §5.10.16 ①）。
            # 现在：生成方 DeepSeek / 剧评人 MiMo / 文风编辑 GLM，**三个职位三个族**。
            # ---- 审查必须**跨族**（2026-11-08 复核）----
            # 同族模型审自己写的稿 = 自我验证盲区。所以这里做两道闸：
            #   ① 没显式指定 -> 自动挑一个跨族的
            #   ② 显式指定但同族 -> **拒绝启用**（宁可没审查，也不要假独立）
            from little_crew.runtime.model_family import (  # noqa: PLC0415
                cross_family, pick_judge)

            _judge = args.llm_critic_model
            if not _judge:
                _picked = pick_judge(args.llm_model)
                if _picked["ok"]:
                    _judge = _picked["model"]
                    print(f"  审查模型自动选跨族：{_judge}（{_picked['reason']}）")
                else:
                    print(f"  ⚠️ 找不到跨族审查模型：{_picked['reason']}")
            if _judge:
                _ind = cross_family(args.llm_model, _judge)
                if not _ind["independent"]:
                    print(f"  ❌ 审查模型与生成同族，已拒绝启用：{_ind['reason']}")
                    _judge = ""
            if _judge:
                critic_client = LlmClient(_judge)
                critic = role_implementation("story_editor", "llm")(client=critic_client)
                stubs["story_editor"] = critic
                print(f"  文风编辑：**真实 LLM 批评家**"
                      f"（{_judge} / {cross_family(args.llm_model, _judge)['judgeFamily']} 族 / 盯文风一致性）")

    # ---- 配乐（`composer`，2026-11-09 重接：决策函数已单测）----
    try:
        from little_crew.runtime.music_bed import resolve

        stubs["composer"] = role_implementation("composer", "rules")(
            resolve_music=resolve,
            ffmpeg=getattr(args, "ffmpeg", "") or "ffmpeg")
        print("  配乐：composer 已绑定（素材优先，程序垫音兜底）")
    except Exception as _e_cp:                                  # noqa: BLE001
        print(f"  ⚠️ composer 绑定失败：{type(_e_cp).__name__}: {_e_cp}")

    # ---- 摄影（`camera_operator`，2026-11-08 首次绑定）----
    # 名册声明 `shot.image -> shot.video`；只在视频模式真正渲染片段。
    try:
        from little_crew.runtime.video_operator import render

        stubs["camera_operator"] = role_implementation("camera_operator", "rules")(
            render_clip=render,
            backend="h3" if getattr(args, "h3", False) else "kenburns",
            ffmpeg=getattr(args, "ffmpeg", "") or "ffmpeg")
        print("  摄影：camera_operator 已绑定（kenburns/h3）")
    except Exception as _e_co2:                                 # noqa: BLE001
        print(f"  ⚠️ camera_operator 绑定失败：{type(_e_co2).__name__}: {_e_co2}")

    # ---- 对白编辑（`dialogue_editor`，2026-11-08 首次绑定）----
    # 名册声明 `script.final -> shot.voice`；确定性实现（规则 + 已标定的估时），
    # **不调模型** —— 断句与停顿是可数的事，让模型重写只会引入抖动。
    if getattr(args, "voice", False):
        try:
            stubs["dialogue_editor"] = role_implementation("dialogue_editor", "rules")()
            print("  对白编辑：dialogue_editor 已绑定（确定性，不调模型）")
        except Exception as _e_de:                              # noqa: BLE001
            print(f"  ⚠️ dialogue_editor 绑定失败：{type(_e_de).__name__}: {_e_de}")

    # ---- 后期统筹（`post_production`，2026-11-13 合并原剪辑师+合成剪辑）----
    try:
        stubs["post_production"] = role_implementation("post_production", "rules")()
        print("  后期统筹：post_production 已绑定（确定性，不调模型）")
    except Exception as _e_pp:                                # noqa: BLE001
        print(f"  ⚠️ 后期统筹装配失败：{type(_e_pp).__name__}: {_e_pp}")

    # ---- 成片整体审（`review_board`，2026-11-08 首次绑定）----
    # 它声明的产物是 `shot.list`（不是 shot.image）—— 审的是"整集节奏/覆盖/偷懒"。
    # 与文风编辑一样**跨族**：审查方不能与生成方同族。
    if getattr(args, "llm", False):
        try:
            from little_crew.runtime.model_family import pick_judge as _pj

            _rb_pick = _pj(args.llm_model)
            if _rb_pick["ok"]:
                stubs["review_board"] = role_implementation("review_board", "llm")(
                    client=LlmClient(_rb_pick["model"]))
                print(f"  成片整体审：review_board 已绑定"
                      f"（{_rb_pick['model']} / 跨族）")
            else:
                print(f"  ⚠️ review_board 未绑定：{_rb_pick['reason']}")
        except Exception as _e_rb:                              # noqa: BLE001
            print(f"  ⚠️ review_board 绑定失败：{type(_e_rb).__name__}: {_e_rb}")

    # ---- 导演（2026-11-05 补）----
    #
    # 🔴 **整集链路里一直没有导演。**
    # `bind("producer", ...)` 只出现在测试里；`episode_demo` 从不绑定它，
    # 于是 `_run_director()` 一开始就早退，`episode.plan` **从来没被产出过**。
    # 后果：① 分镜拿不到预算 ② 接口清单的「预算偏差」永远没有输入
    #      （真跑里 `inputs.planScenes = 0` 才被发现）。
    if args.llm:
        stubs["producer"] = role_implementation("producer", "llm")(client=LlmClient(args.llm_model))
        print("  导演：**真实 LLM**（产出 episode.plan，喂给分镜师的预算）")

    if not args.llm:
        print("  编剧：规则桩（确定性）")
    # 预算（2026-11-12）：从环境变量读；一个都没设就是 unlimited（行为不变）。
    #   LITTLE_CREW_BUDGET_WALL_MS / _STEPS / _TOKENS / _CNY
    from little_crew.agent.budget import BudgetLedger as _Ledger

    _ledger = _Ledger.from_env()
    if not _ledger.unlimited():
        print(f"  预算：{_ledger.limits}（超限会返回 F-BUDGET 并中止该步）")
    orch = CrewOrchestrator(
        max_rounds=3,
        budget=_ledger.limits,
        model_families={"screenwriter": "deepseek", "storyboard_artist": "deepseek",
                        "dramaturge": "mimo", "story_editor": "glm",
                        "review_board": "qwen"})
    # 质检员（2026-11-12）：看图判崩没崩，产物 `qc.report` 由 run() 消费。
    # 装配时把单镜视觉检查注入场记职位。
    try:
        from little_crew.review.vision_review import review

        _qc_client = None
        if args.llm:
            _qc_client = LlmClient(getattr(args, "qc_model", "mimo-v2.6-flash")
                                   or "mimo-v2.6-flash", timeout_s=45)
            print(f"  质检员：**真实视觉模型**（{_qc_client.model_id}）")
        else:
            print("  质检员：未绑（没有 LLM 客户端，视觉闸退回直调）")
        if _qc_client is not None:
            # 隐藏 provider：场记并入审片（2026-11-24），执行入口仍是
            # `continuity_supervisor/vision`，报告/画布归 review_board。
            stubs["continuity_supervisor"] = role_implementation("continuity_supervisor", "vision")(
                review_images=review, client=_qc_client,
                max_shots=media["vision_max_shots"])
    except Exception as _e_qc0:                                # noqa: BLE001
        print(f"  ⚠️ 质检员装配失败：{type(_e_qc0).__name__}: {_e_qc0}")

    _rm = _cp.apply_to_stubs(stubs, _crew)["removed"]
    if _rm:
        print("  编制裁剪：未绑定 " + ",".join(_rm))
    orch.bind_many(stubs)

    # ---------- 装配渲染 ----------
    ck = RenderCheckpoint(work / "checkpoint", episode_id=args.episode_id)
    if args.dry_run:
        renderer = CachingRenderer(
            RenderSession(_DryChannel(), _null_compiler()),
            ContentCache(work / "cache"),
            fetcher=lambda r: f"PNG:{r.uri}".encode(), checkpoint=ck)
        backend = None
    else:
        _rm = str(getattr(args, "render_model", "") or "").strip()
        if not _rm and str(getattr(args, "render_path", "local")) == "cloud":
            _rm = "gpt-image-2.6-sunburst"
        spec = build_default_registry().get(_rm or "z-image-turbo")
        if spec is None:
            print(f"  ❌ 渲染模型 {_rm!r} 未注册（可用 --render-model 指定已注册模型）")
            return 1
        if _rm:
            print(f"  渲染模型：{_rm}（{spec.display_name}）")
        # 后端由 `--backend` 决定（默认 localgen，与改造前一致）。
        #
        # 改造前这里写死 `BackendKind.HTTP` —— 于是整集永远走 local-gen，
        # 而 `composition.zimage_controlnet` 是 **ComfyUI 专用**，
        # 结果白模控制图生成了也永远编译不进去。
        from little_crew.runtime.backend_select import (
            describe as _describe_backend,
            make_channel as _make_channel,
            pick_backend as _pick_backend,
        )

        from little_crew.compiler.router import route_execution
        from little_crew.models.spec import TaskKind

        try:
            be = route_execution(spec, _pick_backend(spec, args.backend), TaskKind.IMAGE_T2I)
        except ValueError as exc:
            print(f"  ❌ {exc}")
            return 1
        print(f"  后端 {args.backend} -> {_describe_backend(be)}")
        ch = _make_channel(be, timeout_s=1800)
        # 云端后端：根路径通常 401/404，探活必假 —— **不探，直接信配置**（与角色设计师一致）
        if bool(getattr(be, "is_local_by_default", True)):
            okv, why = ch.available()
            if not okv:
                print(f"  ❌ {args.backend} 不可用：{why}")
                print("     先启动服务，或加 --dry-run 只验证到分镜。")
                return 1
        else:
            print("  云端后端：跳过探活（远端根路径不接受健康检查）")
        # **编译器按后端选**（2026-10-22）：`_null_compiler()` 意味着 IR 从不被编译
        # —— 一直是「一份 http 形态的任务」，ComfyUI 收不了，而 local-gen 正好要它。
        _comp = (_comfy_compiler(ch, be.endpoint)
                 if be.kind is BackendKind.COMFYUI else _null_compiler())
        renderer = CachingRenderer(RenderSession(ch, _comp),
                                   ContentCache(work / "cache"),
                                   fetcher=artifact_fetcher_for(ch),
                                   checkpoint=ck)
        backend = be

    # ---------- 对照用本地渲染器（B3）----------
    # 主渲染器可能是云端（--render-model 选中云端模型）；对照必须显式用本地，
    # 否则会把云端再跑一遍（第一次跑就白花了 ¥1.6）。
    _local_renderer = None
    if getattr(args, "compare_local", False) and not args.dry_run:
        try:
            from little_crew.runtime.backend_select import (
                make_channel as _mk_ch2, pick_backend as _pick_be2)
            from little_crew.runtime.cache import ContentCache as _CC2
            from little_crew.runtime.cached_render import (
                CachingRenderer as _CR2,
                artifact_fetcher_for as _af2)
            from little_crew.runtime.cache_measure import _null_compiler as _nc2
            from little_crew.runtime.render import RenderSession as _RS2
            from little_crew.runtime.checkpoint import RenderCheckpoint as _RC2

            _spec2 = build_default_registry().get("z-image-turbo")
            _be2 = _pick_be2(_spec2, args.backend)
            _ch2 = _mk_ch2(_be2, timeout_s=1800)
            _ok2, _why2 = _ch2.available()
            if not _ok2:
                print(f"  ⚠️ 对照已关闭：本地后端 {args.backend} 不可用（{_why2}）")
            else:
                _local_renderer = _CR2(
                    _RS2(_ch2, _nc2()), _CC2(work / "cache_local"),
                    fetcher=_af2(_ch2),
                    checkpoint=_RC2(work / "checkpoint_local",
                                    episode_id=args.episode_id))
                print(f"  对照：本地渲染器就绪（{args.backend}）")
        except Exception as _e2:                              # noqa: BLE001
            print(f"  ⚠️ 对照本地渲染器构建失败：{type(_e2).__name__}: {_e2}")

    # ---------- 跑 ----------
    runner = _Runner(orch, renderer, episode_id=args.episode_id,
                     title=args.title, backend=backend)
    apply_media_options(runner, media)
    runner.checkpoint_inputs = stage_inputs
    # ---- 续跑（2026-11-08）----
    _resume_info = None
    if getattr(args, "from_stage", ""):
        from little_crew.runtime import stage_checkpoint as _sc0

        _wd0 = work
        _chk = _sc0.check(_wd0, args.from_stage,
                          inputs=stage_inputs)
        print(f"  续跑自 {args.from_stage}：{_chk['reason']}")
        if _chk["ok"] and _chk["reuse"]:
            reuse = set(_chk["reuse"])

            def replay(stage, key):
                return _sc0.payload_of(_wd0, stage, key) if stage in reuse else None

            _resume_info = {
                "from": args.from_stage,
                "draft": replay("script", "draft"),
                "shotList": replay("storyboard", "shotList"),
                "irHashes": replay("render", "irHashes") or {},
                "irJson": replay("render", "irJson") or {},
                # 预演产物（2026-11-12）：有就复用，不重跑白模
                "previs": {"firsts": replay("previs", "firsts") or {},
                           "resolution": replay("previs", "resolution") or [640, 384]},
                "reuse": _chk["reuse"], "recompute": _chk["recompute"],
            }
            runner.resume_data = _resume_info
            print(f"    复用 {_chk['reuse']} · 重算 {_chk['recompute']}")
        else:
            print("  ⚠️ 续跑条件不满足，改为完整跑一遍")

    runner.human_gate_enabled = bool(args.human_gate)
    runner.gate_auto = str(getattr(args, 'gate_auto', '') or '')

    runner.character_sheets_enabled = bool(getattr(args, "char_sheets", False))
    runner.character_sheets_limit = int(getattr(args, "char_sheet_limit", 6) or 6)
    runner.character_sheet_style = str(getattr(args, "char_sheet_style", "") or "")
    # ---- 运行选项（2026-11-14 A1）：抽到 `runtime.run_options`，与 CLI/Server 共用 ----
    from little_crew.runtime.run_options import (
        apply_anchor_appearance as _apply_anchor,
        set_script_threshold as _set_th,
    )

    runner.target_seconds = float(getattr(args, "target_seconds", 0.0) or 0.0)
    runner.shots_target = int(getattr(args, "shots_target", 0) or 0)
    _th = _set_th(float(getattr(args, "script_threshold", 0.0) or 0.0))
    runner.script_threshold = _th or None
    if _th > 0:
        print(f"  剧本阈值：{_th:.0f}（默认 65；阻断级意见仍照旧阻断）")
    runner.style_hint = str(getattr(args, "style_hint", "") or "")
    runner.render_path = str(getattr(args, "render_path", "local") or "local")
    runner.cloud_model = (str(getattr(args, "render_model", "") or "")
                          or ("gpt-image-2.6-sunburst"
                              if runner.render_path == "cloud" else ""))
    _ai = _apply_anchor(runner, getattr(args, "cast_anchor", None))
    if _ai.get("castAnchors"):
        print(f"  角色锚点：{'、'.join(_ai['castAnchors'])}"
              + (f" · 外观锁定 {_ai['appearances']} 个（来自 sheet.json）"
                 if _ai.get("appearances") else ""))
    runner.compare_local = bool(getattr(args, "compare_local", False))
    if _local_renderer is not None:
        runner.local_renderer = _local_renderer
        runner.local_backend = _be2
    elif getattr(args, "compare_local", False):
        runner.compare_local = False          # 没有本地渲染器就不要空跑
    runner.character_sheet_proportion = str(getattr(args, "char_sheet_proportion", "adult") or "adult")
    runner.character_sheet_refine = bool(getattr(args, "char_sheet_refine", False))
    runner.character_sheet_qc = bool(getattr(args, "char_sheet_qc", False))
    runner.cloud_model = (str(getattr(args, "cloud_model", "") or "")
                          or str(getattr(args, "render_model", "") or ""))
    runner.cover_enabled = bool(getattr(args, "cover", False))
    runner.cover_mode = str(getattr(args, "cover_mode", "poster") or "poster")
    runner.cover_variants = int(getattr(args, "cover_variants", 2) or 2)
    runner.cover_title = str(getattr(args, "cover_title", "") or "")
    runner.cover_title_mode = str(getattr(args, "cover_title_mode", "overlay") or "overlay")
    runner.cover_title_style = str(getattr(args, "cover_title_style", "banner") or "banner")
    runner.cover_subtitle = str(getattr(args, "cover_subtitle", "") or "")
    runner.cover_badge = str(getattr(args, "cover_badge", "") or "")
    # ---- 口型视频通道（2026-11-15）----
    # ---- 相机参数（2026-11-15）----
    from little_crew.runtime.run_options import (
        _camera_of as _cam_of, _load_camera_map as _load_cmap,
    )

    try:
        runner.camera_default = _cam_of(
            str(getattr(args, "camera_focal", "") or ""),
            str(getattr(args, "camera_aperture", "") or ""),
            str(getattr(args, "camera_body", "") or ""),
            str(getattr(args, "camera_lens", "") or ""),
            str(getattr(args, "camera_angle", "") or "")) or None
        runner.camera_map = _load_cmap(str(getattr(args, "camera_map", "") or "")) or None
        from little_crew.runtime.run_options import _load_scene_cards as _load_scenes

        runner.scene_cards = _load_scenes(
            str(getattr(args, "scene_cards", "") or "")) or None
        from little_crew.runtime.run_options import _load_costume_map as _load_cm

        runner.costume_map = _load_cm(
            str(getattr(args, "costume_map", "") or "")) or None
        if runner.costume_map:
            print(f"  造型覆盖：{len(runner.costume_map)} 条（按镜头/场次选造型）")
        if runner.scene_cards:
            print(f"  场景卡：{len(runner.scene_cards)} 张（确定性注入）")
        if runner.camera_default:
            print(f"  相机参数：{runner.camera_default}（查表→提示词）")
        if runner.camera_map:
            print(f"  相机覆盖：{len(runner.camera_map)} 条（按镜头/场次）")
    except Exception as _e_cam:                              # noqa: BLE001
        print(f"  ⚠️ 相机参数无效：{_e_cam}")

    runner.scene_views_enabled = args.scene_views and not args.dry_run
    runner.scene_concepts_enabled = args.scene_concepts and not args.dry_run
    runner.scene_views_hero_max = args.scene_views_hero_max
    from little_crew.runtime.run_options import parse_scene_tiers as _pst
    runner.scene_views_tiers = _pst(getattr(args, "scene_views_tiers", ""))
    runner.scene_views_llm = not bool(getattr(args, "scene_views_no_llm", False))
    runner.series_dir = str(getattr(args, "series_dir", "") or "")
    _brief_path = str(getattr(args, "episode_brief", "") or "")
    if _brief_path:
        try:
            import json as _bj
            runner.episode_brief = _bj.loads(open(_brief_path, encoding="utf-8").read())
            print(f"  本章契约 brief：{runner.episode_brief.get('chapterId')}")
        except Exception as _be:
            print(f"  ⚠️ brief 读取失败：{_be}")
            runner.episode_brief = None
    if runner.series_dir:
        print(f"  系列台账：{runner.series_dir}（跨集复用/升档）")
    if runner.scene_views_enabled:
        print("  场景空间视图：开（按导演/镜头信号自动选 Tier1/Tier2）")
    runner.lipsync_enabled = bool(getattr(args, "lipsync", False))
    runner.lipsync_resolution = str(getattr(args, "lipsync_resolution", "480P") or "480P")
    runner.lipsync_max_shots = int(getattr(args, "lipsync_max_shots", 0) or 0)
    runner.lipsync_all_shots = bool(getattr(args, "lipsync_all_shots", False))
    runner.lipsync_style = str(getattr(args, "lipsync_style", "") or "")
    if runner.lipsync_enabled:
        print(f"  口型通道：开（{runner.lipsync_resolution} · ¥0.5/秒@480P）")
    runner.cover_title_style = str(getattr(args, "cover_title_style", "banner") or "banner")
    runner.cover_subtitle = str(getattr(args, "cover_subtitle", "") or "")
    runner.cover_badge = str(getattr(args, "cover_badge", "") or "")
    runner.title = str(getattr(args, "title", "") or "")
    runner.character_sheet_qc_strict = bool(getattr(args, "char_sheet_qc_strict", False))
    runner.storyboard_retries = int(getattr(args, 'storyboard_retries', 2))
    runner.voice_debug = bool(args.voice)
    runner.forge_voices = bool(args.voice) and not args.no_forge_voices
    runner.ffmpeg = r"D:\AI\FFmpeg\bin\ffmpeg.exe"
    runner.final_enabled = bool(args.final)   # §3.11 配音轨（默认关闭）
    runner.engine_seed = args.seed
    runner.engine_steps = args.steps
    runner.workdir = work
    runner.crew_profile = _crew
    # ⚠️ 调试开关：只为验证下游链路，**正式跑不要开**。
    # 开了之后 `scriptVerdict` 仍会如实显示 REVISE —— 不掩盖剧本没过这一事实。
    runner.force_accept_script = bool(args.accept_script)
    runner.video_mode = bool(args.video_mode)
    runner.video_seconds = float(args.video_mode_seconds)
    # 2026-11-16：视频模型决定"是否需要外部 TTS"（H3 原生音频 → 不起 TTS）
    runner.video_model = ("minimax-h3" if getattr(args, "h3", False)
                          else "wan22-5b-ti2v")
    runner._workdir = work
    # ---- 白模（2026-10-19）----
    runner.stop_after = str(args.stop_after or "")
    if runner.stop_after:
        print(f"  ⏸ 按要求停在「{runner.stop_after}」后")
    from little_crew.config import blender_endpoint, blender_executable

    runner.blender_exe = str(args.blender or "")
    runner.use_white_model = bool(args.use_white_model)
    runner.comfy_input_dir = (Path(args.comfy_input) if args.comfy_input else None)
    if args.use_white_model and not (blender_executable(runner.blender_exe) or blender_endpoint()):
        print("  ⚠️ --use-white-model 需要配置 Blender 白模服务，或传入 --blender")
    if args.use_white_model and not args.comfy_input:
        print("  ⚠️ --use-white-model 需要 --comfy-input（控制图必须投放进 ComfyUI 的 input/）")
    if args.video_mode:
        print(f"  视频模式：**真片段**（{args.video_mode_seconds}s/镜，"
              f"约 331s/镜 —— 请估算总耗时）")
    # 顾问批评家：**不进裁定**，只产意见（见 EpisodeRunner.advisory_critics）
    # 2026-11-24：场记已并入审片 —— 批评家仍用隐藏 provider id 执行，
    # 报告里的 `position` 会映射回合并后的职位（review_board）。
    if args.llm_advisory and args.llm:
        runner.advisory_critics = ("continuity_supervisor",
                                   "compliance_officer")
        print("  顾问批评家：连贯性 / 合规 / 节奏（**不进裁定**）")
    if args.accept_script:
        print("  ⚠️ --accept-script：无视剧本门禁裁定（仅用于验证下游）")

    # 产物散落在缓存的**分片目录**里，所以要能按文件名找回来。
    # 视频层要求调用方提供解析方式 —— 它不该去猜目录结构。
    #
    # 解析器抽在 `runtime.episode.artifact_resolver`（2026-10-23 审计 H-21）：
    # 产品 CLI 也需要同一个东西，两处各写一份必然漂移 ——
    # 而漂移的表现是"demo 能合视频、CLI 永远合不出来"。
    runner.resolve_artifact = (None if args.no_video
                               else artifact_resolver(work))
    if not args.no_video:
        print(f"  视频合成已启用（产物按名解析于 {work.name}/）")

    print("【1–2】剧本闭环 + 分镜")
    print("-" * 78)
    t0 = time.perf_counter()
    # ---- 中断也要留记录（2026-10-20）----
    #
    # 正常结束时 `run.report.json` 会写全。但**中途停下时原来什么都没有** ——
    # 跑了 26 分钟、第 30 镜发现不对、停下，然后没有任何东西说明
    # "前 29 镜是怎么判的、卡在哪"。
    #
    # 所以这里捕获三类收尾：Ctrl+C、异常、主动停（`--stop-after`）。
    try:
        res = runner.run(source, limit=args.limit)
    except (KeyboardInterrupt, StopRequested) as exc:
        from little_crew.runtime.episode import StopRequested as _SR  # noqa: F401
        from little_crew.runtime.partial_report import (
            summary_line,
            write_partial,
        )

        pth = write_partial(
            work,
            episode_id=args.episode_id,
            title=args.title,
            stage=getattr(runner, "stage", ""),
            reason=str(exc) or "用户中断",
            trace=getattr(runner, "trace", {}),
            started_at=getattr(runner, "_t0", None),
        )
        print()
        print("  ⏸ 已停下 —— 半成品报告已写：")
        print(f"    {pth}")
        print(f"    {summary_line(pth)}")
        print("    续跑：用同一个 --workdir 再跑（已算的不重算）")
        try:
            if getattr(runner, "progress", None) is not None:
                runner.progress.finish(ok=False, error=f"中断：{exc}")
        except Exception:                                    # noqa: BLE001
            pass
        return 0
    except Exception as exc:                                # noqa: BLE001
        from little_crew.runtime.partial_report import write_partial

        pth = write_partial(
            work,
            episode_id=args.episode_id,
            title=args.title,
            stage=getattr(runner, "stage", ""),
            reason=f"{type(exc).__name__}: {exc}",
            trace=getattr(runner, "trace", {}),
            started_at=getattr(runner, "_t0", None),
        )
        print(f"  ❌ 出错（{type(exc).__name__}），半成品报告：{pth}")
        try:
            if getattr(runner, "progress", None) is not None:
                runner.progress.finish(ok=False, error=f"{type(exc).__name__}: {exc}")
        except Exception:                                    # noqa: BLE001
            pass
        raise
    wall = time.perf_counter() - t0
    # 进度终态：正常结束（成功/失败都写，便于外部区分"跑完"与"卡住"）
    try:
        if getattr(runner, "progress", None) is not None:
            runner.progress.finish(ok=bool(getattr(res, "ok", False)),
                                   error=str(getattr(res, "reason", "") or ""))
    except Exception:                                        # noqa: BLE001
        pass

    # 调用树 + 预算落盘（2026-11-12）：span 只在内存，崩溃即丢
    try:
        from little_crew.runtime.trace_dump import dump as _trace_dump

        _spans = []
        try:
            _rt = getattr(orch, "runtime", None)
            _spans = _rt.spans() if hasattr(_rt, "spans") else []
        except Exception:                                    # noqa: BLE001
            _spans = []
        _ledger = {}
        try:
            _ledger = orch.ledger.as_dict()
        except Exception:                                    # noqa: BLE001
            _ledger = {}
        _tp = _trace_dump(work, episode_id=args.episode_id,
                          ok=bool(getattr(res, "ok", False)),
                          stages=getattr(runner, "trace", {}) or {},
                          spans=_spans, budget=_ledger,
                          reason=str(getattr(res, "reason", "") or ""))
        if _tp:
            print(f"  调用树：{len(_spans)} 条 span -> {_tp}")
    except Exception:                                        # noqa: BLE001
        pass

    # 剧本与分镜的中间结果
    black = orch.snapshot()["blackboard"]
    cycle_rounds = res.script_rounds
    print(f"  剧本：{cycle_rounds} 轮 → {res.script_verdict}")
    print(f"  分镜：{res.planned_shots} 个镜头"
          f"（全集 {res.shot_count}）")

    # ---- 场景越权 -> 否决（2026-11-01）----
    #
    # 下游（分镜）引入了上游（剧本）没有的场景主体时，产物**不算交付成功**。
    # 实测依据：三镜盲判里两镜只得 1 分，根因就是提示词里「山坡」与「花田」并存。
    if getattr(runner, "scene_veto", False):
        print()
        print("  ❌ 场景越权 —— 交付被否决（下游改了上游要的场景）")
        for _c in runner.scene_conflicts[:3]:
            if _c.get("severity") == "error":
                print(f"     {_c.get('shotId')}: {_c.get('reason', '')[:88]}")
        print("     处置：退回分镜重写（不得引入剧本未授权的场景主体）")
        # ⚠️ **否决也要把证据写下来**（2026-11-10）：
        # 原来这里直接 return 3，于是整集**没有 master.json / run.report.json**，
        # 外部只能看到"退出码 1"，看不到"为什么没交付" —— 正是我们反复说的
        # "缺席可辨"被违反。现在照样写交付目录（含否决原因），再退出。
        try:
            from little_crew.runtime.episode import write_delivery as _wd_v

            _m_v = getattr(res, "manifest", None)
            _ev_v = getattr(res, "evidence", None)
            write_delivery(Path(args.workdir), manifest=_m_v,
                           evidence=_ev_v, result=res)
            _rej = Path(args.workdir) / "delivery" / "rejection.json"
            _rej.write_text(__import__("json").dumps({
                "kind": "delivery.rejection",
                "reason": "场景越权（分镜引入了剧本未授权的场景主体）",
                "conflicts": [c for c in runner.scene_conflicts
                              if c.get("severity") == "error"][:10],
            }, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"     已记录否决原因 -> {_rej}")
        except Exception as _e_v:                              # noqa: BLE001
            print(f"     ⚠️ 否决记录未写出：{type(_e_v).__name__}: {_e_v}")
        return 3

    if args.dry_run:
        print()
        print("=" * 78)
        _print_advisory(res)
        print(f"dry-run 结束：剧本与分镜已跑通（{wall:.1f}s），未出图")
        print("=" * 78)
        return 0

    print()
    print("【3–4】桥接 + 渲染")
    print("-" * 78)
    print(f"  实算 {res.rendered}  命中 {res.cache_hits}  失败 {res.failed}")
    print(f"  耗时 {res.wall_seconds:.1f}s")
    if _resume_info:
        try:
            import json as _jr

            _outr = Path(args.workdir) / "delivery"
            _outr.mkdir(parents=True, exist_ok=True)
            (_outr / "resume.json").write_text(
                _jr.dumps({"kind": "episode.resume", **_resume_info,
                           "wallSeconds": round(res.wall_seconds, 1)},
                          ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:                                    # noqa: BLE001
            pass
    for f in res.failures[:5]:
        print(f"    ❌ {f['graphId']}  [{f['failure']}] {f['reason'][:60]}")

    print()
    print("【5】成片清单与交付证据")
    print("-" * 78)
    if res.manifest is None:
        # ⚠️ **这条提前退出路径也必须显示分类与处置** ——
        # 剧本没过是最常见的失败，而它根本走不到最后那行报告。
        # （第一版只加在最后一行，导致最常见的失败反而看不到分类。）
        print(f"  ❌ {res.reason}")
        if res.failure_kind:
            print(f"  失败分类 {res.failure_kind}")
            print(f"  处置     {FAILURE_ACTIONS.get(res.failure_kind, '（未登记）')}")
        return 1
    m = res.manifest
    print(f"  成片：{m.shot_count} 镜 / {m.total_seconds:.1f} 秒"
          f"（阶段 {m.stage}，待补 {'/'.join(m.pending_stages)}）")
    print()
    print(f"  {'镜头':<24} {'景别':<14} {'运镜':<12} {'时长':>6}  产物")
    print("  " + "-" * 74)
    for e in m.shots:
        mark = "✅" if e["ready"] else "❌"
        print(f"  {e['shotId']:<24} {e['shotSize']:<14}"
              f" {e['cameraMovement']:<12} {e['durationSec']:>5.1f}s"
              f"  {mark} {len(e['artifacts'])}")

    # ---------- 视频 ----------
    if res.video is not None:
        print()
        print("【6】视频合成")
        print("-" * 78)
        v = res.video
        if hasattr(v, "ok"):
            print(f"  {'✅ 成片' if v.ok else '⚠️ 部分成功'}  "
                  f"{v.clips_built}/{v.clips_total} 镜  "
                  f"{v.seconds:.1f} 秒  {v.bytes/1024/1024:.2f} MB  "
                  f"墙钟 {v.wall_seconds:.1f}s")
            if v.reason and not v.ok:
                print(f"  说明：{v.reason}")
            if v.stderr_tail:
                print(f"  首条错误：{v.stderr_tail[:140]}")
        else:
            print(f"  ⚠️ 未合成：{v}")

    ev = res.evidence
    print()
    print("  交付证据链：")
    print(f"    产物 {len(ev.artifacts)} 个   内容哈希 {len(ev.ir_hashes)} 条")
    print(f"    缓存：命中 {ev.cache_hits} / 实算 {ev.rendered}，"
          f"节省 {ev.seconds_saved:.1f}s")
    print("    硬规则校验：")
    for k, v in ev.checks.items():
        print(f"      {'✅' if v else '❌'} {k}")

    _print_advisory(res)

    # ---------- 落盘 ----------
    # 与产品 CLI 共用同一份实现（`runtime.episode.write_delivery`）——
    # 报告页按 `<work>/delivery/` 读三份文件，两边必须一致（审计 M-28）。
    out_dir = write_delivery(work, result=res, manifest=m, evidence=ev)
    report = work / "report" / "index.html"
    if report.is_file():
        print(f"  交付报告：{report.resolve()}")

    print()
    print("=" * 78)
    print(f"结果：{'✅ 跑通一集' if res.ok else '⚠️ 未完全跑通'} —— {res.reason}")
    # **失败分类 + 处置建议**（2026-10-17）：
    # 只说"未通过"会让读者把三种完全不同的情况混成一个 ——
    #   评审服务抽风 / 判定作废 / 产物真的不够好
    # 它们的处置分别 是"重跑 / 换族重审 / 返工"，差别很大。
    if res.failure_kind:
        print(f"  失败分类 {res.failure_kind}")
        print(f"  处置     {FAILURE_ACTIONS.get(res.failure_kind, '（未登记）')}")
    print(f"  覆盖率 {res.coverage:.0%}（{res.rendered + res.cache_hits}"
          f"/{res.planned_shots} 镜有产物）")
    print(f"  墙钟 {wall:.1f}s   成片时长 {res.total_seconds:.1f}s")
    # ---- 资产落盘（2026-10-21）----
    #
    # 角色定妆表原来只活在内存与那次报告里 —— 换一集就从头再生成，
    # 无法「还是这个少女」。这里把它落成 `assets/characters/<角色>/sheet.json`，
    # 并记下来源（哪一集、什么 seed），供下一集 `--inputs` 复用。
    try:
        from little_crew.runtime.assets import write_characters

        _chars = getattr(res, "characters", None) or {}
        _sheets = _chars.get("sheets") if isinstance(_chars, dict) else None
        if _sheets:
            _man = write_characters(work, _sheets,
                                    episode_id=args.episode_id,
                                    seed=str(_chars.get("seed") or ""))
            print(f"  资产：{len(_man['characters'])} 个角色 -> "
                  f"{work / 'assets' / 'characters'}")
    except Exception as _e:                                    # noqa: BLE001
        print(f"  ⚠️ 资产落盘失败（不影响交付）：{type(_e).__name__}: {_e}")

    print(f"  交付物写入 {out_dir}")
    print("=" * 78)
    _print_clips(runner, args.video_mode)
    _print_audio(runner, args.video_mode)

    return 0 if res.ok else 1


class _Runner(EpisodeRunner):
    """把后端交给流水线 —— HTTP 与编译两条路的差异只在这里。"""

    def __init__(self, orch: Any, renderer: Any, *, episode_id: str,
                 title: str, backend: Any) -> None:
        super().__init__(orch, renderer, episode_id=episode_id, title=title)
        self._backend = backend

    def engine_backend(self) -> Any:
        return self._backend


class _DryChannel:
    """dry-run 用的假通道。"""

    def __init__(self) -> None:
        self.endpoint = "http://dry:1"
        self.channel_id = "dry"
        self._n = 0
        self._by: dict[str, Any] = {}

    def available(self) -> tuple[bool, str]:
        return True, ""

    def submit(self, job: Any) -> Any:
        if job.idempotency_key in self._by:
            return self._by[job.idempotency_key]
        self._n += 1
        h = JobHandle(job_id=job.idempotency_key, channel_id=f"d{self._n}",
                      status=JobStatus.PENDING)
        self._by[job.idempotency_key] = h
        return h

    def poll(self, h: Any) -> Any:
        h.status = JobStatus.SUCCEEDED
        return h

    def collect(self, h: Any) -> list[Any]:
        return [ArtifactRef(kind="image", uri=f"/view?filename={h.channel_id}.png")]

    def reconcile(self, ids: Any) -> dict:
        return {}

    def cancel(self, h: Any) -> None:
        pass


if __name__ == "__main__":
    raise SystemExit(main())
