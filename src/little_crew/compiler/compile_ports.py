"""Node ordering, port resolution, graph references and type compatibility."""
from __future__ import annotations

import hashlib
from typing import Any
from typing import Mapping
from little_crew.capability.capability import NodeSpec
from little_crew.capability.capability import Severity
from little_crew.capability.comfy_interfaces import IMAGELIKE_INPUT_DTYPES
from little_crew.compiler.compile_rules import (
    CompileError,
    CompileErrorCode,
    CompileRule,
    DegradationNotice,
    NoticeKind,
    _KNOWN_PORT_TYPES,
    _as_edge_ref,
)


class PortResolution:
    def _build_constraint_registry(
        self, ir: Mapping[str, Any],
    ) -> dict[str, Mapping[str, Any]]:
        """收集全部约束声明（图级 + 节点级），并校验引用完整性。

        为什么需要独立注册表：约束可以声明在 ``graph.constraints``，
        也可以由节点通过 ``semantic.constraintRefs`` 引用。降级时需要按约束
        （而非按节点）汇总阈值放宽量，否则图级约束会被漏掉 ——
        表现为"门禁仍用原阈值，降级后必然失败"，降级链形同虚设。

        同时校验悬空引用：``constraintRefs`` 指向不存在的约束是典型的
        IR 书写错误（多为拼写错误），必须在编译期报出而非静默忽略。
        """
        registry: dict[str, Mapping[str, Any]] = {}
        for c in ir.get("constraints", ()) or ():
            registry[c["ref"]] = c

        for node in ir.get("nodes", ()):
            for cref in (node.get("semantic") or {}).get("constraintRefs", ()) or ():
                if cref in registry:
                    continue
                # 节点引用但图级未声明 -> 悬空引用
                raise CompileError(
                    CompileErrorCode.DANGLING_REF,
                    f"节点 {node['id']!r} 引用了未声明的约束 {cref!r}；"
                    f"请在 graph.constraints 中声明该约束，或修正拼写",
                    ir_node_id=node["id"],
                    detail={
                        "declaredConstraints": sorted(registry),
                        "referenced": cref,
                    },
                )
        return registry

    def _adjust_thresholds(
        self,
        eff_rule: CompileRule,
        degraded_kind: str,
        node: Mapping[str, Any],
        notices: list[DegradationNotice],
        adjustments: dict[str, float],
        constraint_registry: Mapping[str, Mapping[str, Any]],
    ) -> None:
        """按约束注册表汇总阈值放宽量，并为每条受影响约束产生通知。"""
        # 该节点自身声明的约束 + 图级约束中断言与此能力相关的约束
        node_refs = list((node.get("semantic") or {}).get("constraintRefs", ()) or ())

        affected: list[str] = list(node_refs)
        # 图级约束：若断言算子与该降级能力相关（如身份→identity_similarity），一并放宽
        relax_ops = set(eff_rule.constraint_threshold_relax)
        for cref, cons in constraint_registry.items():
            if cref in affected:
                continue
            op = (cons.get("assertion") or {}).get("op")
            if op in relax_ops:
                affected.append(cref)

        for cref in affected:
            cons = constraint_registry.get(cref)
            if cons is None:
                continue

            # 同一约束可能被多个节点触发（例如镜头里两个节点都声明了 cr_costume_007），
            # 但**阈值只需放宽一次**。若累加多次，约束会被过度放宽而失去把关作用 ——
            # 这是比"重复通知"严重得多的功能性缺陷。
            already = cref in adjustments
            if not already:
                for _op, delta in eff_rule.constraint_threshold_relax.items():
                    prev = adjustments.get(cref)
                    adjustments[cref] = round((prev if prev is not None else 0.0) + delta, 6)
            else:
                continue

            assertion = cons.get("assertion") or {}
            old_thr = assertion.get("threshold")
            new_thr = (
                round(float(old_thr) - adjustments[cref], 6)
                if isinstance(old_thr, (int, float)) else None
            )
            notices.append(DegradationNotice(
                kind=NoticeKind.THRESHOLD_ADJUSTED, ir_node_id=node["id"],
                severity=Severity.WARNING.value,
                frm=f"{degraded_kind} 完整能力",
                to=f"阈值 {old_thr} -> {new_thr}" if new_thr is not None
                    else f"放宽 +{adjustments[cref]}",
                reason="身份锁定能力下降后原阈值已不可达；不放宽则门禁必然失败",
                affected_constraints=(cref,),
                threshold_adjusted={
                    "constraintRef": cref,
                    "from": old_thr,
                    "to": new_thr,
                    "delta": adjustments[cref],
                },
                impact="该约束的实际严格度下降，审片报告会单列标记",
                ui_hint="恢复完整节点后阈值将自动回到原值",
                reversible=True,
            ))

    # ---- 拓扑排序 ------------------------------------------------------

    def _topo_order(self, ir: Mapping[str, Any]) -> list[str]:
        """按数据边做拓扑排序。检测环与悬空引用。

        确定性：同层节点按 id 字典序，保证编译结果可复现。
        """
        nodes = {n["id"]: n for n in ir["nodes"]}
        deps: dict[str, set[str]] = {nid: set() for nid in nodes}
        for e in ir.get("edges", ()):
            if e.get("type") != "data":
                continue
            src, dst = e["from"]["node"], e["to"]["node"]
            if src not in nodes:
                raise CompileError(CompileErrorCode.DANGLING_REF,
                                   f"数据边 {e['id']!r} 的源节点 {src!r} 不存在",
                                   ir_node_id=dst)
            if dst not in nodes:
                raise CompileError(CompileErrorCode.DANGLING_REF,
                                   f"数据边 {e['id']!r} 的目标节点 {dst!r} 不存在",
                                   ir_node_id=src)
            deps[dst].add(src)

        # 同时把 inputs 里的端口引用视为依赖（有些引用未显式建边）
        for nid, node in nodes.items():
            for val in (node.get("inputs") or {}).values():
                if isinstance(val, Mapping) and "ref" in val:
                    ref = val["ref"]
                    if ref not in nodes:
                        raise CompileError(
                            CompileErrorCode.DANGLING_REF,
                            f"节点 {nid!r} 的输入引用了不存在的节点 {ref!r}",
                            ir_node_id=nid,
                        )
                    deps[nid].add(ref)

        ready = sorted(nid for nid, d in deps.items() if not d)
        order: list[str] = []
        remaining = {nid: set(d) for nid, d in deps.items()}
        while ready:
            nid = ready.pop(0)
            order.append(nid)
            for other in sorted(remaining):
                if nid in remaining[other]:
                    remaining[other].discard(nid)
                    if not remaining[other] and other not in order and other not in ready:
                        ready.append(other)
            ready.sort()
        if len(order) != len(nodes):
            cyclic = sorted(set(nodes) - set(order))
            raise CompileError(CompileErrorCode.CYCLE,
                               f"IR 含环，无法编译：{cyclic}",
                               detail={"cycleNodes": cyclic})
        return order

    # ---- 实现选型与降级 -------------------------------------------------

    def _select_class_type(
        self, rule: CompileRule, nid: str, notices: list[DegradationNotice],
    ) -> tuple[str | None, str | None, CompileRule | None, CompileRule]:
        """按优先级选择可用 class_type；全不可用时走降级链。

        返回 ``(选中的 class_type, 被降级前的 kind 或 None, 目标规则, 源规则)``。

        **为什么需要同时返回两个规则**（这是本方法最容易做错的地方）：
          - 端口映射（port_map）与参数映射（param_map）必须用**目标规则** ——
            否则会把源规则的端口名（IPAdapter 的 image/weight）写进目标节点（LoRA），
            造成假漂移与执行期报错。
          - 降级补偿（adjust_on_degrade）与阈值放宽量（constraint_threshold_relax）
            必须用**源规则** —— 因为"能力变弱了、需要怎么补偿"这件事的定义在源能力上，
            目标规则对此一无所知（它的这两张表是空的）。
        """
        chosen = self.matrix.first_available(rule.class_types)
        if chosen is not None:
            return chosen, None, rule, rule

        # 沿降级链
        target_kind = rule.degrade_to
        seen: set[str] = set()
        while target_kind and target_kind not in seen:
            seen.add(target_kind)
            target_rule = self.rules.get(target_kind)
            if target_rule is None:
                break
            alt = self.matrix.first_available(target_rule.class_types)
            if alt is not None:
                notices.append(DegradationNotice(
                    kind=NoticeKind.DEGRADED, ir_node_id=nid,
                    severity=Severity.WARNING.value,
                    frm=f"{rule.kind} @ {rule.class_types[0]}",
                    to=f"{target_kind} @ {alt}",
                    reason=f"目标环境缺少节点 {list(rule.class_types)}",
                    impact="身份锁定能力下降；相关一致性约束阈值已自动放宽",
                    ui_hint=rule.install_hint,
                    reversible=True,
                ))
                return alt, rule.kind, target_rule, rule
            target_kind = target_rule.degrade_to
        return None, None, None, rule

    # ---- 输入解析 ------------------------------------------------------

    def _resolve_inputs(
        self,
        node: Mapping[str, Any],
        rule: CompileRule,
        chosen: str,
        graph: dict[str, Any],
        nodes: Mapping[str, Any],
        ir: Mapping[str, Any],
        nid: str,
        notices: list[DegradationNotice],
        load_image_injections: dict[str, str],
        skip_set: set[str] | None = None,
        remap: Mapping[str, tuple[str, str]] | None = None,
        chosen_by_node: Mapping[str, str] | None = None,
        model_outputs: Mapping[str, tuple[str, int]] | None = None,
    ) -> dict[str, Any]:
        """解析一个节点的输入。

        **两种"上游不可用"的情形必须区别对待**：

        | 情形 | 正确处理 |
        |---|---|
        | 上游是**可选**能力且不可用，而当前端口**可选** | 留空即可（继续） |
        | 上游是**可选**能力且不可用，而当前端口**必需** | **沿依赖图重接到最近的存活祖先** |

        早期版本对两者一视同仁地 ``continue`` —— 结果图里出现
        "必需端口缺输入"的节点，**本地校验看不出来**，只有真实 ComfyUI
        会以 ``required_input_missing`` 拒绝。这是端到端验证抓出的真实缺陷。

        Args:
            skip_set: 已被跳过的 IR 节点 id 集合。
            remap: ``被跳过节点 -> (最近存活祖先, 该祖先的输出端口)``。
            chosen_by_node: ``IR 节点 id -> 选中的 class_type``（用于**类型校验**：
                重接后的祖先输出类型必须与端口要求一致，否则宁可留空也不能接错）。
            model_outputs: ``端口类型 -> outputIndex``，来自自动注入的模型源。
                用于**按类型自动补齐必需端口**（见 `_autowire_required`）。
        """
        inputs: dict[str, Any] = {}
        spec = self.matrix.spec(chosen)
        skip_set = skip_set or set()
        remap = remap or {}
        chosen_by_node = chosen_by_node or {}
        model_outputs = model_outputs or {}

        for ir_port, cname in rule.port_map.items():
            src = (node.get("inputs") or {}).get(ir_port)
            if src is None and ir_port in ("model", "clip") and rule.requires_model_source:
                # 未显式连接 model/clip -> 指向**实际注入的**模型源。
                #
                # ⚠️ 这里原来写死 `[MODEL_SOURCE_ID, 0/1]`（2026-10-23 审计 H-15）：
                #   · 分离式模型源（Z-Image）注入的是 `n_src_model_source_zimage`
                #     + `n_zimage_clip` / `n_zimage_vae`，**没有** `n_ckpt` ——
                #     写死就是悬空引用；
                #   · `clip` 取输出索引 1 —— 而 `UNETLoader` 只有 1 个输出（`[0]`），
                #     `[1]` 越界。
                # 正确做法：问**注入时记下的端口 → (节点, 索引)** 映射
                # （`model_outputs` 就是干这个的），取不到再按配置推导。
                want = "MODEL" if ir_port == "model" else "CLIP"
                if spec is not None and not spec.has_port(cname):
                    continue
                got = (model_outputs or {}).get(want)
                if got is not None:
                    inputs[cname] = [got[0], got[1]]
                    continue
                sid = self._model_source_default_id()
                inputs[cname] = [sid,
                                 self._output_index_for(sid, want, nodes, graph)]
                continue
            if src is None:
                continue

            if isinstance(src, Mapping) and "ref" in src:
                src_node_id = src["ref"]
                src_ir = nodes.get(src_node_id)
                if src_ir is None:
                    raise CompileError(
                        CompileErrorCode.DANGLING_REF,
                        f"输入 {ir_port!r} 引用了不存在的节点 {src_node_id!r}",
                        ir_node_id=nid,
                    )

                if src_node_id in skip_set and src_node_id not in graph:
                    # 上游被跳过 -> 重接。这一步是必需的，不是优化。
                    resolved = self._resolve_remap(src_node_id, nodes, remap)
                    if resolved is None:
                        continue
                    tgt, tgt_port = resolved
                    if tgt not in nodes and tgt not in graph:
                        # ⚠️ **兜底目标既不在 IR 也不在图里**。
                        #
                        # `_remap_table` 的兜底已改成按编译器配置推导
                        # （审计 H-6），但仍要防"推导出来的那个 id 也没注入"
                        # —— 例如配置与 IR 不一致时。绝不能再走 `nodes[tgt]`
                        # 直接下标（那会抛裸 KeyError，审计 H-6 的崩溃点）。
                        # 这里如实留空 + 发通知，由 3.5) 终检报 INCOMPLETE_GRAPH。
                        notices.append(DegradationNotice(
                            kind=NoticeKind.SKIPPED_OPTIONAL, ir_node_id=nid,
                            severity=Severity.WARNING.value,
                            frm=f"{src_node_id}.{src['port']}",
                            to=f"{tgt}.{tgt_port}（该节点既不在 IR 也不在图中，未接线）",
                            reason=(f"上游 {src_node_id!r} 已被跳过，兜底重接目标 "
                                    f"{tgt!r} 不存在"),
                            impact=f"必需端口 {cname} 将缺输入，提交时会被 ComfyUI 拒绝",
                            ui_hint=("补齐缺失的权重文件，或在 IR 里显式声明模型源节点；"
                                     "分离式模型源（Z-Image）通路不要依赖固定 id 兜底"),
                        ))
                        continue
                    if not self._output_matches(
                        nodes.get(tgt), tgt_port, chosen, cname, spec,
                        chosen_by_node,
                    ):
                        notices.append(DegradationNotice(
                            kind=NoticeKind.SKIPPED_OPTIONAL, ir_node_id=nid,
                            severity=Severity.WARNING.value,
                            frm=f"{src_node_id}.{src['port']}",
                            to=f"{tgt}.{tgt_port}（类型不符，未接线）",
                            reason=(f"上游被跳过，最近的存活祖先 {tgt} 输出 "
                                    f"{tgt_port!r} 与端口 {chosen}.{cname} 的类型要求不符"),
                            impact=f"{cname} 将缺输入，提交时会被 ComfyUI 拒绝",
                            ui_hint="请补齐缺失的权重文件，或在 IR 中改用其他能力路径",
                        ))
                        continue
                    inputs[cname] = [tgt, self._output_index_for(
                        tgt, tgt_port, nodes, graph)]
                    continue

                if src_node_id not in graph:
                    # 上游被跳过但无存活祖先可重接 —— 如实报告，不静默留空
                    notices.append(DegradationNotice(
                        kind=NoticeKind.SKIPPED_OPTIONAL, ir_node_id=nid,
                        severity=Severity.WARNING.value,
                        frm=f"{src_node_id}.{src['port']}", to="(无存活祖先)",
                        reason=f"输入 {ir_port!r} 依赖的节点 {src_node_id!r} 已被跳过，"
                               f"且沿依赖图找不到可替代的存活祖先",
                        impact=f"必需端口 {cname} 将缺输入，提交时可能被 ComfyUI 拒绝",
                        ui_hint="检查 IR 的依赖链是否完整",
                    ))
                    continue

                out_idx = self._output_index(src_ir, src["port"])
                inputs[cname] = [src_node_id, out_idx]
            elif isinstance(src, Mapping) and "binding" in src:
                value = self._resolve_binding(src["binding"], ir, nid, ir_port, cname)
                inputs[cname] = self._coerce_for_port(
                    value, ir_port, cname, chosen, spec, graph, nid,
                    notices, load_image_injections,
                )
            else:
                inputs[cname] = self._coerce_for_port(
                    src, ir_port, cname, chosen, spec, graph, nid,
                    notices, load_image_injections,
                )

        # **按类型自动补齐**仍然空着的必需端口。
        #
        # 两类来源，按优先级：
        #   ① 模型加载器（MODEL / CLIP / VAE）—— 数据来源是确定的
        #   ② **已编译图中任何提供该类型的节点** —— 取最近编译的一个
        #
        # 场景②的必要性：ComfyUI 升级可能**改名**端口（如 `KSampler.latent_image`
        # → `latent`），此时 IR 声明的连线会被"端口不存在则剔除"的逻辑丢掉，
        # 于是必需端口留空。图里明明有 LATENT 的提供者（就是采样器的上游），
        # 不接上就是白白产出一张不完整的图。
        #
        # 不补的后果：图里出现必需端口缺输入的节点，**本地校验看不出来**，
        # 提交时被 ComfyUI 以 `required_input_missing` 拒绝（缺陷 1 的原貌）。
        if spec is not None:
            self._autowire_required(
                node, chosen, spec, inputs, graph, nid, notices,
                model_outputs, chosen_by_node,
            )

        return inputs

    def _autowire_required(
        self,
        node: Mapping[str, Any],
        chosen: str,
        spec: NodeSpec,
        inputs: dict[str, Any],
        graph: dict[str, Any],
        nid: str,
        notices: list[DegradationNotice],
        model_outputs: Mapping[str, tuple[str, int]],
        chosen_by_node: Mapping[str, str],
    ) -> None:
        """把仍空着的**必需**端口按类型接上提供者。

        优先级：模型加载器 / 已注入的前置加载器 > 图中最近的一个同类型提供者。
        都找不到则留空 —— 由编译末尾的**产出完整性终检**兜底报错。
        """
        consumers: dict[str, set[str]] = {}
        for gid, gnode in graph.items():
            for val in (gnode.get("inputs") or {}).values():
                ref = _as_edge_ref(val)
                if ref is not None:
                    consumers.setdefault(ref[0], set()).add(gid)
        exclude: set[str] = {nid}
        stack = [nid]
        while stack:
            cur = stack.pop()
            for dep_gid in consumers.get(cur, ()):
                if dep_gid not in exclude:
                    exclude.add(dep_gid)
                    stack.append(dep_gid)

        for pname, pspec in spec.inputs_required.items():
            if pname in inputs or not pspec.is_link:
                continue
            dtype = pspec.dtype

            # ① 已知来源（模型加载器 **或** 自动注入的前置加载器）
            #
            # ⚠️ 这里曾经写死 `msid = self._model_source_id_for(graph)`，
            #   即"提供者一定是模型源节点"。**那是错的**：
            #   `composition.model_patch` 注入的 `ModelPatchLoader` 输出 MODEL_PATCH，
            #   而模型源（CheckpointLoaderSimple）根本不产出该类型。
            #   写死的后果是 `model_patch` 被接到模型源的 output[0]（MODEL）——
            #   图**看起来完整**、编译**不报错**，但语义完全错位。
            #
            #   所以来源必须随类型一起记录，而不是靠"类型 -> 假设的节点"推。
            src = model_outputs.get(dtype)
            if graph and src is not None and src[0] not in exclude:
                msid, idx = src
                inputs[pname] = [msid, idx]
                notices.append(DegradationNotice(
                    kind=NoticeKind.AUTO_INJECTED, ir_node_id=nid,
                    severity=Severity.INFO.value,
                    frm=f"{chosen}.{pname} 未声明",
                    to=f"{msid}[{idx}] ({dtype})",
                    reason=(f"必需端口 {pname} 在 IR 中未声明，已按端口类型 "
                            f"{dtype} 接到其提供者节点"),
                    impact="该输入的值来自加载器节点，与 IR 意图一致",
                    ui_hint=f"如需精确控制 {pname}，请在 IR 的 inputs 中显式声明",
                ))
                continue

            # ② 图中最近的一个同类型提供者
            provider = self._find_provider(graph, dtype, exclude=exclude)
            if provider is None:
                continue
            pid, pidx = provider
            inputs[pname] = [pid, pidx]
            notices.append(DegradationNotice(
                kind=NoticeKind.AUTO_INJECTED, ir_node_id=nid,
                severity=Severity.WARNING.value,
                frm=f"{chosen}.{pname} 缺输入",
                to=f"{pid}[{pidx}] ({dtype})",
                reason=(f"必需端口 {pname} 未获得输入（常见成因：目标环境的端口被改名，"
                        f"IR 声明的连线因此失效）。已按类型 {dtype} 接到图中最近的提供者"),
                impact=("图结构恢复完整；但该连线是**按类型推断**的，"
                        "若语义不符请检查 IR 的端口声明"),
                ui_hint=f"核对 IR 中 {pname!r} 的连线是否仍指向正确的上游节点",
                reversible=True,
            ))

    def _find_provider(
        self,
        graph: Mapping[str, Any],
        dtype: str,
        *,
        exclude: set[str] | frozenset[str] = frozenset(),
    ) -> tuple[str, int] | None:
        """在已编译图中找**最近一个**输出该类型的节点。

        "最近"按图的插入顺序取最后一个 —— 编译按拓扑序进行，
        故最后插入的节点在数据流上离当前节点最近。
        """
        best: tuple[str, int] | None = None
        for gid, gnode in graph.items():
            if gid in exclude:
                continue
            gspec = self.matrix.spec(str(gnode.get("class_type", "")))
            if gspec is None:
                continue
            outs = tuple(str(d) for d in gspec.outputs)
            if dtype in outs:
                best = (gid, outs.index(dtype))
        return best


    def _declared_file_for(
        self,
        node: Mapping[str, Any],
        ir: Mapping[str, Any],
        port: str,
    ) -> str | None:
        """取出某 IR 节点在指定 ComfyUI 端口上**声明的文件名**（无则 None）。

        目前只有两类文件端口：
          ``lora_name`` <- 来自 ``bindings[CHAR-xxx].loraFile``
          ``ckpt_name`` <- 来自节点 ``params.ckpt_name``（或规则表默认值）

        存在的理由：判断"某漂移是否属于这个节点"时必须比对**文件名**，
        只比端口名会把同一端口上的不同文件混为一谈。
        """
        if port == "lora_name":
            cref = (node.get("semantic") or {}).get("characterRef")
            b = (ir.get("bindings") or {}).get(cref or "")
            if isinstance(b, Mapping) and b.get("loraFile"):
                return str(b["loraFile"])
            return None
        if port == "ckpt_name":
            v = (node.get("params") or {}).get("ckpt_name")
            return str(v) if v else None
        return None

    # ---- 被跳过节点的下游重接 -------------------------------------------

    def _remap_table(
        self,
        skip_set: set[str],
        deps: Mapping[str, set[str]],
        nodes: Mapping[str, Any],
    ) -> dict[str, tuple[str, str]]:
        """为每个被跳过的节点求"最近存活祖先 + 输出端口"。

        为什么需要它：一个可选节点被跳过后，**下游引用它的必需端口不能留空** ——
        否则图里会出现"结构不完整但本地校验看不出"的节点（端到端验证抓出的缺陷）。

        重接语义：把"经过被跳过节点的数据流"接回该数据的**来源**。
        例：``n_ckpt -> n_lora(缺文件) -> n_ks``
            跳掉 n_lora 后，n_ks.model 应重接到 n_ckpt.MODEL。

        沿**输入依赖**方向（即数据来源方向）BFS，取第一个非跳过节点。

        ⚠️ **兜底 id 必须按当前编译器配置推导**（2026-10-23 审计 H-6）。
        原来写死 ``MODEL_SOURCE_ID``（`n_ckpt`）—— 而分离式模型源
        （Z-Image）注入的是 `n_src_model_source_zimage`，`n_ckpt` 根本不存在，
        于是重接指向一个不存在的节点（表现为裸 `KeyError`，或提交时被拒）。
        """
        out: dict[str, tuple[str, str]] = {}
        fallback = self._model_source_default_id()
        for sid in skip_set:
            src_node = nodes.get(sid) or {}
            srule = self.rules.get(str(src_node.get("kind") or ""))
            primary_port = (
                str(srule.output_ports[0])
                if srule is not None and srule.output_ports
                else "MODEL"
            )
            seen: set[str] = {sid}
            inputs_map = src_node.get("inputs") or {}
            frontier: list[tuple[str, str]] = []
            secondary: list[tuple[str, str]] = []
            for in_name, v in inputs_map.items():
                if not isinstance(v, Mapping) or "ref" not in v:
                    continue
                pair = (str(v["ref"]), str(v.get("port") or primary_port))
                if (str(v.get("port") or "").upper() == primary_port.upper()
                        or str(in_name).upper() == primary_port.upper()):
                    frontier.append(pair)
                else:
                    secondary.append(pair)
            frontier.extend(secondary)
            # 广度优先：先近后远
            anchor: tuple[str, str] | None = None
            while frontier and anchor is None:
                nxt: list[tuple[str, str]] = []
                for cand, cand_port in frontier:
                    if cand in seen:
                        continue
                    seen.add(cand)
                    if cand not in skip_set and cand in nodes:
                        anchor = (cand, cand_port)
                        break
                    cnode = nodes.get(cand) or {}
                    c_inputs = cnode.get("inputs") or {}
                    c_pri: list[tuple[str, str]] = []
                    c_sec: list[tuple[str, str]] = []
                    for cv in c_inputs.values():
                        if isinstance(cv, Mapping) and "ref" in cv:
                            cpair = (str(cv["ref"]), str(cv.get("port") or cand_port))
                            if str(cv.get("port") or "").upper() == primary_port.upper():
                                c_pri.append(cpair)
                            else:
                                c_sec.append(cpair)
                    if c_pri or c_sec:
                        nxt.extend(c_pri)
                        nxt.extend(c_sec)
                    else:
                        for d_id in deps.get(cand, ()):
                            nxt.append((d_id, cand_port))
                frontier = nxt

            # 兜底：图上找不到就从自动注入的模型源取（模型/条件类端口的主要来源）
            out[sid] = anchor or (fallback, primary_port)
        return out

    def _model_source_default_id(self) -> str:
        """本编译器配置下**自动注入的模型源节点 id**。

        与 `_inject_model_source` 里 `src_id` 的推导必须一致 —— 否则
        「重接指向哪里」和「实际注入到哪个 id」会各说各话。
        """
        kind = str(getattr(self, "model_source_kind", "model.checkpoint"))
        if kind == "model.checkpoint":
            return self.MODEL_SOURCE_ID
        return f"n_src_{kind.replace('.', '_')}"

    def _check_graph_refs(self, graph: Mapping[str, Any]) -> None:
        """**产出图引用自检**：每条连线的目标必须在图里、输出索引不得越界。

        这是 3.5) 完整性终检缺的那一半（审计 M-18）：

        | 检查 | 缺了会怎样 |
        |---|---|
        | 目标节点在图里 | 悬空引用 -> ComfyUI 报 `required_input_missing`（或裸 KeyError） |
        | 输出索引 < 该节点输出数 | 越界 -> ComfyUI 500，而归因要重跑一遍 |

        单独成方法是为了**能被直接测**：正常路径上，上游的守卫
        （`_output_index_for` / 重接兜底 / 模型源推导）已经把这两类缺陷挡住了，
        所以这里更像是"最后一道闸"—— 而闸门必须**证明自己会落下**。
        """
        dangling: list[str] = []
        bad_index: list[str] = []
        for gid, gnode in graph.items():
            for pname, val in (gnode.get("inputs") or {}).items():
                ref = _as_edge_ref(val)
                if ref is None:
                    if (isinstance(val, (list, tuple)) and len(val) == 2
                            and isinstance(val[0], str) and val[0] in graph
                            and (isinstance(val[1], bool)
                                 or not isinstance(val[1], int)
                                 or val[1] < 0)):
                        bad_index.append(
                            f"{gid}.{pname} -> {val[0]}[{val[1]!r}]（非法输出索引）")
                    continue
                tgt, idx = ref
                tnode = graph.get(tgt)
                if tnode is None:
                    dangling.append(f"{gid}.{pname} -> {tgt!r}")
                    continue
                tspec = self.matrix.spec(str(tnode.get("class_type") or ""))
                if tspec is None:
                    continue          # 环境里没有这个节点的契约，无从判断
                n_out = len(tspec.outputs or ())
                if n_out and not (0 <= idx < n_out):
                    bad_index.append(
                        f"{gid}.{pname} -> {tgt}[{idx}]"
                        f"（{tnode.get('class_type')} 只有 {n_out} 个输出）")

        if not (dangling or bad_index):
            return
        raise CompileError(
            CompileErrorCode.DANGLING_REF if dangling
            else CompileErrorCode.PORT_MISMATCH,
            (f"产出的图有 {len(dangling)} 条悬空引用、"
             f"{len(bad_index)} 条越界输出索引 —— "
             + "; ".join((dangling + bad_index)[:8])
             + ("…" if len(dangling) + len(bad_index) > 8 else "")),
            detail={
                "dangling": dangling,
                "badIndex": bad_index,
                "reason": ("这两类缺陷本地看不出来，提交时才会被 ComfyUI 拒绝，"
                           "而归因只能靠重跑。编译器必须自证产出的图是完整的。"),
                "remedy": ("悬空：检查重接兜底的模型源 id 是否与实际注入的一致；"
                           "越界：检查 IR 声明的输出端口是否在该节点的真实输出里"),
            },
        )

    def _output_index_for(
        self,
        tgt: str,
        tgt_port: str,
        nodes: Mapping[str, Any],
        graph: Mapping[str, Any],
    ) -> int:
        """取重接目标的输出索引；**IR 里没有它时按图推断**。

        为什么需要兜底：自动注入的节点（模型源、加载器）只在 `graph` 里、
        不在 `nodes`（IR）里 —— 对它们无法用 `_output_index`（它读 IR 的
        `outputs` / 编译规则的 `output_ports`）。
        推断方式：在该 class_type 的**真实输出类型表**里按端口类型找下标，
        找不到就用 0。3.6) 的引用自检会再核一遍越界。
        """
        ir_node = nodes.get(tgt)
        if ir_node is not None:
            return self._output_index(ir_node, tgt_port)
        gnode = graph.get(tgt) or {}
        gspec = self.matrix.spec(str(gnode.get("class_type") or ""))
        if gspec is not None:
            want = str(tgt_port or "").upper()
            for i, dt in enumerate(gspec.outputs or ()):
                if str(dt).upper() == want:
                    return i
        return 0

    @staticmethod
    def _resolve_remap(
        node_id: str,
        nodes: Mapping[str, Any],
        remap: Mapping[str, tuple[str, str]],
    ) -> tuple[str, str] | None:
        """取重接目标；目标自身也被跳过时继续沿链上溯（带环保护）。"""
        seen: set[str] = set()
        cur = node_id
        while cur not in seen:
            seen.add(cur)
            entry = remap.get(cur)
            if entry is None:
                return None
            tgt, port = entry
            if tgt == cur:
                return None
            if tgt not in remap:
                return (tgt, port)
            cur = tgt
        return None

    def _output_matches(
        self,
        src_ir_node: Mapping[str, Any] | None,
        src_port: str,
        chosen: str,
        cname: str,
        spec: NodeSpec | None,
        chosen_by_node: Mapping[str, str],
    ) -> bool:
        """校验"重接后的祖先输出类型"与"当前端口要求的类型"是否一致。

        **类型不符时宁可不接线**：错接会产出语义错误的图，而留空至少会被
        ComfyUI 的必需输入校验拦住 —— 前者是静默错误，后者是显式失败。
        """
        if spec is None or src_ir_node is None:
            return True
        target = spec.port(cname)
        if target is None:
            return True
        src_id = str(src_ir_node.get("id") or "")
        chosen_ct = chosen_by_node.get(src_id)
        if chosen_ct:
            src_spec = self.matrix.spec(chosen_ct)
            if src_spec is not None and src_spec.outputs:
                outs_u = [str(d).upper() for d in src_spec.outputs]
                kn = str(src_port).upper()
                if kn in _KNOWN_PORT_TYPES and kn not in outs_u:
                    return False
                if kn in outs_u:
                    return kn == str(target.dtype).upper()
        dtype = self._ir_port_dtype(src_ir_node, src_port, chosen_by_node)
        if dtype is None:
            return True  # 无从判断则不阻拦
        return dtype == target.dtype

    def _ir_port_dtype(
        self,
        ir_node: Mapping[str, Any],
        port: str,
        chosen_by_node: Mapping[str, str],
    ) -> str | None:
        """推断 IR 某个输出端口的 ComfyUI 类型。"""
        kn = str(port).upper()
        src_id = str(ir_node.get("id") or "")
        chosen_ct = chosen_by_node.get(src_id)
        if chosen_ct:
            src_spec = self.matrix.spec(chosen_ct)
            if src_spec is not None and src_spec.outputs:
                outs_u = [str(d).upper() for d in src_spec.outputs]
                if kn in outs_u:
                    return kn
                if kn in _KNOWN_PORT_TYPES:
                    return None
        if kn in _KNOWN_PORT_TYPES:
            return kn
        return None


    # ---- 端口类型强制 --------------------------------------------------

    def _coerce_for_port(
        self,
        value: Any,
        ir_port: str,
        port_name: str,
        chosen: str,
        spec: NodeSpec | None,
        graph: dict[str, Any],
        nid: str,
        notices: list[DegradationNotice],
        injections: dict[str, str],
    ) -> Any:
        """把 IR 值强制转换为目标端口要求的类型。

        目前处理一类关键情形：**端口要求 IMAGE，但值是文件路径字符串**。
        ComfyUI 的 IMAGE 是张量，文件路径必须先经 ``LoadImage`` 转换。

        不做这一步的后果：编译"成功"，但提交到真实 ComfyUI 必然报类型错误。
        这是本项目早期版本的真实缺陷 —— 端口类型守卫存在，但因未做
        widget 值的类型校验而漏过。

        修复方式：自动注入 ``LoadImage``，并产出 ``AUTO_INJECTED`` 通知
        （与模型源注入同一机制，保持行为一致、可观测）。
        """
        if spec is None:
            return value
        p = spec.port(port_name)
        if p is None or p.dtype not in IMAGELIKE_INPUT_DTYPES:
            return value
        if not isinstance(value, str) or not value:
            return value

        loader_cls = self._first_available_kind("image.file")
        if loader_cls is None:
            raise CompileError(
                CompileErrorCode.MISSING_REQUIRED_NODE,
                f"端口 {chosen}.{port_name} 要求 {p.dtype}，"
                f"但输入是文件路径 {value!r}，而环境中没有可用的 LoadImage 节点来转换它",
                ir_node_id=nid,
                detail={"requiredDtype": p.dtype, "value": value,
                        "triedKinds": ["image.file"]},
            )

        loader_id = self._load_image_node_id(value)
        if loader_id not in graph:
            graph[loader_id] = {
                "class_type": loader_cls,
                "inputs": {"image": value},
                "_meta": {"title": f"载入图片：{value.split('/')[-1]}",
                          "irNodeId": nid, "autoInjectedFor": f"{chosen}.{port_name}"},
            }
            injections[loader_id] = value
            notices.append(DegradationNotice(
                kind=NoticeKind.AUTO_INJECTED, ir_node_id=nid,
                severity=Severity.INFO.value,
                frm=f"{chosen}.{port_name} 收到文件路径",
                to=f"{loader_cls}({value}) -> {p.dtype}",
                reason=f"端口 {port_name} 要求 {p.dtype}（张量），而 IR 提供的是文件路径字符串",
                impact=("已自动插入图片加载节点。附带收益：LoadImage 自带 IS_CHANGED，"
                        "锚点图换版时 ComfyUI 会自动重算下游"),
                ui_hint="如需控制加载行为（如遮罩/裁剪），请在 IR 中显式添加 image.file 节点",
            ))
        return [loader_id, 0]

    def _load_image_node_id(self, path: str) -> str:
        """由文件路径**确定性派生**的节点 id。

        必须确定性：编译是纯函数，同一 IR 必得同一图与同一哈希。
        用路径哈希而非自增计数器，避免"节点顺序变化导致哈希漂移"。
        """
        digest = hashlib.sha256(path.encode("utf-8")).hexdigest()[:10]
        return f"n_loadimg_{digest}"

    def _first_available_kind(self, kind: str) -> str | None:
        """在能力矩阵中找出该 kind 的可用 class_type（不产生通知）。"""
        rule = self.rules.get(kind)
        if rule is None:
            return None
        return self.matrix.first_available(rule.class_types)

    # ---- 规则表不变量检查 ------------------------------------------------
