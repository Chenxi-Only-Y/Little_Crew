"""Compile rules, result records and validation errors."""
from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field
from typing import Any
from typing import Mapping
from typing import Sequence
from little_crew.capability.capability import CapabilityMatrix
from little_crew.capability.capability import Drift
from little_crew.capability.capability import LINK_PORT_DTYPES
from little_crew.capability.capability import PortRequirement
from little_crew.capability.capability import Severity


COMPILE_RULE_VERSION = "little_crew.compile/v1"


# ==========================================================================
# 错误与通知
# ==========================================================================

class CompileErrorCode(str):
    UNKNOWN_KIND = "UNKNOWN_KIND"
    MISSING_REQUIRED_NODE = "MISSING_REQUIRED_NODE"
    DANGLING_REF = "DANGLING_REF"
    PORT_MISMATCH = "PORT_MISMATCH"
    MISSING_BINDING = "MISSING_BINDING"
    CYCLE = "CYCLE"
    PORT_TYPE_CONFLICT = "PORT_TYPE_CONFLICT"
    #: 图能构造出来但**结构不完整**：必需输入未被填充。
    #:
    #: 单独成一类，因为这类失败**本地校验发现不了** —— 只有真实 ComfyUI
    #: 会以 `required_input_missing` 拒绝。端到端验证抓出的缺陷正是这一类，
    #: 所以必须在编译期就拦下（见 compile() 的 3.5) 产出完整性终检）。
    INCOMPLETE_GRAPH = "INCOMPLETE_GRAPH"


@dataclass
class CompileError(Exception):
    code: str
    message: str
    ir_node_id: str | None = None
    detail: Mapping[str, Any] = field(default_factory=dict)

    def __str__(self) -> str:  # pragma: no cover - 展示用
        loc = f" @{self.ir_node_id}" if self.ir_node_id else ""
        return f"[{self.code}]{loc} {self.message}"

    def as_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message,
                "irNodeId": self.ir_node_id, "detail": dict(self.detail)}


class NoticeKind(str):
    DEGRADED = "DEGRADED"                        # 沿降级链替换了实现
    SKIPPED_OPTIONAL = "SKIPPED_OPTIONAL"        # 可选节点无法实现，已跳过
    SUBSTITUTED = "SUBSTITUTED"                  # 端口/取值被替换
    THRESHOLD_ADJUSTED = "THRESHOLD_ADJUSTED"    # 约束阈值随能力变化自动调整
    AUTO_INJECTED = "AUTO_INJECTED"              # 自动补齐了隐含前置节点
    DRIFT_RECORDED = "DRIFT_RECORDED"            # 记录了环境漂移但不阻断
    #: 缓存键不完整 —— 节点可能有未声明的外部依赖，无法判断"重跑是否真的重跑"
    CACHE_KEY_INCOMPLETE = "CACHE_KEY_INCOMPLETE"


@dataclass
class DegradationNotice:
    """降级通知。**必须携带影响评估与修复建议** —— 这是与模板填充的分水岭。"""

    kind: str
    ir_node_id: str | None
    severity: str = Severity.WARNING.value
    frm: str = ""
    to: str = ""
    reason: str = ""
    affected_constraints: tuple[str, ...] = ()
    threshold_adjusted: Mapping[str, Any] | None = None
    impact: str = ""
    ui_hint: str = ""
    reversible: bool = True

    def as_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "kind": self.kind,
            "irNodeId": self.ir_node_id,
            "severity": self.severity,
            "from": self.frm,
            "to": self.to,
            "reason": self.reason,
            "impact": self.impact,
            "uiHint": self.ui_hint,
            "reversible": self.reversible,
        }
        if self.affected_constraints:
            d["affectedConstraints"] = list(self.affected_constraints)
        if self.threshold_adjusted:
            d["thresholdAdjusted"] = dict(self.threshold_adjusted)
        return d


# ==========================================================================
# 端口类型
# ==========================================================================

#: ComfyUI 的端口类型名。IR 的输出端口名**直接沿用这套命名**
#: （``MODEL`` / ``CLIP`` / ``IMAGE`` / ``CONDITIONING`` / ``LATENT`` / ``VAE`` / …），
#: 因此可以用它反查"某个 IR 输出端口产出什么类型"。
#:
#: 这个反查存在的理由：**上游被跳过而需要重接时，必须校验类型是否吻合**。#: 错接会产出语义错误的图（静默错误），留空至少会被 ComfyUI 的必需输入校验拦住
#: （显式失败）—— 两害相权，宁可选后者。
#:
#: ⚠️ **由 `capability.LINK_PORT_DTYPES` 派生，不另写一份**（2026-10-23 审计 H-14）。
#: 两张手工表曾经漂移：`MODEL_PATCH` 只有这里缺、`PHOTOMAKER` 只有那边缺 ——
#: 于是同一个类型在两个方向上各漏一次：漏检完整性、又跳过类型校验。
_KNOWN_PORT_TYPES: frozenset[str] = frozenset(LINK_PORT_DTYPES)


def _as_edge_ref(val: Any) -> tuple[str, int] | None:
    """把 ``[节点id, 输出索引]`` 认出来；不是连线就返回 ``None``。

    只认我们自己构造的形态（长度 2、首元素非空字符串、次元素非负整数）——
    判得宽松会把 widget 的普通列表值误当连线，那会让自检报假警。
    """
    if not isinstance(val, (list, tuple)) or len(val) != 2:
        return None
    tgt, idx = val
    if not isinstance(tgt, str) or not tgt:
        return None
    if isinstance(idx, bool) or not isinstance(idx, int) or idx < 0:
        return None
    return tgt, idx


# ==========================================================================
# 编译规则表
# ==========================================================================

@dataclass(frozen=True)
class CompileRule:
    """一条 kind → ComfyUI 节点 的编译规则。

    字段说明
    --------
    class_types     候选 class_type，按优先级排列（首选在前）
    degrade_to      全部候选都不可用时的降级目标 kind
    port_map        IR 输入端口 -> ComfyUI 输入名
    param_map       IR params 键 -> ComfyUI 输入名
    defaults        编译时补全的默认 widget 值
    output_ports    ComfyUI 输出端口名序列（用于解析 ref 的 outputIndex）
    required        缺失且无降级路径时是否阻断编译
    requires_model_source
                    该节点需要一个上游 MODEL/CLIP 源；缺失时自动注入
                    CheckpointLoaderSimple（解决"用户觉得理所当然而省略"的漏洞）
    adjust_on_degrade
                    被降级替换时，对 params 做的调整（如提高 LoRA 权重补偿身份锁定）
    """

    kind: str
    class_types: tuple[str, ...]
    port_map: Mapping[str, str] = field(default_factory=dict)
    param_map: Mapping[str, str] = field(default_factory=dict)
    param_templates: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    defaults: Mapping[str, Any] = field(default_factory=dict)
    output_ports: tuple[str, ...] = ()
    required: bool = True
    requires_model_source: bool = False
    #: **前置加载器需求**：``{kind: 该加载器提供的输出类型}``。
    #:
    #: 存在的理由：早期规则模型假设"一条规则 = 一个节点"，但真实节点图里存在
    #: **两节点模式** —— 加载器（产出模型/适配器对象）+ 应用器（消费它）。
    #: 典型：``IPAdapterAdvanced`` 需要 ``ipadapter``(IPADAPTER) 输入，
    #: 而该输入**不是模型加载器能提供的**（模型加载器只产出 MODEL/CLIP/VAE）。
    #:
    #: 声明后，编译器会**按需自动注入**该加载器节点并连线 —— 与模型源注入同一机制。
    requires_loader: Mapping[str, str] = field(default_factory=dict)
    degrade_to: str | None = None
    install_hint: str = ""
    adjust_on_degrade: Mapping[str, Any] = field(default_factory=dict)
    #: 该 kind 的约束若依赖此节点，降级时阈值放宽量
    constraint_threshold_relax: Mapping[str, float] = field(default_factory=dict)
    seeded: bool = False


class CompileRuleTable:
    """规则表。以声明式映射实现，与具体 ComfyUI 版本解耦。"""

    def __init__(self, rules: Sequence[CompileRule], *, version: str = COMPILE_RULE_VERSION) -> None:
        self.version = version
        self._rules: dict[str, CompileRule] = {r.kind: r for r in rules}

    def get(self, kind: str) -> CompileRule | None:
        return self._rules.get(kind)

    def kinds(self) -> list[str]:
        return sorted(self._rules)

    # ---- 需求生成 ------------------------------------------------------

    #: IR 语义输出端口名 -> ComfyUI 端口类型。用于在编译前精确校验端口类型。
    IR_OUTPUT_DTYPES: Mapping[str, str] = {
        "MODEL": "MODEL", "CLIP": "CLIP", "VAE": "VAE",
        "CONDITIONING": "CONDITIONING", "LATENT": "LATENT", "IMAGE": "IMAGE",
        "AUDIO": "AUDIO", "MASK": "MASK",
    }

    def requirements(
        self,
        ir: Mapping[str, Any],
        *,
        matrix: CapabilityMatrix | None = None,
        files_by_port: Mapping[str, tuple[str, ...]] | None = None,
    ) -> dict[str, PortRequirement]:
        """由规则表 + IR 推导出"本次编译对环境的要求"，交给能力矩阵做漂移检测。

        这里不实际编译，只声明需求 —— 因此可以在**编译前**就把环境问题报出来。

        关键设计：``class_types`` 是**备选**而非并列需求。若把每个备选都当作独立
        需求，则"任一备选缺失"都会误判为阻断 —— 这会让降级链完全失效。
        因此本方法按 kind 分组，并在提供 ``matrix`` 时**解析出实际会被选中的那一个**
        class_type，只对它声明需求；若全部备选都不可用，则把该 kind 的首选报告为缺失，
        由编译器的降级链接手。

        ``files_by_port``：端口名 -> 该端口需要的文件值（如 LoRA 文件名）。
        只挂到**确实拥有该端口**的 class_type 上，避免在无关节点上误报文件缺失。
        """
        files_by_port: dict[str, tuple[str, ...]] = dict(files_by_port or {})

        # kind -> {rule, nodes}
        grouped: dict[str, dict[str, Any]] = {}
        for node in ir.get("nodes", []):
            rule = self.get(node["kind"])
            if rule is None:
                continue
            slot = grouped.setdefault(rule.kind, {"rule": rule, "nodes": []})
            slot["nodes"].append(node)

        reqs: dict[str, PortRequirement] = {}

        for kind in sorted(grouped):
            slot = grouped[kind]
            rule: CompileRule = slot["rule"]
            nodes: list[Mapping[str, Any]] = slot["nodes"]
            candidates: tuple[str, ...] = rule.class_types

            # 解析实际选中的实现（沿降级链预演）与**生效规则**
            if matrix is not None:
                chosen, _degraded, eff_rule = self._resolve_target_kind(rule, matrix, self)
            else:
                chosen, eff_rule = (candidates[0] if candidates else None), rule

            ports: dict[str, str] = {}
            enums: dict[str, tuple[str, ...]] = {}
            # 注意：eff_rule 为 None 表示"全部候选与降级链都不可用"。
            # 此时仍必须算出需求，否则能力矩阵无法报告"这个可选能力缺失"。
            # 因此用源规则兜底 —— 需求的用途是**描述期望**，不是描述现实。
            for node in nodes:
                dyn_ports, dyn_enums = self._dynamic_requirements(eff_rule or rule, node)
                ports.update(dyn_ports)
                for k, v in dyn_enums.items():
                    enums[k] = tuple(sorted(set(enums.get(k, ())) | set(v)))

            # 只对选中的 class_type 声明需求；无可用实现时报告首选（触发降级/阻断判定）
            targets: tuple[str, ...] = (chosen,) if chosen else (candidates[:1] or (kind,))

            for ct in targets:
                # 文件型需求只挂到真正拥有该端口的节点上
                ct_files = {p: v for p, v in files_by_port.items() if p in ports}
                if ct in reqs:
                    prev = reqs[ct]
                    merged_files = dict(prev.files)
                    for p, v in ct_files.items():
                        merged_files[p] = tuple(sorted(set(merged_files.get(p, ())) | set(v)))
                    reqs[ct] = PortRequirement(
                        ports={**prev.ports, **ports},
                        enums={**prev.enums, **enums},
                        files=merged_files,
                        required=prev.required or rule.required,
                        install_hint=prev.install_hint or rule.install_hint,
                    )
                else:
                    reqs[ct] = PortRequirement(
                        ports=ports, enums=enums, files=ct_files,
                        required=rule.required, install_hint=rule.install_hint,
                    )
        return reqs

    #: kind -> {ComfyUI 输入名: 期望端口类型}。连接端口由 IR 上游输出类型决定，
    #: 此表用于在编译前就校验端口类型是否匹配（不必等到编译）。
    OUTPUT_DTYPE_BY_PORT: Mapping[str, Mapping[str, str]] = {
        "prompt.text": {"clip": "CLIP", "text": "STRING"},
        "prompt.negative": {"clip": "CLIP", "text": "STRING"},
        "style.bible": {"clip": "CLIP", "text": "STRING"},
        "identity.lora": {"model": "MODEL", "clip": "CLIP", "lora_name": ""},
        "identity.reference": {"model": "MODEL", "image": "IMAGE"},
        "composition.controlnet": {"positive": "CONDITIONING", "negative": "CONDITIONING",
                                   "control_net": "CONTROL_NET", "image": "IMAGE"},
        "latent.from_image": {"pixels": "IMAGE", "vae": "VAE"},
        "sample.ksampler": {"model": "MODEL", "positive": "CONDITIONING",
                            "negative": "CONDITIONING", "latent_image": "LATENT"},
        "decode.vae": {"samples": "LATENT", "vae": "VAE"},
        "io.save_image": {"images": "IMAGE"},
        "video.i2v": {"image": "IMAGE", "model": "MODEL"},
        "video.ref2v": {"image": "IMAGE", "model": "MODEL"},
        "perf.sage_attention": {"model": "MODEL"},
        "prompt.fuse": {"conditioning_to": "CONDITIONING", "conditioning_from": "CONDITIONING"},
        "model.checkpoint": {"ckpt_name": ""},
        "latent.empty": {"width": "INT", "height": "INT", "batch_size": "INT"},
        "audio.tts": {"text": "STRING", "voice": ""},
    }

    def _dynamic_requirements(
        self, rule: CompileRule, node: Mapping[str, Any],
    ) -> tuple[dict[str, str], dict[str, tuple[str, ...]]]:
        """从单个节点的实际取值推导需求（端口 + 枚举取值）。

        注意：``param_map`` 的**键是 IR 参数名，值是 ComfyUI 输入名**。
        需求必须用**值**（ComfyUI 输入名）声明 —— 用键会得到
        "节点上不存在输入端口 sampler" 这类假漂移。
        """
        ports: dict[str, str] = {}
        enums: dict[str, tuple[str, ...]] = {}

        # 连接端口：类型由 OUTPUT_DTYPE_BY_PORT 声明
        dtype_by_port = self.OUTPUT_DTYPE_BY_PORT.get(rule.kind, {})
        for cname in rule.port_map.values():
            ports.setdefault(cname, dtype_by_port.get(cname, ""))
        # widget 端口：默认值字段名即 ComfyUI 输入名
        for pname in rule.defaults:
            ports.setdefault(pname, dtype_by_port.get(pname, ""))
        # 参数映射值（ComfyUI 输入名）
        for cname in rule.param_map.values():
            ports.setdefault(cname, dtype_by_port.get(cname, ""))
        for cname in rule.param_templates.values():
            ports.setdefault(cname, dtype_by_port.get(cname, ""))

        params = node.get("params") or {}
        # 枚举取值：参数值映射到 ComfyUI 输入名后声明
        for pkey, cname in rule.param_map.items():
            val = params.get(pkey)
            if isinstance(val, str) and cname.endswith("_name"):
                enums[cname] = tuple(sorted(set(enums.get(cname, ())) | {val}))

        return ports, enums

    def _resolve_target_kind(
        self,
        rule: CompileRule,
        matrix: CapabilityMatrix,
        rules: "CompileRuleTable",
    ) -> tuple[str | None, str | None, CompileRule | None]:
        """在不实际编译的前提下，预演"会选中哪个 class_type、是否会降级、生效规则是谁"。

        与 ComfyCompiler._select_class_type 保持同一逻辑，但不产生通知对象。
        """
        chosen = matrix.first_available(rule.class_types)
        if chosen is not None:
            return chosen, None, rule
        target = rule.degrade_to
        seen: set[str] = set()
        while target and target not in seen:
            seen.add(target)
            t_rule = rules.get(target)
            if t_rule is None:
                break
            alt = matrix.first_available(t_rule.class_types)
            if alt is not None:
                return alt, rule.kind, t_rule
            target = t_rule.degrade_to
        return None, None, None


#: 平台内置规则表。新增模型/节点只需在此追加规则，不改编译器代码。
DEFAULT_RULES: tuple[CompileRule, ...] = (
    # ---- 前置：模型源 ----------------------------------------------------
    CompileRule(
        kind="model.checkpoint",
        class_types=("CheckpointLoaderSimple", "CheckpointLoader"),
        port_map={},
        param_map={"ckpt_name": "ckpt_name"},
        # ⚠️ 文件名必须与**官方发布名逐字一致**。
        #
        # 这里曾写成 `sdxl_base_1.0.safetensors`（社区简写，去掉了 `sd_xl_` 前缀）——
        # 那是错的：ComfyUI 的 `ckpt_name` 是**枚举**，按磁盘上的真实文件名匹配，
        # 不做任何模糊匹配。错一个字符就是 `FILE_MISSING` 硬阻断。
        #
        # 官方名（HuggingFace 与 ModelScope 一致，文件内嵌 `modelspec.title`
        # 亦为 "Stable Diffusion XL 1.0 Base"）：
        #     sd_xl_base_1.0.safetensors
        defaults={"ckpt_name": "sd_xl_base_1.0.safetensors"},
        output_ports=("MODEL", "CLIP", "VAE"),
        required=True,
        install_hint="CheckpointLoaderSimple 为 ComfyUI 内置节点，缺失说明安装异常",
    ),
    # ---- 模型源（分离加载）：Z-Image --------------------------------------
    #
    # ⚠️ **这是一条独立 kind，不是 `model.checkpoint` 的候选补充。**
    #
    # 原因：Z-Image 在 ComfyUI 里是**分离加载** —— 它没有"一个 checkpoint
    # 包含全部"的形态，而是三个节点各管一段：
    #
    #     UNETLoader  -> MODEL
    #     CLIPLoader  -> CLIP      （type="qwen_image"，Z-Image 归在 Qwen-Image 架构）
    #     VAELoader   -> VAE
    #
    # 而 `model.checkpoint` 的候选只能是**都能被同一个 IR 节点参数化**的加载器
    # （它们读 `ckpt_name`）。把 UNETLoader 塞进那条规则的候选列表里，
    # 会得到一个"能选中但参数名对不上"的假支持。
    #
    # **这是"一条规则 = 一个节点"这一假设第三次成为阻碍**
    # （前两次：IPAdapter 与 ModelPatchLoader 的"加载器 + 应用器"模式）。
    # 解法与那两次一致：把多节点模式显式声明出来（这里是 `requires_loader`），
    # 由编译器负责注入与接线 —— 而不是让一条规则硬扛三个节点。
    CompileRule(
        kind="model.source_zimage",
        class_types=("UNETLoader",),
        port_map={},
        param_map={"unet_name": "unet_name"},
        defaults={"unet_name": "", "weight_dtype": "default"},
        output_ports=("MODEL",),
        required=False,
        #: 分离加载：CLIP 与 VAE 各需一个独立加载器
        requires_loader={
            "model.zimage_clip": "CLIP",
            "model.zimage_vae": "VAE",
        },
        install_hint="UNETLoader 为 ComfyUI 内置节点",
    ),
    CompileRule(
        kind="model.zimage_clip",
        class_types=("CLIPLoader",),
        port_map={},
        param_map={"clip_name": "clip_name", "type": "type"},
        #: Z-Image 的文本编码器是 Qwen3-4B，ComfyUI 里对应 `qwen_image` 类型。
        #  实测确认：`ZImageFunControlnet` 继承自 `QwenImageDiffsynthControlnet`。
        defaults={"clip_name": "", "type": "qwen_image"},
        output_ports=("CLIP",),
        required=False,
        install_hint="CLIPLoader 为 ComfyUI 内置节点",
    ),
    CompileRule(
        kind="model.zimage_vae",
        class_types=("VAELoader",),
        port_map={},
        param_map={"vae_name": "vae_name"},
        defaults={"vae_name": ""},
        output_ports=("VAE",),
        required=False,
        install_hint="VAELoader 为 ComfyUI 内置节点",
    ),
    # ---- 提示词 ---------------------------------------------------------
    CompileRule(
        kind="prompt.text",
        class_types=("CLIPTextEncode", "BNK_CLIPTextEncodeAdvanced"),
        port_map={"clip": "clip"},
        param_map={"text": "text"},
        defaults={"text": ""},
        output_ports=("CONDITIONING",),
        required=True,
    ),
    CompileRule(
        kind="prompt.negative",
        class_types=("CLIPTextEncode",),
        port_map={"clip": "clip"},
        param_map={"text": "text"},
        defaults={"text": ""},
        output_ports=("CONDITIONING",),
        required=True,
    ),
    # ---- 身份锁定：LoRA（MODEL+CLIP 双输出版） ---------------------------
    # ---- 身份锁定：LoRA（MODEL+CLIP 双输出版） ---------------------------
    #
    # ⚠️ `required=False` 是**刻意的**，理由与硬件实测约束直接相关：
    #
    #   角色 LoRA 需要训练。本机 Z-Image 的 fp32 底模需 **22.93 GB 内存**，
    #   而本机只有 **15.8 GB** —— 因此**无法训练角色 LoRA**。
    #   若把 `identity.lora` 标为必需，就等于"平台在这台机器上永远无法出片"，
    #   哪怕参考图（identity.reference）路径完全可用。
    #
    #   所以它必须是**可降级**的：
    #     有 LoRA  -> 用它（身份锁定最强）
    #     无 LoRA  -> 沿 identity.reference（参考图）路径降级，并发显式降级通知
    #
    #   对应地，文件缺失的判定也区分了必需/可选（见 compile() 的 soft_blockers）：
    #   可选规则缺文件是**降级信号**，不是错误。
    CompileRule(
        kind="identity.lora",
        class_types=("LoraLoader",),
        port_map={"model": "model", "clip": "clip"},
        param_map={"lora_name": "lora_name", "strength": "strength_model"},
        defaults={"strength_model": 0.75, "strength_clip": 0.75},
        output_ports=("MODEL", "CLIP"),
        required=False,
        requires_model_source=True,
        degrade_to="identity.lora_model_only",
        install_hint=("LoraLoader 为 ComfyUI 内置节点。若本机无法训练角色 LoRA"
                      "（显存/内存不足），可只用参考图路径，身份锁定强度下降"),
        constraint_threshold_relax={"identity_similarity": 0.10},
    ),
    # 仅改 MODEL 的 LoRA 变体。**契约与上一档不同**：无 clip 输入、无 CLIP 输出，
    # 故必须是独立 kind —— 混在同一 kind 会编译出类型错位的图。
    CompileRule(
        kind="identity.lora_model_only",
        class_types=("LoraLoaderModelOnly",),
        port_map={"model": "model"},
        param_map={"lora_name": "lora_name", "strength": "strength_model"},
        defaults={"strength_model": 0.75},
        output_ports=("MODEL",),
        required=False,
        requires_model_source=True,
        install_hint="LoraLoaderModelOnly 为 ComfyUI 内置节点",
    ),
    # ---- 文件加载：把资产路径变成张量 ------------------------------------
    #
    # 为什么必须有这条规则：
    #   IPAdapterAdvanced.image 的端口类型是 **IMAGE**（张量），不是文件路径。
    #   IR 的 bindings 里存的是路径字符串，**必须经 LoadImage 转换**。
    #   早期版本把路径字符串直接塞进 IMAGE 端口 —— 编译"成功"但真实执行必报错。
    #   这是能力矩阵（端口类型）本应拦住、却因守卫缺失而漏掉的缺陷。
    #
    # 附带收益：LoadImage 自带 IS_CHANGED（对文件内容做 sha256），
    #   因此锚点图换版时 ComfyUI 会**自动重算**下游 —— 与我们的产物时效清单天然互补。
    CompileRule(
        kind="image.file",
        class_types=("LoadImage", "LoadImageOutput"),
        port_map={},
        param_map={"image": "image"},
        defaults={"image": ""},
        output_ports=("IMAGE", "MASK"),
        required=True,
        install_hint="LoadImage 为 ComfyUI 内置节点，缺失说明安装异常",
    ),
    # ---- 控制信号预处理：模糊 --------------------------------------------
    #
    # **为什么模糊能改善白模控制**（实测，见 CHANGELOG alpha.21）：
    # 白模的实心剪影**带内部明暗**，模型会去**描摹骨架的内部细节**
    # （手臂、腿的精确位置），人物因此被驯化成骨架形 —— 就是"完全不像人"。
    # 高斯模糊抹掉内部结构，只留"**这一团是中景偏左的一个人，这么大**"，
    # 形状细节交还给图像模型。**定位信息保住，外观自由度还给模型。**
    #
    # **为什么做成图节点而不是平台侧预处理**：
    #   · 图节点 -> `blur_radius` **自动进入 IR 哈希**，
    #     改模糊半径必然重渲（平台侧预处理则需要额外维护一份参数哈希，
    #     漏了就是"改了参数却命中旧缓存"，而那是无法察觉的）
    #   · 图里看得见做了什么，可追溯
    CompileRule(
        kind="composition.image_blur",
        class_types=("ImageBlur",),
        port_map={"image": "image"},
        param_map={"blur_radius": "blur_radius", "sigma": "sigma"},
        #: 半径 18px @832×480 是实测的平衡点（见 p3_shape_compare.png）；
        #: `sigma` 是高斯标准差，ComfyUI 用它控制衰减。
        defaults={"blur_radius": 18, "sigma": 5.0},
        output_ports=("IMAGE",),
        required=False,
        install_hint="ImageBlur 为 ComfyUI 内置节点，缺失说明安装异常",
    ),
    # ---- 空间控制：Z-Image Fun ControlNet --------------------------------
    #
    # ⚠️ **契约与上面的 `composition.controlnet` 完全不同，必须是独立 kind。**
    #
    #   composition.controlnet        : {positive, negative, control_net, image}
    #                                   -> (CONDITIONING, CONDITIONING)   条件补丁
    #   composition.zimage_controlnet : {model, model_patch, vae, image}
    #                                   -> MODEL                          模型补丁
    #
    # 前者**补条件**，后者**补模型**。混在一个 kind 里会编译出类型错位的图
    # —— 与 `identity.lora` / `identity.lora_model_only` 分家是同一理由。
    #
    # 它还是"加载器 + 应用器"两节点模式的又一例：
    # `ZImageFunControlnet` 需要 `model_patch`(MODEL_PATCH)，
    # 而该类型**不是模型加载器能提供的** —— 由 `composition.model_patch` 提供。
    #
    # 实测依据（2026-10-12，真机跑通）：
    #   白模 Gray 序列 → 本节点 → 机位与姿态跟随白模；
    #   同提示词同种子只换白模，相对基线平均绝对差 35.6~37.8（阈值 8）
    CompileRule(
        kind="composition.zimage_controlnet",
        class_types=("ZImageFunControlnet",),
        # ⚠️ 端口取舍依据**真机抓取的签名**（ComfyUI 0.39.0 的 /object_info）：
        #     required : model(MODEL) model_patch(MODEL_PATCH) vae(VAE) strength(FLOAT)
        #     optional : image(IMAGE) inpaint_image(IMAGE) mask(MASK)
        #                start_percent(FLOAT) end_percent(FLOAT)
        #
        # ⚠️⚠️ **`port_map` 不是"必需端口表"，而是"IR 端口 -> ComfyUI 端口的完整映射表"。**
        #
        # 这里踩过一个代价很高的坑：既然 `image` 在真机里是**可选**的，
        # 就把它从 `port_map` 里删掉了 —— 想表达"它不是必需的"。
        # 但 `_resolve_inputs` **只遍历 `port_map`**：
        #   · 不在 port_map 里 -> IR 声明的连线**被静默丢弃**
        # 后果是产出的图里 `ZImageFunControlnet` **根本没有 image 输入**，
        # 于是 ControlNet 什么都不做 —— 生成结果与"完全不加控制"**逐像素相同**。
        # 而本地编译不报错、图看起来完整、通知也说"已接线"。
        #
        # **"可选"的表达方式是 `required=False` 与 defaults，不是从 port_map 里删。**
        port_map={"model": "model", "vae": "vae",
                  "image": "image",
                  "start_percent": "start_percent",
                  "end_percent": "end_percent"},
        param_map={"strength": "strength"},
        defaults={"strength": 1.0},
        output_ports=("MODEL",),
        required=False,
        requires_model_source=True,
        #: 本规则的实现还需要一个前置加载器节点（kind -> 该加载器的输出类型）
        requires_loader={"composition.model_patch": "MODEL_PATCH"},
        #: **不设降级目标** —— 空间控制没有"退一步还能用"的替代品。
        #  没有 ControlNet 就退化成纯文生图，那是**功能缺失**而不是降级，
        #  如实报缺比假装降级更诚实（`required=False` 已允许整体不放它）。
        degrade_to=None,
        constraint_threshold_relax={"camera_consistency": 0.10},
        install_hint=("ZImageFunControlnet 为 ComfyUI 内置节点。"
                      "缺失说明安装异常"),
    ),
    # Z-Image ControlNet 的权重加载器。
    #
    # ⚠️ 权重放 **`models/model_patches/`**，不是 `controlnet/`
    #   —— 它的类型是 MODEL_PATCH，且 ComfyUI 按张量键
    #   `control_all_x_embedder.2-1.weight` 识别为
    #   "alipai z image fun controlnet"（见 nodes_model_patch.py:271）。
    #
    # `name` 走 **defaults 而非 port** —— 与 `identity.ipadapter` 的 `preset` 同型：
    # 权重是否存在由部署方保证，**不参与本地文件校验**。
    # 这样也避免了 `FILE_MISSING` 在没装权重的机器上硬阻断整条链。
    CompileRule(
        kind="composition.model_patch",
        class_types=("ModelPatchLoader",),
        port_map={},
        param_map={"name": "name"},
        #: 空串会被 `_inject_required_loaders` 用 `default_model_patch`
        #: 填上（见 ComfyCompiler 构造参数）。
        defaults={"name": ""},
        output_ports=("MODEL_PATCH",),
        required=False,
        install_hint="ModelPatchLoader 为 ComfyUI 内置节点",
    ),
    # ---- 身份锁定：参考图注入（可降级为 LoRA） ---------------------------
    #
    # ⚠️ 候选的**契约不变量**：本规则的 port_map 假设候选都接受
    #    `model`(MODEL) + `image`(IMAGE) 并输出 **MODEL**。
    #
    #    早期版本把 `ReferenceLatent` 也列为候选 —— 那是**错误的**：
    #      ReferenceLatent 输出 CONDITIONING（不是 MODEL），
    #      且只有 `conditioning`(CONDITIONING) + `latent`(LATENT) 两个输入，
    #      **既没有 model 也没有 image 端口**。
    #
    #    为什么测试没发现：夹具里 IPAdapter 存在，规则总命中第一候选，
    #    `ReferenceLatent` 从未被选中。**真实环境才暴露**（本地未装 IPAdapter，
    #    于是降级到第三候选，产出一张类型完全错位的图）。
    #
    #    由此新增两条防线（见 `_validate_rule_invariants` 与
    #    `capability.CapabilityMatrix.detect_rule_signature_conflicts`）。
    CompileRule(
        kind="identity.reference",
        class_types=("IPAdapterAdvanced", "IPAdapterUnifiedLoader"),
        # `ipadapter` 是 IPAdapterAdvanced 的**必需**输入，但它由另一个节点提供
        # （见 `identity.ipadapter` 规则）。这里声明映射关系，
        # 由编译器**按需自动注入加载器**——与模型源注入同一机制。
        port_map={"model": "model", "image": "image"},
        param_map={"weight": "weight", "weight_type": "weight_type"},
        defaults={"weight": 0.65, "weight_type": "linear"},
        output_ports=("MODEL",),
        required=False,
        requires_model_source=True,
        #: 本规则的实现还需要一个前置加载器节点（kind -> 该加载器的输出类型）
        requires_loader={"identity.ipadapter": "IPADAPTER"},
        degrade_to="identity.lora",
        install_hint="安装 ComfyUI_IPAdapter_plus 以恢复完整身份锁定强度",
        adjust_on_degrade={"strength_model": 0.90, "strength_clip": 0.90},
        constraint_threshold_relax={"identity_similarity": 0.08},
    ),
    # IPAdapter 模型加载器。存在的理由：`IPAdapterAdvanced` 需要 `ipadapter`
    # (IPADAPTER) 输入，而该输入**不是模型加载器能提供的**（它产出 MODEL/CLIP/VAE）。
    #
    # 这暴露了早期规则模型的一个结构性局限：**"一条规则 = 一个节点"** 的假设
    # 对"加载器 + 应用器"这类两节点模式不成立。此规则即该模式的补全。
    CompileRule(
        kind="identity.ipadapter",
        class_types=("IPAdapterUnifiedLoader", "IPAdapterModelLoader"),
        port_map={"model": "model"},
        param_map={"preset": "preset"},
        defaults={"preset": "PLUS (high strength)"},
        output_ports=("MODEL", "IPADAPTER"),
        required=False,
        requires_model_source=True,
        install_hint="安装 ComfyUI_IPAdapter_plus 及其 IPAdapter 权重",
    ),
    # ---- 构图锁定（Sketch-Lock） ----------------------------------------
    #
    # 两档的**元数不同**：Advanced 输出 (positive, negative) 两个 CONDITIONING，
    # 基础版输出单个 CONDITIONING 且只接受一个 conditioning 输入。
    # 这是真实语义差异，不能混在一个 kind 里。
    CompileRule(
        kind="composition.controlnet",
        class_types=("ControlNetApplyAdvanced",),
        port_map={"positive": "positive", "negative": "negative",
                  "control_net": "control_net", "image": "image"},
        param_map={"strength": "strength"},
        defaults={"strength": 0.8},
        output_ports=("CONDITIONING", "CONDITIONING"),
        required=False,
        degrade_to="composition.controlnet_basic",
        install_hint="ControlNetApplyAdvanced 为 ComfyUI 内置节点",
    ),
    CompileRule(
        kind="composition.controlnet_basic",
        class_types=("ControlNetApply",),
        port_map={"positive": "conditioning",
                  "control_net": "control_net", "image": "image"},
        param_map={"strength": "strength"},
        defaults={"strength": 0.8},
        output_ports=("CONDITIONING",),
        required=False,
        install_hint="ControlNetApply 为 ComfyUI 内置节点",
    ),
    # ---- 潜空间 ---------------------------------------------------------
    CompileRule(
        kind="latent.empty",
        class_types=("EmptyLatentImage", "EmptySD3LatentImage"),
        param_map={"width": "width", "height": "height", "batch_size": "batch_size"},
        defaults={"width": 768, "height": 1344, "batch_size": 1},
        output_ports=("LATENT",),
        required=True,
    ),
    CompileRule(
        kind="latent.from_image",
        class_types=("VAEEncode",),
        port_map={"pixels": "pixels", "vae": "vae"},
        output_ports=("LATENT",),
        required=True,
    ),
    # ---- 采样（核心，不可降级） ------------------------------------------
    #
    # KSampler 与 KSamplerAdvanced **参数契约不同**：
    #   KSampler          : seed, denoise
    #   KSamplerAdvanced  : noise_seed, add_noise, start_at_step, end_at_step,
    #                       return_with_leftover_noise（**没有 denoise**）
    # 混为一个 kind 会让 seed/denoise 映射到不存在的端口。故拆开并用 degrade_to 串联。
    CompileRule(
        kind="sample.ksampler",
        class_types=("KSampler",),
        port_map={"model": "model", "positive": "positive",
                  "negative": "negative", "latent_image": "latent_image"},
        param_map={"steps": "steps", "cfg": "cfg", "sampler": "sampler_name",
                   "scheduler": "scheduler", "denoise": "denoise"},
        defaults={"steps": 20, "cfg": 5.5, "sampler_name": "dpmpp_2m",
                  "scheduler": "karras", "denoise": 1.0, "seed": 0},
        output_ports=("LATENT",),
        required=True,
        seeded=True,
        degrade_to="sample.ksampler_advanced",
        install_hint="KSampler 为 ComfyUI 内置节点，缺失说明安装异常",
    ),
    CompileRule(
        kind="sample.ksampler_advanced",
        class_types=("KSamplerAdvanced",),
        port_map={"model": "model", "positive": "positive",
                  "negative": "negative", "latent_image": "latent_image"},
        # 参数名不同：种子走 noise_seed，且无 denoise
        param_map={"steps": "steps", "cfg": "cfg", "sampler": "sampler_name",
                   "scheduler": "scheduler", "seed": "noise_seed"},
        defaults={"steps": 20, "cfg": 5.5, "sampler_name": "dpmpp_2m",
                  "scheduler": "karras",
                  "add_noise": "enable", "start_at_step": 0, "end_at_step": 10000,
                  "return_with_leftover_noise": "disable"},
        output_ports=("LATENT",),
        required=False,
        seeded=False,   # 种子由 param_map 直接映射，无需派生注入
        install_hint="KSamplerAdvanced 为 ComfyUI 内置节点",
    ),
    # ---- 解码 -----------------------------------------------------------
    CompileRule(
        kind="decode.vae",
        class_types=("VAEDecode",),
        port_map={"samples": "samples", "vae": "vae"},
        output_ports=("IMAGE",),
        required=True,
    ),
    # ---- 保存 -----------------------------------------------------------
    CompileRule(
        kind="io.save_image",
        class_types=("SaveImage",),
        port_map={"images": "images"},
        param_map={"filename_prefix": "filename_prefix"},
        defaults={"filename_prefix": "Little Crew"},
        output_ports=(),
        required=True,
    ),
    # ---- 视频 -----------------------------------------------------------
    #
    # 这里刻意**分成三个 kind**，而不是把三个节点塞进一个候选列表。
    #
    # 原因（真实环境核实所得）：这三种节点是**三种不同的架构**，端口契约毫无共同点：
    #
    #   WanImageToVideo         两阶段：吃 positive/negative CONDITIONING + vae，
    #                           吐 (positive, negative, latent) 三个输出
    #   MiniMaxH3ImageToVideo   一体化：吃 clip + vae + prompt 字符串，
    #                           吐 (positive, latent) 两个输出，图像输入走 optional
    #   SVD_img2vid_Conditioning 吃 clip_vision + init_image + motion_bucket_id，
    #                           吐三个输出
    #
    # 把它们混在一个 kind 里，任何"最小公倍数"式的 port_map 都会在真机上错位。
    # 正确做法：**每个架构一个 kind**，用 `degrade_to` 串联成降级链。
    #
    # 注：本机（未装任何视频权重）三者**节点都在**，因此编译能过、
    #     但执行期会因缺权重而失败 —— 这是预期的，由 runtime 层的检查点与
    #     失败码处理，不属于编译层的职责。
    CompileRule(
        kind="video.i2v",
        class_types=("WanImageToVideo",),
        port_map={"positive": "positive", "negative": "negative", "vae": "vae",
                  "image": "start_image"},
        param_map={"frames": "length", "width": "width", "height": "height",
                   "batch_size": "batch_size"},
        defaults={"length": 81, "width": 832, "height": 480, "batch_size": 1},
        output_ports=("CONDITIONING", "CONDITIONING", "LATENT"),
        required=False,
        degrade_to="video.i2v_h3",
        install_hint="安装 Wan 视频节点包（WanImageToVideo 为 ComfyUI 内置）",
    ),
    CompileRule(
        kind="video.i2v_h3",
        class_types=("MiniMaxH3ImageToVideo",),
        port_map={"clip": "clip", "vae": "vae", "image": "first_frame"},
        param_map={"prompt": "prompt", "frames": "length",
                   "width": "width", "height": "height"},
        defaults={"length": 124, "width": 768, "height": 1344, "prompt": ""},
        output_ports=("CONDITIONING", "LATENT"),
        required=False,
        degrade_to="video.i2v_svd",
        install_hint="安装 Comfy-Org/MiniMax-H3 节点与权重",
    ),
    CompileRule(
        kind="video.i2v_svd",
        class_types=("SVD_img2vid_Conditioning",),
        port_map={"clip_vision": "clip_vision", "image": "init_image", "vae": "vae"},
        param_map={"frames": "video_frames", "width": "width", "height": "height",
                   "fps": "fps"},
        defaults={"video_frames": 25, "width": 1024, "height": 576, "fps": 6,
                  "motion_bucket_id": 127, "augmentation_level": 0.0},
        output_ports=("CONDITIONING", "CONDITIONING", "LATENT"),
        required=False,
        install_hint="SVD_img2vid_Conditioning 为 ComfyUI 内置节点，需 SVD 权重",
    ),
    # ⚠️ 已知能力缺口（真实环境核实所得，**尚未打通**）
    #
    # MiniMaxH3ReferenceToVideo 的参考图输入是 `ref_images`，类型为
    # **COMFY_AUTOGROW_V3** —— 一种**动态端口**，可挂任意数量的参考图，
    # 另有 `ref_videos` / `ref_audios` / `ref_video_audios` 三类动态输入。
    #
    # 而本平台 IR 目前的 `bindings.CHAR-xxxx.anchorSet.front` 表达的是
    # **单一参考图**。二者不匹配，因此本规则**暂时不能声明 image 映射** ——
    # 否则会编译出一张把单图塞进动态端口的错图。
    #
    # 打通它需要 IR 侧先支持"多参考资产"（见 docs/01 §3.3 binding 定义），
    # 属独立工作项。在那之前，本 kind 在环境缺 ref2v 时会沿 degrade_to 降级，
    # 而在环境有 ref2v 时会因缺少必需输入而**在编译期被端口校验拦下**（而非静默出错）。
    CompileRule(
        kind="video.ref2v",
        class_types=("MiniMaxH3ReferenceToVideo",),
        port_map={"clip": "clip", "vae": "vae"},
        param_map={"prompt": "prompt", "frames": "length",
                   "width": "width", "height": "height"},
        defaults={"length": 124, "width": 768, "height": 1344, "prompt": "",
                  "ref_image_size": "match"},
        output_ports=("CONDITIONING", "LATENT"),
        required=False,
        degrade_to="video.i2v_h3",
        install_hint="需要 MiniMax H3 Ref2VA 权重与节点；缺失时身份锁定强度下降",
        constraint_threshold_relax={"identity_similarity": 0.10},
    ),
    # ---- 音频 -----------------------------------------------------------
    CompileRule(
        kind="audio.tts",
        class_types=("QwenTTSNode", "GPTSoVITSNode", "EdgeTTSNode"),
        param_map={"text": "text", "voice": "voice", "speed": "speed"},
        defaults={"speed": 1.0},
        output_ports=("AUDIO",),
        required=False,
        install_hint="安装 TTS 节点包（Qwen-TTS / GPT-SoVITS / Edge-TTS）",
    ),
    # ---- 性能 -----------------------------------------------------------
    CompileRule(
        kind="perf.sage_attention",
        class_types=("MiniMaxH3MemoryEfficientSageAttentionPatch", "SageAttentionPatch"),
        port_map={"model": "model"},
        output_ports=("MODEL",),
        required=False,
        install_hint="安装 SageAttention 加速节点（可选，仅影响速度）",
    ),
    CompileRule(
        kind="style.bible",
        class_types=("CLIPTextEncode",),
        port_map={"clip": "clip"},
        param_map={"text": "text"},
        defaults={"text": ""},
        output_ports=("CONDITIONING",),
        required=False,
    ),
    CompileRule(
        kind="script.beat",
        class_types=("CLIPTextEncode",),      # 占位：语义节点，实际由上游 Agent 展开
        param_map={"text": "text"},
        defaults={"text": ""},
        output_ports=("CONDITIONING",),
        required=False,
    ),
    CompileRule(
        kind="prompt.fuse",
        class_types=("ConditioningConcat",),
        port_map={"conditioning_1": "conditioning_to",
                  "conditioning_2": "conditioning_from"},
        output_ports=("CONDITIONING",),
        required=False,
        degrade_to="prompt.fuse_combine",
        install_hint="ConditioningConcat 为 ComfyUI 内置节点",
    ),
    # 语义相同（合并两路条件）但**端口名不同**：
    #   ConditioningConcat 用 conditioning_to / conditioning_from（拼接，语义"叠加"）
    #   ConditioningCombine 用 conditioning_1 / conditioning_2（平均，语义"混合"）
    # 二者输出都是单个 CONDITIONING，可互为降级，但不能共用一套 port_map。
    CompileRule(
        kind="prompt.fuse_combine",
        class_types=("ConditioningCombine",),
        port_map={"conditioning_1": "conditioning_1",
                  "conditioning_2": "conditioning_2"},
        output_ports=("CONDITIONING",),
        required=False,
        install_hint="ConditioningCombine 为 ComfyUI 内置节点",
    ),
)


# ==========================================================================
# 编译结果
# ==========================================================================

@dataclass
class CompileResult:
    graph: dict[str, Any]                    # ComfyUI API 格式
    notices: list[DegradationNotice] = field(default_factory=list)
    drifts: list[Drift] = field(default_factory=list)
    graph_hash: str = ""
    ir_hash: str = ""
    catalog_hash: str = ""
    rule_version: str = COMPILE_RULE_VERSION
    threshold_adjustments: dict[str, float] = field(default_factory=dict)
    auto_injected: list[str] = field(default_factory=list)
    #: 为满足端口类型而自动注入的图片加载节点：{node_id: 文件路径}
    load_image_injections: dict[str, str] = field(default_factory=dict)
    #: 需要新增 LoadImage 的（class_type, port）清单，供需求声明在**编译前**校验
    required_loaders: list[tuple[str, str]] = field(default_factory=list)
    #: 确定性存疑的节点：{ir_node_id: (class_type, determinism)}
    #: 供 runtime 决定是否需要核对缓存，避免"以为重跑其实没跑"
    determinism_concerns: dict[str, tuple[str, str]] = field(default_factory=dict)

    @property
    def blocked(self) -> bool:
        return any(d.severity == Severity.BLOCKER.value for d in self.drifts)

    def warnings(self) -> list[DegradationNotice]:
        return [n for n in self.notices if n.severity == Severity.WARNING.value]

    def summary(self) -> dict[str, Any]:
        return {
            "graphHash": self.graph_hash,
            "irHash": self.ir_hash,
            "catalogHash": self.catalog_hash,
            "ruleVersion": self.rule_version,
            "nodeCount": len(self.graph),
            "noticeCount": len(self.notices),
            "blockerCount": sum(1 for d in self.drifts if d.severity == Severity.BLOCKER.value),
            "autoInjected": list(self.auto_injected),
            "thresholdAdjustments": dict(self.threshold_adjustments),
        }
