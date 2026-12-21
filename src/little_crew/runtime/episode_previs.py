"""White-model blocking and conditioning for the shot."""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any
from typing import Mapping


class PrevisStages:

    #: 动作名 -> 白模序列目录名。**不在表里的动作退回 `act_stand`。**
    #:
    #: 镜头动作 -> **白模渲染模板名**。
    #:
    #: ⚠️ **权威定义已下移到 `agent/messages.py`** —— 它定义的是
    #: `Shot.action` 能取什么值，而 `Shot` 在消息层。
    #: 这里保留这个名字是**别名**，避免破坏既有调用方
    #: （`episode.py` 自身与测试都用 `EpisodeRunner.PREVIS_ACTIONS`）。
    #:
    #: 为什么下移：`agent/storyboard_llm.py` 要用它校验 LLM 输出，
    #: 而 `agent`(层 6) 不能 import `runtime`(层 8)。**不要把这份表抄回来** ——
    #: 两份真相比一份错更难查。
    #:
    #: 做成 property 而不是类属性：`episode.py` 全篇用**函数内延迟导入**
    #: （避免顶层循环 import），而类属性在**定义时**求值 ——
    #: 那会强制在模块顶层导入 `messages`，破坏这套约定。
    @property
    def PREVIS_ACTIONS(self) -> Mapping[str, str]:     # noqa: N802 - 保持原名
        from little_crew.agent.messages import PREVIS_ACTIONS as _PA

        return _PA

    def _control_frame_for(self, shot: Any) -> Path | None:
        """取这一镜的白模控制帧：**新白模优先，旧的启发式兜底**。"""
        sid = str(getattr(shot, "shot_id", "") or "")
        got = self.previs_first.get(sid) if sid else None
        if got is not None and Path(got).is_file():
            return Path(got)
        return self._previs_frame_for(shot)

    def _run_previs(self, shots: Any = None) -> dict[str, Any]:
        """跑**预演师**：分镜 → 布局 → 每镜白模 → 首帧。

        产出的首帧存进 `self.previs_first`，供 `_control_frame_for` 取用。

        **失败不阻断**（没有白模，分镜照样能出图，只是失去空间约束），
        但失败原因要进返回值，不能静默。
        """
        impls = getattr(self.orch, "_impls", {}) or {}
        if "previs" not in impls:
            # **不能返回空 dict**（2026-10-29 修）。
            #
            # `{}` 与「白模跑了但没产出」在结报告里长得一模一样 ——
            # 于是「没绑上实现」会被误读成「白模失败」，而白模失败又被
            # 设计成"不阻断"，最终表现是：一集"跑通"了，控制图一张没进画面。
            #
            # 本项目一条硬规矩：**不可用必须报出来，不能假装成功。**
            #
            # 2026-11-24 职业合并：**白模预演师并入分镜师**。执行 id 仍是隐藏
            # provider `previs`（实现原样保留），图/报告归属 `storyboard_artist`。
            return {"ok": False,
                    "reason": "没有绑定 previs 实现 —— 加 --llm"
                              "（--llm-previs 需要它）"}
        shot_list = self.orch.blackboard.value("shot.list")
        # 白模只预演**将要渲染的那几镜**（`--limit` 必须同时管这两处）。
        # 原来取的是全量表 —— 于是 `--limit 3` 仍渲 39 镜的白模，
        # 多出来的永远不会被用到：白花钱、白等时间。
        if shots:
            try:
                import dataclasses as _dc

                shot_list = _dc.replace(shot_list, shots=tuple(shots))
            except Exception:                            # noqa: BLE001
                import types as _t

                shot_list = _t.SimpleNamespace(shots=tuple(shots))
        if shot_list is None:
            return {"ok": False, "reason": "没有镜头表 —— 无法预演"}
        # ⚠️ 2026-10-21 实测：`--limit 3` 只限制了**渲染**，白模仍按全量
        # 39 镜跑（多花约 10 分钟），因为这里取的是 `blackboard` 的**全量**表。
        #
        try:
            # 隐藏 provider：执行 id 保留 `previs`（实现不重写），
            # 职位口径归 `storyboard_artist`（图/报告/编制都按合并职位显示）。
            out = self.orch.run_stage("previs", "previs.layouts",
                                     {"shot.list": shot_list})
        except Exception as e:                                # noqa: BLE001
            return {"ok": False, "reason": f"{type(e).__name__}: {e}"[:200]}
        if not getattr(out, "ok", False):
            return {"ok": False, "reason": str(getattr(out, "error", ""))[:200]}
        layouts = self.orch.blackboard.value("previs.layouts") or []
        made: list[str] = []
        failed: list[dict[str, str]] = []
        from little_crew.runtime.previs import render_layout
        for lay in layouts:
            if str(lay.get("verdict")) != "KEEP":
                failed.append({"shotId": str(lay.get("shotId")),
                               "reason": f"布局未通过：{lay.get('verdict')}"})
                continue
            r = render_layout(lay.get("layout") or {}, blender=self.blender_exe,
                              out_root=str(self.workdir / "previs"),
                              resolution=self.previs_resolution)
            if r.get("ok"):
                # **存"人形"那份，不存圆柱那份**（`alpha.108` 实测）：
                # 圆柱当 ControlNet 输入会把人体压成"柱子形状的涂抹"；
                # 人形（锥台躯干+球头+两腿）能出正常人体。
                # 圆柱版留着给人看（`previs.mp4`），不进控制链路。
                ctrl = r.get("control") or ""
                target = Path(ctrl) if ctrl else Path(r["first"])
                if not ctrl:
                    failed.append({
                        "shotId": str(lay.get("shotId")),
                        "reason": "没有控制图（退回圆柱首帧，画质会差）"})
                self.previs_first[str(lay.get("shotId"))] = target
                made.append(str(lay.get("shotId")))
            else:
                failed.append({"shotId": str(lay.get("shotId")),
                               "reason": str(r.get("reason"))[:160]})
        return {"ok": bool(made), "shots": made, "failed": failed}

    def _previs_frame_for(self, shot: Any) -> Path | None:
        """给一个镜头挑白模控制帧。**确定性且有理由，不是随便挑。**

        两条规则：

        ① **按动作选序列** —— 走路的镜头用走路的白模，而不是站姿
        ② **取动作的峰值帧而非首帧** —— 动作模板在 ``t=0`` 是**起始站姿**
           （见 `pose_at`），取首帧会得到一张"没在动"的图。
           这是实测踩过的**采样陷阱**：以为是"姿态没生效"，其实是取错了帧。

        取不到时返回 ``None``，由调用方退化为"无控制"——
        **缺白模不该让整镜失败**，只是失去空间约束。
        """
        if self.previs_root is None:
            return None
        act = str(getattr(shot, "action", "") or "").strip().lower()
        sub = self.PREVIS_ACTIONS.get(act, "act_stand")
        d = Path(self.previs_root) / sub / self.previs_channel
        if not d.is_dir():
            return None
        frames = sorted(d.glob("*.png"))
        if not frames:
            return None
        # 峰值帧：动作模板在 t=0 是起始站姿，取正中而非首帧
        return frames[len(frames) // 2]

    def _stage_control_image(self, frame: Path) -> str:
        """把控制图**投放**到 ComfyUI 的 `input/` 目录，返回可用的文件名。

        **为什么必须做这一步**：ComfyUI 的 `LoadImage` 走
        `folder_paths.get_annotated_filepath()`，**只认 `input/` 内的相对文件名**：
          · 传绝对路径 -> `custom_validation_failed`（提交被拒）
          · 传一个不在 input/ 里的"相对名" -> 找不到文件

        投放是**幂等**的：按内容哈希命名，同一帧重复投放只覆盖同名文件。
        用哈希而不是原名，是为了避免不同动作序列里同名的 `f00020.png` 互相覆盖
        —— 那会让"换了白模"这件事**看不出来**（图还是老的），
        与缓存串号是同一类无法察觉的失效。
        """
        import hashlib
        import shutil

        if self.comfy_input_dir is None:
            return str(frame)

        raw = frame.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()[:16]
        name = f"previs_{frame.parent.parent.name}_{digest}.png"
        dest = Path(self.comfy_input_dir) / name
        if not dest.is_file():
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(frame, dest)
        return name

    def _apply_white_model(self, ir: dict[str, Any], shot: Any) -> dict[str, Any]:
        """把白模控制接进 IR。**不需要控制时返回原 IR。**

        变换三步：

        ① `model.checkpoint` -> `model.source_zimage`
           （ComfyUI 里 Z-Image 是分离加载：UNET + CLIP + VAE 三个节点）
        ② **把所有指向模型源的 CLIP / VAE 端口改指到辅助加载器**
        ③ 插入 `image.file`（控制图）+ `composition.zimage_controlnet`，
           并把采样的 model 输入改接到控制节点

        **为什么做在 IR 层而不是图里**：这样缓存键（`irHash`）会包含控制图路径 ——
        **换了控制图就是换了 IR，缓存会正确失效**。
        若在图里偷偷加节点，改了白模却命中旧缓存，而那是无法察觉的。

        ⚠️ 第 ② 步不是可选的。`shot_to_ir` 把 prompt 节点的 `clip` 端口**显式**
        指向模型源（`{"ref": "n_ckpt", "port": "CLIP"}`）。换源之后
        `n_ckpt` 是 `UNETLoader`，它的 `output[0]` 是 **MODEL** ——
        ComfyUI 会以 `return_type_mismatch: clip, received_type(MODEL)` 拒绝。
        """
        want_ctrl = self.use_white_model
        want_src = self.use_zimage_source or want_ctrl
        # **新白模优先**（2026-10-19）：`PrevisAgent` 判断布局 + Blender 渲染的首帧。
        # 旧的启发式挑帧（按动作选序列 + 取峰值帧）**降为兜底** ——
        # 它是为「姿态」服务的，而新范围只要位置与机位。
        frame = self._control_frame_for(shot) if want_ctrl else None
        if frame is None:
            want_ctrl = False
        if not want_src:
            return ir

        out = dict(ir)
        nodes = [dict(n) for n in ir.get("nodes", ())]

        # ---- ① 模型源 + ② 辅助加载器 ----
        #
        # 这两步抽到 `runtime/model_source.py` 了 —— 因为
        # **「哪些模型源可用、怎么换」是 Z-Image 通路的公共知识**，
        # 不该埋在 `EpisodeRunner` 的私有方法里；
        # 白模 A/B 实验脚本是它的第二个调用方，而**复制即漂移**。
        from little_crew.runtime.model_source import apply_zimage_source
        src = apply_zimage_source(
            nodes,
            unet_name=self.zimage_unet,
            clip_name=self.zimage_clip,
            vae_name=self.zimage_vae,
            aux_loader_kind=self._aux_loader_kind,
            src_node_id="n_ckpt",
        )
        src_id = src["src_id"]
        node_ids = {n["id"] for n in nodes}

        # ---- ③ 控制（只在需要时）----
        #
        # 这一步也抽到了 `runtime/model_source.py`（同理由：A/B 脚本要用它，
        # 而复制即漂移）。
        from little_crew.runtime.model_source import apply_control
        # **只在真的要用控制图时调用**：
        # 早先这里无条件调用，于是 `want_ctrl=False`（拿不到控制图）时
        # 仍会求值 `_stage_control_image(None)` -> `AttributeError`。
        # 白模失败本应「降级为不出控制图」，不该把整集打崩。
        if want_ctrl:
            apply_control(
                nodes,
                src=src,
                staged_image=self._stage_control_image(frame),
                blur_radius=int(self.previs_blur_radius),
                blur_sigma=float(self.previs_blur_sigma),
                strength=float(self.control_strength),
                channel=str(self.previs_channel),
            )
        out["nodes"] = nodes
        return out

    def _aux_loader_kind(self, dtype: str) -> str:
        """查编译器：模型源里哪个辅助加载器提供 ``dtype``。

        从**规则表**读而不是写死 —— 换模型源实现时不必改这里。
        编译器不可得时返回空串（调用方退回原引用）。
        """
        try:
            compiler = getattr(
                getattr(self.renderer, "session", None), "compiler", None)
            rules = getattr(compiler, "rules", None)
            if rules is None:
                return ""
            src = rules.get(getattr(compiler, "model_source_kind",
                                    "model.checkpoint"))
            if src is None:
                return ""
            for lkind, ldtype in (src.requires_loader or {}).items():
                if str(ldtype).upper() == dtype.upper():
                    return str(lkind)
        except Exception:                                     # noqa: BLE001
            pass
        return ""
