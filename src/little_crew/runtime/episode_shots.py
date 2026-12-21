"""Translate a shot into the render IR with appearance and costume bindings."""
from __future__ import annotations

from pathlib import Path
from typing import Any
from typing import Mapping


class ShotStages:
    def _bridge(self, shot: Any) -> dict[str, Any]:
        """把镜头桥接为 IR。

        **角色外观在这里进入提示词** —— 这是"角色一致"的文字层实现。

        ⚠️ 外观必须**逐字稳定**（同一角色任何镜头都得到同一串字符），
        否则 `irHash` 会随镜头漂移，缓存永不命中，而且看起来像正常行为。
        `Appearance.prompt_fragment()` 保证了这一点。
        """
        from little_crew.agent.ir_bridge import shot_to_ir

        text = self._with_appearance(shot)
        # 记下"我们要求的是什么"（**并入外观之后**的描述）——
        # 那才是真正决定画面内容的文本。写进实例字典而不是改签名：
        # `_bridge` 的签名被测试 monkeypatch 依赖，改它等于改契约。
        try:
            self._prompts_seen[str(getattr(shot, "shot_id", ""))] = str(
                getattr(text, "description", "") or "")
        except Exception:                                # noqa: BLE001
            pass
        # ---- 角色锚点图（2026-11-05 接入）----
        #
        # `shot_to_ir(anchor_sets=...)` 从 alpha.130 就支持，编译器的
        # `identity.ipadapter -> lora -> lora_model_only` 降级链也写好了，
        # **但从来没有任何调用方传过它** —— 于是"角色一致性"一直只在提示词文字层。
        # 这里补上调用方：能找到定妆图就传，找不到就**不传**（不编路径）。
        _anchors = getattr(self, "_anchor_table", None)
        if _anchors is None:
            try:
                from little_crew.runtime import anchors as _anc

                _wd = getattr(self, "_workdir", None) or getattr(self, "workdir", None)
                _anchors = {}
                if _wd:
                    _anchors = _anc.discover(Path(str(_wd)) / "assets")
                if not _anchors:
                    # 退到仓库级资产库（跨集复用）
                    _anchors = _anc.discover(
                        Path(__file__).resolve().parents[3] / "assets")
                self._anchor_table = _anchors
            except Exception:                              # noqa: BLE001
                _anchors = {}
                self._anchor_table = {}
        _sets = {}
        try:
            from little_crew.runtime import anchors as _anc2

            _sets = _anc2.sets_for(getattr(shot, "characters", ()), _anchors)
            if _sets:
                self._anchors_used[str(getattr(shot, "shot_id", ""))] = sorted(_sets)
        except Exception as _e_anc:                        # noqa: BLE001
            _sets = {}
            print(f"  ⚠️ 角色锚点未生效：{type(_e_anc).__name__}: {_e_anc}")
        # ---- 按视角选图（2026-11-16）----
        # 定妆板是多视图（正面特写/正面全身/侧面/背面）；按镜头机位+景别裁最接近的视图，
        # 比"一律拿正脸图"更贴近过肩/侧身/全景镜头。**启发式**，不宣称身份度量。
        _cam = self._camera_for_shot(shot)
        try:
            from little_crew.runtime import anchors as _anc3

            _wd_v = (Path(str(getattr(self, "_workdir", None)
                              or getattr(self, "workdir", "")))
                     / "assets" / "anchors" / "views")
            _views: dict[str, dict] = {}
            for _nm, _ap in list(_sets.items()):
                _sel = _anc3.select_reference(
                    str(_nm), str(_ap),
                    angle=str((_cam or {}).get("angle", "")),
                    shot_size=str(getattr(shot, "shot_size", "")),
                    out_dir=_wd_v)
                if _sel.get("path") and _sel.get("source") != "single":
                    _sets[_nm] = str(_sel["path"])
                    _views[str(_nm)] = dict(_sel)
            if _views:
                self._anchor_views[str(getattr(shot, "shot_id", ""))] = _views
        except Exception as _e_view:                       # noqa: BLE001
            print(f"  ⚠️ 按视角选图失败（不阻断）：{type(_e_view).__name__}: {_e_view}")
        # ---- 造型版本（2026-11-15）：按镜选服装，锚点也换成该版本 ----
        _costume = self._costume_for(shot)
        _costume_id = str(_costume.get("variant") or "")
        _costume_txt = str(_costume.get("appearance") or "")
        if _costume_id:
            for _cid, _ent in (_costume.get("characters") or {}).items():
                if isinstance(_ent, dict) and _ent.get("image"):
                    _sets[str(_cid)] = str(_ent["image"])
            try:
                if getattr(self, "_outfits_used", None) is None:
                    self._outfits_used = {}
                self._outfits_used[str(getattr(shot, "shot_id", ""))] = {
                    "variant": _costume_id,
                    "characters": {str(k): _costume_id
                                   for k in (_costume.get("characters") or {})},
                    "anchors": {str(k): str(v.get("image"))
                                for k, v in (_costume.get("characters") or {}).items()
                                if isinstance(v, dict) and v.get("image")},
                    "appearance": _costume_txt,
                }
            except Exception:                                 # noqa: BLE001
                pass
        _scene_card = self._scene_card_for(shot)
        ir = shot_to_ir(
            text, episode_id=self.episode_id,
            anchor_sets=dict(_sets) if _sets else None,
            checkpoint=self.engine_checkpoint, steps=self.engine_steps,
            cfg=self.engine_cfg, sampler=self.engine_sampler,
            scheduler=self.engine_scheduler,
            resolution=self.engine_resolution,
            style_suffix=self.engine_style,
            prompt_language=self.engine_language,
            camera=_cam or None,
            scene_card=_scene_card or None,
            costume=_costume_id,
            costume_appearance=_costume_txt)
        if _cam:
            try:
                if getattr(self, "_camera_plan", None) is None:
                    self._camera_plan = {}
                self._camera_plan[str(getattr(shot, "shot_id", ""))] = dict(_cam)
            except Exception:                                 # noqa: BLE001
                pass
        if _scene_card:
            try:
                from little_crew.ir.scene_card import scene_fingerprint as _sc_fp

                if getattr(self, "_scene_cards_used", None) is None:
                    self._scene_cards_used = {}
                self._scene_cards_used[str(getattr(shot, "shot_id", ""))] = {
                    "sceneId": str(getattr(shot, "scene_id", "") or ""),
                    "fingerprint": _sc_fp(_scene_card)}
            except Exception:                                 # noqa: BLE001
                pass
        # 空间控制：白模预演 -> ControlNet
        return self._apply_white_model(ir, shot)

    def _outfits(self) -> dict:
        """惰性发现造型资产：工作目录 `assets/` 优先，其次仓库级 `assets/`。"""
        if getattr(self, "outfit_table", None) is not None:
            return dict(self.outfit_table or {})
        from little_crew.runtime import anchors as _anc

        table: dict = {}
        wd = getattr(self, "_workdir", None) or getattr(self, "workdir", None)
        for root in ([Path(str(wd)) / "assets"] if wd else []) + [
                Path(__file__).resolve().parents[3] / "assets"]:
            try:
                found = _anc.discover_outfits(root)
            except Exception:                                 # noqa: BLE001
                found = {}
            for cid, variants in (found or {}).items():
                table.setdefault(cid, {}).update(variants)
        self.outfit_table = table
        return table

    def _costume_for(self, shot: Any) -> dict:
        """解析该镜的造型：`shotId` > `sceneId` > 不换装。

        返回 `{"variant": 版本id, "appearance": 合并外观文本,
        "characters": {角色: {image, appearance, name}}}`；没有则 `{}`。
        """
        m = getattr(self, "costume_map", None)
        if not isinstance(m, Mapping) or not m:
            return {}
        sid = str(getattr(shot, "shot_id", "") or "")
        scene = str(getattr(shot, "scene_id", "") or "")
        variant = str(m.get(sid) or m.get(scene) or "").strip()
        if not variant:
            return {}
        table = self._outfits()
        if not table:
            print(f"  ⚠️ 造型 {variant!r} 未生效：没有 outfits/ 资产")
            return {}
        from little_crew.runtime import anchors as _anc

        chars = _anc.outfits_for(getattr(shot, "characters", ()) or (),
                                 table, variant)
        if not chars:
            print(f"  ⚠️ 造型 {variant!r} 未生效：出场角色没有该版本")
            return {}
        parts = []
        for cid, ent in chars.items():
            app = str(ent.get("appearance") or "").strip()
            if app:
                parts.append(f"{cid}：{app}")
        return {"variant": variant, "appearance": "；".join(parts),
                "characters": chars}

    def _scene_card_for(self, shot: Any) -> dict:
        """解析该镜的场景卡：显式 `scene_cards` 优先，其次美术指导的 `art.bible.scenes`。

        匹配规则：先按 `sceneId` 精确匹配；再按**尾部数字**模糊匹配
        （剧本场次号与镜头 sceneId 常常写法不同：`S01` vs `S01-1` / `SC-E100-001`）。
        没有卡片就返回 `{}` —— 不凭空生成场景描述。
        """
        import re as _re

        from little_crew.ir.scene_card import canonical_scene_card

        buckets: list[dict] = []
        sc = getattr(self, "scene_cards", None)
        if isinstance(sc, dict) and sc:
            buckets.append({str(k): v for k, v in sc.items()
                            if isinstance(v, dict)})
        # 2026-11-15：场景设计师的产物优先于美术 bible 的旁证
        for attr in ("_scene_library", "_art_bible"):
            lib = getattr(self, attr, None)
            if isinstance(lib, dict):
                scenes = lib.get("scenes")
                if isinstance(scenes, list):
                    buckets.append({str(x.get("sceneId") or ""): x
                                    for x in scenes if isinstance(x, dict)})
        sid = str(getattr(shot, "scene_id", "") or "")
        if not sid or not buckets:
            return {}
        def _tail(v: str) -> str:
            # ⚠️ 必须**按整数归一**：`SC-E100-002` 的 "002" 与 `S02` 的 "02"
            # 是同一个场次号，直接比字符串会漏匹配（2026-11-15 测试抓到）。
            nums = _re.findall(r"\d+", str(v))
            if not nums:
                return ""
            try:
                return str(int(nums[-1]))
            except ValueError:
                return nums[-1]

        tail = _tail(sid)
        for bucket in buckets:
            if sid in bucket:
                try:
                    return canonical_scene_card(bucket[sid])
                except ValueError as exc:
                    print(f"  ⚠️ 场景卡无效（{sid}）：{exc}")
                    return {}
            if tail:
                for key, card in bucket.items():
                    if _tail(key) == tail:
                        try:
                            return canonical_scene_card(card)
                        except ValueError as exc:
                            print(f"  ⚠️ 场景卡无效（{key}）：{exc}")
                            return {}
        return {}

    def _camera_for_shot(self, shot: Any) -> dict[str, str]:
        """解析该镜的相机参数：默认值 <- 按镜头/场次覆盖。

        返回**已归一化**的字典（`{focal: "85mm", ...}`）；没有则返回 `{}`。
        坏值会让 `canonical_camera` 抛 ValueError —— 在 `_bridge` 处暴露成明确
        错误，而不是"我明明设了 85mm，其实没生效"。
        """
        from little_crew.ir.camera_lexicon import canonical_camera

        base: dict = {}
        d = getattr(self, "camera_default", None)
        if isinstance(d, dict) and d:
            base.update(d)
        m = getattr(self, "camera_map", None)
        if isinstance(m, dict) and m:
            sid = str(getattr(shot, "shot_id", ""))
            scene = str(getattr(shot, "scene_id", ""))
            for k in (sid, scene):
                ov = m.get(k)
                if isinstance(ov, dict) and ov:
                    base.update(ov)
        try:
            return canonical_camera(base)
        except ValueError as exc:
            print(f"  ⚠️ 相机参数无效（{getattr(shot, 'shot_id', '?')}）：{exc}")
            return {}

    def _with_appearance(self, shot: Any) -> Any:
        """把出场角色的外观片段并进镜头描述。

        产出的是一个**新的 Shot**（`Shot` 是 dataclass，用 `replace` 复制）——
        不改调用方传进来的对象，因为那一份可能还要用于别处。

        ⚠️ **每段外观都必须带上角色名。**
        同框两个角色时，若只写「（外观A；外观B）」，模型**分不清哪段是谁的** ——
        实测产出的正是"乌黑高马尾…；乌黑高马尾…"这种无法归属的描述。
        加上名字后变成「少女：…；旅人：…」，归属才明确。

        这与 `ir_bridge` 里给角色标记 ``@名字`` 是同一个道理：
        **提示词里的每一段都必须能追溯到它说的是谁。**
        """
        if not self.characters or not self.characters.sheets:
            return shot

        try:
            names = tuple(getattr(shot, "characters", ()) or ())
            frags: list[str] = []
            for nm in names:
                sheet = self.characters.by_name(nm)
                if sheet is None:
                    continue
                f = sheet.prompt_fragment
                if not f:
                    continue
                tagged = f"{nm}：{f}"
                if tagged not in frags:
                    frags.append(tagged)
            if not frags:
                return shot

            import dataclasses
            import re

            # ⚠️ **去掉 `@名字` 标记**（2026-10-17 从证据链里发现的）。
            #
            # `@名字` 是**剧本解析约定**（`_characters_of()` 靠它认角色），
            # 不是画面内容。留着它会原样进提示词：
            #
            #     实测：`@少女 独自走在山坡上采花…（少女：…）`
            #
            # 模型看到的是一个无意义的 `@` 符号 —— 轻则被忽略，
            # 重则被当成"另一个人"的标记。**解析标记不该漏进产物。**
            desc = re.sub(r"@([^\s@（）,，。；;]+)", r"\1",
                          str(shot.description or ""))
            merged = f"{desc}（{'；'.join(frags)}）"
            return dataclasses.replace(shot, description=merged)
        except Exception:                                     # noqa: BLE001
            # 外观合并失败**不该毁掉整集** —— 退化成没有外观的提示词，
            # 结果只是"角色可能不一致"，而不是"出不了片"。
            return shot

    # ---- 角色定妆 ------------------------------------------------------

    def _design_characters(self, script: str) -> Any:
        """跑角色设计师，产出定妆表。**失败不阻断整集。**"""
        from little_crew.agent.roles import role_implementation

        try:
            rules = role_implementation("character_designer", "rules")(
                overrides=self.character_overrides or {})
            return rules.design(script, episode_id=self.episode_id)
        except Exception:                                     # noqa: BLE001
            return None
