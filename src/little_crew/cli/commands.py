"""CLI 子命令的实现。

设计原则
--------
**命令是"薄编排"，不是"第二套实现"。**
每个命令只做三件事：① 解析参数与配置 ② 组装已有的层 ③ 呈现结果。
判定逻辑在 `review/`，执行在 `runtime/`，编译在 `compiler/` ——
本模块**不复制**它们中的任何一条规则。

这样做的理由很实际：**若命令里藏了业务规则，那些规则就永远不会被测到**
（测试测的是层，不是 CLI）。而 CLI 一旦成为事实上的第二实现，
两边迟早漂移，且漂移无法察觉。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from little_crew.cli import ExitCode

__all__ = ["cmd_probe", "cmd_compile", "cmd_shot", "cmd_episode"]


# ---------------------------------------------------------------------------
# 公共工具
# ---------------------------------------------------------------------------

def _endpoints(args: Any) -> tuple[str, str]:
    """解析两个端点。**参数 > .env > 默认**。"""
    from little_crew.config import env_value, local_gen_endpoint

    comfy = (getattr(args, "comfyui", "") or ""
             or env_value("COMFYUI_ENDPOINT", "")
             or "http://127.0.0.1:8188")
    local = local_gen_endpoint(getattr(args, "local_gen", ""))
    return comfy.rstrip("/"), local.rstrip("/")


def _emit(args: Any, human: str, machine: dict[str, Any]) -> None:
    """统一输出：`--json` 给机器，默认给人。"""
    if getattr(args, "json", False):
        print(json.dumps(machine, ensure_ascii=False, indent=2))
    else:
        print(human)


def _repo_root() -> Path:
    """项目根（`src/little_crew/cli/` 往上三层）。"""
    return Path(__file__).resolve().parents[3]


# ---------------------------------------------------------------------------
# probe
# ---------------------------------------------------------------------------

def cmd_probe(args: Any) -> int:
    """探测环境：两个通道是否可用、能力矩阵有多少节点。"""
    from little_crew.capability.capability import probe_from_object_info
    from little_crew.models.spec import Backend, BackendKind
    from little_crew.runtime.channels.comfy import ComfyChannel
    from little_crew.runtime.channels.http import HttpChannel

    comfy_ep, local_ep = _endpoints(args)
    report: dict[str, Any] = {
        "comfyui": {"endpoint": comfy_ep},
        "localGen": {"endpoint": local_ep},
    }
    lines = ["环境探测", "=" * 60]

    # ---- ComfyUI ----
    ch = ComfyChannel(Backend(kind=BackendKind.COMFYUI, endpoint=comfy_ep,
                              is_local_by_default=True),
                      endpoint=comfy_ep, timeout_s=60)
    ok, why = ch.available()
    report["comfyui"].update({"available": ok, "detail": why})
    lines.append(f"  ComfyUI   {comfy_ep}")
    lines.append(f"    {'✅ 可用' if ok else '❌ 不可用'}  {why}")

    if ok:
        try:
            raw = ch.probe_catalog()
            m = probe_from_object_info(raw, endpoint=comfy_ep,
                                       comfy_version="unknown")
            report["comfyui"].update({
                "nodeCount": m.node_count(),
                "catalogHash": m.catalog_hash(),
            })
            lines.append(f"    节点 {m.node_count()} 个   "
                         f"catalogHash={m.catalog_hash()[:24]}…")

            # 关键节点是否在位（决定哪些能力可用）
            needed = ("ZImageFunControlnet", "ModelPatchLoader", "ImageBlur",
                      "UNETLoader", "CLIPLoader", "VAELoader",
                      "CheckpointLoaderSimple", "KSampler")
            have = {n: m.spec(n) is not None for n in needed}
            report["comfyui"]["nodes"] = have
            missing = [n for n, v in have.items() if not v]
            lines.append(f"    关键节点 {'全部在位' if not missing else '缺 ' + ', '.join(missing)}")

            if getattr(args, "save_snapshot", ""):
                p = Path(args.save_snapshot)
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(json.dumps(m.to_snapshot(), ensure_ascii=False,
                                        indent=2), encoding="utf-8")
                lines.append(f"    快照已存 {p}")
                report["comfyui"]["snapshot"] = str(p)
        except Exception as e:                          # noqa: BLE001
            report["comfyui"]["error"] = f"{type(e).__name__}: {e}"
            lines.append(f"    ⚠️ 能力探测失败：{type(e).__name__}: {e}")

    # ---- local-gen ----
    hch = HttpChannel(Backend(kind=BackendKind.HTTP, endpoint=local_ep,
                              path="/v1/images/generations",
                              is_local_by_default=True),
                      timeout_s=60)
    ok2, why2 = hch.available()
    report["localGen"].update({"available": ok2, "detail": why2})
    lines.append(f"  local-gen {local_ep}")
    lines.append(f"    {'✅ 可用' if ok2 else '❌ 不可用'}  {why2}")

    # ---- 配置里声明的后端 ----
    try:
        from little_crew.models.registry import build_default_registry
        reg = build_default_registry()
        report["models"] = reg.summary()
        lines.append(f"  模型注册表：{len(reg.all())} 个模型")
    except Exception as e:                              # noqa: BLE001
        report["models"] = {"error": str(e)}

    both = ok and ok2
    report["ok"] = both
    lines.append("=" * 60)
    lines.append("结论：" + ("两个通道都可用" if both else
                             "至少一个通道不可用（见上）"))

    _emit(args, "\n".join(lines), report)
    # **环境不可用 -> 专用退出码**（不是通用失败）
    return ExitCode.OK if both else ExitCode.ENVIRONMENT


# ---------------------------------------------------------------------------
# compile
# ---------------------------------------------------------------------------

def cmd_compile(args: Any) -> int:
    """只编译 IR，不提交。（排查"为什么这张图不对"的第一站。）"""
    from little_crew.capability.capability import probe_from_object_info
    from little_crew.compiler.compiler import ComfyCompiler, CompileError
    from little_crew.models.spec import Backend, BackendKind
    from little_crew.runtime.channels.comfy import ComfyChannel

    src = Path(args.ir)
    if not src.is_file():
        raise FileNotFoundError(src)
    ir = json.loads(src.read_text(encoding="utf-8"))

    comfy_ep, _ = _endpoints(args)
    ch = ComfyChannel(Backend(kind=BackendKind.COMFYUI, endpoint=comfy_ep,
                              is_local_by_default=True),
                      endpoint=comfy_ep, timeout_s=120)
    ok, why = ch.available()
    if not ok:
        print(f"ComfyUI 不可用：{why}", file=sys.stderr)
        return ExitCode.ENVIRONMENT

    m = probe_from_object_info(ch.probe_catalog(), endpoint=comfy_ep,
                               comfy_version="unknown")
    c = ComfyCompiler(m)
    try:
        res = c.compile(ir)
    except CompileError as e:
        print(f"编译失败：{e}", file=sys.stderr)
        return ExitCode.FAILED

    payload = {
        "graphId": res.graph_hash,
        "irHash": res.ir_hash,
        "nodeCount": len(res.graph),
        "notices": [n.as_dict() for n in res.notices],
        "drifts": [d.as_dict() if hasattr(d, "as_dict") else str(d)
                   for d in res.drifts],
        "graph": res.graph,
    }
    lines = [
        "编译结果",
        "=" * 60,
        f"  图哈希   {res.graph_hash}",
        f"  IR 哈希  {res.ir_hash}",
        f"  节点数   {len(res.graph)}",
        f"  通知     {len(res.notices)} 条",
        f"  漂移     {len(res.drifts)} 条",
    ]
    for n in res.notices[:6]:
        d = n.as_dict()
        lines.append(f"    [{d['kind']}] {d['from']} -> {d['to']}")
    if len(res.notices) > 6:
        lines.append(f"    … 另 {len(res.notices) - 6} 条")

    if args.out:
        Path(args.out).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        lines.append(f"  已写入 {args.out}")

    _emit(args, "\n".join(lines), payload)
    return ExitCode.OK


# ---------------------------------------------------------------------------
# shot
# ---------------------------------------------------------------------------

def _load_shot(text_or_path: str):
    """从文件或一段直接描述构造 `Shot`。"""
    from little_crew.agent.messages import Shot

    p = Path(text_or_path)
    if p.is_file():
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, dict) and "shotId" in data:
            # 允许省略信封字段 —— CLI 的输入不该要求用户填消息元数据
            for k, v in (("frm", "cli"), ("to", "cli")):
                data.setdefault(k, v)
            return Shot(**{k: v for k, v in data.items()
                           if k in Shot.__dataclass_fields__})
        raise ValueError(f"{p} 不是合法的镜头 JSON（缺 shotId）")

    return Shot(frm="cli", to="cli", shot_id="SH-CLI-001", scene_id="SC-CLI-001",
                description=text_or_path, shot_size="full",
                camera_movement="static", action="stand",
                characters=(), duration_sec=5.0)


def cmd_shot(args: Any) -> int:
    """跑单个镜头 —— 排查"这一镜为什么不对"的最小单元。"""
    from little_crew.agent.ir_bridge import shot_to_ir
    from little_crew.capability.capability import probe_from_object_info
    from little_crew.compiler.compiler import ComfyCompiler
    from little_crew.models.spec import Backend, BackendKind
    from little_crew.runtime.channels.comfy import ComfyChannel
    from little_crew.runtime.channels.http import HttpChannel
    from little_crew.runtime.render import RenderSession

    shot = _load_shot(args.shot)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    ir = shot_to_ir(shot, episode_id="CLI", steps=args.steps)
    comfy_ep, local_ep = _endpoints(args)

    if args.channel == "comfyui":
        ch = ComfyChannel(Backend(kind=BackendKind.COMFYUI, endpoint=comfy_ep,
                                  is_local_by_default=True),
                          endpoint=comfy_ep, timeout_s=1800)
        ok, why = ch.available()
        if not ok:
            print(f"ComfyUI 不可用：{why}", file=sys.stderr)
            return ExitCode.ENVIRONMENT
        m = probe_from_object_info(ch.probe_catalog(), endpoint=comfy_ep,
                                   comfy_version="unknown")
        sess = RenderSession(ch, ComfyCompiler(m))
        outcome = sess.render(ir, job_id=shot.shot_id)
    else:
        be = Backend(kind=BackendKind.HTTP, endpoint=local_ep,
                     path="/v1/images/generations",
                     body_template=('{"prompt": "{prompt}", "width": {width},'
                                    ' "height": {height},'
                                    ' "num_inference_steps": {steps},'
                                    ' "seed": {seed}}'),
                     response_path="data.0.url",
                     is_local_by_default=True)
        ch2 = HttpChannel(be, timeout_s=1800)
        ok, why = ch2.available()
        if not ok:
            print(f"local-gen 不可用：{why}", file=sys.stderr)
            return ExitCode.ENVIRONMENT
        sess = RenderSession(ch2, None)
        outcome = sess.render_http(
            {"prompt": shot.description, "width": 832, "height": 480,
             "steps": args.steps, "seed": args.seed},
            backend=be, job_id=shot.shot_id)

    payload = {
        "shotId": shot.shot_id,
        "ok": outcome.ok,
        "failure": str(outcome.failure),
        "reason": outcome.reason,
        "seconds": round(outcome.seconds, 2),
        "artifacts": [a.uri for a in outcome.artifacts],
    }
    lines = [
        "单镜渲染",
        "=" * 60,
        f"  镜头     {shot.shot_id}",
        f"  通道     {args.channel}",
        f"  {'✅ 成功' if outcome.ok else '❌ 失败'}   {outcome.seconds:.1f}s",
    ]
    if outcome.ok:
        for a in outcome.artifacts:
            lines.append(f"    产物 {a.uri}")
    else:
        lines.append(f"    原因 [{outcome.failure}] {outcome.reason}")

    _emit(args, "\n".join(lines), payload)
    return ExitCode.OK if outcome.ok else ExitCode.FAILED


# ---------------------------------------------------------------------------
# episode
# ---------------------------------------------------------------------------

#: 未提供 `--script` 时用的内置剧本。
#:
#: **为什么内置一份**：CLI 的"跑一集"若必须自带文件，第一次用的人
#: 就卡在"我该写什么格式"。给一份可跑的样例，命令能直接成功，
#: 用户再照它的格式替换。这与 `--help` 里有示例是同一个道理。
_SAMPLE_SCRIPT = """[场1] 山中·午后
少女背着竹篮走在山路上，篮里已有半篮紫色花穗。
她看见路边躺着一个人，蹲下探他的额头，烫得吓人。

[场2] 山中·傍晚
旅人醒来，两人对坐。远处是成片的薰衣草田。
少女指向山下，那里有灯火。
"""


def cmd_episode(args: Any) -> int:
    """跑一集 —— 剧本 → 分镜 → 角色定妆 → 渲染 → 门禁 → 合成。"""
    from little_crew.agent.crew_stubs import default_crew_stubs
    # ⚠️ 这一行**曾经是一条裸表达式**（`FAILURE_ACTIONS, CrewOrchestrator`）——
    # 同步文件时丢了 `from ... import ` 前缀，语法合法、语义是"求值后丢弃"，
    # 于是整条 `little-crew episode` 在跑到 :415 时 `NameError`。
    # 静态检查器不报、类型检查器没接、`cli/check.py` 只测 HTTP 接口
    # —— 产品的"跑一集"主命令 100% 不可用而全绿。守卫见 `cli/check.py` 的
    # 「自由变量」段（AST 检查函数体里引用的名字必须在本函数内被绑定）。
    from little_crew.agent.orchestrator import FAILURE_ACTIONS, CrewOrchestrator
    from little_crew.models.spec import BackendKind
    from little_crew.runtime.cache import ContentCache
    from little_crew.runtime.cached_render import (CachingRenderer,
                                                   artifact_fetcher_for)
    from little_crew.runtime.checkpoint import RenderCheckpoint
    from little_crew.runtime.episode import (EpisodeRunner, artifact_resolver,
                                             check_workdir_episode,
                                             write_delivery)
    from little_crew.runtime.render import RenderSession

    # 开跑前校验可选阶段，避免渲完才发现输入不齐。
    from little_crew.runtime.run_options import media_options
    from little_crew.config import blender_endpoint, blender_executable

    blender = str(getattr(args, "blender", "") or "")
    qc = bool(getattr(args, "llm_qc", False))
    voice = bool(getattr(args, "voice", False))
    vision = bool(getattr(args, "vision_review", False)) or qc
    vision_max = int(getattr(args, "vision_max", 12))
    try:
        media_options(voice=voice, vision_review=vision,
                      vision_model=str(getattr(args, "vision_model", "") or ""),
                      vision_max=vision_max,
                      lipsync=bool(getattr(args, "lipsync", False)))
        llm_roles = ("producer", "previs", "art", "scene", "schedule", "gaffer", "compliance", "critics", "qc")
        selected_llm = [f"--llm-{name}" for name in llm_roles if getattr(args, f"llm_{name}", False)]
        if selected_llm and not getattr(args, "llm", False):
            raise ValueError(f"{'、'.join(selected_llm)} 需要 --llm")
        if getattr(args, "vision_model", "") and not vision:
            raise ValueError("--vision-model 需要 --vision-review 或 --llm-qc")
        if getattr(args, "llm_previs", False) and not (blender_executable(blender) or blender_endpoint()):
            raise ValueError("--llm-previs 需要在外置服务配置 Blender，或传入 --blender <exe>")
    except ValueError as exc:
        print(f"运行选项无效：{exc}", file=sys.stderr)
        return ExitCode.USAGE

    # ---- 集号与防串集 ----
    #
    # ⚠️ 集号原来写死成 `"CLI"`（2026-10-23 审计 H-4）：每一集都进同一个
    # shotId 命名空间、同一个检查点账本、同一片缓存，而报告一切正常。
    ep_id = str(getattr(args, "episode_id", "") or "E100")
    title = str(getattr(args, "title", "") or "CLI 一集")

    work = Path(args.out)
    old_id, conflict = check_workdir_episode(work, ep_id)
    if conflict and not getattr(args, "allow_reuse", False):
        print(f"[X] {conflict}", file=sys.stderr)
        print("      换一个 --out（推荐），或加 --fresh 清空，"
              "或加 --allow-reuse 强行覆盖", file=sys.stderr)
        return ExitCode.USAGE
    if getattr(args, "fresh", False) and work.exists():
        import shutil

        resolved_work = work.resolve()
        resolved_cwd = Path.cwd().resolve()
        resolved_home = Path.home().resolve()
        if (resolved_work == resolved_work.parent
                or resolved_work == resolved_home
                or resolved_work == resolved_cwd
                or resolved_cwd.is_relative_to(resolved_work)):
            print(f"[X] 拒绝使用 --fresh 清空危险目录：{resolved_work}", file=sys.stderr)
            return ExitCode.USAGE
        try:
            shutil.rmtree(resolved_work)
        except OSError as exc:
            print(f"[X] --fresh 清空目录失败（{resolved_work}）：{exc}", file=sys.stderr)
            return ExitCode.ENVIRONMENT
    work.mkdir(parents=True, exist_ok=True)

    if args.script:
        sp = Path(args.script)
        if not sp.is_file():
            raise FileNotFoundError(sp)
        source = sp.read_text(encoding="utf-8")
    else:
        source = _SAMPLE_SCRIPT

    comfy_ep, local_ep = _endpoints(args)

    # ---- 组装渲染器（通道差异只在这一段）----
    if args.channel == "comfyui":
        from little_crew.capability.capability import probe_from_object_info
        from little_crew.compiler.compiler import ComfyCompiler
        from little_crew.models.spec import Backend
        from little_crew.runtime.channels.comfy import ComfyChannel

        be = Backend(kind=BackendKind.COMFYUI, endpoint=comfy_ep,
                     is_local_by_default=True)
        ch = ComfyChannel(be, endpoint=comfy_ep, timeout_s=1800)
        ok, why = ch.available()
        if not ok:
            print(f"ComfyUI 不可用：{why}", file=sys.stderr)
            return ExitCode.ENVIRONMENT
        m = probe_from_object_info(ch.probe_catalog(), endpoint=comfy_ep,
                                   comfy_version="unknown")
        compiler = ComfyCompiler(m, model_source_kind="model.source_zimage")
        renderer = CachingRenderer(RenderSession(ch, compiler),
                                   ContentCache(work / "cache"),
                                   fetcher=artifact_fetcher_for(ch),
                                   checkpoint=RenderCheckpoint(
                                       work / "checkpoint", episode_id=ep_id))
        backend = None
    else:
        from little_crew.models.registry import build_default_registry
        from little_crew.runtime.channels.http import HttpChannel

        # ⚠️ **从注册表取后端声明，不要在这里另写一份。**
        #
        # 早期版本手写 `path` / `body_template` / `response_path`，
        # 而模板里只列了 4 个字段 —— 但 `EpisodeRunner._values()` 会发 6 个
        # （还有 `negative_prompt`），于是 local-gen 以 **HTTP 422** 拒绝。
        #
        # 那类缺陷的教训很直接：**同一份契约在两处维护，必然漂移**，
        # 而漂移的表现是"服务端说参数不对，可参数看着都对"。
        # 注册表已经是那份契约的单一来源。
        # 主渲染模型（2026-11-14 A1）：默认 z-image-turbo；`--render-model`
        # 可换云端模型（如 gpt-image-2.6-sunburst）——选中逻辑与 demo/API 共用。
        from little_crew.runtime.run_options import (
            is_local_backend as _is_local_be,
            pick_main_spec as _pick_main,
        )

        try:
            spec, be = _pick_main(str(getattr(args, "render_model", "") or ""),
                                  str(getattr(args, "render_path", "local") or "local"))
        except Exception as _e_ms:                            # noqa: BLE001
            print(f"渲染模型选择失败：{_e_ms}", file=sys.stderr)
            return ExitCode.ENVIRONMENT

        if _is_local_be(be) and getattr(args, "local_gen", "") and local_ep:
            import dataclasses as _dc

            be = _dc.replace(be, endpoint=local_ep)

        ch = HttpChannel(be, timeout_s=1800)
        if _is_local_be(be):
            print(f"  外置 local-gen HTTP：{be.endpoint}")
            ok, why = ch.available()
            if not ok:
                print(f"本地渲染后端不可用：{why}", file=sys.stderr)
                return ExitCode.ENVIRONMENT
        else:
            print(f"  云端渲染：{spec.model_id} · {be.endpoint}（跳过探活）")
        renderer = CachingRenderer(RenderSession(ch, None),
                                   ContentCache(work / "cache"),
                                   fetcher=artifact_fetcher_for(ch),
                                   checkpoint=RenderCheckpoint(
                                       work / "checkpoint", episode_id=ep_id))
        backend = be

    # ---- 组装剧组 ----
    orch = CrewOrchestrator(max_rounds=3, model_families={})
    # ---- 真实 LLM 剧组（2026-11-14 A1 续）：与 demo 共用一份绑定逻辑 ----
    from little_crew.runtime.llm_crew import (
        bind_llm_crew as _bind_llm,
        describe_binding as _describe_bind,
    )

    _stubs = default_crew_stubs()
    from little_crew.runtime import crew_profile as _cp

    requested_roles = [role for enabled, role in (
        # 2026-11-24 职业合并：功能联动按**合并后的职位**。
        # （场记归审片、白模预演归分镜师；旧 id 不是职位，会被编制判为未知。）
        (voice, "audio_engineer"), (qc, "review_board"),
        (getattr(args, "llm_previs", False), "storyboard_artist")) if enabled]
    _crew = _cp.resolve(
        feature_roles=requested_roles,
        profile=str(getattr(args, "crew_profile", "standard") or "standard"),
        add=[x for x in str(getattr(args, "crew_add", "") or "").split(",")
             if x.strip()],
        remove=[x for x in str(getattr(args, "crew_remove", "") or "").split(",")
                if x.strip()],
        commercial=bool(getattr(args, "commercial", False)))
    if not _crew["ok"]:
        print("[X] 编制不可用：" + "；".join(_crew["errors"]), file=sys.stderr)
        return ExitCode.ENVIRONMENT
    for role in requested_roles:
        if not _cp.feature_allowed(_crew, role):
            print(f"剧组编制未启用 {role}，无法运行所选功能", file=sys.stderr)
            return ExitCode.USAGE
    print(f"  剧组编制：{_crew['preset']} · 启用 {len(_crew['active'])} 位"
          + (f" · 自动补齐 {','.join(_crew['autoAdded'])}" if _crew["autoAdded"] else "")
          + f" · 验证级别 {_crew['level']}")
    _binfo = _bind_llm(
        _stubs,
        llm=bool(getattr(args, "llm", False)),
        llm_model=str(getattr(args, "llm_model", "deepseek-flash") or "deepseek-flash"),
        llm_reviewer=str(getattr(args, "llm_reviewer", "mimo-v2.6-flash")
                         or "mimo-v2.6-flash"),
        llm_critic_model=str(getattr(args, "llm_critic_model", "GLM-5.3-flash")
                             or "GLM-5.3-flash"),
        director=bool(getattr(args, "llm_producer", False) or getattr(args, "llm_director", False)),
        previs=bool(getattr(args, "llm_previs", False)),
        art=bool(getattr(args, "llm_art", False)),
        scene=bool(getattr(args, "llm_scene", False)),
        schedule=bool(getattr(args, "llm_schedule", False)),
        gaffer=bool(getattr(args, "llm_gaffer", False)),
        critics=bool(getattr(args, "llm_critics", False)),
        qc=qc,
        qc_max_shots=vision_max,
        compliance=bool(getattr(args, "llm_compliance", False)),
    )
    if qc and _binfo.get("qcError"):
        print(f"视觉质检装配失败：{_binfo['qcError']}", file=sys.stderr)
        return ExitCode.ENVIRONMENT
    if not _binfo["ok"]:
        print(f"[X] {_binfo['error']}", file=sys.stderr)
        return ExitCode.ENVIRONMENT
    for _line in _describe_bind(_binfo):
        print(f"  {_line}")
    if voice:
        from little_crew.agent.roles import role_implementation

        _stubs["audio_engineer"] = role_implementation("audio_engineer", "rules")()
    _cp.apply_to_stubs(_stubs, _crew)
    orch.bind_many(_stubs)

    class _R(EpisodeRunner):
        def engine_backend(self) -> Any:
            return backend

    runner = _R(orch, renderer, episode_id=ep_id, title=title)
    runner.workdir = work
    runner.crew_profile = _crew
    runner.engine_seed = args.seed
    runner.engine_steps = args.steps
    runner.verify_artifacts = not args.no_gate
    runner.assemble_video = not args.no_video
    runner.blender_exe = blender
    # ⚠️ **必须设解析器**（2026-10-23 审计 H-21）。
    #
    # `assemble_video=True` 只表示"想合成"，而合成要从**产物名**找到真实文件；
    # 解析器为 None 时 `_assemble()` 直接 `return (None, None)` ——
    # 于是 `--no-video` 形同虚设：视频永远合不出来，且不报错。
    runner.resolve_artifact = None if args.no_video else artifact_resolver(work)
    # ---- 运行选项（2026-11-14 A1）：与 demo/API 共用一份装配逻辑 ----
    from little_crew.runtime.run_options import (
        apply_options as _apply_run_opts,
        normalize as _norm_run_opts,
    )

    try:
        _opts = _norm_run_opts(
            cast_anchors=getattr(args, "cast_anchor", None),
            render_path=str(getattr(args, "render_path", "local") or "local"),
            style_hint=str(getattr(args, "style_hint", "") or ""),
            render_model=str(getattr(args, "render_model", "") or ""),
            shots_target=int(getattr(args, "shots_target", 0) or 0),
            target_seconds=float(getattr(args, "target_seconds", 0.0) or 0.0),
            cover=bool(getattr(args, "cover", False)),
            cover_mode=str(getattr(args, "cover_mode", "poster") or "poster"),
            cover_variants=int(getattr(args, "cover_variants", 2) or 2),
            cover_title=str(getattr(args, "cover_title", "") or ""),
            cover_title_style=str(getattr(args, "cover_title_style", "banner") or "banner"),
            cover_subtitle=str(getattr(args, "cover_subtitle", "") or ""),
            cover_badge=str(getattr(args, "cover_badge", "") or ""),
            camera_focal=str(getattr(args, "camera_focal", "") or ""),
            camera_aperture=str(getattr(args, "camera_aperture", "") or ""),
            camera_body=str(getattr(args, "camera_body", "") or ""),
            camera_lens=str(getattr(args, "camera_lens", "") or ""),
            camera_angle=str(getattr(args, "camera_angle", "") or ""),
            camera_map=str(getattr(args, "camera_map", "") or ""),
            scene_cards=str(getattr(args, "scene_cards", "") or ""),
            costume_map=str(getattr(args, "costume_map", "") or ""),
            lipsync=bool(getattr(args, "lipsync", False)),
            lipsync_resolution=str(getattr(args, "lipsync_resolution", "480P") or "480P"),
            lipsync_style=str(getattr(args, "lipsync_style", "") or ""),
            lipsync_max_shots=int(getattr(args, "lipsync_max_shots", 0) or 0),
            lipsync_all_shots=bool(getattr(args, "lipsync_all_shots", False)),
            char_sheets=bool(getattr(args, "char_sheets", False)),
            char_sheet_style=str(getattr(args, "char_sheet_style", "") or ""),
            char_sheet_refine=bool(getattr(args, "char_sheet_refine", False)),
            char_sheet_qc=bool(getattr(args, "char_sheet_qc", False)),
            voice=voice, vision_review=vision,
            vision_model=str(getattr(args, "vision_model", "") or ""),
            vision_max=vision_max,
            script_threshold=float(getattr(args, "script_threshold", 0.0) or 0.0),
            scene_concepts=bool(getattr(args, "scene_concepts", False)),
        )
        _eff = _apply_run_opts(runner, _opts)
        runner.series_dir = str(getattr(args, "series_dir", "") or "")
        if _eff.get("castAnchors"):
            print(f"  角色锚点：{'、'.join(_eff['castAnchors'])}"
                  + (f" · 外观锁定 {_eff['anchorAppearances']} 个"
                     if _eff.get("anchorAppearances") else ""))
        if _eff.get("shotsTarget"):
            print(f"  目标镜数：{_eff['shotsTarget']} · 目标时长 {_eff['targetSeconds']}s")
        if _eff.get("scriptThreshold"):
            print(f"  剧本阈值：{_eff['scriptThreshold']:.0f}")
        print(f"  渲染路径：{_eff.get('renderPath', 'local')}"
              + ("（整集云端图生图）" if _eff.get("renderPath") == "cloud" else "（本地）"))
    except Exception as _e_opt:                              # noqa: BLE001
        print(f"运行选项装配失败：{_e_opt}", file=sys.stderr)
        return ExitCode.USAGE
    if args.white_model:
        runner.use_white_model = True
        runner.use_zimage_source = True
        runner.previs_root = Path(args.white_model)

    res = runner.run(source, limit=(args.limit or None))

    payload = res.as_dict()
    lines = [
        "一集流水线",
        "=" * 60,
        f"  剧本   {res.script_rounds} 轮 → {res.script_verdict}"
        # **失败分类必须显示出来**（2026-10-17）：否则"未通过"把
        # "服务抽风"和"产物不行"混成一个词，读者会误读。
        + (f"   [{res.failure_kind}]" if res.failure_kind else ""),
        f"  镜头   {res.planned_shots} 镜   出图 {res.rendered + res.cache_hits}"
        f"   失败 {res.failed}",
        f"  覆盖率 {res.coverage:.0%}   墙钟 {res.wall_seconds:.1f}s",
    ]
    ev = res.evidence
    if ev is not None and ev.gate:
        c = (ev.gate.get("counts") or {})
        lines.append(f"  门禁   KEEP {c.get('kept', 0)} / RETRY {c.get('retry', 0)}"
                     f" / ESCALATE {c.get('escalate', 0)}"
                     f" / 跳过 {c.get('skipped', 0)}")
        for x in (ev.gate.get("results") or []):
            if x.get("verdict") != "KEEP":
                for rep in (x.get("repairs") or []):
                    lines.append(f"    ⚠️ {rep[:96]}")
    # **告诉用户该做什么**，而不是只告诉他没成。
    # 这三类的处置完全不同：重派 / 换族重审 / 返工。
    if res.failure_kind in FAILURE_ACTIONS:
        lines.append(f"  处置   {FAILURE_ACTIONS[res.failure_kind]}")
    lines.append(f"  结果   {'✅ ' if res.ok else '⚠️ '}{res.reason}")

    # ---- 交付落盘 ----
    #
    # ⚠️ 落到 `<work>/delivery/`，**不是** `<work>/run.report.json`（2026-10-23
    # 审计 M-28）。报告页（`report_html.build_report`）读的是
    # `<work>/delivery/run.report.json` —— 产品 CLI 写到根目录时，
    # 用 CLI 跑完一集、打开报告页看到的是**空页面**，而且没人报错。
    # 同一段逻辑抽在 `runtime/episode.write_delivery`，demo 与 CLI 共用。
    out_dir = write_delivery(work, result=res,
                             manifest=res.manifest, evidence=res.evidence)
    lines.append(f"  交付   {out_dir}（run.report / episode.master / "
                 f"delivery.evidence）")

    report = work / "report" / "index.html"
    if report.is_file():
        payload["reportPath"] = str(report.resolve())
        lines.append(f"  报告   {report.resolve()}")

    _emit(args, "\n".join(lines), payload)
    return ExitCode.OK if res.ok else ExitCode.FAILED

# ---------------------------------------------------------------------------
# HTTP 客户端（serve / submit / status / fetch）—— 2026-11-11
# ---------------------------------------------------------------------------

def _http_json(url: str, *, method: str = "GET",
               body: dict | None = None, timeout: float = 30.0,
               raw_response: bool = False, max_bytes: int | None = None):
    """最小 JSON 客户端（只用标准库）。返回 `(status, payload)`。"""
    import json as _json
    import os as _os
    import urllib.error as _ue
    import urllib.parse as _up
    import urllib.request as _ur

    parsed = _up.urlsplit(str(url or ""))
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return 0, {"error": f"无效服务地址：{url!r}（仅支持 http/https）"}
    limit = int(max_bytes if max_bytes is not None else (512 * 1024 * 1024 if raw_response else 16 * 1024 * 1024))
    data = None
    headers = {"Accept": "application/json"}
    token = str(_os.environ.get("LITTLE_CREW_API_TOKEN") or "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if body is not None:
        data = _json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = _ur.Request(url, data=data, headers=headers, method=method)
    try:
        with _ur.urlopen(req, timeout=timeout) as r:
            raw = r.read(limit + 1)
            if len(raw) > limit:
                return 0, {"error": f"响应体超过上限（>{limit} bytes）"}
            if raw_response:
                return r.status, raw
            try:
                return r.status, _json.loads(raw.decode("utf-8"))
            except Exception:                                 # noqa: BLE001
                return r.status, raw
    except _ue.HTTPError as e:
        raw = e.read(1024 * 1024)
        try:
            return e.code, _json.loads(raw.decode("utf-8"))
        except Exception:                                     # noqa: BLE001
            return e.code, raw
    except Exception as e:                                    # noqa: BLE001
        return 0, {"error": f"{type(e).__name__}: {e}"}


def cmd_serve(args: Any) -> int:
    from little_crew.api.server import serve

    import threading as _th

    web = str(getattr(args, "web", "") or "")
    try:
        httpd = serve(host=args.host, port=args.port, web_root=web or None,
                      tls_cert=getattr(args, "tls_cert", None), tls_key=getattr(args, "tls_key", None))
    except ValueError as exc:
        print(f"启动服务参数无效：{exc}", file=sys.stderr)
        return ExitCode.USAGE
    display_host = f"[{args.host}]" if ":" in str(args.host) and not str(args.host).startswith("[") else args.host
    scheme = "https" if httpd.tls_enabled else "http"
    address = f"{scheme}://{display_host}:{httpd.server_port}"
    print(f"  启动 API：{address}")
    print("  端点：POST /v1/episode · GET /v1/runs/{id} · "
          "GET /v1/runs/{id}/artifacts · GET /v1/capabilities")
    if web:
        print(f"  工作台：{address}/   （静态目录 {web}）")
    else:
        print("  工作台：未托管（前端请 `npm run dev`，或用 --web frontend/dist）")
    print("  Ctrl-C 退出")
    # ⚠️ `serve()` 是给测试用的（后台线程起完就返回）；CLI 必须**阻塞住**，
    # 否则进程打印两行就退出，客户端连不上（2026-11-11 实测）。
    try:
        _th.Event().wait()
    except KeyboardInterrupt:
        print("  收到 Ctrl-C，关闭服务")
    finally:
        httpd.shutdown()
        httpd.server_close()
    return 0


def cmd_submit(args: Any) -> int:
    """提交一集（异步）。打印 runId，后续用 status/fetch。"""
    from pathlib import Path

    script = str(args.script_text or "")
    if args.script:
        script = Path(args.script).read_text(encoding="utf-8")
    if not script.strip():
        print("  缺少剧本：用 --script <文件> 或 --script-text <文本>")
        return 2
    body = {"script": script, "episodeId": args.episode_id,
            "out": args.out, "limit": args.limit or None,
            "gate": not args.no_gate, "allowReuse": bool(getattr(args, "allow_reuse", False))}
    if getattr(args, "series_dir", ""):
        body["seriesDir"] = args.series_dir
    if getattr(args, "scene_concepts", False):
        body["sceneConcepts"] = True
    st, payload = _http_json(f"{args.server}/v1/episode", method="POST", body=body)
    _emit(args, f"  提交：HTTP {st} · runId {(payload or {}).get('runId')}",
          {"status": st, **(payload if isinstance(payload, dict) else {})})
    return 0 if st == 202 else 1


def cmd_status(args: Any) -> int:
    st, payload = _http_json(f"{args.server}/v1/runs/{args.run_id}")
    if st != 200:
        _emit(args, f"  查询失败：HTTP {st} · {payload}", {"status": st,
                                                          "payload": payload})
        return 1
    p = payload or {}
    human = (f"  {p.get('runId')} · {p.get('state')} · "
             f"{p.get('kind')} · error={p.get('error') or '无'}")
    _emit(args, human, p)
    return 0


def cmd_fetch(args: Any) -> int:
    """把某次运行交付目录里的文件全部下载到 --out。"""
    from pathlib import Path

    from urllib.parse import quote
    from little_crew.runtime.scene_concepts import is_concept_asset

    base = f"{args.server}/v1/runs/{args.run_id}"
    st, listing = _http_json(base + "/artifacts")
    if st != 200:
        print(f"  列产物失败：HTTP {st} · {listing}")
        return 1
    files = (listing or {}).get("files") or []
    if not files:
        print(f"  没有产物：{(listing or {}).get('note') or '交付目录为空'}")
        return 1
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    got = 0
    for f in files:
        name = str(f.get("name") or "")
        if not is_concept_asset(name) and (name in ("", ".", "..")
                or any(ch in name for ch in ("/", "\\", ":", "\x00"))):
            print(f"    ✗ 非法产物名称：{name!r}")
            continue
        st2, data = _http_json(base + f"/artifacts/{quote(name, safe='')}", timeout=300.0,
                              raw_response=True)
        if st2 != 200 or not isinstance(data, (bytes, bytearray)):
            print(f"    ✗ {name}：HTTP {st2}")
            continue
        target = out / name
        if target.is_symlink() or not target.resolve().is_relative_to(out.resolve()):
            print(f"    ✗ 产物目标越界：{name!r}")
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(bytes(data))
        got += 1
        print(f"    ✓ {name}  {len(data)/1024:.1f} KB")
    print(f"  已下载 {got}/{len(files)} 个 -> {out}")
    return 0 if got == len(files) else 1

def cmd_doctor(args: Any) -> int:
    from little_crew.cli import doctor as _doc

    return _doc.main((["--json"] if getattr(args, "json", False) else []))


def cmd_library(args: Any) -> int:
    from little_crew.cli import library as _lib

    argv = []
    if getattr(args, "outputs", ""):
        argv += ["--outputs", str(args.outputs)]
    if getattr(args, "failed", False):
        argv += ["--failed"]
    if getattr(args, "json", False):
        argv += ["--json"]
    return _lib.main(argv)


def cmd_report(args: Any) -> int:
    """生成某一集的报告页（`report_html.build_report`）并打印路径。

    为什么要这个命令：报告页组件早就写了，但**只在测试里被调用过** ——
    真跑完一集不会有任何页面。这里把"生成"变成一个显式动作，
    后续接进主流程时只需在收尾处调同一个函数。
    """
    from pathlib import Path

    from little_crew.runtime.report_html import build_report

    wd = Path(str(args.workdir))
    if not (wd / "delivery").is_dir():
        print(f"  没有 delivery/：{wd}（这一集可能还没跑完）")
        return 2
    page = build_report(wd, title=str(getattr(args, "title", "") or "")).resolve()
    print(f"  报告页：{page}")
    print(f"  用浏览器打开：file:///{str(page).replace(chr(92), '/')}")
    return 0
