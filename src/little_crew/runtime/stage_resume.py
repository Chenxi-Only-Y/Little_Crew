"""按阶段续跑（2026-11-24）：**打回只重跑受影响段**。

## 为什么需要

之前"打回"是"停下 + 用同一请求 + 新随机数重开整条链路" —— 效果对，但成本不对：
剧本、分镜、渲染这些**上游**会被重新算一遍（虽然图能命中内容缓存，LLM 调用省不掉）。

本模块把 CLI 已有的 `--from` 续跑能力接到 API：读 `<workdir>/checkpoint/stages.json`，
把 **`from` 之前已完成的阶段产物**作为 `resume_data` 交给 `EpisodeRunner`：

- `draft` 复用  -> 跳过剧本生成（剧本返工循环不跑）
- `shotList` 复用 -> 跳过镜头表生成
- `previs` 复用 -> 跳过白模首帧
- `render` 的 `irHashes/irJson` -> 只用于"哪一镜变了"的诊断（图仍走内容缓存）

## 阶段映射

画布阶段（`script/asset/storyboard/render/assemble`）→ 检查点阶段
（`script/storyboard/previs/render/voice/mix/final`）：

- 剧本 → `script`；资产/分镜 → `storyboard`；渲染 → `render`；
  合成/交付 + 音频（配音/配乐）→ `voice`（音频从 `voice` 重新生成）

## 边界

- 输入指纹必须一致（集号 + 剧本哈希 + 选项）：不同输入**不允许**重放别人的产物，
  这正是 `stage_checkpoint.check` 的职责，本模块不绕过它。
- `from=script` 没有可复用阶段（剧本就是第一段），等价于完整重跑 → 不返回 resume。
- `from=mix/final` 需要 `voice` 阶段的检查点，而当前流水线不保存 voice 阶段 ->
  会自动退到 `voice`（或由调用方退回完整重跑）。
"""
from __future__ import annotations

import json
from typing import Any, Mapping

from little_crew.runtime import stage_checkpoint as SC

__all__ = ["checkpoint_stage", "checkpoint_options", "inputs_for", "payload",
           "mark_rework_shots", "seed_cast_map", "MAX_RESUME_STAGE"]

#: 检查点里真正可用来续跑的最晚阶段（voice/mix/final 不落检查点）
MAX_RESUME_STAGE = "voice"

#: 画布阶段 → 检查点阶段
_CANVAS_TO_CHECKPOINT: dict[str, str] = {
    "script": "script",
    "asset": "storyboard",
    "storyboard": "storyboard",
    "render": "render",
    "assemble": "voice",
}

#: 参与输入指纹的选项（必须与运行语义相关且稳定；路径/时间之类不要放）
_OPTION_KEYS = ("cover", "visionReview", "voice", "lipsync", "charSheets",
                "sceneConcepts", "shotsTarget", "targetSeconds", "renderModel",
                "crewProfile", "commercial")


def checkpoint_stage(canvas_stage: str) -> str:
    """画布阶段 → 检查点阶段（未知按 render 处理，反正要重渲）。"""
    return _CANVAS_TO_CHECKPOINT.get(str(canvas_stage or ""), "render")


def checkpoint_options(body: Mapping[str, Any] | None) -> dict[str, Any]:
    """从请求体挑出稳定的输入指纹选项。"""
    body = dict(body or {})
    out: dict[str, Any] = {}
    for key in _OPTION_KEYS:
        if key in body:
            out[key] = body.get(key)
    return out


def inputs_for(*, episode_id: str, script: str,
               options: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """检查点输入指纹（与 `stage_checkpoint.save(meta=...)` 对齐）。"""
    return {"episodeId": str(episode_id or ""),
            "inputHash": SC.input_hash(str(script or ""), dict(options or {}))}


def payload(workdir: Any, from_stage: str, *,
            inputs: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """构建可从 `from_stage` 续跑的 `resume_data`。

    返回 `{ok, reason, reuse, recompute, resume}`：
    - `resume` 为空 dict 表示**不能**续跑（调用方应退回完整重跑）；
    - `ok` 是 `stage_checkpoint.check` 的判定（输入指纹不一致时也为 False）。
    """
    chk = SC.check(workdir, str(from_stage or ""), inputs=dict(inputs or {}))
    if not chk.get("ok"):
        return {**chk, "resume": {}}
    if not chk.get("reuse"):
        # script 是第一个阶段：没有上游可复用，等价于完整重跑，不该谎称"可以续跑"
        return {**chk, "ok": False,
                "reason": "该阶段没有可复用的上游产物（等价于完整重跑）",
                "resume": {}}
    reuse = set(chk["reuse"])

    def replay(stage: str, key: str) -> Any:
        return SC.payload_of(workdir, stage, key) if stage in reuse else None

    resume = {
        "from": str(from_stage),
        "draft": replay("script", "draft"),
        "shotList": replay("storyboard", "shotList"),
        "irHashes": replay("render", "irHashes") or {},
        "irJson": replay("render", "irJson") or {},
        "previs": {"firsts": replay("previs", "firsts") or {},
                   "resolution": replay("previs", "resolution") or [640, 384]},
        "reuse": list(chk["reuse"]),
        "recompute": list(chk["recompute"]),
    }
    return {**chk, "resume": resume}


#: 打回一次给 IR 的 `seedDerivation.attempt` 加多少（编译期据此换种子）
REWORK_ATTEMPT_STEP = 1


def mark_rework_shots(irs: list, picked: list, shots, *,
                      attempt: int = REWORK_ATTEMPT_STEP) -> list[str]:
    """把**被打回镜头**的 IR 标记成"这次要重算"。

    做法：只给这些镜头的 IR 的 `provenance.seedDerivation.attempt` 加偏移 ——
    IR 内容哈希因此改变 -> 内容缓存 miss -> **只重渲这几镜**；其余镜头
    IR 不变 -> 命中缓存。这是"打回只重跑受影响段"落到镜头粒度的关键。

    返回实际改到的 shotId 列表（便于日志与测试）。
    """
    wanted = {str(s) for s in (shots or ()) if str(s)}
    if not wanted:
        return []
    touched: list[str] = []
    for i, (shot, ir) in enumerate(zip(picked, irs)):
        sid = str(getattr(shot, "shot_id", "") or "")
        if sid not in wanted or not isinstance(ir, dict):
            continue
        new_ir = json.loads(json.dumps(ir))
        prov = new_ir.setdefault("provenance", {})
        sd = prov.setdefault("seedDerivation", {})
        sd["attempt"] = int(sd.get("attempt") or 0) + int(attempt or 1)
        irs[i] = new_ir
        touched.append(sid)
    return touched


def seed_cast_map(cast_map, seed) -> int:
    """音频打回：给每个角色的合成参数换一个种子，返回改到的角色数。

    TTS 对同一文本是**确定性**的；不换种子时"打回声音"等于原样再合成一遍。
    `voice_track.build` 会把 cast_map 里的 `seed` 传给合成后端（breeze 的
    `synth(seed=...)`），所以这里只改参数表，不动合成实现。
    """
    if not seed:
        return 0
    changed = 0
    for entry in (cast_map or {}).values():
        if isinstance(entry, dict):
            entry["seed"] = int(seed)
            changed += 1
    return changed
