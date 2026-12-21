"""命令行入口 —— 平台的**产品级**对外接口。

与 demo 模块的区别
------------------
项目里已有若干 `*_demo.py`（`episode_demo` / `p3_episode` / `crew_demo` …），
它们的作用是**验证机制**：参数少、路径固定、输出给人看。

本模块是**产品入口**，三个差别：

| | demo 模块 | 本模块 |
|---|---|---|
| 参数 | 硬编码 + 少量开关 | 完整、有默认值、可脚本化 |
| 退出码 | 多为 0/1 | **分类的退出码**（见 `ExitCode`），CI 可据此分流 |
| 输出 | 给人看的富文本 | `--json` 给机器，默认给人 |

**为什么这很重要**：没有产品入口时，一切实测都只能靠 demo ——
而 demo 的参数不可控，"跑一集"就成了一次性动作，无法进 CI、无法被别人复现。

零第三方依赖
------------
只用标准库 `argparse`。`pyproject.toml` 声明 `dependencies = []`，
而 CLI 是**用户第一个碰到的面**——它若能因为缺依赖跑不起来，
"零依赖"这个卖点就白说了。

子命令
------
    probe     探测环境（ComfyUI / local-gen / 能力矩阵）
    compile   只编译 IR，产出执行图或请求体（不提交）
    shot      跑单个镜头
    episode   跑一集（分镜 → 渲染 → 门禁 → 合成）
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from little_crew.cli import ExitCode

__all__ = ["main", "ExitCode", "build_parser"]


class _Parser(argparse.ArgumentParser):
    """用法错误一律退出 `ExitCode.USAGE`（3）。

    ## 为什么必须覆盖（2026-10-23 审计 M-27）

    argparse 默认 `sys.exit(2)`，而本项目的 `2` 是**环境不可用**
    （服务没起、缺权重）。两者混用会让 CI 把"命令写错了"当成"环境没装好" ——
    于是它去重装依赖，而不是改命令。**退出码是分类而不是二值**这件事，
    在参数这一层就失效了。

    子命令解析器由 `add_subparsers` 自动用同一个类构造，所以只改这一处即可。
    """

    def error(self, message: str) -> None:                # noqa: D102
        self.print_usage(sys.stderr)
        print(f"{self.prog}: 用法错误：{message}", file=sys.stderr)
        raise SystemExit(ExitCode.USAGE)


def build_parser() -> argparse.ArgumentParser:
    p = _Parser(
        prog="little-crew",
        description="小剧组 · Little Crew —— AIGC 漫剧生成平台",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "退出码：0 成功 / 1 业务失败 / 2 环境不可用 / 3 用法错误\n"
            "示例：\n"
            "  little-crew probe\n"
            "  little-crew probe --json\n"
            "  little-crew episode --script config/script.txt --limit 3\n"
        ),
    )
    p.add_argument("--version", action="store_true", help="打印版本并退出")
    sub = p.add_subparsers(dest="command", metavar="<命令>")

    # ---- probe ----
    sp = sub.add_parser("probe", help="探测运行环境")
    sp.add_argument("--comfyui", default="", help="ComfyUI 端点（默认取 .env）")
    sp.add_argument("--local-gen", default="", dest="local_gen",
                    help="local-gen 端点（默认取 .env）")
    sp.add_argument("--json", action="store_true", help="输出 JSON")
    sp.add_argument("--save-snapshot", default="",
                    help="把能力矩阵快照存到指定路径")

    # ---- compile ----
    sc = sub.add_parser("compile", help="只编译 IR（不提交）")
    sc.add_argument("ir", help="IR JSON 文件路径")
    sc.add_argument("--out", default="", help="输出路径（默认打印到 stdout）")
    sc.add_argument("--json", action="store_true", help="输出 JSON")

    # ---- shot ----
    ss = sub.add_parser("shot", help="跑单个镜头")
    ss.add_argument("shot", help="镜头 JSON 文件路径，或一段直接描述")
    ss.add_argument("--channel", choices=("comfyui", "local-gen"),
                    default="local-gen", help="走哪条通道")
    ss.add_argument("--out", default="outputs/cli", help="产物目录")
    ss.add_argument("--seed", type=int, default=7)
    ss.add_argument("--steps", type=int, default=8)
    ss.add_argument("--json", action="store_true")

    # ---- episode ----
    se = sub.add_parser("episode", help="跑一集")
    se.add_argument("--script", default="", help="剧本文件路径")
    se.add_argument("--limit", type=int, default=0, help="只跑前 N 镜（0=全部）")
    se.add_argument("--channel", choices=("comfyui", "local-gen"),
                    default="local-gen")
    se.add_argument("--out", default="outputs/episode", help="工作目录")
    se.add_argument("--seed", type=int, default=7)
    se.add_argument("--steps", type=int, default=8)
    se.add_argument("--no-gate", action="store_true",
                    help="关闭验收门禁（默认开启）")
    se.add_argument("--no-video", action="store_true", help="不做视频合成")
    se.add_argument("--white-model", default="",
                    help="白模序列根目录（启用空间控制）")
    # ⚠️ 2026-10-23 审计 H-4：集号原来写死成 "CLI" ——
    # 于是每一集都进同一个 shotId 命名空间、同一个检查点账本、同一片缓存，
    # 而报告一切正常。开新一集必须换它。
    se.add_argument("--episode-id", default="E100",
                    help="集号，写进 shotId 与报告（默认 E100）。"
                         "**开新一集必须换它**，否则镜头号会重名、缓存会串")
    se.add_argument("--title", default="CLI 一集", help="集标题")
    se.add_argument("--fresh", action="store_true",
                    help="先清空工作目录（新一集进同一个目录时用）")
    se.add_argument("--allow-reuse", action="store_true",
                    help="允许往已有**别的集**的工作目录里写（默认拒绝）")
    # ---- 2026-11-14（A1）：与 episode_demo 对齐的能力开关 ----
    se.add_argument("--crew-profile", default="standard", dest="crew_profile",
                    choices=("minimal", "standard", "full", "custom"),
                    help="剧组编制模板（职业可选）")
    se.add_argument("--crew-add", default="", dest="crew_add",
                    help="逗号分隔：额外启用的职位")
    se.add_argument("--crew-remove", default="", dest="crew_remove",
                    help="逗号分隔：要移除的职位")
    se.add_argument("--commercial", action="store_true", dest="commercial",
                    help="商用模式：强制启用合规官")
    se.add_argument("--render-path", default="local", choices=("local", "cloud"),
                    dest="render_path",
                    help="渲染路径（用户显式选）：local / cloud（整集云端图生图）")
    se.add_argument("--render-model", default="", dest="render_model",
                    help="主渲染模型（默认 z-image-turbo；填云端模型如 "
                         "gpt-image-2.6-sunburst 即整集用云端）")
    se.add_argument("--cast-anchor", action="append", default=[],
                    dest="cast_anchor", metavar="NAME=PATH",
                    help="角色名=锚点图路径（可重复）；自动读取 sheet.json 外观")
    se.add_argument("--style-hint", default="", dest="style_hint",
                    help="统一画风提示（拼进每镜提示词）")
    se.add_argument("--shots-target", type=int, default=0, dest="shots_target",
                    help="目标镜数（0=不约束）；60s 短片建议 12")
    se.add_argument("--target-seconds", type=float, default=0.0,
                    dest="target_seconds", help="目标总时长（秒）")
    se.add_argument("--cover", action="store_true",
                    help="生成封面（默认生成式海报：模型直接画标题）")
    se.add_argument("--cover-mode", default="poster",
                    choices=("poster", "select", "generate"), dest="cover_mode",
                    help="封面模式：poster=模型直接生海报（默认）/ select=选帧+叠字 / generate=图生图无标题")
    se.add_argument("--cover-variants", type=int, default=2, dest="cover_variants",
                    help="生成式海报变体数（每张 ¥0.05）")
    se.add_argument("--cover-title", default="", dest="cover_title")
    se.add_argument("--cover-title-style", default="banner",
                    choices=("banner", "brush", "seal", "display", "classic"),
                    dest="cover_title_style",
                    help="标题艺术字风格（默认 banner：横排粗体+金描边+缎带）")
    se.add_argument("--cover-subtitle", default="", dest="cover_subtitle")
    se.add_argument("--cover-badge", default="", dest="cover_badge")
    se.add_argument("--camera-focal", default="", dest="camera_focal",
                    choices=("", "14mm", "24mm", "35mm", "50mm", "85mm", "135mm"))
    se.add_argument("--camera-aperture", default="", dest="camera_aperture",
                    choices=("", "f1.4", "f2", "f2.8", "f4", "f8", "f11"))
    se.add_argument("--camera-body", default="", dest="camera_body",
                    choices=("", "digital8k", "70mm", "16mm", "s35"))
    se.add_argument("--camera-lens", default="", dest="camera_lens",
                    choices=("", "anamorphic", "macro", "vintage",
                             "tilt_shift", "swirl", "clinical"))
    se.add_argument("--camera-angle", default="", dest="camera_angle",
                    choices=("", "eye_level", "low", "high", "dutch", "overhead"))
    se.add_argument("--costume-map", default="", dest="costume_map",
                    help="造型覆盖 JSON（{shotId/sceneId: variant}）")
    se.add_argument("--scene-cards", default="", dest="scene_cards",
                    help="场景卡 JSON 文件（跨集复用/手工固定场景）")
    se.add_argument("--series-dir", default="", help="沿用指定系列台账的预算")
    se.add_argument("--scene-concepts", action="store_true",
                    help="云端逐场终稿概念图（每场一张）")
    se.add_argument("--camera-map", default="", dest="camera_map",
                    help="按镜头/场次覆盖的相机 JSON 文件")
    se.add_argument("--voice", action="store_true", help="启用对白配音")
    se.add_argument("--lipsync", action="store_true",
                    help="口型视频通道（需要 --voice 和 DASHSCOPE_API_KEY）")
    se.add_argument("--lipsync-resolution", default="480P", choices=("480P", "720P"),
                    dest="lipsync_resolution")
    se.add_argument("--lipsync-max-shots", type=int, default=0, dest="lipsync_max_shots")
    se.add_argument("--lipsync-all-shots", action="store_true", dest="lipsync_all_shots")
    se.add_argument("--lipsync-style", default="", choices=("", "speech", "sing", "perform"),
                    dest="lipsync_style")
    se.add_argument("--char-sheets", action="store_true", dest="char_sheets",
                    help="生成角色四视图设定板")
    se.add_argument("--char-sheet-style", default="", dest="char_sheet_style")
    se.add_argument("--char-sheet-refine", action="store_true",
                    dest="char_sheet_refine", help="设定板保图微调（+1 次生图）")
    se.add_argument("--char-sheet-qc", action="store_true", dest="char_sheet_qc",
                    help="设定板 VLM 质检（12 条）")
    se.add_argument("--script-threshold", type=float, default=0.0,
                    dest="script_threshold",
                    help="剧本通过阈值（0=默认 65；60s 无对白短片建议 55）")
    se.add_argument("--vision-review", action="store_true", help="启用单镜视觉抽检")
    se.add_argument("--vision-model", default="", help="直调视觉闸使用的模型")
    se.add_argument("--vision-max", type=int, default=12, dest="vision_max",
                    help="视觉闸最多抽检几镜（默认 12）")
    # ---- 真实 LLM 剧组（2026-11-14）：默认关闭，开了才花钱 ----
    se.add_argument("--llm", action="store_true",
                    help="编剧/剧评人/分镜师换成真实 LLM（默认规则桩）")
    se.add_argument("--llm-model", default="deepseek-flash", dest="llm_model")
    se.add_argument("--llm-reviewer", default="mimo-v2.6-flash",
                    dest="llm_reviewer", help="审核方模型（必须与编剧不同族）")
    se.add_argument("--llm-critic-model", default="GLM-5.3-flash",
                    dest="llm_critic_model")
    se.add_argument("--llm-director", action="store_true", dest="llm_director")
    se.add_argument("--llm-previs", action="store_true", dest="llm_previs")
    se.add_argument("--blender", default="", help="白模预演用的 Blender 可执行文件")
    se.add_argument("--llm-art", action="store_true", dest="llm_art")
    se.add_argument("--llm-compliance", action="store_true", dest="llm_compliance",
                    help="合规官用视觉模型做内容初审（默认只做授权+交付审计）")
    se.add_argument("--llm-scene", action="store_true", dest="llm_scene",
                    help="场景设计师用真实 LLM（默认规则桩）")
    se.add_argument("--llm-schedule", action="store_true", dest="llm_schedule")
    se.add_argument("--llm-gaffer", action="store_true", dest="llm_gaffer")
    se.add_argument("--llm-critics", action="store_true", dest="llm_critics")
    se.add_argument("--llm-qc", action="store_true", dest="llm_qc",
                    help="质检员用真实视觉模型（默认关）")
    se.add_argument("--json", action="store_true")

    # ---- serve / submit / status / fetch（HTTP 客户端，2026-11-11）----
    sv = sub.add_parser("serve", help="启动 HTTP API（对外接口）")
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=8787)
    sv.add_argument("--web", default="",
                    help="可选：前端构建产物目录（如 frontend/dist）。"
                         "设了它则由本服务托管工作台，单进程即可打开")
    sv.add_argument("--tls-cert", default="", help="HTTPS 证书链（PEM）")
    sv.add_argument("--tls-key", default="", help="HTTPS 私钥（PEM）")

    sb = sub.add_parser("submit", help="提交一集（异步，返回 runId）")
    sb.add_argument("--script", default="", help="剧本文件路径")
    sb.add_argument("--script-text", default="", help="直接给剧本文本")
    sb.add_argument("--episode-id", default="API", help="集号")
    sb.add_argument("--out", default="outputs/api", help="服务端工作目录")
    sb.add_argument("--limit", type=int, default=0)
    sb.add_argument("--no-gate", action="store_true")
    sb.add_argument("--server", default="http://127.0.0.1:8787")
    sb.add_argument("--allow-reuse", action="store_true", help="允许复用已完成的其他集输出目录")
    sb.add_argument("--series-dir", default="", help="服务端的系列台账目录")
    sb.add_argument("--scene-concepts", action="store_true", help="云端逐场终稿概念图")
    sb.add_argument("--json", action="store_true")

    stp = sub.add_parser("status", help="查某次运行的状态")
    stp.add_argument("run_id")
    stp.add_argument("--server", default="http://127.0.0.1:8787")
    stp.add_argument("--json", action="store_true")

    ft = sub.add_parser("fetch", help="下载某次运行的交付产物")
    ft.add_argument("run_id")
    ft.add_argument("--out", default="outputs/fetched")
    ft.add_argument("--server", default="http://127.0.0.1:8787")

    # ---- doctor / library / report（2026-11-12）----
    dr = sub.add_parser("doctor", help="环境自检（服务/key/模型/磁盘/ffmpeg）")
    dr.add_argument("--json", action="store_true")

    lb = sub.add_parser("library", help="列出跑过的每一集")
    lb.add_argument("--outputs", default="", help="outputs 目录（默认 outputs）")
    lb.add_argument("--failed", action="store_true", help="只看未交付的")
    lb.add_argument("--json", action="store_true")

    rp = sub.add_parser("report", help="生成某一集的报告页")
    # ---- provider：第三方供应商 / 自定义模型 API（2026-11-13）----
    pv = sub.add_parser("provider", help="第三方供应商 / 自定义模型 API")
    pv_sub = pv.add_subparsers(dest="provider_action")
    pv_sub.add_parser("vendors", help="内置供应商目录")
    pv_sub.add_parser("list", help="已配置的供应商与模型")
    pv_t = pv_sub.add_parser("test", help="检查配置/凭据/端点（不生成）")
    pv_t.add_argument("model_id")
    pv_a = pv_sub.add_parser("add", help="追加一条供应商配置（先校验后写）")
    pv_a.add_argument("--json", required=True, help="供应商 JSON")
    pv_a.add_argument("--dry-run", action="store_true")
    rp.add_argument("workdir", help="这一集的目录（如 outputs/_EF38）")
    rp.add_argument("--title", default="", help="标题（默认取集信息）")

    restore = sub.add_parser("workspace-restore", help="将完整工作台 ZIP 恢复到尚不存在的新目录")
    restore.add_argument("archive")
    restore.add_argument("--workspace-root", required=True)

    mcp = sub.add_parser("director-mcp", help="启动小导的本机 MCP 接入进程")
    mcp.add_argument("--port", type=int, default=8792, help="已打开的小剧组本机服务端口")
    plugin = sub.add_parser("director-plugin", help="生成小导本机插件并输出客户端安装命令")
    plugin.add_argument("client", choices=("codex", "deepseek", "antigravity", "mcp"))
    plugin.add_argument("--profile", default="web", help="DeepSeek Harness profile")
    plugin.add_argument("--install", action="store_true", help="通过客户端 CLI 安装插件，不授权画布")

    return p


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    except Exception:                                   # noqa: BLE001
        pass

    args = build_parser().parse_args(argv)

    if args.version:
        from little_crew.version import VERSION
        print(f"小剧组 · Little Crew  {VERSION}")
        return ExitCode.OK

    if not args.command:
        build_parser().print_help()
        return ExitCode.USAGE

    if args.command == "director-plugin":
        from little_crew.runtime.director_plugins import prepare

        if args.install:
            from little_crew.cli.director_mcp import install
            if args.client == "mcp":
                print("通用 MCP 请去掉 --install 以输出配置。", file=sys.stderr)
                return ExitCode.USAGE
            return install([args.client, "--profile", args.profile])
        try:
            print(prepare(args.client, args.profile)["command"])
            return ExitCode.OK
        except (ValueError, OSError) as exc:
            print(str(exc), file=sys.stderr)
            return ExitCode.ENVIRONMENT

    if args.command == "director-mcp":
        from little_crew.cli.director_mcp import serve_stdio

        if not 1 <= args.port <= 65535:
            print("本机工作台端口无效。", file=sys.stderr)
            return ExitCode.USAGE
        return serve_stdio(args.port)

    if args.command == "workspace-restore":
        from pathlib import Path
        from little_crew.runtime.workspace_backup import restore_archive

        try:
            restore_archive(Path(args.archive), Path(args.workspace_root))
        except (OSError, ValueError) as exc:
            print(f"恢复失败：{exc}", file=sys.stderr)
            return ExitCode.USAGE
        print("工作台已恢复。请在新工作目录启动，并在设置中导入已恢复的画布。")
        return ExitCode.OK

    from little_crew.cli import commands, provider_cmd

    handler = {
        "probe": commands.cmd_probe,
        "compile": commands.cmd_compile,
        "shot": commands.cmd_shot,
        "episode": commands.cmd_episode,
        "serve": commands.cmd_serve,
        "submit": commands.cmd_submit,
        "status": commands.cmd_status,
        "fetch": commands.cmd_fetch,
        "provider": provider_cmd.cmd_provider,
        "doctor": commands.cmd_doctor,
        "library": commands.cmd_library,
        "report": commands.cmd_report,
    }.get(args.command)
    if handler is None:                                 # pragma: no cover
        print(f"未知命令：{args.command}", file=sys.stderr)
        return ExitCode.USAGE

    try:
        return int(handler(args))
    except KeyboardInterrupt:
        print("\n已中断", file=sys.stderr)
        return ExitCode.INTERRUPTED
    except FileNotFoundError as e:
        print(f"文件不存在：{e}", file=sys.stderr)
        return ExitCode.USAGE
    except ValueError as e:
        print(f"参数错误：{e}", file=sys.stderr)
        return ExitCode.USAGE


if __name__ == "__main__":
    raise SystemExit(main())
