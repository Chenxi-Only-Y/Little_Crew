"""Defaults shared by episode production stages."""
from __future__ import annotations

from pathlib import Path
from typing import Any


class EpisodeOptions:

    # ---- 视频合成 ------------------------------------------------------

    #: 是否在跑完一集后自动合成视频。**默认开启** —— 关掉它没有好处。
    assemble_video: bool = True

    #: 产物存放根目录（决定成片落在哪）。由调用方在构造后设置。
    workdir: Path | None = None

    #: 合成产物的子目录名
    video_subdir: str = "delivery"

    #: 成片文件名
    video_filename: str = "episode.master.mp4"

    #: 产物名 → Path 的解析函数。为 None 时跳过视频合成。
    resolve_artifact: Any = None

    #: 成片分辨率
    video_width: int = 832
    video_height: int = 480

    # ---- 口型视频通道（2026-11-15）-------------------------------------
    #: 给「静帧 + 对白」的镜头生成说话视频，成片合成时替换该镜的 Ken Burns。
    #: **默认关**：按秒计费（480P ¥0.5/秒），单镜约 ¥2.4。
    lipsync_enabled: bool = False
    lipsync_resolution: str = "480P"
    lipsync_style: str = ""
    #: 0 = 不限；>0 时只做前 N 个符合条件的镜头（控成本）
    lipsync_max_shots: int = 0
    #: True = 所有「有对白 + 有图」的镜头都做；False = 只做特写/近景
    lipsync_all_shots: bool = False
    lipsync_poll_seconds: float = 15.0
    lipsync_timeout_seconds: float = 1200.0

    # ---- 相机/光学参数（2026-11-15）-----------------------------------
    #: 全片默认相机参数：`{focal, aperture, body, lens, angle}`。
    #: 由 `ir.camera_lexicon` 查表拼进提示词（确定性、可复现、进 IR 哈希）。
    camera_default: Any = None
    #: 按镜头/场次覆盖：`{shotId 或 sceneId: {focal: ...}}`（覆盖默认）。
    camera_map: Any = None

    # ---- 场景卡（2026-11-15）-------------------------------------------
    #: 显式场景卡：`{sceneId: {space, materials, props, palette, era}}`。
    #: 优先于美术指导产物；用于"跨集复用同一场景"或手工固定。
    scene_cards: Any = None
    #: 场景空间视图（2026-11-17）：Tier1/Tier2 由上游信号自动选
    scene_views_enabled: bool = False
    scene_concepts_enabled: bool = False
    #: 每集 Tier3（九宫格+平面图）上限，默认 2 场
    scene_views_hero_max: int = 2
    #: 档位决策：LLM（默认）或频率启发式；人工覆盖优先
    scene_views_llm: bool = True
    scene_views_tiers: Any = None
    #: 系列台账目录（设置后启用跨集复用/升档）
    series_dir: str = ""
    #: 本章契约（entry/exit + 章卡 + 上一章摘要），子导演只读这个，不读全剧
    episode_brief: Any = None
    scene_views_report: dict[str, Any] = None  # type: ignore[assignment]

    #: 造型覆盖（2026-11-15）：`{shotId 或 sceneId: 造型 variant}`。
    #: 换装是角色设计的事；这里只做"这一镜用哪套造型"的选择。
    costume_map: Any = None
    #: 造型资产表（惰性发现）：`{角色: {variant: {image, appearance, name}}}`。
    outfit_table: Any = None

    #: 剧组编制（2026-11-16）：`resolve()` 的结果；由入口在绑定前注入。
    #: 报告里会带 `active/skipped/autoAdded/hash/verification/level`。
    crew_profile: Any = None

    # ---- 空间控制：白模 ------------------------------------------------

    #: **L3 跨模型族盲读器**（`agent.blind.BlindReader`）。`None` = 不做盲读。
    #:
    #: ⚠️ 它是**增量能力**：`None` 时盲读约束会被如实报成"缺观测"而跳过，
    #: 不是静默通过 —— 这条保证了"没配 VLM"和"盲读说没问题"可区分。
    blind_reader: Any = None

    #: **返工闭环最多跑几轮。**
    #:
    #: `0` = 关闭返工（门禁只判定不重跑）。
    #:
    #: ⚠️ **没有这个上限，循环可能白烧算力** ——
    #: 门禁不退让（例如约束本身不可满足）时会一直重跑。
    #: 上限是三道防烧闸里的第一道（见 `_repair_loop`）。
    max_repair_rounds: int = 2

    #: **是否在渲染后跑验收门禁**（C3）。
    #:
    #: 关闭时证据里的 `gate` 为空 —— 与"门禁跑了且全过"**可区分**。
    #: 这个区分是刻意的：把"没检查"与"检查了没问题"混为一谈，
    #: 正是 C3 要消灭的自我签收。
    verify_artifacts: bool = True

    #: ⚠️ **调试用**：无视剧本门禁裁定，强行进入分镜与渲染。
    #:
    #: 存在的理由：**"剧本标定"与"下游链路"是两件独立的验证**。
    #: 剧本门禁的阈值还在标定中（分数有噪声），而下游（桥接/渲染/合成）
    #: 的正确性不该被一个可调阈值挡住 —— 否则每次验下游都要先赌剧本能过。
    #:
    #: **正式跑绝不能开。** 开了会让不合格剧本也出片，
    #: 所以：① 默认 False；② 结果里 `scriptAccepted` 仍如实标记为 False；
    #: ③ CLI 的帮助文案明确写"调试用"。
    force_accept_script: bool = False

    #: **视频模式**（2026-10-18 V2）：开了就在静帧之后自动跑第二段，
    #: 把每个静帧动画化成片段，再拼成成片。
    #:
    #: ⚠️ **成本**：实测 331s/镜。2 镜 ≈ 11 分钟，24 镜 ≈ **2.3 小时**。
    #: 所以默认关闭 —— 打开它是个决定，不是一个顺手。
    video_mode: bool = False

    #: 每镜片段的秒数（H3 实测上限 10 秒，2 秒最稳）
    video_seconds: float = 2.0

    #: **顾问批评家**（2026-10-18）：这些职位的意见会进报告，但**不进裁定**。
    #:
    #: 例如 `("continuity_supervisor", "compliance_officer")`。
    #: 空元组 = 不跑（默认）。
    #:
    #: ⚠️ 它们**不是免费的**：每个职位每集一次 LLM 调用。
    advisory_critics: tuple[str, ...] = ()

    #: **每镜的白模首帧**（`shotId -> Path`），由 `_run_previs()` 填。
    #: 有它就用它当控制图；没有才退到旧的启发式挑帧。
    # ⚠️ **必须在这里声明默认值，不能写 `field(default_factory=dict)`** ——
    # `EpisodeRunner` 是**普通类**（手写 `__init__`），不是 dataclass。
    # 写 `field(...)` 会让类属性变成 `Field` 对象，`self.previs_first` 直接是坏的
    # （实测：`AttributeError: 'Field' object has no attribute 'items'`）。
    # 真正的每实例字典在 `__init__` 里建。
    previs_first: dict[str, Path] = {}

    #: 白模渲染的 Blender 可执行文件。空则不需要白模。
    blender_exe: str = ""

    #: 白模分辨率 —— **必须与出图一致**，否则首帧做 ControlNet 会被缩放。
    previs_resolution: tuple[int, int] = (640, 384)

    #: 是否把白模预演作为控制信号注入（需要 ComfyUI 通道 + Z-Image ControlNet）
    use_white_model: bool = False

    #: 是否把模型源换成 Z-Image 的**分离加载**。
    #:
    #: ⚠️ **与 `use_white_model` 是两件独立的事**，必须能分别开关 ——
    #: 否则**做不了对照实验**：
    #:   · 两个都开 —— 有控制
    #:   · 只开这个 —— 无控制的基线（用来量控制到底带来了多少改变）
    #:   · 只开白模 —— 无意义（控制节点需要 Z-Image 的 VAE 与架构）
    #:
    #: 把它们耦合在一起的后果，实测就是对照组全部编译失败
    #: （退回 `model.checkpoint` -> `CheckpointLoaderSimple`，
    #: 而 Z-Image 环境里没有可用的 checkpoint 文件）。
    use_zimage_source: bool = False

    #: 白模预演序列的根目录（每个动作一个子目录，内含 `gray/` 与 `depth/`）
    previs_root: Path | None = None

    #: 控制通道：`"gray"` 或 `"depth"`。
    #:
    #: **实测结论：gray 优于 depth** —— depth 那版产出的图无头、手臂怪异
    #: （见 CHANGELOG alpha.19）。这与策划书 §3.8.8 的 U2 预期相反。
    previs_channel: str = "gray"

    #: ComfyUI 的 `input/` 目录。
    #:
    #: ⚠️ **必须设置，否则白模控制不生效**（且不会报错）。
    #: ComfyUI 的 `LoadImage` 走 `folder_paths.get_annotated_filepath()`，
    #: **只接受该目录内的相对文件名** —— 绝对路径会被
    #: `custom_validation_failed` 拒绝；而若把绝对路径当相对名传进去，
    #: 它会在 `input/` 下找一个同名文件，找不到就失败。
    #:
    #: 白模帧原本在项目外的预演目录里，因此必须先**投放**进来。
    comfy_input_dir: Path | None = None

    #: ControlNet 强度。
    #:
    #: ⚠️ **实测 0.5 是"定位准 + 人自然"的平衡点**（见 CHANGELOG alpha.21）。
    #: 三档强度（1.0 / 0.6 / 0.35）的**构图、人物大小、位置完全一致**，
    #: 只有姿态自由度不同 —— 所以**降强度不损失定位**，只让人更自然。
    #: 早期默认 1.0 时人物被白模骨架驯化，"完全不像人"。
    control_strength: float = 0.5

    #: 控制信号的高斯模糊半径（像素，@832×480 基准）。**0 = 不模糊。**
    #:
    #: 为什么需要它：白模的实心剪影带内部明暗，模型会去描摹骨架的内部细节
    #: （手臂、腿的精确位置），人物被驯化成骨架形。模糊抹掉内部结构，
    #: 只留"这一团是中景偏左的一个人，这么大" —— **定位保住，外观还给模型**。
    #:
    #: 做成**图节点**而非平台侧预处理：`blur_radius` 会自动进入 IR 哈希，
    #: 改半径必然重渲。平台侧处理则要额外维护一份参数哈希 ——
    #: 漏了就是"改了参数却命中旧缓存"，那类失效**无法察觉**。
    previs_blur_radius: int = 18

    #: 模糊的高斯标准差（配合 `previs_blur_radius`）
    previs_blur_sigma: float = 5.0

    #: Z-Image 的三个权重文件名（ComfyUI 侧）
    zimage_unet: str = "z_image_turbo_int8_convrot.safetensors"
    zimage_clip: str = "qwen_3_4b_fp4_mixed.safetensors"
    zimage_vae: str = "ae.safetensors"

    # ---- 渲染（由调用方提供引擎参数）----------------------------------

    #: 引擎名（写进 IR 的 checkpoint 字段）
    engine_checkpoint: str = "z-image-turbo"
    #: 采样步数
    engine_steps: int = 8
    #: 随机种子
    engine_seed: int = 7
    #: 风格后缀（应与引擎语言匹配）
    engine_style: str = "2D 动画风格，赛璐璐上色，电影感构图，细致背景，戏剧性光影"
    #: 提示词片段语言
    engine_language: str = "zh"

    #: 产出分辨率 `(宽, 高)`。
    #:
    #: ⚠️ **这个值必须与引擎实际产出一致** —— 它会变成
    #: `cr_res_*` 硬约束（`resolution_matches`），不符就阻断交付。
    #: 把约束写死成一个与实际产出无关的常量，
    #: 结果是**每一镜都被判不合格**（实测：夹具产 64x48 而约束写 832x480，
    #: 12 镜全部 RETRY）。门禁没错，是约束没反映真实规格。
    engine_resolution: tuple[int, int] = (832, 480)
    #: 采样器与 CFG。
    #:
    #: ⚠️ **这两个值对 ControlNet 的效果影响极大，不是"随便选一个"。**
    #: 实测（2026-10-12，Z-Image + Fun-ControlNet lite）：
    #:   · `euler` + cfg 4.0 -> 干净、机位跟随
    #:   · `dpmpp_2m` + cfg 5.5 -> **大片暗块、荧光错色、人物数量错乱**
    #: 后者与"控制强度过高把画面压垮"的表现一致。
    #: 默认取 Z-Image-Turbo 官方示例的 `euler` + 4.0。
    engine_sampler: str = "euler"
    engine_cfg: float = 4.0
    #: 采样调度器。
    #:
    #: ⚠️ **Z-Image 上不能用 `karras`** —— 实测产出大片暗块 + 荧光错色
    #: + 人物数量错乱；换 `simple` 后完全干净（其余参数全同）。
    engine_scheduler: str = "simple"


    #: 角色外观的人工覆盖：``{角色名: {字段: 值}}``。给了就以它为准。
    character_overrides: Any = None
