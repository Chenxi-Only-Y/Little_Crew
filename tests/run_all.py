"""一键跑全部测试套件 + 架构守卫。

用法（从 platform 目录）：
    python tests/run_all.py

设计说明
--------
核心自检沿用单独的命令入口，同时收集 tests/ 的 pytest 和 frontend/tests/ 的 Node 测试。

本脚本把每个套件作为**子进程**运行，原因有二：
  1. 各套件会调用 `sys.stdout.reconfigure(encoding="utf-8")`，同进程重复调用有副作用
  2. 子进程隔离能暴露 import 期错误（如循环依赖、路径依赖），同进程导入会掩盖问题

结果通过**退出码**判断，而非解析中文输出 —— 避免编码问题干扰判定。
"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

PLATFORM = Path(__file__).resolve().parents[1]
SRC = PLATFORM / "src"

#: (显示名, 运行方式, 期望项数或 None 表示不检查)
#:
#: 放在 ``src/little_crew/<层>/`` 下的是**单层单元测试**（只依赖更低的层）；
#: 放在 ``tests/`` 下的是**跨层集成测试**（架构守卫允许它那样做）。
SUITES: list[tuple[str, list[str], int | None]] = [
    ("IR 规范化与哈希", [sys.executable, "-m", "little_crew.ir.test_canonical"], 37),
    ("编译器与能力矩阵", [sys.executable, "-m", "little_crew.compiler.test_compiler"], 167),
    ("真实环境回归", [sys.executable, "-m", "little_crew.compiler.test_real_env"], 19),
    ("IR 出口（三模态×双通道）", [sys.executable, "-m", "little_crew.compiler.exits_check"], 19),
    ("模型授权门禁", [sys.executable, "-m", "little_crew.governance.test_license"], 33),
    ("三层调用协议", [sys.executable, "-m", "little_crew.agent.selfcheck"], 30),
    ("质检员", [sys.executable, "-m", "little_crew.review.qc_inspector_check"], 21),
    ("合规官（授权/交付/内容初审）", [sys.executable, "-m", "little_crew.agent.compliance_audit_check"], 20),
    ("交付元数据（AI标识/署名/素材）", [sys.executable, "-m", "little_crew.runtime.delivery_meta_check"], 12),
    ("造型版本化（换装）", [sys.executable, "-m", "little_crew.runtime.outfit_check"], 16),
    ("设定板质检", [sys.executable, "-m", "little_crew.review.sheet_qc_check"], 19),
    ("封面设计师", [sys.executable, "-m", "little_crew.review.cover_designer_check"], 38),
    ("后期统筹", [sys.executable, "-m", "little_crew.runtime.post_production_check"], 14),
    ("云端整集回归", [sys.executable, "-m", "little_crew.runtime.cloud_episode_check"], 10),
    ("运行选项装配", [sys.executable, "-m", "little_crew.runtime.run_options_check"], 18),
    ("真实 LLM 剧组", [sys.executable, "-m", "little_crew.runtime.llm_crew_check"], 15),
    ("生图去重/缓存", [sys.executable, "-m", "little_crew.runtime.cloud_cache_check"], 14),
    ("自定义供应商", [sys.executable, "-m", "little_crew.runtime.custom_providers_check"], 30),
    # 模型供应商设置（2026-11-25）：内置目录 + 自定义模型 API（设置页）
    ("模型供应商设置", [sys.executable, "-m", "little_crew.api.provider_settings_check"], 34),
    ("角色设定图", [sys.executable, "-m", "little_crew.runtime.character_sheets_check"], 47),
    ("三级内容缓存", [sys.executable, "-m", "little_crew.runtime.selfcheck"], 42),
    ("模型路由与双通道", [sys.executable, str(PLATFORM / "tests" / "test_model_routing.py")], 60),
    # **同一模型的调用串行化**：GLM 端点并发受限，并发调用时第二个返回空内容，
    # 而上层只看到 [empty-output]（2026-10-19 实测，稳定复现）。
    ("LLM 调用串行化", [sys.executable, str(PLATFORM / "tests" / "test_llm_lock.py")], 7),
    # B 类最后两个职位：美术指导（art.bible）/ 制片主任（production.schedule）
    ("美术指导+制片主任", [sys.executable, "-m", "little_crew.agent.b_class_llm_check"], 33),
    # 白模布局校验器：PrevisAgent 的验收标准。纯几何，与 Blender 同一套数学。
    ("白模布局校验", [sys.executable, "-m", "little_crew.agent.previs_layout_check"], 24),
    # 白模生产模块：布局→spec→Blender→帧→mp4+首帧。**可选增强，但失败必须可见。**
    ("白模渲染", [sys.executable, "-m", "little_crew.runtime.previs_check"], 16),
    # 参考视频规格：按目标视频模型契约算"刚好过线"，并校核已渲的视频。
    ("参考视频规格", [sys.executable, "-m", "little_crew.runtime.video_ref_check"], 28),
    # 发布器：把产物变成 URL（视频模型只收 URL）。接口可替换，实现按需加。
    ("产物发布器", [sys.executable, "-m", "little_crew.runtime.publish_check"], 14),
    # 工作室：图上改一镜的布局并只重渲那一镜。真起服务、不调 Blender。
    ("工作室编辑", [sys.executable, "-m", "little_crew.runtime.studio_check"], 31),
    # 半成品报告：中途停下时把「到哪了」落成文件。纯文件读写。
    ("半成品报告", [sys.executable, "-m", "little_crew.runtime.partial_report_check"], 29),
    ("报告页（新产物+静态图）", [sys.executable, "-m", "little_crew.runtime.report_html_check"], 21),
    # 资产库：角色定妆表落盘 + 读回复用。纯文件。
    ("资产库", [sys.executable, "-m", "little_crew.runtime.assets_check"], 26),
    # 后端选择：把"用哪个后端"从入口脚本搬出来。含源码守卫（不再写死 HTTP）。
    ("后端选择", [sys.executable, "-m", "little_crew.runtime.backend_select_check"], 22),
    # 场景主体冲突：下游越权新增场景主体（2026-10-29 实测撞出来的真事）。
    ("场景主体冲突", [sys.executable, "-m", "little_crew.review.scene_subject_check"], 19),
    ("暂存发布", [sys.executable, "-m", "little_crew.runtime.staging_publish_check"], 13),
    ("接口缺陷清单", [sys.executable, "-m", "little_crew.review.interface_defects_check"], 20),
    ("渲染审片", [sys.executable, "-m", "little_crew.review.image_review_check"], 11),
    ("视觉闸", [sys.executable, "-m", "little_crew.review.vision_review_check"], 15),
    ("音频师·配音", [sys.executable, "-m", "little_crew.runtime.dialogue_editor_agent_check"], 12),
    ("配乐摄影职位", [sys.executable, "-m", "little_crew.runtime.music_camera_agents_check"], 12),
    ("音乐床决策", [sys.executable, "-m", "little_crew.runtime.music_stage_check"], 14),
    ("逐场分镜", [sys.executable, "-m", "little_crew.runtime.storyboard_stage_check"], 18),
    ("场景主体修复", [sys.executable, "-m", "little_crew.runtime.subject_repair_check"], 16),
    ("视觉重渲", [sys.executable, "-m", "little_crew.runtime.vision_rework_check"], 19),
    ("断点续跑", [sys.executable, "-m", "little_crew.runtime.stage_checkpoint_check"], 19),
    ("人工 Gate", [sys.executable, "-m", "little_crew.runtime.human_gate_check"], 17),
    ("产物清理", [sys.executable, "-m", "little_crew.runtime.prune_artifacts_check"], 21),
    ("进度落盘", [sys.executable, "-m", "little_crew.runtime.progress_check"], 20),
    ("结构化日志", [sys.executable, "-m", "little_crew.runtime.runlog_check"], 12),
    ("调用树落盘", [sys.executable, "-m", "little_crew.runtime.trace_dump_check"], 12),
    ("场景预算协调器", [sys.executable, "-m", "little_crew.governance.plan_alloc_check"], 38),
    ("处置闭环", [sys.executable, "-m", "little_crew.governance.disposition_check"], 20),
    ("provider 指纹", [sys.executable, "-m", "little_crew.governance.provider_fingerprint_check"], 14),
    ("配音规则", [sys.executable, "-m", "little_crew.review.voice_cast_check"], 19),
    ("配音轨", [sys.executable, "-m", "little_crew.runtime.voice_track_check"], 19),
    ("对白编辑", [sys.executable, "-m", "little_crew.governance.dialogue_editor_check"], 19),
    ("混流", [sys.executable, "-m", "little_crew.runtime.mixdown_check"], 19),
    ("音乐床", [sys.executable, "-m", "little_crew.runtime.music_bed_check"], 14),
    ("存音色工具", [sys.executable, "-m", "little_crew.runtime.voice_save_check"], 4),
    ("音色设计", [sys.executable, "-m", "little_crew.runtime.voice_design_check"], 15),
    ("能力通道层", [sys.executable, "-m", "little_crew.runtime.capability_channels_check"], 14),
    ("模型路由", [sys.executable, "-m", "little_crew.runtime.model_routing_check"], 16),
    ("成片合成", [sys.executable, "-m", "little_crew.runtime.finalize_check"], 9),
    ("摄像接口", [sys.executable, "-m", "little_crew.runtime.video_operator_check"], 12),
    ("证据链可校验", [sys.executable, "-m", "little_crew.runtime.evidence_verify_check"], 9),
    ("证据包导出", [sys.executable, "-m", "little_crew.runtime.evidence_bundle_check"], 10),
    ("定向返工", [sys.executable, "-m", "little_crew.runtime.rework_check"], 13),
    ("定向返工执行", [sys.executable, "-m", "little_crew.runtime.rework_pipeline_check"], 13),
    ("角色锚点发现", [sys.executable, "-m", "little_crew.runtime.anchors_check"], 9),
    ("角色定妆表", [sys.executable, "-m", "little_crew.agent.character_sheet_check"], 78),
    ("多智能体协作", [sys.executable, str(PLATFORM / "tests" / "test_agent_collab.py")], 49),
    ("剧组编排闭环", [sys.executable, "-m", "little_crew.agent.orchestrator_check"], 63),
    ("预算账本", [sys.executable, "-m", "little_crew.agent.budget_check"], 21),
    ("并发调度", [sys.executable, "-m", "little_crew.agent.scheduler_check"], 14),
    ("核心职位规则桩", [sys.executable, "-m", "little_crew.agent.crew_stubs_check"], 82),
    ("场景设计师", [sys.executable, "-m", "little_crew.agent.scene_designer_check"], 16),
    # 真实 LLM 职位的自检。**用假客户端，不消耗 API** ——
    # 它验的是机制（返工意见真的传到模型了吗、空转会不会被当成成功），
    # 那些必须能被**确定性地**断言，不能靠"我看模型像是改了"。
    ("LLM 职位机制", [sys.executable, "-m", "little_crew.agent.crew_llm_check"], 38),
    # ⚠️ 这一套的存在理由（2026-10-17 的教训）：`crew_llm_check` 只碰
    # `DramaturgeLlm().client`，**从不调用它的 `__call__`** ——
    # 于是剧评人换完整性公式时漏了 import，1205 项测试全过、
    # 直到真实一集连崩 3 次才暴露。**"能构造"不等于"能工作"。**
    ("LLM 剧评人", [sys.executable, "-m", "little_crew.agent.dramaturge_llm_check"], 17),
    # A 类审查职位的**通用批评家**：一次覆盖 5 个（story_editor /
    # continuity_supervisor / compliance_officer / pacing_editor /
    # review_board）。假客户端，不吃 API。
    # 38 = 37 + D10a（2026-11-23：旧审读职位不在名册，契约只剩 SCRIPT_REVIEWERS）
    ("通用批评家", [sys.executable, "-m", "little_crew.agent.critic_llm_check"], 38),
    # B 类第一个：导演产出 episode.plan（每场镜头预算 + 基调 + 动机）
    ("制片主任·拍摄方案", [sys.executable, "-m", "little_crew.agent.director_llm_check"], 41),
    # 导演**接线**（不是职位本身）：plan 有没有真的注入到分镜师，
    # 以及**调用顺序**对不对（晚于分镜则预算毫无意义）。
    # 单开文件是为了避开 episode_check 里既有的 G/H 段标签。
    ("导演接线", [sys.executable, "-m", "little_crew.runtime.director_wiring_check"], 15),
    ("灯光师", [sys.executable, "-m", "little_crew.agent.gaffer_llm_check"], 30),
    ("镜头→IR 桥接", [sys.executable, "-m", "little_crew.agent.ir_bridge_check"], 74),
    ("相机参数→提示词", [sys.executable, "-m", "little_crew.ir.camera_lexicon_check"], 14),
    ("镜头词表（景别/运镜/机位）", [sys.executable, "-m", "little_crew.ir.shot_lexicon_check"], 15),
    ("按视角选图", [sys.executable, "-m", "little_crew.runtime.anchors_view_check"], 12),
    ("场景空间视图（Tier1/2）", [sys.executable, "-m", "little_crew.runtime.scene_views_check"], 47),
    ("章节契约/总导演上下文", [sys.executable, "-m", "little_crew.runtime.chapter_plan_check"], 16),
    ("边界审（契约+VLM）", [sys.executable, "-m", "little_crew.runtime.boundary_audit_check"], 23),
    # B2 自动循环（2026-11-18）：VLM diff -> 自动 hint -> 只补拍边界镜 -> 复审，
    # 重试上限 2；仍红/契约红/无判官都**诚实升级人工**，不假装绿。
    ("边界重拍自动循环", [sys.executable, "-m", "little_crew.runtime.boundary_retake_check"], 70),
    ("插件化注册", [sys.executable, "-m", "little_crew.runtime.plugin_check"], 36),
    # 职位声明和执行入口集中在 agent/roles；两个内置插件合计 20 个职位。
    ("全职业插件化 15/15", [sys.executable, "-m", "little_crew.runtime.core_crew_check"], 51),
    ("职业依赖/顺序", [sys.executable, "-m", "little_crew.runtime.position_order_check"], 22),
    ("场景档位 LLM 决策", [sys.executable, "-m", "little_crew.runtime.scene_tier_planner_check"], 20),
    # 系列资产台账（2026-11-18 #8）：多进程并发写 + 合并锁（按集增量、原子写、
    # 陈旧锁可破、幂等），保证并行跑多集不丢场景/角色/usage。
    ("系列资产台账", [sys.executable, "-m", "little_crew.runtime.series_bible_check"], 44),
    ("每镜资产记录", [sys.executable, "-m", "little_crew.runtime.shot_manifest_check"], 19),
    ("系列档位决策", [sys.executable, "-m", "little_crew.runtime.series_planner_check"], 15),
    ("系列预算与终稿概念图", [sys.executable, "-m", "little_crew.runtime.series_budget_check"], 17),
    ("cameraDefaults 导演计划", [sys.executable, "-m", "little_crew.runtime.camera_defaults_check"], 12),
    ("场景卡→提示词", [sys.executable, "-m", "little_crew.ir.scene_card_check"], 12),
    ("渲染编排", [sys.executable, "-m", "little_crew.runtime.render_check"], 60),
    ("HTTP 通道端到端", [sys.executable, "-m", "little_crew.runtime.channels.http_e2e_check"], 11),
    ("渲染并发策略", [sys.executable, "-m", "little_crew.runtime.render_policy_check"], 16),
    ("缓存感知渲染", [sys.executable, "-m", "little_crew.runtime.cached_render_check"], 66),
    ("渲染检查点与续跑", [sys.executable, "-m", "little_crew.runtime.checkpoint_check"], 54),
    # ⚠️ 这一套用**假通道**：H3 单镜约 340 秒，真打服务的测试没人会跑，
    # 而没人跑的测试等于没有。
    ("H3 音轨渲染", [sys.executable, "-m", "little_crew.runtime.h3_video_check"], 31),
    ("口型视频通道", [sys.executable, "-m", "little_crew.runtime.lipsync_check"], 27),
    ("音频来源（原生音频/TTS）", [sys.executable, "-m", "little_crew.runtime.voice_source_check"], 9),
    ("剧组编制（职业可选）", [sys.executable, "-m", "little_crew.runtime.crew_profile_check"], 24),
    ("无限画布后端（依赖图）", [sys.executable, "-m", "little_crew.runtime.pipeline_graph_check"], 20),
    # 顾问批评家的守卫：**取不到可审正文 -> error，不是 PASS**。
    # 单开文件是为了避开 episode_check 里既有的 G/H 段标签（之前撞过两次）。
    ("顾问批评家守卫", [sys.executable, "-m", "little_crew.runtime.advisory_check"], 10),
    # **轮询必须节流**：紧循环曾把 Windows 临时端口打光（TIME_WAIT 21427 > 16384），
    # 表现为"异步渲染随机失败"。这条守住 sleep，防止后人当冗余删掉。
    ("轮询节流", [sys.executable, "-m", "little_crew.runtime.polling_check"], 6),
    # video_mode **第二段**：把已有静帧动画化。
    # 反馈循环很贵（2 镜 ≈12 分钟 / 整集 ≈2.4 小时），所以先用假通道验接线。
    # 重点是失败语义：**拿不到本地后端绝不退回付费 API**。
    ("video_mode 第二段", [sys.executable, "-m", "little_crew.runtime.video_mode_check"], 36),
    ("一集流水线", [sys.executable, "-m", "little_crew.runtime.episode_check"], 99),
    ("视频合成", [sys.executable, "-m", "little_crew.runtime.video_check"], 66),
    ("端到端真机", [sys.executable, str(PLATFORM / "tests" / "test_e2e_comfy.py")], 19),
    ("确定性验收门禁", [sys.executable, "-m", "little_crew.review.check"], 116),
    ("L3 跨模型族盲读", [sys.executable, "-m", "little_crew.agent.blind_check"], 19),
    ("L2 一致性描述子", [sys.executable, "-m", "little_crew.review.embed_check"], 51),
    ("命令行与 HTTP 接口", [sys.executable, "-m", "little_crew.cli.check"], 77),
    ("运维 CLI（doctor/library/report）", [sys.executable, "-m", "little_crew.cli.ops_check"], 16),
    ("部署边界（镜像/外部服务）", [sys.executable, "-m", "little_crew.cli.deploy_check"], 25),
    ("20 集批量回归（语料/汇总）", [sys.executable, "-m", "little_crew.cli.regression_check"], 14),
    ("文档图/演示素材", [sys.executable, "-m", "little_crew.cli.docs_check"], 10),
    ("密钥与同步边界", [sys.executable, "-m", "little_crew.cli.secrets_check"], 13),
    # 2026-11-23：`config/project.toml` 运行期没有读取者，它的数字是"设计记录"。
    # 这条锁住"记录 = 代码"，否则它会变成会误导人的文档（实测已漂移过：80 vs 65）。
    ("配置记录一致性", [sys.executable, "-m", "little_crew.cli.project_toml_check"], 8),
    ("LLM 温度配置", [sys.executable, "-m", "little_crew.agent.temperature_check"], 18),
    # 27 = 19 + H1–H8（2026-11-23：静态前端托管 `--web` 的边界）
    ("对外接口面", [sys.executable, "-m", "little_crew.api.surface_check"], 55),
    # 计划画布（2026-11-24）：先建画布再跑 —— 预览/开关/跑前打回/序列化
    ("计划画布", [sys.executable, "-m", "little_crew.runtime.plan_check"], 25),
    # 暂停 / 打回（2026-11-24）：跑中的两个人工时点 —— 等待、继续、打回、取消
    ("暂停与打回", [sys.executable, "-m", "little_crew.runtime.human_control_check"], 35),
    # 职业参数 schema（P0，2026-11-24）：参数必须真的被运行时消费（防假控件）
    ("职业参数 schema", [sys.executable, "-m", "little_crew.runtime.role_params_check"], 20),
    # 尾帧导出（P2，2026-11-24）：每个镜头导出一张尾帧，供镜头衔接/剪辑取用
    ("尾帧导出", [sys.executable, "-m", "little_crew.runtime.tail_frames_check"], 8),
    # A/B（P3，2026-11-24）：双计划对比（纯函数）
    ("双计划对比", [sys.executable, "-m", "little_crew.runtime.compare_check"], 12),
    ("后端 pytest", [sys.executable, str(PLATFORM / "tests" / "pytest_offline.py")], None),
    ("前端 Node 测试", ["node", "--test", "frontend/tests/*.test.mjs"], None),
    ("架构依赖守卫", [sys.executable, str(PLATFORM / "tests" / "test_architecture.py")], None),
]


def _extract_count(text: str) -> tuple[int, int] | None:
    """从套件输出读取真实通过数与执行数。"""
    import re

    match = re.search(r"^结果：\s*(\d+)/(\d+)\s+通过", text, re.MULTILINE)
    return (int(match[1]), int(match[2])) if match else None


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        pass

    import os

    # 测试不写仓库（2026-11-12）：否则每次跑都会改 research/script-rounds/E100.json
    os.environ.setdefault("LITTLE_CREW_RESEARCH_DUMP", "0")
    # 任务表现在会落盘（api.runs）：测试必须用**独立临时目录**，
    # 否则上一次跑留下的 runId 会让 `/v1/runs` 初始列表不为空（D10 直接挂）。
    if not os.environ.get("LITTLE_CREW_RUNS_DIR"):
        import tempfile

        os.environ["LITTLE_CREW_RUNS_DIR"] = tempfile.mkdtemp(prefix="lc_runs_")
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC) + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONIOENCODING"] = "utf-8"

    print("=" * 78)
    print("小剧组 · Little Crew —— 全量测试")
    print("=" * 78)
    print(f"源码根: {SRC}")
    print()

    total_passed = 0
    total_executed = 0
    skipped: list[tuple[str, int]] = []
    failures: list[tuple[str, str]] = []
    t0 = time.perf_counter()

    for name, cmd, expected in SUITES:
        t = time.perf_counter()
        proc = subprocess.run(
            cmd, cwd=str(PLATFORM), env=env,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            check=False,
        )
        elapsed = time.perf_counter() - t
        out = (proc.stdout or "") + (proc.stderr or "")
        count = _extract_count(out)
        ok = proc.returncode == 0
        was_skipped = ok and "结果：SKIP" in out.splitlines()
        if was_skipped and expected is not None:
            skipped.append((name, expected))
        elif expected is not None and count is not None:
            passed, executed = count
            total_passed += passed
            total_executed += executed
            ok = ok and passed == executed == expected
        elif expected is not None:
            ok = False
            out += "\n套件未报告真实执行数。"

        if expected is None and ok and name in {"后端 pytest", "前端 Node 测试"}:
            import re
            matched = re.search(r"(\d+) passed" if name == "后端 pytest" else r"(?:ℹ|#) pass (\d+)", out)
            if matched:
                passed = int(matched[1])
                count = passed, passed
                total_passed += passed
                total_executed += passed
        mark = "-" if was_skipped else "v" if ok else "X"
        count_txt = ("跳过" if was_skipped else f"{count[0]}/{count[1]} 项" if count else "—")
        print(f" [{mark}] {name:20} {count_txt:>8}   {elapsed:5.2f}s")

        if not ok:
            failures.append((name, out))

        if expected is not None and count is not None and count[1] != expected:
            print(f"       ⚠ 用例数由 {expected} 变为 {count[1]} —— "
                  f"请确认是有意增删，还是测试被误改")

    total_elapsed = time.perf_counter() - t0

    print()
    print("=" * 78)
    if failures:
        for name, out in failures:
            print(f"\n----- {name} 失败输出（尾部 40 行）-----")
            for line in out.splitlines()[-40:]:
                print("  " + line)
        print("=" * 78)
        print(f"结果：FAIL（{len(failures)} 个套件失败，耗时 {total_elapsed:.2f}s）")
        return 1

    print(f"结果：已执行用例 {total_passed}/{total_executed} 通过，"
          f"架构守卫 PASS，耗时 {total_elapsed:.2f}s")
    for name, expected in skipped:
        print(f"跳过：{name}（{expected} 个计划用例未执行）")
    print("=" * 78)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
