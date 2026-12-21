"""Rule validation and binding model files to loaders."""
from __future__ import annotations

import hashlib
from typing import Any
from typing import Mapping
from little_crew.capability.capability import Severity
from little_crew.ir.canonical import derive_seed
from little_crew.compiler.compile_rules import (
    CompileError,
    CompileErrorCode,
    CompileRule,
    DegradationNotice,
    NoticeKind,
)


class BindingResolution:
    def validate_rule_invariants(self) -> list[dict[str, Any]]:
        """校验每条规则的**候选项之间契约一致**。

        为什么必须有这个检查
        --------------------
        规则的 ``port_map`` / ``output_ports`` 是对**所有候选**共同成立的契约假设。
        若某个候选的真实端口签名与假设不符，就会出现：
          · 规则"选中"了它（因为它在能力矩阵里存在）
          · 但编译出的图**类型完全错位**
          · 而漂移检测不会报错（因为它校验的是"端口是否存在"，不是"候选之间是否一致"）

        **真实案例**：`identity.reference` 曾把 `ReferenceLatent` 列为第三候选。
        `ReferenceLatent` 输出 CONDITIONING（不是 MODEL），且只有
        `conditioning` + `latent` 两个输入 —— 没有 `model`、没有 `image`。
        本地未装 IPAdapter 时它被选中，产出一张类型错位的图。

        **为什么单元测试没发现**：夹具环境里 IPAdapter 存在，规则总命中第一候选，
        该候选从未被选中。只有真实环境（缺 IPAdapter）才暴露。
        → 因此本检查必须在**接入真实环境时**主动调用。

        返回问题清单（空列表 = 健康）。每项含 kind / class_type / 具体不符点。
        """
        problems: list[dict[str, Any]] = []

        for rule in self.rules._rules.values():  # noqa: SLF001 - 同模块内访问
            present = [ct for ct in rule.class_types if self.matrix.has(ct)]
            if len(present) < 2:
                continue  # 候选不足两个，无一致性问题

            # 以**第一个存在的候选**为基准
            base_ct = present[0]
            base = self.matrix.spec(base_ct)
            if base is None:
                continue

            for ct in present[1:]:
                spec = self.matrix.spec(ct)
                if spec is None:
                    continue
                diffs: list[str] = []

                # ① 输出类型必须一致（否则下游接线全错）
                if tuple(spec.outputs) != tuple(base.outputs):
                    diffs.append(
                        f"输出类型不一致: {base_ct}={list(base.outputs)} "
                        f"vs {ct}={list(spec.outputs)}"
                    )

                # ② port_map 声明的每个 ComfyUI 端口都必须存在
                for ir_port, cname in rule.port_map.items():
                    if not spec.has_port(cname):
                        diffs.append(f"缺少 port_map 要求的输入 {cname!r}(对应 IR {ir_port!r})")

                # ③ 文件型/必需 widget 端口也应在场
                for pname in rule.defaults:
                    if not spec.has_port(pname):
                        diffs.append(f"缺少 defaults 要求的输入 {pname!r}")

                if diffs:
                    problems.append({
                        "kind": rule.kind,
                        "baseClassType": base_ct,
                        "conflictingClassType": ct,
                        "diffs": diffs,
                        "impact": ("该候选若被选中（例如前面的候选在目标环境缺失），"
                                   "会编译出类型错位的图"),
                        "remedy": (f"从 kind {rule.kind!r} 的 class_types 中移除 {ct!r}，"
                                   f"或为它单独定义一个新的 kind"),
                    })
        return problems

    def validate_rule_declarations(self) -> list[dict[str, Any]]:
        """对照**真实 spec** 校验每条规则的声明本身是否成立。

        与 `validate_rule_invariants` 的分工：

        | 检查 | 回答的问题 | 适用 |
        |---|---|---|
        | `validate_rule_invariants` | 同 kind 内多个候选**彼此**是否一致 | 多候选规则 |
        | `validate_rule_declarations` | 规则声明与**目标实现**是否吻合 | 所有规则 |

        为什么需要后者：修掉候选冲突后，多数规则变成**单候选**，
        而单候选规则没有"彼此差异"可查 —— 于是"声明本身写错"就无人发现。
        典型错误：`port_map` 里的 ComfyUI 端口名拼错、`param_map` 指向不存在的 widget、
        `output_ports` 声明的类型/数量与实现不符。

        返回问题清单（空列表 = 健康）。
        """
        problems: list[dict[str, Any]] = []

        for rule in self.rules._rules.values():  # noqa: SLF001
            for ct in rule.class_types:
                spec = self.matrix.spec(ct)
                if spec is None:
                    continue  # 该候选不在本环境，无从校验（属正常）
                diffs: list[str] = []

                # ① port_map 的两侧：IR 端口要有来源，ComfyUI 端口要存在
                for ir_port, cname in rule.port_map.items():
                    if not spec.has_port(cname):
                        diffs.append(
                            f"port_map 声明的输入 {cname!r}(对应 IR {ir_port!r}) "
                            f"在 {ct} 上不存在"
                        )

                # ② param_map / defaults 的目标端口要存在
                for pkey, cname in rule.param_map.items():
                    if not spec.has_port(cname):
                        diffs.append(f"param_map 目标 {cname!r}(来自 IR {pkey!r}) 不存在")
                for pname in rule.defaults:
                    if not spec.has_port(pname):
                        diffs.append(f"defaults 目标 {pname!r} 不存在")

                # ③ output_ports 校验（空声明 = 不关心，显式跳过）
                if rule.output_ports:
                    declared = tuple(str(x) for x in rule.output_ports)
                    actual = tuple(str(x) for x in spec.outputs)
                    if len(declared) != len(actual):
                        diffs.append(
                            f"output_ports 声明 {len(declared)} 个，实际 {len(actual)} 个 "
                            f"(声明={list(declared)} 实际={list(actual)})"
                        )
                    elif declared != actual:
                        # 数量相同但类型不同：可能是"语义名 vs 类型名"的差异，记为提示
                        type_names = {"CONDITIONING", "LATENT", "IMAGE", "MASK",
                                      "MODEL", "CLIP", "VAE", "AUDIO", "VIDEO"}
                        if all(d in type_names for d in declared):
                            diffs.append(
                                f"output_ports 类型序列不符：声明={list(declared)} "
                                f"实际={list(actual)}（按位置解析 outputIndex 会错位）"
                            )

                if diffs:
                    problems.append({
                        "kind": rule.kind,
                        "classType": ct,
                        "diffs": diffs,
                        "remedy": f"修正 kind {rule.kind!r} 对 {ct} 的声明，或改用其他实现",
                    })
        return problems

    def _output_index(self, src_ir: Mapping[str, Any], port_name: str) -> int:
        """把 IR 输出端口名解析为 ComfyUI 的 outputIndex。

        规则：先查 IR 声明的 outputs 顺序；否则按编译规则的 output_ports；
        再否则按 ComfyUI 输出的类型名匹配；最后回退到 0（并依赖后续校验）。
        """
        declared = list((src_ir.get("outputs") or {}))
        if port_name in declared:
            return declared.index(port_name)

        rule = self.rules.get(src_ir["kind"])
        if rule is not None:
            if port_name in rule.output_ports:
                return rule.output_ports.index(port_name)
            # 允许用小写/类型名引用
            for idx, op in enumerate(rule.output_ports):
                if op.lower() == port_name.lower():
                    return idx

        # 端口名本身是数字（如 "0"）
        try:
            return int(port_name)
        except (TypeError, ValueError):
            pass
        return 0

    def _resolve_binding(
        self, binding_path: str, ir: Mapping[str, Any],
        nid: str, ir_port: str, cname: str,
    ) -> Any:
        """解析 graph.bindings 引用，如 CHAR-0007.anchorSet.front 或 CHAR-0007.loraFile。"""
        bindings = ir.get("bindings") or {}
        root = None
        rest_path = ""
        for cand in sorted((str(k) for k in bindings), key=len, reverse=True):
            if binding_path == cand:
                root = cand
                rest_path = ""
                break
            if binding_path.startswith(cand + "."):
                root = cand
                rest_path = binding_path[len(cand) + 1:]
                break
        if root is None:
            parts = binding_path.split(".")
            root = parts[0]
            rest_parts = parts[1:]
        else:
            rest_parts = rest_path.split(".") if rest_path else []
        if root not in bindings:
            raise CompileError(
                CompileErrorCode.MISSING_BINDING,
                f"资产绑定 {root!r} 不存在于 graph.bindings",
                ir_node_id=nid,
                detail={"available": sorted(bindings)},
            )
        cur: Any = bindings[root]
        for p in rest_parts:
            if isinstance(cur, Mapping) and p in cur:
                cur = cur[p]
            else:
                raise CompileError(
                    CompileErrorCode.MISSING_BINDING,
                    f"资产绑定路径 {binding_path!r} 在 {p!r} 处中断",
                    ir_node_id=nid,
                    detail={"resolvedSoFar": cur if isinstance(cur, (str, int, float)) else "..."},
                )
        return cur

    # ---- 参数映射 ------------------------------------------------------

    @staticmethod
    def _binding_shortfall(
        node: Mapping[str, Any],
        rule: CompileRule,
        ir: Mapping[str, Any],
    ) -> str:
        """可选节点"参数取不到"的原因；能取到就返回空串。

        目前只覆盖一类：`param_map` 要 `lora_name`，而 binding 里没有
        `loraFile`。这是 `identity.lora` / `identity.lora_model_only`
        在本机（角色 LoRA 训不出来）的**常态**，不是异常。

        为什么返回字符串而不是布尔：调用方要把它写进降级通知的
        `reason` —— "为什么这个节点没进图"必须能被人读懂。
        """
        params = node.get("params") or {}
        if "lora_name" not in rule.param_map or "lora_name" in params:
            return ""
        cref = str((node.get("semantic") or {}).get("characterRef") or "")
        bind = (ir.get("bindings") or {}).get(cref) if cref else None
        if isinstance(bind, Mapping) and bind.get("loraFile"):
            return ""
        return (f"binding {cref!r} 未提供 loraFile"
                f"（该角色只有锚点图，没有可用的 LoRA 文件）")

    def _apply_params(
        self,
        node: Mapping[str, Any],
        rule: CompileRule,
        chosen: str,
        inputs: dict[str, Any],
        ir_hash: str,
        ir: Mapping[str, Any],
    ) -> None:
        params = node.get("params") or {}

        for pkey, cname in rule.param_map.items():
            if pkey in params:
                inputs[cname] = params[pkey]
            elif pkey == "lora_name":
                # 从 bindings 取 LoRA 文件名
                sem = node.get("semantic") or {}
                cref = sem.get("characterRef")
                bind = (ir.get("bindings") or {}).get(cref or "")
                if isinstance(bind, Mapping) and bind.get("loraFile"):
                    inputs[cname] = bind["loraFile"]
                else:
                    # ⚠️ 走到这里说明前置检查漏了（`_binding_shortfall` 已覆盖
                    # "可选节点缺 loraFile"）。错误文案必须说清缺的是**字段**，
                    # 不是 binding —— 早期写"binding 未提供"会把人引去查绑定表，
                    # 而绑定表其实好好的（2026-10-23 审计 H-13 的第三条）。
                    raise CompileError(
                        CompileErrorCode.MISSING_BINDING,
                        f"节点 {node['id']!r} 需要 LoRA 文件，但 binding {cref!r} "
                        f"存在却没有 `loraFile` 字段",
                        ir_node_id=node["id"],
                    )

        # 端口引用的参数（如 prompt.text 来自上游）
        for ir_port, cname in rule.param_map.items():
            src = (node.get("inputs") or {}).get(ir_port)
            if isinstance(src, Mapping) and "ref" in src:
                inputs[cname] = [src["ref"], self._output_index(
                    next(n for n in ir["nodes"] if n["id"] == src["ref"]), src["port"]
                )]
            elif isinstance(src, Mapping) and "binding" in src:
                inputs[cname] = self._resolve_binding(src["binding"], ir, node["id"], ir_port, cname)

        # 种子：由 provenance.seedDerivation 确定性派生
        if rule.seeded and "seed" not in inputs:
            inputs["seed"] = self._derive_seed_from_ir(ir, node)


    def _derive_seed_from_ir(self, ir: Mapping[str, Any], node: Mapping[str, Any]) -> int:
        prov = ir.get("provenance") or {}
        sd = prov.get("seedDerivation") or {}
        if all(k in sd for k in ("projectSeed", "episodeIdx", "sceneIdx", "shotIdx")):
            return derive_seed(
                int(sd["projectSeed"]), int(sd["episodeIdx"]), int(sd["sceneIdx"]),
                int(sd["shotIdx"]), int(sd.get("attempt", 0)),
            )
        # 无种子派生信息时，从 graphId 稳定派生（保证可复现，但不可跨项目对齐）
        return int(hashlib.sha256(str(ir.get("graphId", "")).encode("utf-8")).hexdigest()[:15], 16)

    # ---- 自动注入：前置加载器 -------------------------------------------

    def _inject_loader(
        self,
        graph: dict[str, Any],
        rule: CompileRule,
        node: Mapping[str, Any],
        chosen: str,
        notices: list[DegradationNotice],
        auto_injected: list[str],
        model_outputs: Mapping[str, tuple[str, int]],
    ) -> dict[str, int]:
        """按 ``rule.requires_loader`` 注入前置加载器，返回其「类型 -> (节点 id, 索引)」。

        **为什么需要这个机制**：真实 ComfyUI 节点图存在"加载器 + 应用器"两节点模式。
        若只声明应用器，产出的图会缺一个必需输入（如 IPAdapter 的 `ipadapter`），
        本地校验看不出来，提交时被拒绝 —— 与缺陷 1 同类。

        注入是**幂等**的，且有两层含义：

        ① 同一 kind 一轮编译只注入一次（用确定性 id ``n_auto_<kind>`` 去重）
        ② **IR 里已显式声明同 kind 的节点时，不注入** —— 复用用户声明的那一个

        第 ② 条曾经缺失：只用 ① 去重时，IR 显式声明的节点用的是**它自己的 id**，
        与 ``n_auto_...`` 不同名，于是去重失效 —— 图里出现**两个** `ModelPatchLoader`，
        两个都产出 MODEL_PATCH。图能编译、能被接受，但**到底用哪一个是不确定的**
        （取决于端口解析时谁先被扫到）。
        """
        merged: dict[str, tuple[str, int]] = {}
        nid = str(node.get("id") or "")

        # 先扫一遍图，收集"IR 已声明的同类加载器"。
        #
        # 判据用 **kind 所属的 class_types**，而不是节点 id ——
        # 因为用户给节点起什么 id 由他决定，我们不能靠名字认它。
        declared: dict[str, tuple[str, int]] = {}
        for other_id, other in graph.items():
            if other_id == nid:
                continue
            lct = str(other.get("class_type") or "")
            for lkind2, _dt in rule.requires_loader.items():
                lr2 = self.rules.get(lkind2)
                if lr2 and lct in lr2.class_types:
                    spec2 = self.matrix.spec(lct)
                    if spec2 is not None:
                        for i, dt2 in enumerate(spec2.outputs):
                            declared.setdefault(str(dt2), (other_id, i))

        for lkind, dtype in rule.requires_loader.items():
            # ② IR 已声明 → 复用它，不注入
            if dtype in declared:
                merged[dtype] = declared[dtype]
                continue

            lrule = self.rules.get(lkind)
            if lrule is None:
                continue
            lchosen = self._select_class_type(lrule, nid, [])[0]
            if lchosen is None:
                continue
            lid = f"n_auto_{lkind.replace('.', '_')}"
            if lid not in graph:
                linputs: dict[str, Any] = {}
                # 加载器自己通常也需要模型源
                if lrule.requires_model_source and model_outputs:
                    msrc_ref = model_outputs.get("MODEL")
                    if msrc_ref is not None:
                        msrc_id, msrc_idx = msrc_ref
                    else:
                        msrc_id, msrc_idx = self._model_source_id_for(graph), 0
                    linputs["model"] = [msrc_id, msrc_idx]
                for pname, dflt in lrule.defaults.items():
                    linputs[pname] = dflt
                lspec0 = self.matrix.spec(lchosen)
                if lspec0 is not None:
                    linputs = {k: v for k, v in linputs.items()
                               if lspec0.has_port(k)}
                graph[lid] = {
                    "class_type": lchosen,
                    "inputs": linputs,
                    "_meta": {"title": f"{lkind}（自动注入）",
                              "irNodeId": nid,
                              "autoInjectedFor": f"{chosen}.{dtype}"},
                }
                auto_injected.append(lid)
                notices.append(DegradationNotice(
                    kind=NoticeKind.AUTO_INJECTED, ir_node_id=nid,
                    severity=Severity.INFO.value,
                    frm=f"{chosen} 需要 {dtype} 输入",
                    to=f"{lchosen} -> {dtype}",
                    reason=(f"{chosen} 的必需输入 {dtype} 由独立的加载器节点提供，"
                            f"而 IR 未声明它，已自动注入 {lchosen}"),
                    impact="身份锁定能力完整可用",
                    ui_hint=f"如需指定具体权重，请在 IR 中添加 {lkind} 节点",
                ))
            lspec = self.matrix.spec(lchosen)
            if lspec is not None:
                for i, dt in enumerate(lspec.outputs):
                    # 值是 (提供者 id, 索引) —— 见 _autowire_required 的说明
                    merged.setdefault(str(dt), (lid, i))
        return merged

    # ---- 自动注入 ------------------------------------------------------

    def _model_provided_types(self) -> frozenset[str]:
        """模型源能提供的输出端口类型集合。

        用于判断"某节点的必需端口能否由模型源按类型补上"。

        ⚠️ **必须遍历模型源规则里的全部候选，而不是只看第一个可用的。**
        取第一个的写法在"单一加载器"下没问题（谁提供 MODEL/CLIP/VAE 都一样），
        但对**分离加载**是错的：Z-Image 的候选只有 `UNETLoader`（输出 MODEL），
        而 CLIP 与 VAE 来自它声明的辅助加载器。

        历史上这里写死 `model.checkpoint` + `first_available` ——
        于是 Z-Image 环境下 `CLIPTextEncode.clip` 会被判成"模型源提供不了"，
        编译器转而去找图中"最近的同类型提供者"，接出一条**语义错位**的边。
        """
        src_rule = self.rules.get(self.model_source_kind)
        if src_rule is None:
            return frozenset()

        types: set[str] = set()
        # 主加载器：**遍历全部候选**（不同环境可能命中不同实现）
        for ct in src_rule.class_types:
            s = self.matrix.spec(ct)
            if s is not None:
                types |= {str(d) for d in s.outputs}
        # 辅助加载器（如 Z-Image 的 CLIPLoader / VAELoader）
        for lkind in src_rule.requires_loader:
            lr = self.rules.get(lkind)
            if lr is None:
                continue
            for ct in lr.class_types:
                s = self.matrix.spec(ct)
                if s is not None:
                    types |= {str(d) for d in s.outputs}
        return frozenset(types)

    def _inject_model_source(
        self,
        graph: dict[str, Any],
        ir: Mapping[str, Any],
        notices: list[DegradationNotice],
        auto_injected: list[str],
    ) -> dict[str, int]:
        """注入模型加载器，并返回 ``端口类型 -> outputIndex`` 映射。

        **为什么返回映射**：其他节点可能有一个"必需但在 IR 中未声明"的端口，
        其类型正好由模型加载器提供（最典型的是 `CLIPTextEncode.clip`）。
        有了这张映射，编译器就能**按类型**把它接上，而不是产出一张
        "必需端口缺输入"的图（那会被真实 ComfyUI 以
        `required_input_missing` 拒绝 —— 端到端验证抓出的缺陷 1）。

        为什么需要它：用户（或上游 Agent）常认为"模型源理所当然存在"而省略它，
        导致编译出的图缺少 MODEL/CLIP 上游而无法执行。自动注入把这类隐性缺口
        变成显式的图节点，并在通知里说明。
        """
        kind = self.model_source_kind
        rule = self.rules.get(kind)
        assert rule is not None
        chosen = self.matrix.first_available(rule.class_types)
        if chosen is None:
            raise CompileError(
                CompileErrorCode.MISSING_REQUIRED_NODE,
                f"无法自动注入模型源（{kind}）："
                f"候选 {list(rule.class_types)} 均不存在",
                detail={"installHint": rule.install_hint},
            )
        # 模型源的节点 id 按 kind 推导 —— 不同模型源用不同 id，
        # 避免"换模型源后 id 复用"导致 `_model_source_id_for` 找错节点。
        #
        # ⚠️ 走 `_model_source_default_id()` 而**不是**在这里再写一遍公式：
        # 这个 id 有两个消费者（注入 vs 重接兜底），两处各写一份就会漂移 ——
        # 而漂移的表现正是 H-6 那种悬空引用。
        src_id = self._model_source_default_id()

        def outputs_map(ct: str, node_id: str) -> dict[str, tuple[str, int]]:
            """端口类型 -> (提供者节点 id, 输出索引)。

            ⚠️ 值里**必须带节点 id**。早期版本只返回裸索引，
            于是调用方只能假设"提供者一定是模型源节点" ——
            而自动注入的前置加载器（如 `ModelPatchLoader`）**不是**模型源，
            结果它的输出被接到了模型源上：图看起来完整、编译不报错，
            **语义完全错位**。
            """
            s = self.matrix.spec(ct)
            if s is None:
                return {}
            return {str(dt): (node_id, i) for i, dt in enumerate(s.outputs)}

        # 优先使用 IR 中显式声明的模型源节点
        #
        # ⚠️ 这里曾经写死 `kind == "model.checkpoint"`。改成 `self.model_source_kind`
        # 是必需的：否则 Z-Image 的 IR 声明了 `model.source_zimage` 也**不被承认**，
        # 编译器会再注入一个 UNETLoader —— 图里出现**两个模型源**，
        # 它们各自带自己的权重参数，到底哪个生效取决于谁先被扫到。
        explicit = next(
            (nd for nd in ir.get("nodes", ())
             if nd.get("kind") == kind), None
        )
        # 承载文件名的参数从 `param_map` 取，不硬编码 ——
        # CheckpointLoaderSimple 用 `ckpt_name`，UNETLoader 用 `unet_name`。
        # 写死的后果是把 `ckpt_name` 塞进 UNETLoader，产生**语义错位的参数**。
        file_param = next(
            (p for p in rule.param_map.values()
             if p in {"ckpt_name", "unet_name", "model_name"}), "ckpt_name")
        ckpt = self.default_checkpoint
        if explicit:
            ckpt = ((explicit.get("params") or {}).get(file_param)
                    or (explicit.get("params") or {}).get("ckpt_name")
                    or ckpt)
            # 显式节点用其自身 id，避免重复注入
            graph[explicit["id"]] = {
                "class_type": chosen,
                # ⚠️ **必须保留该节点已有的其他参数。**
                #
                # 这里曾经写成 `inputs={file_param: ckpt}` —— 直接重建，
                # 于是丢掉 `_apply_params` 刚写进去的一切（如 UNETLoader 的
                # `weight_dtype`）。后果是 ComfyUI 以
                # `required_input_missing: weight_dtype` 拒绝整张图，
                # 而本地编译**不报任何错**、图看起来完整。
                "inputs": {**(graph.get(explicit["id"], {}).get("inputs") or {}),
                           file_param: ckpt},
                "_meta": {"title": (explicit.get("meta") or {}).get("title", "模型加载"),
                          "irNodeId": explicit["id"]},
            }
            auto_injected.append(explicit["id"])
            return self._inject_aux_loaders(
                graph, rule, chosen, explicit["id"],
                explicit.get("params") or {},
                outputs_map(chosen, explicit["id"]), notices, auto_injected)

        src_inputs: dict[str, Any] = {**rule.defaults, file_param: ckpt}
        ms_spec = self.matrix.spec(chosen)
        if ms_spec is not None:
            src_inputs = {k: v for k, v in src_inputs.items() if ms_spec.has_port(k)}
        graph[src_id] = {
            "class_type": chosen,
            "inputs": src_inputs,
            "_meta": {"title": "模型加载（自动注入）", "irNodeId": src_id},
        }
        auto_injected.append(src_id)
        notices.append(DegradationNotice(
            kind=NoticeKind.AUTO_INJECTED, ir_node_id=src_id,
            severity=Severity.INFO.value, frm="(absent)", to=f"{chosen}({ckpt})",
            reason="IR 未声明模型源，但下游节点需要 MODEL/CLIP",
            impact="已自动补齐；若需更换底模请在 IR 中显式声明 model.checkpoint 节点",
            ui_hint=f"在 IR 中添加 {kind} 节点以显式控制底模",
        ))

        return self._inject_aux_loaders(
            graph, rule, chosen, src_id, {},
            outputs_map(chosen, src_id), notices, auto_injected)

    def _inject_aux_loaders(
        self,
        graph: dict[str, Any],
        rule: CompileRule,
        chosen: str,
        src_id: str,
        params: Mapping[str, Any],
        merged: dict[str, tuple[str, int]],
        notices: list[DegradationNotice],
        auto_injected: list[str],
    ) -> dict[str, tuple[str, int]]:
        """注入模型源声明的**辅助加载器**（分离加载用）。

        与 `_inject_loader` 的分工：
          · `_inject_loader`  —— "**某个应用器节点**缺一个输入，给它补个加载器"
          · 本方法        —— "**模型源本身**由多个节点组成"（如 Z-Image 的 CLIP/VAE）

        两者都产出 `类型 -> (节点 id, 索引)`，下游消费方式一致。

        ⚠️ **必须被"显式声明"与"自动注入"两条路径都调用。**
        早期版本只放在自动注入那条路径的末尾 —— 于是 IR 显式声明模型源时，
        辅助加载器不会被建出来，下游只好退回"按类型找最近的提供者"，
        从"模型源的一部分"退化成"补救性接线"。
        """
        if rule.requires_loader:
            for lkind, ldtype in rule.requires_loader.items():
                lrule = self.rules.get(lkind)
                if lrule is None:
                    continue
                lchosen = self.matrix.first_available(lrule.class_types)
                if lchosen is None:
                    continue
                # id 只取 lkind 的末段 —— 全名会得到 `n_src_model_source_zimage_zimage_clip`
                # 这种又长又重复的名字，读图时很难看
                # 只取 lkind 的末段 —— 否则 `model.source_zimage` 与
                # `model.zimage_clip` 会拼出 `source_zimage_zimage_clip`
                # 这种重复的怪名字
                lid = f"n_{lkind.split('.')[-1]}"
                if lid not in graph:
                    linputs: dict[str, Any] = {}
                    for pname, dflt in lrule.defaults.items():
                        # IR 的模型源节点可以携带辅助加载器的权重名 ——
                        # 一个节点写三个文件名，比逼用户建三个节点自然得多。
                        linputs[pname] = (params or {}).get(pname, dflt)
                    lspec = self.matrix.spec(lchosen)
                    if lspec is not None:
                        linputs = {k: v for k, v in linputs.items()
                                   if lspec.has_port(k)}
                        for i, dt in enumerate(lspec.outputs):
                            if str(dt) == ldtype:
                                merged[str(dt)] = (lid, i)
                    graph[lid] = {
                        "class_type": lchosen,
                        "inputs": linputs,
                        "_meta": {"title": f"{lkind}（模型源的一部分，自动注入）",
                                  "irNodeId": src_id,
                                  "partOfModelSource": rule.kind},
                    }
                    auto_injected.append(lid)
                    notices.append(DegradationNotice(
                        kind=NoticeKind.AUTO_INJECTED, ir_node_id=src_id,
                        severity=Severity.INFO.value,
                        frm=f"{rule.kind} 的 {ldtype} 需独立加载器",
                        to=f"{lchosen} -> {ldtype}",
                        reason=(f"模型源 {rule.kind} 是**分离加载**："
                                f"{ldtype} 不来自主加载器 {chosen}，"
                                f"已自动注入 {lchosen}"),
                        impact="模型源完整，下游按端口类型接线",
                        ui_hint=f"如需指定 {ldtype} 的权重，请在 IR 中显式声明 {lkind}",
                    ))
        return merged

    # ---- 文件型需求 ----------------------------------------------------

    def _file_requirements(self, ir: Mapping[str, Any]
                           ) -> dict[str, tuple[tuple[str, str], ...]]:
        """从 IR 提取文件型输入需求，**按端口名**分组，并保留**来源 kind**。

        按端口名而非 class_type 分组，因为：
          - 同一 kind 可能因降级映射到不同的 class_type（端口名才是稳定标识）
          - 能力矩阵需要 ``(class_type, port)`` 二元组才能查对象文件候选列表

        **为什么必须保留来源 kind**：``FILE_MISSING`` 漂移对象本身**不带**规则信息，
        因此"这个缺失文件来自必需规则还是可选规则"必须在源头记下来 ——
        否则缺一个**可选**的身份 LoRA 就会把整条管线硬阻断。

        重要：IR 未显式声明 model.checkpoint 时，编译器会自动注入默认底模。
        因此这里必须**把默认底模一并计入需求** —— 否则"底模文件不在目标环境"
        这一最致命的故障会被漏检，编译期照过、执行期才失败。

        返回形如 ``{"lora_name": (("identity.lora", "linwan_v3.safetensors"),)}``。
        """
        files: dict[str, set[tuple[str, str]]] = {}
        bindings = ir.get("bindings") or {}

        def add(port: str, kind: str, value: str) -> None:
            files.setdefault(port, set()).add((kind, value))

        # kind -> 承载文件值的 ComfyUI 端口名
        port_of_kind = {
            "identity.lora": "lora_name",
            "model.checkpoint": "ckpt_name",
        }

        declared_ckpt = False
        needs_model_source = False
        want_types = self._model_provided_types() if self.model_source_kind == "model.checkpoint" else frozenset()
        for node in ir.get("nodes", ()):
            kind = node.get("kind")
            rule = self.rules.get(kind) if kind else None
            if rule is not None and rule.requires_model_source:
                needs_model_source = True
            elif rule is not None and not needs_model_source and want_types:
                planned = {
                    cname for ir_p, cname in rule.port_map.items()
                    if (node.get("inputs") or {}).get(ir_p) is not None
                }
                ct = self.matrix.first_available(rule.class_types)
                nspec = self.matrix.spec(ct) if ct else None
                if nspec is not None and any(
                    p.dtype in want_types
                    for pn, p in nspec.inputs_required.items()
                    if pn not in planned
                ):
                    needs_model_source = True

            if kind == "identity.lora":
                sem = node.get("semantic") or {}
                cref = sem.get("characterRef")
                bind = bindings.get(cref or "")
                if isinstance(bind, Mapping) and bind.get("loraFile"):
                    add(port_of_kind["identity.lora"], str(kind), str(bind["loraFile"]))
            elif kind == "model.checkpoint":
                ck = (node.get("params") or {}).get("ckpt_name")
                if ck:
                    add(port_of_kind["model.checkpoint"], str(kind), str(ck))
                    declared_ckpt = True

        if (self.model_source_kind == "model.checkpoint"
                and needs_model_source and not declared_ckpt):
            add(port_of_kind["model.checkpoint"], "model.checkpoint",
                self.default_checkpoint)

        return {p: tuple(sorted(v)) for p, v in files.items()}
