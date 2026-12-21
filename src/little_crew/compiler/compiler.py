"""IR → ComfyUI 执行图的编译器。

对应设计文档 §3.5 / §7.1 / §7.4
--------------------------------
本模块是"双层同构 DAG"的落地处：把语义完整的 Unified IR 编译为 ComfyUI 可执行的
API 格式图，并在环境能力不足时沿降级链回退，产出 **显式降级通知**。

编译契约
--------
  输入：UnifiedIR + CapabilityMatrix + COMPILE_RULE_VERSION
  输出：CompileResult { graph, notices[], warnings[], graphHash, sourceRefs }
  纯度：编译是**纯函数** —— 同一 (IR, Matrix, RuleVersion) 必得同一 graph 与 hash
  失败：四类结构化错误 UNKNOWN_KIND / MISSING_REQUIRED_NODE / DANGLING_REF / PORT_MISMATCH

与"模板填充"范式的根本差异
--------------------------
模板填充通过**固定节点 ID** 注入参数：目标环境节点 ID 一变即静默失效或静默产错图。
本编译器按 **kind → classType 映射 + 能力矩阵校验 + 降级链** 工作，因此：
  1. 节点缺失时可自动降级（如 IPAdapter -> LoRA 并提高权重）
  2. 降级必然产出 DegradationNotice，携带影响评估与修复建议
  3. 阈值随降级自动调整（如身份相似度 0.82 -> 0.74），使门禁与新能力匹配
  4. 文件型输入（LoRA/模型）在编译期即校验是否在目标环境
"""

from __future__ import annotations

import hashlib
from dataclasses import replace
from typing import Any
from typing import Iterable
from typing import Mapping
from little_crew.capability.capability import CapabilityMatrix
from little_crew.capability.capability import Drift
from little_crew.capability.capability import DriftKind
from little_crew.capability.capability import PortRequirement
from little_crew.capability.capability import Severity
from little_crew.capability.comfy_interfaces import IMAGELIKE_INPUT_DTYPES
from little_crew.capability.comfy_interfaces import THIRD_PARTY_NODES_IN_USE
from little_crew.capability.comfy_interfaces import DeterminismClass
from little_crew.ir.canonical import canonical_json
from little_crew.ir.canonical import content_hash
from little_crew.ir.canonical import normalize
from little_crew.compiler.compile_rules import (
    COMPILE_RULE_VERSION,
    CompileError,
    CompileErrorCode,
    CompileResult,
    CompileRule,
    CompileRuleTable,
    DEFAULT_RULES,
    DegradationNotice,
    NoticeKind,
    _KNOWN_PORT_TYPES,
    _as_edge_ref,
)
from little_crew.compiler.compile_ports import (
    PortResolution,
)
from little_crew.compiler.compile_bindings import (
    BindingResolution,
)

__all__ = [
    "COMPILE_RULE_VERSION",
    "CompileErrorCode",
    "CompileError",
    "NoticeKind",
    "DegradationNotice",
    "CompileRule",
    "CompileRuleTable",
    "CompileResult",
    "ComfyCompiler",
    "DEFAULT_RULES",
]

class ComfyCompiler(PortResolution, BindingResolution):
    """IR → ComfyUI API 格式图的编译器。纯函数式：无 IO、无随机。"""

    #: 自动注入的模型源节点 ID。固定值以保证编译确定性。
    MODEL_SOURCE_ID = "n_ckpt"

    @staticmethod
    def _model_source_id_for(graph: Mapping[str, Any]) -> str:
        """推导本轮的模型源节点 id。

        **不存实例状态**：``ComfyCompiler`` 声称"纯函数式、无 IO、无随机"，
        若把"上一轮注入了哪个 id"记在 self 上，连续两次 ``compile()``
        就会互相影响 —— 那不再是纯函数，也会让同一 IR 在不同调用顺序下
        产出不同的图哈希。

        推导规则：优先取 IR 显式声明的模型节点（编译产物中 class_type 为
        模型加载器的那个），否则用固定的 ``MODEL_SOURCE_ID``。
        """
        loader_types = {"CheckpointLoaderSimple", "CheckpointLoader",
                        "UNETLoader", "CheckpointLoaderSimpleAdv"}
        for gid, gnode in graph.items():
            if str(gnode.get("class_type", "")) in loader_types:
                return gid
        return ComfyCompiler.MODEL_SOURCE_ID

    def __init__(
        self,
        matrix: CapabilityMatrix,
        rules: CompileRuleTable | None = None,
        *,
        default_checkpoint: str = "sd_xl_base_1.0.safetensors",
        default_model_patch: str = "",
        model_source_kind: str = "model.checkpoint",
    ) -> None:
        self.matrix = matrix
        self.rules = rules or CompileRuleTable(DEFAULT_RULES)
        self.default_checkpoint = default_checkpoint
        self.default_model_patch = default_model_patch
        #: 当前环境用哪条规则作**模型源**。
        #:
        #: ``model.checkpoint`` 是"单一 checkpoint 加载器"（SDXL 走这条）；
        #: ``model.source_zimage`` 是"分离加载"（UNET + CLIP + VAE 三个节点）。
        #: 二者不能合并成一条规则 —— **"一条规则 = 一个节点"的假设对分离加载不成立**，
        #: 而那个假设在本项目里已经是第三次成为阻碍（前两次是 IPAdapter 与
        #: ModelPatchLoader 的"加载器 + 应用器"模式）。
        self.model_source_kind = model_source_kind

        # 把 `default_model_patch` **灌进规则本身**，而不是在每个注入点各处理一次。
        #
        # 理由：`composition.model_patch` 的 `name` 是个"由部署决定的文件名"，
        # 而规则表里只能写空串占位。若在每个用到它的地方分别兜底，
        # 早晚会漏一处 —— 而漏掉的表现是**产出一张没有控制效果的图**，
        # 看起来像"ControlNet 没用"，不像配置错误。
        #
        # 与 `default_checkpoint` 的差别：那个有"IR 里显式声明优先"的语义，
        # 这个没有 —— 权重文件是纯粹的部署参数，不来自 IR。
        if default_model_patch:
            patched = dict(self.rules._rules)
            r = patched.get("composition.model_patch")
            if r is not None:
                patched["composition.model_patch"] = replace(
                    r, defaults={**r.defaults,
                                 "name": r.defaults.get("name")
                                 or default_model_patch})
                self.rules = CompileRuleTable(tuple(patched.values()))

    # ---- 公开入口 ------------------------------------------------------

    def compile(self, ir: Mapping[str, Any]) -> CompileResult:
        """编译主流程。任何结构性问题抛 CompileError；能力问题产出 drift/notice。"""
        normalized = normalize(ir)
        ir_hash = content_hash(ir)
        notices: list[DegradationNotice] = []
        adjustments: dict[str, float] = {}
        auto_injected: list[str] = []
        load_image_injections: dict[str, str] = {}
        determinism_concerns: dict[str, tuple[str, str]] = {}
        #: class_type -> 受影响的 ir_node_id 列表（用于按类去重告警）
        determinism_nodes_by_class: dict[str, list[str]] = {}

        nodes = {n["id"]: n for n in normalized["nodes"]}
        order = self._topo_order(normalized)

        # 0) 约束注册表：收集图级约束 + 节点引用的约束，并校验引用完整性。
        #    健全的约束注册表是"降级时能正确放宽阈值"的前提：
        #    否则降级只影响节点自身声明的约束，图级约束会被漏掉。
        constraint_registry = self._build_constraint_registry(normalized)

        # 1) 需求声明 + 漂移检测（编译前即可发现环境问题）
        files_by_port = self._file_requirements(normalized)
        reqs = self.rules.requirements(
            normalized,
            matrix=self.matrix,
            files_by_port={p: tuple(v for _, v in pairs)
                           for p, pairs in files_by_port.items()},
        )
        if self.model_source_kind == "model.checkpoint" and "ckpt_name" in files_by_port:
            ms_rule = self.rules.get("model.checkpoint")
            ms_ct = self.matrix.first_available(ms_rule.class_types) if ms_rule else None
            if ms_ct and ms_ct not in reqs:
                ms_spec = self.matrix.spec(ms_ct)
                if ms_spec is not None and ms_spec.has_port("ckpt_name"):
                    reqs[ms_ct] = PortRequirement(
                        files={"ckpt_name": tuple(v for _, v in files_by_port["ckpt_name"])},
                        required=True,
                        install_hint=ms_rule.install_hint if ms_rule else "",
                    )
        drifts = self.matrix.detect_drift(reqs)

        # 2) 预判：阻断级漂移默认拒绝，只有可选规则缺少文件才能降级。
        #
        # ⚠️ 关键区分：`FILE_MISSING` 漂移对象本身**不带**规则信息，因此
        #    "这个缺失文件来自必需规则还是可选规则"必须回查 `files_by_port`。
        #
        #    若不区分，缺一个**可选**的身份 LoRA 就会把整条管线硬阻断 ——
        #    而本机**无法训练角色 LoRA**（Z-Image fp32 底模需 22.93 GB
        #    > 本机 15.8 GB 内存），于是"必须提供角色 LoRA"这条约束
        #    等于让平台在这台机器上永远无法出片。
        #
        #    可选规则缺文件不是错误，是**降级信号**：应当继续编译、
        #    改走降级链，并发出显式降级通知（含影响评估与修复建议）。
        optional_pairs: set[tuple[str, str]] = set()
        #: (端口, 文件名) -> 来源 kind。用于在降级通知里说明"缺的是谁要的东西"
        pair_kind: dict[tuple[str, str], str] = {}
        for port, pairs in files_by_port.items():
            for kind, value in pairs:
                pair_kind[(port, value)] = kind
                rule = self.rules.get(kind)
                if rule is None or not rule.required:
                    optional_pairs.add((port, value))

        blockers = [d for d in drifts if d.severity == Severity.BLOCKER.value]
        hard_blockers: list[Drift] = []
        soft_blockers: list[Drift] = []
        for d in blockers:
            if d.kind == DriftKind.FILE_MISSING.value and (d.port, str(d.expected)) in optional_pairs:
                soft_blockers.append(d)
            else:
                hard_blockers.append(d)

        if soft_blockers:
            for d in soft_blockers:
                kind = pair_kind.get((d.port or "", str(d.expected)), "?")
                notices.append(DegradationNotice(
                    kind=NoticeKind.SKIPPED_OPTIONAL,
                    ir_node_id=None,
                    severity=Severity.WARNING.value,
                    frm=str(d.class_type),
                    to="(沿该 kind 的降级链继续)",
                    reason=(f"可选文件 {d.expected!r}（端口 {d.port}，来自 kind {kind!r}）"
                            f"不在目标环境中；不阻断编译，改走降级链。"
                            f"典型成因：本机无法训练角色 LoRA（内存不足），"
                            f"故只能走参考图路径。"),
                    impact="身份锁定强度下降；一致性约束阈值将按降级补偿表自动放宽",
                    ui_hint=d.remedy or "安装对应权重，或接受参考图路径的强度",
                    reversible=True,
                ))

        if hard_blockers:
            raise CompileError(
                CompileErrorCode.MISSING_REQUIRED_NODE,
                "目标环境与必需节点、端口或模型文件不兼容，编译被阻断："
                + "; ".join(f"{d.class_type}.{d.port or '-'} ({d.kind})" for d in hard_blockers[:5]),
                detail={"drifts": [d.as_dict() for d in hard_blockers]},
            )

        # 2.5) 计算**必须跳过的节点**与其**下游重接表**
        #
        # 为什么必须有这一步：漂移检测报出"某节点的文件缺失"之后，编译器若照常
        # 生成该节点，就会产出**引用不存在文件的图** —— 本地看着没问题，
        # 提交时被 ComfyUI 以 `value_not_in_list` 拒绝。
        #
        # 这是端到端验证抓出的真实缺陷：漂移检测**知道** `LoraLoader.lora_name`
        # 不在环境里，但编译器没有据此行事。而这恰恰是本项目最反对的
        # "静默产出必错图"。
        #
        # 跳过之后必须**重接下游**，否则下游节点的必需端口会留空 ——
        # 那是同一类缺陷的另一副面孔。
        missing_by_node: dict[str, set[str]] = {}

        # 先做一次**预选型**：确定每个 IR 节点将被编译成哪个 class_type。
        #
        # 为什么必须预选型而不能按 IR 的 kind 匹配：降级会改变归属关系。
        # 例：`identity.reference` 在缺 IPAdapter 时降级到 `LoraLoader`，
        # 于是漂移报的是 `LoraLoader.lora_name`，而 IR 里那个节点的 kind
        # 却是 `identity.reference` —— 按 kind 匹配会漏掉它，
        # 结果就是"漂移检测报了缺失，编译器却照样生成引用该文件的节点"。
        # 这正是缺陷 2 的原貌。
        preselected: dict[str, str] = {}
        for nid2, n2 in nodes.items():
            r2 = self.rules.get(n2.get("kind"))
            if r2 is None:
                continue
            ct2 = self._select_class_type(r2, nid2, [])[0]
            if ct2:
                preselected[nid2] = ct2

        file_drifts = [
            d for d in soft_blockers
            if d.kind == DriftKind.FILE_MISSING.value and d.port
        ]
        for nid2, ct2 in preselected.items():
            spec2 = self.matrix.spec(ct2)
            if spec2 is None:
                continue
            for d in file_drifts:
                if d.class_type != ct2:
                    continue
                # 该节点选中的实现上，这个端口确实承载着这个缺失文件
                p2 = spec2.port(d.port) if hasattr(spec2, "port") else None
                if p2 is None:
                    continue
                declared = self._declared_file_for(nodes[nid2], normalized, d.port)
                if declared and declared == str(d.expected):
                    missing_by_node.setdefault(nid2, set()).add(str(d.expected))

        # 依赖图（被跳过节点的输入来源），供重接时上溯
        deps: dict[str, set[str]] = {
            nid2: {str(v["ref"]) for v in (n2.get("inputs") or {}).values()
                   if isinstance(v, Mapping) and "ref" in v}
            for nid2, n2 in nodes.items()
        }

        #: 因能力缺失而失去执行者的约束（编译末尾会据此把阈值归零并告警）
        skipped_constraints: set[str] = set()
        skip_set: set[str] = set(missing_by_node)
        remap = self._remap_table(skip_set, deps, nodes)

        for nid in sorted(skip_set):
            files_missing = sorted(missing_by_node[nid])
            kind = str(nodes[nid].get("kind"))
            rule = self.rules.get(kind)
            if rule is not None and rule.required:
                # 必需规则的权重缺失 = 真的跑不了，不假装能跑
                raise CompileError(
                    CompileErrorCode.MISSING_REQUIRED_NODE,
                    f"必需节点 {nid!r}({kind}) 依赖的权重文件不在目标环境："
                    + ", ".join(files_missing),
                    ir_node_id=nid,
                    detail={"missingFiles": files_missing,
                            "installHint": rule.install_hint},
                )
            skipped_constraints.update(
                (nodes[nid].get("semantic") or {}).get("constraintRefs", ())
            )
            tgt, tgt_port = remap.get(nid, ("?", "?"))
            notices.append(DegradationNotice(
                kind=NoticeKind.SKIPPED_OPTIONAL, ir_node_id=nid,
                severity=Severity.WARNING.value,
                frm=f"{kind} @ {nodes[nid].get('kind')}",
                to=f"(已跳过，下游重接到 {tgt}.{tgt_port})",
                reason=(f"权重文件 {files_missing} 不在目标环境。"
                        f"**移除该节点而非生成一个引用不存在文件的节点** —— "
                        f"后者会产出「编译通过但提交必失败」的图。"),
                impact=("该能力未生效，其约束已从注册表移除；"
                        "一致性约束阈值将按降级补偿表放宽"),
                ui_hint=(rule.install_hint if rule else "")
                        or f"把 {files_missing} 放入 ComfyUI 对应 models 子目录并重启",
                reversible=True,
            ))

        # 3) 逐节点编译
        graph: dict[str, Any] = {}
        model_source_injected = False
        #: 模型加载器的「端口类型 -> outputIndex」，供按类型自动补齐必需端口
        #: 端口类型 -> (提供者节点 id, 输出索引)
        model_outputs: dict[str, tuple[str, int]] = {}
        chosen_by_node: dict[str, str] = {}
        for nid in order:
            node = nodes[nid]
            kind = node["kind"]
            rule = self.rules.get(kind)
            if rule is None:
                raise CompileError(
                    CompileErrorCode.UNKNOWN_KIND,
                    f"未登记的节点类型 {kind!r}（规则表版本 {self.rules.version}）",
                    ir_node_id=nid,
                    detail={"availableKinds": self.rules.kinds()},
                )

            if nid in skip_set:
                continue        # 已在 2.5) 处理并发出通知

            # 本节点**已经由 IR 安排**的 ComfyUI 端口名（还没解析成连线，只看声明）。
            # 用途：判断"模型加载器能否补上本节点缺的必需端口"时，
            # 只能看**真正缺的**那些，不能把 IR 已声明的算进去。
            inputs_planned: set[str] = {
                cname
                for ir_port, cname in rule.port_map.items()
                if (node.get("inputs") or {}).get(ir_port) is not None
            }

            # 选型：端口/参数映射用**目标规则**，降级补偿用**源规则**。
            chosen, degrade_from, target_rule, source_rule = self._select_class_type(
                rule, nid, notices)
            if chosen is None:
                # 无可用实现且无降级链
                if rule.required:
                    raise CompileError(
                        CompileErrorCode.MISSING_REQUIRED_NODE,
                        f"必需节点 {kind!r} 在目标环境无可用实现（候选 {rule.class_types}）",
                        ir_node_id=nid,
                        detail={"installHint": rule.install_hint},
                    )
                skip_set.add(nid)
                remap.update(self._remap_table({nid}, deps, nodes))
                skipped_constraints.update(
                    (node.get("semantic") or {}).get("constraintRefs", ())
                )
                notices.append(DegradationNotice(
                    kind=NoticeKind.SKIPPED_OPTIONAL, ir_node_id=nid,
                    severity=Severity.INFO.value, frm=kind, to="(skipped)",
                    reason=f"候选 {list(rule.class_types)} 在目标环境均不存在",
                    impact="该可选能力未生效，不影响主流程产出",
                    ui_hint=rule.install_hint,
                ))
                continue

            eff_rule = target_rule or rule

            # ⚠️ **可选节点"参数取不到"也要跳过，不能整集失败**（2026-10-23 审计 H-13）
            #
            # 实测链路：本机没装 IPAdapter -> `identity.reference` 沿
            # `degrade_to` 降级成 `identity.lora` -> 后者的 `param_map` 要
            # `lora_name` -> 而平台产出的 binding 只有 `shotId`/`anchorSet`，
            # **没有 `loraFile`**（角色 LoRA 本机训不出来）-> `_apply_params`
            # 抛 `MISSING_BINDING` -> **整集编译硬失败**。
            #
            # 这是**负向降级**：降级反而比不降级更致命，直接违反
            # 「降级必须改变图、而不是阻断出片」。而这两个 kind 都是
            # `required=False` —— 可选能力把整集挡住了，方向就是错的。
            #
            # 为什么必须在**这里**判、不能等 `_apply_params` 抛：
            # 抛错发生在图构造中途，那时已无法再走"跳过 + 下游重接"，
            # 只剩整集失败一条路。所以提前判，走既有的 skip 机制。
            shortfall = self._binding_shortfall(node, eff_rule, normalized)
            if shortfall:
                if eff_rule.required:
                    raise CompileError(
                        CompileErrorCode.MISSING_BINDING,
                        f"节点 {nid!r}({kind}) 是必需节点，但 {shortfall}",
                        ir_node_id=nid,
                    )
                skip_set.add(nid)
                remap.update(self._remap_table({nid}, deps, nodes))
                skipped_constraints.update(
                    (node.get("semantic") or {}).get("constraintRefs", ())
                )
                tgt, tgt_port = remap.get(nid, ("?", "?"))
                notices.append(DegradationNotice(
                    kind=NoticeKind.SKIPPED_OPTIONAL, ir_node_id=nid,
                    severity=Severity.WARNING.value,
                    frm=f"{kind} @ {chosen}", to=f"(已跳过，下游重接到 {tgt}.{tgt_port})",
                    reason=(f"{shortfall}。**移除该节点而不是让整集编译失败** —— "
                            f"身份锁定是可选增强，缺它应当降级而不是阻断出片。"),
                    impact="该镜不使用角色 LoRA 锁定；锚点图/提示词仍照常生效",
                    ui_hint=(source_rule.install_hint
                             or "为本角色补充 loraFile 绑定，或安装 IPAdapter 走锚点图路径"),
                    reversible=True,
                ))
                continue

            # 自动注入模型源。
            #
            # 触发条件有两个，缺一不可：
            #   ① 规则声明 `requires_model_source`（如 LoRA / 采样器）
            #   ② **本节点有必需端口，且其类型正好由模型加载器提供**
            #      —— 典型是 `CLIPTextEncode.clip`(CLIP)。
            #      它的规则没声明 requires_model_source（文本编码本身不加载模型），
            #      但缺了 CLIP 就编不出完整的图。
            #
            # 只靠 ① 会漏掉 prompt.* 这类节点，产出的图必然被 ComfyUI 以
            # `required_input_missing` 拒绝 —— 端到端验证抓出的缺陷 1。
            need_source = eff_rule.requires_model_source
            if not need_source and not model_source_injected:
                node_spec0 = self.matrix.spec(chosen)
                if node_spec0 is not None:
                    want = self._model_provided_types()
                    if any(p.dtype in want
                           for pn, p in node_spec0.inputs_required.items()
                           if pn not in inputs_planned):
                        need_source = True

            if need_source and not model_source_injected:
                model_outputs = self._inject_model_source(
                    graph, normalized, notices, auto_injected)
                model_source_injected = True

            # 注入**前置加载器**（如 IPAdapter 的权重加载器），并把它的输出类型
            # 合入 model_outputs —— 这样"应用器"缺的 `ipadapter` 端口就能被补上。
            if eff_rule.requires_loader:
                loader_outputs = self._inject_loader(
                    graph, eff_rule, node, chosen, notices,
                    auto_injected, model_outputs,
                )
                if loader_outputs:
                    merged_outputs = dict(model_outputs)
                    merged_outputs.update(loader_outputs)
                    node_outputs = merged_outputs
                else:
                    node_outputs = model_outputs
            else:
                node_outputs = model_outputs

            # 解析输入（使用被选中规则的端口映射）
            inputs = self._resolve_inputs(
                node, eff_rule, chosen, graph, nodes, normalized, nid,
                notices, load_image_injections,
                skip_set=skip_set, remap=remap, chosen_by_node=chosen_by_node,
                model_outputs=node_outputs,
            )

            # 参数（widget 值）
            self._apply_params(node, eff_rule, chosen, inputs, ir_hash, normalized)

            # 降级后的参数补偿：补偿表定义在**源规则**上（"能力变弱了要怎么补"）
            if degrade_from is not None and source_rule.adjust_on_degrade:
                for pkey, val in source_rule.adjust_on_degrade.items():
                    inputs[pkey] = val

            # 默认值补全（不覆盖已设置值）
            for pname, dflt in eff_rule.defaults.items():
                if pname not in inputs:
                    inputs[pname] = dflt

            # 端口存在性最终校验（防止规则表与实际环境不一致）
            spec = self.matrix.spec(chosen)
            if spec is not None:
                unknown = [p for p in inputs if not spec.has_port(p)]
                if unknown:
                    # 端口不存在则剔除并记录（多为可选 widget 在旧版本不存在）
                    for p in unknown:
                        inputs.pop(p, None)
                    notices.append(DegradationNotice(
                        kind=NoticeKind.SUBSTITUTED, ir_node_id=nid,
                        severity=Severity.WARNING.value, frm=chosen, to=chosen,
                        reason=f"目标环境节点 {chosen} 上不存在输入 {unknown}，已剔除",
                        impact="对应参数未生效",
                        ui_hint=f"检查 {chosen} 的节点版本",
                    ))

            # 约束阈值随降级自动调整（放宽量取自**源规则**）
            # 关键：阈值必须按**约束注册表**调整，而非只按本节点声明的约束 ——
            # 否则图级约束（graph.constraints）在降级时会被漏掉，
            # 表现为"门禁仍用原阈值，于是降级后必然失败"，降级链形同虚设。
            if degrade_from is not None and source_rule.constraint_threshold_relax:
                self._adjust_thresholds(
                    source_rule, degrade_from, node, notices,
                    adjustments, constraint_registry,
                )

            # 确定性检查：**"重跑是否真的重跑"取决于 ComfyUI 的缓存键是否完整**
            #
            # 事实依据（research/comfyui-internals/caching.py:117）：
            #   节点签名 = [class_type, is_changed] + 全部 inputs + 祖先签名
            # 因此：
            #   · 种子已写入 inputs（我们做确定性派生）⇒ 换种子会自动重算 ✅
            #   · 但节点若读外部状态（文件/时间/网络）且**未声明钩子**，
            #     同名 inputs 会产生不同输出 —— 缓存键不完整
            # 而我们**无法从 /object_info 探测钩子存在性**（那是类方法）。
            #
            # 告警粒度：**按 class_type 去重**，每类只报一条。
            # 理由：一个 60 镜的剧集会有数百个节点，逐节点告警会淹没真正的问题。
            # 同一类节点的风险是同一个，报一次即可，节点清单列在通知内容里。
            node_spec = self.matrix.spec(chosen)
            if node_spec is not None and node_spec.determinism == DeterminismClass.UNKNOWN.value:
                determinism_concerns[nid] = (chosen, node_spec.determinism)
                determinism_nodes_by_class.setdefault(chosen, []).append(nid)

            graph[nid] = {
                "class_type": chosen,
                "inputs": inputs,
                "_meta": {
                    "title": (node.get("meta") or {}).get("title", kind),
                    "irNodeId": nid,
                    **({"irKind": kind} if kind != chosen else {}),
                },
            }
            chosen_by_node[nid] = chosen

        # 3.5) **补接线 + 产出完整性终检**
        #
        # 先补一遍接线（second pass），再终检。为什么需要两遍：
        # 第一遍按拓扑序逐节点解析输入，此时**排在后面的提供者还没编译出来**。
        # 一个只声明了自身、没有上游声明的节点，就会在第一遍里找不到 IMAGE /
        # CONDITIONING 之类的提供者而留空。等全图构建完再补，提供者必然已在。
        #
        # 补接线之后仍缺的**连线端口**才算真缺陷 —— 那意味着这张图提交给
        # ComfyUI 必然被 `required_input_missing` 拒绝。这是端到端验证
        # 抓出的真实缺陷类别（`CLIPTextEncode.clip` 缺失）。
        #
        # ⚠️ **只查连线端口，不查 widget 端口**：`KSampler.steps` 这类
        # widget 输入缺值时 ComfyUI 会用节点自带默认值，不会失败。
        # 若把它们也算缺陷，"只声明部分参数的 IR"就会被误判为错误 ——
        # 那会逼着每个 IR 写全所有参数，与"IR 只表达语义"的设计相悖。
        for nid in list(graph):
            gnode = graph[nid]
            gspec = self.matrix.spec(gnode["class_type"])
            if gspec is None:
                continue
            self._autowire_required(
                nodes.get(nid, {"id": nid}), gnode["class_type"], gspec,
                gnode["inputs"], graph, nid, notices,
                model_outputs, chosen_by_node,
            )

        incomplete: list[str] = []
        for gid, gnode in graph.items():
            gspec = self.matrix.spec(gnode["class_type"])
            if gspec is None:
                continue
            provided = set(gnode["inputs"])
            for pname, pspec in gspec.inputs_required.items():
                if pname in provided or not pspec.is_link:
                    continue
                incomplete.append(
                    f"{gid}({gnode['class_type']}).{pname} [{pspec.dtype}]"
                )

        if incomplete:
            raise CompileError(
                CompileErrorCode.INCOMPLETE_GRAPH,
                "编译产出的图不完整：以下必需**连线**输入未被填充 —— "
                + "; ".join(incomplete[:8])
                + ("…" if len(incomplete) > 8 else ""),
                detail={
                    "incomplete": incomplete,
                    "reason": ("这些端口在本地校验中不会被发现，"
                               "但提交到真实 ComfyUI 时会被 required_input_missing 拒绝。"
                               "典型成因：上游节点被跳过且未能重接，"
                               "或 IR 未声明该输入而编译器也未能自动注入。"
                               "（widget 型端口缺值不在此列 —— ComfyUI 会用默认值。）"),
                    "remedy": ("补齐缺失的权重文件以恢复上游节点；"
                               "或在 IR 中显式声明该输入；"
                               "或检查依赖链是否完整"),
                },
            )

        if not graph:
            raise CompileError(
                CompileErrorCode.MISSING_REQUIRED_NODE,
                "编译结果为空：所有节点均无可用的目标实现",
            )

        # 3.6) **产出图引用自检**（2026-10-23 审计 M-18）
        #
        # 3.5) 只验「必需端口**有没有被填**」，不验「填进去的连线**指向谁、
        # 指向第几个输出**」。于是两类缺陷能一路流到提交：
        #
        #   · **悬空节点 id** —— 重接兜底指到一个不存在的节点（H-6）
        #   · **越界输出索引** —— 写死 `[n_ckpt, 1]` 而 `UNETLoader` 只有 1 个输出（H-15）
        #
        # 它们在 ComfyUI 那边表现为 `required_input_missing` 或 500，
        # 而归因要重跑一遍才知道。ARCHITECTURE §2.1.2 的要求是
        # 「**编译器必须自证产出的图是完整的**」—— 这正是缺的那一半。
        self._check_graph_refs(graph)

        graph_hash = "sha256:" + hashlib.sha256(
            canonical_json(graph).encode("utf-8")
        ).hexdigest()

        # 被跳过的可选节点所关联的约束：其阈值放宽量需要单独说明，
        # 因为该约束已完全失去执行者（不是"能力变弱"，而是"能力消失"）。
        for cref in sorted(skipped_constraints):
            if cref in adjustments:
                continue
            adjustments[cref] = 0.0
            notices.append(DegradationNotice(
                kind=NoticeKind.THRESHOLD_ADJUSTED, ir_node_id=None,
                severity=Severity.WARNING.value,
                frm="约束有执行者", to="约束失去执行者",
                reason=f"约束 {cref} 依赖的可选能力在目标环境缺失，已无法执行",
                affected_constraints=(cref,),
                impact="该约束不再被校验，产出质量可能下降且不会被门禁拦截",
                ui_hint="安装对应节点包以恢复该约束的执行",
                reversible=True,
            ))

        # 确定性存疑告警：**按 class_type 去重**，每类一条。
        # 逐节点告警会让 60 镜的剧集产出数百条同义通知，淹没真正的问题节点。
        for ctype in sorted(determinism_nodes_by_class):
            affected = sorted(determinism_nodes_by_class[ctype])
            tp = THIRD_PARTY_NODES_IN_USE.get(ctype)
            if tp and tp.get("unreviewed"):
                hint = (f"该节点来自第三方节点包 {tp['pack']}，其失效钩子尚未核实。"
                        f"核实方法：{tp['review_hint']}")
                reason = f"{ctype} 的缓存失效钩子未核实（第三方节点包 {tp['pack']}）"
            else:
                hint = ("① 若确认该节点输出仅由输入决定，可在环境配置中声明 "
                        "determinism=pure 消除本提示；"
                        "② 若它读文件/时间，请确认其声明了 IS_CHANGED")
                reason = ("该节点的缓存失效钩子无法从 /object_info 探测"
                          "（IS_CHANGED / fingerprint_inputs 是类方法，不在 schema 里）")
            notices.append(DegradationNotice(
                kind=NoticeKind.CACHE_KEY_INCOMPLETE, ir_node_id=affected[0],
                severity=Severity.WARNING.value,
                frm=f"{ctype}（确定性未核实）",
                to=f"已标记，涉及 {len(affected)} 个节点",
                reason=reason,
                impact=("若该节点实际读取外部状态而未声明钩子，相同输入可能复用失效缓存 —— "
                        "表现为「以为重跑了其实没重跑」。该风险仅影响本类节点，"
                        "同一 class_type 只报一次"),
                ui_hint=hint,
                reversible=True,
            ))

        return CompileResult(
            graph=graph, notices=_dedupe_notices(notices), drifts=drifts,
            graph_hash=graph_hash, ir_hash=ir_hash,
            catalog_hash=self.matrix.catalog_hash(),
            rule_version=self.rules.version,
            threshold_adjustments={k: v for k, v in sorted(adjustments.items())},
            auto_injected=auto_injected,
            load_image_injections=dict(sorted(load_image_injections.items())),
            required_loaders=sorted(set(self._collect_required_loaders(normalized))),
            determinism_concerns=dict(sorted(determinism_concerns.items())),
        )

    def _collect_required_loaders(self, ir: Mapping[str, Any]) -> list[tuple[str, str]]:
        """编译**前**就能算出的 (class_type, port) 清单 —— 这些端口会收到文件路径。

        用途：`requirements()` 据此提前声明"需要 LoadImage"，
        使"环境缺 LoadImage"在编译前的漂移检测阶段就被发现，
        而不是等到逐节点编译时才报错。
        """
        out: list[tuple[str, str]] = []
        for node in ir.get("nodes", ()):
            rule = self.rules.get(node.get("kind", ""))
            if rule is None:
                continue
            for ir_port, cname in rule.port_map.items():
                src = (node.get("inputs") or {}).get(ir_port)
                has_path = (
                    isinstance(src, Mapping) and "binding" in src
                ) or (isinstance(src, str) and src and "." in src)
                if not has_path:
                    continue
                for ct in rule.class_types:
                    p = self.matrix.spec(ct)
                    if p is not None and (port := p.port(cname)) is not None:
                        if port.dtype in IMAGELIKE_INPUT_DTYPES:
                            out.append((ct, cname))
        return out

    # ---- 约束注册表 ----------------------------------------------------


def _dedupe_notices(notices: Iterable[DegradationNotice]) -> list[DegradationNotice]:
    """按内容去重通知，并保持首次出现顺序。

    去重是必要的：同一轮编译中多个节点可能触发内容完全一致的自动注入/替换通知，
    重复项会污染 UI 与审片报告，也会让"降级计数"这类指标失真。
    """
    seen: set[tuple] = set()
    out: list[DegradationNotice] = []
    for n in notices:
        d = n.as_dict()
        key = (
            d["kind"], d["irNodeId"], d["severity"], d["from"], d["to"],
            d["reason"], tuple(d.get("affectedConstraints", ())),
            canonical_json(d.get("thresholdAdjusted")) if d.get("thresholdAdjusted") else "",
        )
        if key in seen:
            continue
        seen.add(key)
        out.append(n)
    return out
