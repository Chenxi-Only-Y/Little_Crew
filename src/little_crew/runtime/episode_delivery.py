"""Episode result types, evidence, delivery writing and assembly rules."""
from __future__ import annotations

import time
from dataclasses import dataclass
from dataclasses import field
from pathlib import Path
from typing import Any
from typing import Mapping
from typing import Sequence



# ==========================================================================
# 交付物
# ==========================================================================

class _ResumedCycle:
    """续跑用的"空闭环"：`final` 直接给出上次定稿，`rounds` 为空。

    ⚠️ 它不是"假装剧本通过了"：报告里 `scriptRounds=0` 且 `resumed=True`，
    读者能看出这一集**没有再跑剧本返工**。
    """

    def __init__(self, draft):
        self.final = draft
        self.rounds = ()
        self.round_count = 0
        self.resumed = True
        # 续跑**不产生裁定** —— 这里如实写"续跑"，而不是伪造 PASS：
        # 报告里能看出这一集没有重新走剧本门禁。
        self.accepted = True
        self.failure_kind = "resumed"
        self.reason = "剧本阶段从 checkpoint 续跑（未重新生成、未重走门禁）"


@dataclass
class EpisodeManifest:
    """成片清单（母版的"目录"）。

    刻意做成**可读的清单**而不是视频文件：
    视频合成需要 FFmpeg（外部依赖），而清单**不依赖任何外部工具**就能产出与校验。
    两者不冲突 —— 清单是"这一集是什么"，视频是它的一种呈现。
    """

    episode_id: str
    title: str = ""
    #: :attr:`stage` 表明本清单覆盖到哪一步
    stage: str = "image"           # image | video | audio
    #: 还差哪些阶段（让审查方看见缺口，而不是以为已完成）
    pending_stages: tuple[str, ...] = ("video", "audio")
    #: 按顺序排列的镜头条目
    shots: tuple[Mapping[str, Any], ...] = ()
    total_seconds: float = 0.0
    created_at: float = field(default_factory=time.time)

    @property
    def shot_count(self) -> int:
        return len(self.shots)

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": "episode.master",
            "episodeId": self.episode_id,
            "title": self.title,
            "stage": self.stage,
            "pendingStages": list(self.pending_stages),
            "shotCount": self.shot_count,
            "totalSeconds": round(self.total_seconds, 2),
            "shots": [dict(s) for s in self.shots],
            "createdAt": self.created_at,
        }


@dataclass
class DeliveryEvidence:
    """交付证据链 —— 证明"这一集是怎么来的"。

    这是审查与验收的依据：没有它，产出只是一个文件，无法追溯它由谁、
    用什么参数、在什么环境下生成。
    """

    episode_id: str
    #: 每个镜头的产物文件名（可直接去产物目录取）
    artifacts: tuple[str, ...] = ()
    #: 内容哈希链：镜头 id -> IR 哈希（改一镜即可看出变了哪个）
    ir_hashes: Mapping[str, str] = field(default_factory=dict)
    #: 产物**文件内容**哈希（文件名 -> sha256）。
    #:
    #: 与 `ir_hashes` 不是一回事：那个是**施工单**的哈希，回答"当时要做什么"；
    #: 这个是**产物字节**的哈希，回答"交付的东西有没有被改过"。
    #: 没有它，`tools/verify_evidence.py` 无法独立核验——只能信证据自述。
    artifact_hashes: Mapping[str, str] = field(default_factory=dict)
    #: 缓存命中统计（成本证据）
    cache_hits: int = 0
    rendered: int = 0
    seconds_saved: float = 0.0
    seconds_spent: float = 0.0
    #: 硬规则校验结果
    checks: Mapping[str, Any] = field(default_factory=dict)
    #: **验收门禁的完整裁定**（C3）。
    #:
    #: 它是 `DeliveryEvidence` 的一部分而不是"另一个文件"，
    #: 因为**交付证据链必须自证合格** —— 只说"我产出了 20 个文件"不够，
    #: 还要能说"这 20 个文件按哪些约束检查过、结论是什么"。
    #: 放在这里，审查方拿到证据链就能复核，不必再去别处找报告。
    gate: Mapping[str, Any] = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)

    @property
    def all_checks_passed(self) -> bool:
        return all(bool(v) for v in self.checks.values()) if self.checks else False

    @property
    def gate_passed(self) -> bool:
        """门禁是否全部通过。

        **未执行门禁时返回 `True`** —— 因为"没跑门禁"不是"门禁没通过"。
        这两件事必须区分：把它们混为一谈，会让"没接门禁"看起来像"门禁失败"，
        也会让"接了但全过"无法与"根本没接"区分。
        是否有门禁结果，看 `gate` 是否为空。
        """
        if not self.gate:
            return True
        counts = self.gate.get("counts") or {}
        return int(counts.get("retry", 0)) == 0 and int(counts.get("escalate", 0)) == 0

    def providers_summary(self) -> dict[str, Any]:
        """这次交付用了哪些模型（含**服务端实际模型名**）。

        契约：**永不抛异常** —— 证据里缺这一节比整份证据写不出来好。
        """
        try:
            from little_crew.governance.provider_fingerprint import summary

            s = summary()
            return {"total": s["total"], "providers": s["providers"],
                    "missingServedModel": s["missingServedModel"]}
        except Exception:                                   # noqa: BLE001
            return {"total": 0, "providers": [], "missingServedModel": 0,
                    "error": "unavailable"}

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": "delivery.evidence",
            "episodeId": self.episode_id,
            "artifactCount": len(self.artifacts),
            "artifacts": list(self.artifacts),
            "irHashes": dict(self.ir_hashes),
            "artifactHashes": dict(self.artifact_hashes),
            "cache": {
                "hits": self.cache_hits, "rendered": self.rendered,
                "secondsSaved": round(self.seconds_saved, 2),
                "secondsSpent": round(self.seconds_spent, 2),
            },
            "checks": dict(self.checks),
            "allChecksPassed": self.all_checks_passed,
            "gate": dict(self.gate),
            "gatePassed": self.gate_passed,
            # provider 指纹：接云 API 之后，"这一版到底用了哪些模型"必须可查
            "providers": self.providers_summary(),
            "createdAt": self.created_at,
        }


@dataclass
class EpisodeResult:
    """一集跑完的结果。**部分成功是常态** —— 不因缺几镜就丢掉整集的记录。"""

    episode_id: str
    ok: bool = False
    script_rounds: int = 0
    script_verdict: str = ""
    #: **失败分类**（2026-10-17）—— 见 `CycleResult.failure_kind` 的说明。
    #:
    #: 存在的理由：`ok=False` 太粗。它把三种完全不同的情况混成一个"没成"：
    #:   · `review-failed` —— 评审**调用失败**（重派就好，与产物无关）
    #:   · `review-invalid` —— 判定作废（换族重审）
    #:   · `below-threshold` / `blocked` —— 产物**真的不够好**（返工）
    #:
    #: 实测里 C 组 5 次有 2 次是第一种，而报告只写"未通过、0 分" ——
    #: 读者会误以为"这个题材质量差"。
    failure_kind: str = ""

    #: **顾问意见**（2026-10-18）：`[{position, verdict, issues, total}]`。
    #:
    #: 与门禁审核者的区别是**它们不进裁定**。为什么：
    #:
    #: 往门禁里塞 3 个未标定的审核者，会让"通过与否"取决于
    #: 哪个提示词更爱挑刺 —— 那不是严谨，是**随机**。
    #: 所以先让它们以顾问身份**产出真实意见**，量出命中率，
    #: 再决定要不要把某一条升成门禁（与 `PASS_THRESHOLD` 同一套纪律）。
    #:
    #: **但它们是真跑的** —— 不是占位。意见会进报告，人看得见。
    #: **真片段拼的成片路径**（`video_mode` 时才有）。
    #:
    #: 与 `video_path` 的区别：
    #:   · `video_path` = 静帧 + Ken Burns（**便宜、随时能出**）
    #:   · `clip_video` = H3 真片段拼的（**331s/镜，贵**）
    #: 两者都在时，**`clip_video` 才是"视频"**，另一个是占位呈现。
    #: **美术设定**（2026-10-19）：`{"ok": bool, "bible": {...}}` 或空。
    art: dict[str, Any] = field(default_factory=dict)

    #: **白模预演**（2026-10-19）：`{"ok", "shots", "failed"}` 或空。
    #: 失败不阻断 —— 它只影响"构图是否受约束"，不影响能否出图。
    previs: dict[str, Any] = field(default_factory=dict)

    #: **排期**（2026-10-19）：`{"ok": bool, "schedule": {...}}` 或空。
    #: 不影响交付判定 —— 它是前置预估，不是门禁。
    schedule: dict[str, Any] = field(default_factory=dict)

    clip_video: str = ""

    #: **人工 Gate**（2026-11-08）：`{"decision", "reviewed", "approved", "assisted", ...}`。
    #:
    #: 为什么必须有：机器判"有没有/崩没崩"，判不了"能不能给人看"。
    #: `reviewed=False` 表示**没问人** —— 它与"人看过且认可"是两件事，
    #: 混在一起，答辩数据就会把"跳过"算成"通过"。
    human_gate: dict[str, Any] = field(default_factory=dict)

    #: **片段音轨检查结果**（V3，2026-10-18）：`{"ok", "clips", "passed", "failed", "reason"}`。
    #:
    #: 为什么单独一个字段：`clip_video` 只说"有没有拼出成片"，
    #: 而 M3 的要求是"**含音轨**"。两件事，必须分开看得见。
    clip_audio: dict[str, Any] = field(default_factory=dict)

    advisory: tuple[dict[str, Any], ...] = ()

    #: **导演方案**（2026-10-18）：`{"ok": bool, "plan": {...}}` 或空。
    #:
    #: 空 = 没启用导演（不是"导演失败了"）。失败时 `ok=False` 且有 `reason`。
    director: dict[str, Any] = field(default_factory=dict)

    #: **灯光方案**（2026-10-18）：`{"ok": bool, "plan": {...}}` 或空。
    gaffer: dict[str, Any] = field(default_factory=dict)
    shot_count: int = 0
    planned_shots: int = 0
    rendered: int = 0
    cache_hits: int = 0
    failed: int = 0
    total_seconds: float = 0.0
    wall_seconds: float = 0.0
    manifest: EpisodeManifest | None = None
    evidence: DeliveryEvidence | None = None
    reason: str = ""
    failures: tuple[Mapping[str, Any], ...] = ()
    #: 视频合成结果（未启用或失败时为 None）
    video: Any = None
    #: 成片视频路径（合成成功时）
    video_path: Path | None = None
    #: 角色定妆表（文字半）—— 交付物的一部分
    characters: Any = None

    #: 场景设计师产物（2026-11-15）：`{scenes: [...], throughLine}`（空 = 未启用）。
    scene_design: dict[str, Any] = field(default_factory=dict)

    #: 场景卡使用台账（2026-11-15）：`{shotId: {sceneId, fingerprint}}`。
    #: 用来核对"同一场戏的镜头是不是拿到了同一张卡"。
    scene_cards: dict[str, Any] = field(default_factory=dict)

    #: 相机参数台账（2026-11-15）：`{shotId: {focal,...}}`（空 = 未启用）。
    camera: dict[str, Any] = field(default_factory=dict)

    #: 剧组编制（2026-11-16）：`{preset,hash,active,skipped,autoAdded,verification,level}`。
    crew: dict[str, Any] = field(default_factory=dict)

    #: 无限画布后端图（2026-11-16）：`delivery/pipeline.graph.json` 的相对路径。
    pipeline_graph: str = ""

    #: 造型使用台账（2026-11-15）：`{shotId: {variant, characters, anchors}}`。
    costumes: dict[str, Any] = field(default_factory=dict)

    #: 交付元数据（2026-11-15）：AI 标识/署名/素材登记的实际落地情况。
    delivery_meta: dict[str, Any] = field(default_factory=dict)

    #: 场记跨镜审计（2026-11-15）：相邻镜头比对；**只报警、不返工**。
    continuity: dict[str, Any] = field(default_factory=dict)

    #: 合规官结论（2026-11-15）：授权归口 + 交付审计 + 内容初审；
    #: `status` 只会是 `blocked` / `needs_human_review`（**永不 `signed`**）。
    compliance: dict[str, Any] = field(default_factory=dict)

    #: 口型通道结论（2026-11-15）：`{enabled, targets, rows, costCny}`；未开启时为空。
    #:
    #: 为什么必须进报告：口型是**按秒计费**的增强能力 ——
    #: 不进报告就等于"花了钱但交付物里看不到"（与 imageCalls 同一个理由）。
    lipsync: dict[str, Any] = field(default_factory=dict)

    #: 生图调用台账（2026-11-15）：`{renderPath, cloud:{new,reused,estCostCny}, local:{...}}`
    #:
    #: 存在的理由：**"这张图是不是重复花钱了"必须能从交付物里看出来** ——
    #: 之前只看 `cacheHits`，"云端图生图不走缓存"这件事完全不可见。
    image_calls: dict[str, Any] = field(default_factory=dict)

    token_usage: dict[str, Any] = field(default_factory=dict)

    @property
    def coverage(self) -> float:
        """已出图镜头 / 计划镜头。**这是"跑通一集"最该看的单一数字。**"""
        return (self.rendered + self.cache_hits) / self.planned_shots \
            if self.planned_shots else 0.0

    @property
    def playable(self) -> bool:
        """**能否连着看** —— "一集"最朴素的含义。

        在此之前"成片"只是一份 JSON 清单：能被审片、能被验收，
        但**不能被播放**。这个属性把那个区别显式化。
        """
        return bool(self.video_path and self.video_path.is_file())

    def as_dict(self) -> dict[str, Any]:
        return {
            "episodeId": self.episode_id,
            "ok": self.ok,
            "scriptRounds": self.script_rounds,
            "scriptVerdict": self.script_verdict,
            "failureKind": self.failure_kind,
            "clipVideo": self.clip_video,
            "art": dict(self.art),
            "schedule": dict(self.schedule),
            "previs": dict(self.previs),
            "clipAudio": dict(self.clip_audio),
            "advisory": [dict(a) for a in self.advisory],
            # 人工 Gate 必须进报告：否则"人没看过"和"人看过并认可"分不出来
            "humanGate": dict(self.human_gate or {}),
            "producer": dict(self.director),
            "gaffer": dict(self.gaffer),
            "plannedShots": self.planned_shots,
            "rendered": self.rendered,
            "cacheHits": self.cache_hits,
            "imageCalls": dict(getattr(self, "image_calls", {}) or {}),
            "lipsync": dict(getattr(self, "lipsync", {}) or {}),
            "compliance": dict(getattr(self, "compliance", {}) or {}),
            "continuity": dict(getattr(self, "continuity", {}) or {}),
            "deliveryMeta": dict(getattr(self, "delivery_meta", {}) or {}),
            "costumes": dict(getattr(self, "costumes", {}) or {}),
            "crew": dict(getattr(self, "crew", {}) or {}),
            "pipelineGraph": str(getattr(self, "pipeline_graph", "") or ""),
            "camera": dict(getattr(self, "camera", {}) or {}),
            "sceneCards": dict(getattr(self, "scene_cards", {}) or {}),
            "sceneDesign": dict(getattr(self, "scene_design", {}) or {}),
            "failed": self.failed,
            "coverage": round(self.coverage, 4),
            "totalSeconds": round(self.total_seconds, 2),
            "wallSeconds": round(self.wall_seconds, 2),
            "playable": self.playable,
            # 场景越权否决是**交付级**结论，必须进报告（2026-11-10）：
            # 之前只看 report.ok，会把"被否决的集"统计成"全绿"
            # （EF17/EF18 就是 ok=True 但 CLI 否决）。
            "sceneVeto": bool(getattr(self, "scene_veto", False)),
            #: 视觉闸是否**一镜都没判成**（0 可判 != 没崩图）
            "visionNotJudged": bool(getattr(self, "vision_not_judged", False)),
            "video": (self.video.as_dict() if hasattr(self.video, "as_dict")
                      else None),
            "videoPath": str(self.video_path) if self.video_path else "",
            "characters": (self.characters.as_dict()
                           if hasattr(self.characters, "as_dict") else None),
            "reason": self.reason,
            "failures": [dict(f) for f in self.failures],
            # ---- 交付证据链 ----
            #
            # ⚠️ **必须导出，否则证据链的价值等于零。**
            # `evidence` 与 `manifest` 早就在 `EpisodeResult` 上，
            # 但 `as_dict()` 从不导出它们 —— 于是报告文件里
            # **看不到门禁裁定**，而"门禁跑没跑、结论是什么"
            # 恰恰是审查方最需要复核的东西。
            #
            # 一份写了不给人看的证据，与没写没有区别。
            "manifest": (self.manifest.as_dict()
                         if hasattr(self.manifest, "as_dict") else None),
            "evidence": (self.evidence.as_dict()
                         if hasattr(self.evidence, "as_dict") else None),
        }


# ==========================================================================
# 交付落盘 / 工作目录守卫 / 产物解析（入口脚本共用的三件小事）
# ==========================================================================
#
# ## 为什么单独抽出来（2026-10-23 审计 M-28 / H-4 / H-21）
# 这三件事原来各自被抄在两个入口里（`episode_demo` 与 `cli.commands`），
# 而**抄写必然漂移**：
#   · 报告页读 `<workdir>/delivery/run.report.json`，而产品 CLI 写的是
#     `<workdir>/run.report.json` —— 于是用 CLI 跑完一集，报告页是**空的**
#     （M-28）；顺带 CLI 也从不写 `episode.master.json` / `delivery.evidence.json`。
#   · 防串集守卫只有 demo 有，CLI 没有；而 CLI 的 `episode_id` 还写死成 "CLI"。
#   · `resolve_artifact` 只有 demo 设，CLI 从不设 —— 于是 `--no-video` 形同虚设
#     （H-21）：`assemble_video=True` 但解析器为 None，视频永远合不出来。
#
# 结论与项目一贯的做法一致：**不要复制，要抽出**。

def write_delivery(
    workdir: str | "Path",
    *,
    result: Any = None,
    manifest: Any = None,
    evidence: Any = None,
) -> "Path":
    """把一集的交付物**统一**落到 ``<workdir>/delivery/``。

    三份文件、一个目录 —— 这是报告页（``report_html.build_report``）约定的位置。
    任何入口（demo / CLI / API）都该走这里，否则报告页读不到东西。

    参数都可以省略：能拿到什么就写什么（例如只有 `result` 时才写 run.report.json）。
    """
    import json as _json
    from pathlib import Path as _Path

    out = _Path(workdir) / "delivery"
    out.mkdir(parents=True, exist_ok=True)

    def _dump(name: str, obj: Any) -> None:
        data = obj.as_dict() if hasattr(obj, "as_dict") else obj
        if data is not None:
            (out / name).write_text(
                _json.dumps(data, ensure_ascii=False, indent=2),
                encoding="utf-8")

    if manifest is not None:
        _dump("episode.master.json", manifest)
    if evidence is not None:
        _dump("delivery.evidence.json", evidence)
    # 指纹单独一份：包外的人想核"用了哪些模型"不用翻整个证据
    try:
        from little_crew.governance.provider_fingerprint import summary as _pf

        _dump("provider_fingerprint.json", _pf())
    except Exception:                                       # noqa: BLE001
        pass
    if result is not None:
        _dump("run.report.json", result)
    # ---- token 用量（2026-11-13，B2 成本测算）----
    # 厂商返回的 usage 此前拿到就丢了 -> "这一集多少钱"只能估。
    # 落盘一份原始 token 数，价格由 tools/cost_report.py 按账单单价换算。
    try:
        _u = (result.get("tokenUsage") if isinstance(result, Mapping)
              else getattr(result, "token_usage", None)) or {}
        if int(_u.get("totalCalls") or 0) > 0:
            _dump("token_usage.json", _u)
    except Exception:                                       # noqa: BLE001
        pass
    # ---- 视觉闸 / 重渲 结论进证据（2026-11-08）----
    # 缺席也要写：**"这集没审"和"这集审过且通过"必须能区分**。
    try:
        for _vn in ("vision_review.json", "vision_rework.json",
                    "storyboard_attempts.json"):
            _vf = out / _vn
            if not _vf.is_file():
                (out / _vn.replace(".json", ".absent.json")).write_text(
                    _json.dumps({"kind": _vn, "present": False,
                                 "why": "本次未产生（未开启或缺依赖）"},
                                ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:                                       # noqa: BLE001
        pass
    if result is not None:
        try:
            from little_crew.runtime.report_html import build_report

            build_report(_Path(workdir))
        except Exception as exc:                              # noqa: BLE001
            import sys

            print(f"交付报告生成失败：{type(exc).__name__}: {exc}", file=sys.stderr)
    return out


def check_workdir_episode(workdir: str | "Path", episode_id: str
                          ) -> tuple[str, str]:
    """看看这个工作目录里**已经跑过哪一集**。

    返回 ``(已有集号, 冲突说明)``；没有冲突时两者都是空串。

    **为什么必须有**：最常见的出错方式不是"写错代码"，是**把新的一集写进老目录** ——
    两集的 shotId 会重名（`SH-E100-S01-001`），缓存会串（同 irHash 直接命中上一集的图），
    而报告看起来一切正常。那正是本项目最忌讳的形态：**看起来成功**。
    """
    import json as _json
    from pathlib import Path as _Path

    prev = _Path(workdir) / "delivery" / "run.report.json"
    if not prev.is_file():
        return "", ""
    try:
        old = _json.loads(prev.read_text(encoding="utf-8"))
    except Exception:                                     # noqa: BLE001
        return "", ""
    old_id = str((old or {}).get("episodeId") or "")
    if not old_id or not episode_id or old_id == episode_id:
        return old_id, ""
    return old_id, (f"这个目录里已经跑过 {old_id}，而你要跑的是 {episode_id}"
                    f"（镜头号会重名、缓存会串）")


def artifact_resolver(workdir: str | "Path"):
    """按**文件名**在工作目录里找产物，返回 ``name -> Path | None`` 的回调。

    给 `EpisodeRunner.resolve_artifact` 用：视频合成要从产物名找到真实文件。
    用 `rglob` + 一次索引缓存：产物散落在 `outputs/<镜头>/...` 各处，
    按名字全盘找一遍是最省事也最不容易漏的做法。
    """
    from pathlib import Path as _Path

    root = _Path(workdir)
    index: dict[str, "Path"] = {}

    def _resolve(name: str):
        if name in index:
            return index[name]
        if not name:
            return None
        direct = root / name
        if direct.is_file():
            index[name] = direct
            return direct
        for q in root.rglob(name):
            index[name] = q
            return q
        return None

    return _resolve


# ==========================================================================
# 合成剪辑（规则桩）
# ==========================================================================

class AssemblyEditorRules:
    """合成剪辑（规则桩）。把镜头产物汇成成片清单 + 交付证据链。

    **它不做视频合成** —— 那需要 FFmpeg，是另一个阶段的职责。
    它做的是**这一集是什么**：哪些镜、多长、按什么顺序、产物在哪。
    """

    def assemble(self, *, episode_id: str, title: str,
                 shots: Sequence[Mapping[str, Any]],
                 artifacts: Mapping[str, Sequence[str]],
                 ir_hashes: Mapping[str, str],
                 cache_stats: Mapping[str, Any],
                 gate: Mapping[str, Any] | None = None,
                 prompts: Mapping[str, str] | None = None,
                 ) -> tuple[EpisodeManifest, DeliveryEvidence]:
        entries: list[dict[str, Any]] = []
        flat: list[str] = []
        for s in shots:
            sid = str(s.get("shotId", ""))
            files = list(artifacts.get(sid, ()))
            flat.extend(files)
            entries.append({
                "shotId": sid,
                "sceneId": str(s.get("sceneId", "")),
                "shotSize": str(s.get("shotSize", "")),
                "cameraMovement": str(s.get("cameraMovement", "")),
                "durationSec": float(s.get("durationSec", 0.0)),
                "characters": list(s.get("characters", ())),
                "artifacts": files,
                #: **我们当初要求的是什么**（外观并入后的镜头描述）。
                #:
                #: 只存哈希是不够的：哈希能验"这张图没被换过"，
                #: 但验不了"图上画的是不是我要的"。两者缺一不可。
                "prompt": (prompts or {}).get(sid, ""),
                #: 有产物才算"已出图" —— 清单要能反映真实缺口
                "ready": bool(files),
            })

        total = sum(e["durationSec"] for e in entries)
        manifest = EpisodeManifest(
            episode_id=episode_id, title=title, stage="image",
            pending_stages=("video", "audio"),
            shots=tuple(entries), total_seconds=total)

        ready = sum(1 for e in entries if e["ready"])
        checks = {
            #: 每个镜头都有产物 —— 缺一镜就不算"跑通一集"
            "allShotsHaveArtifacts": ready == len(entries) and bool(entries),
            #: 每镜都在硬上限内
            "allShotsWithinDurationLimit": all(
                e["durationSec"] <= 10.0 for e in entries),
            #: 清单非空
            "manifestNonEmpty": bool(entries),
            #: 产物文件名唯一（重名会互相覆盖）
            "artifactsUnique": len(set(flat)) == len(flat),
            #: 有内容哈希链（否则无法追溯"改了什么"）
            "hasContentHashChain": all(
                ir_hashes.get(str(s.get("shotId", ""))) for s in shots),
        }

        evidence = DeliveryEvidence(
            episode_id=episode_id, artifacts=tuple(flat),
            ir_hashes=dict(ir_hashes),
            cache_hits=int(cache_stats.get("hits", 0)),
            rendered=int(cache_stats.get("rendered", 0)),
            seconds_saved=float(cache_stats.get("secondsSaved", 0.0)),
            seconds_spent=float(cache_stats.get("secondsSpent", 0.0)),
            checks=checks,
            gate=dict(gate or {}))
        return manifest, evidence


# ==========================================================================
# 一集流水线
# ==========================================================================

class StopRequested(Exception):
    """主动停下（`--stop-after`）。**不是错误** —— 是"按要求停在这里"。"""


def _cover_enabled() -> bool:
    """封面设计师是否启用（环境变量开关；默认关）。"""
    import os as _os

    return str(_os.environ.get("LITTLE_CREW_COVER") or "").strip() in (
        "1", "true", "yes", "on")


def _cs_enabled() -> bool:
    """角色图集是否启用（环境变量开关；默认关 —— 按张计费）。"""
    from little_crew.runtime.character_sheets import enabled_by_env

    return enabled_by_env()
