# 项目架构总纲

> **类型**：主文档 · 架构
> **时效**：2026-11-18 · 0.8.6
> **权威**：✅ 权威（分层与依赖方向）
> **一句话**：11 个分层包（守卫 12 层）的分层、依赖方向与新增模块登记；依赖方向由 `tests/test_architecture.py` 机器强制。

> **本文回答一个问题**：这个项目由哪些部分组成、各自职责边界在哪、彼此怎么通信。
>
> 配套文档：《[设计文档](docs/01-平台设计文档.md)》（做什么、为什么）·《[模型调研与适配](docs/02-模型调研与适配方案.md)》（接什么模型）

---

## 0. 一句话架构

```
语义图  ←→  统一 IR  ←→  ComfyUI 执行图
             ↑
     三层智能体协议（L1 决策 / L2 协作 / L3 执行）
```

**分层铁律**：`ir` 是叶子层（零内部依赖，不得依赖任何兄弟包）；
其余各层只能依赖序号比它小的层。**该约束由 `tests/test_architecture.py` 机器强制。**

---

## 1. 两个正交的分层轴（先说清，否则后面全是混淆）

项目里有两个"分层"概念，它们**互不替代**：

| 轴 | 含义 | 落在哪 | 数量 |
|---|---|---|---|
| **轴 A：代码分层** | 源码包的组织与依赖方向 | `src/little_crew/*` 各子包 | **11 个分层包** + 包根豁免（`plugin/`、`plugins/`）；守卫 `LAYER_ORDER` 共 **12 层**（`version`/`config` 为 0 层） |
| **轴 B：运行时分层** | 智能体调用链的层级 | `agent` 包内的 `Layer` 枚举 | 3 层（L1/L2/L3） |

**轴 A 是"代码住在哪"，轴 B 是"运行时谁调用谁"。**

一个例子说清二者关系：

- `little_crew.compiler`（轴 A 的 [3] 层）**不是**智能体，它是**纯函数库**——给定 IR 与环境快照，返回执行图。
- 运行时，`image_gen` Agent（轴 B 的 L2）在一次推理循环里调用 `comfy.submit` 工具（轴 B 的 L3）；
  那个 L3 工具**内部**会去调 `little_crew.compiler.compile()`（轴 A 的 [3] 层）。

```
轴 B（运行时调用树）              轴 A（代码依赖）
  L1 master_director
    └─ L2 image_gen ──────────► 用 little_crew.agent.protocol（[3] 层）
         └─ L3 comfy.submit ──► 用 little_crew.compiler（[3] 层）
                                 └─► 用 little_crew.capability（[2] 层）
                                      └─► 用 little_crew.ir（[0] 层）
```

> **为什么必须分清**：轴 B 的 R1–R4 规则（L3 不得回调上层）保证 **L3 永远确定性**；
> 轴 A 的依赖方向保证**代码可独立测试、可独立发布**。两者管的不是一回事。

---

## 2. 代码分层：11 个分层包（守卫 12 层）

```
Little_Crew/
├── src/little_crew/
│   ├── version.py              [0] 版本与标识的单一来源（登记为层，包根豁免层序）
│   ├── config.py               [0] 运行期配置读取（同上）
│   ├── net.py                      跨层 HTTP/TLS 策略（包根豁免，不登记为层）
│   ├── ir/                     [0] 叶子：统一 IR 规范与规范化
│   ├── governance/             [1] 模型授权门禁
│   ├── models/                 [2] 模型规格与通道声明 ← 双通道抽象的落点
│   ├── capability/             [2] ComfyUI 环境能力矩阵与漂移检测
│   ├── compiler/               [3] IR -> 执行图/请求编译器 + 模型路由
│   ├── agent/                  [3] 三层调用协议（+ 名册，从插件注册表构建）
│   ├── review/                 [4] 验收层（断言算子/门禁/返工闭环/质检/封面）
│   ├── runtime/                [4] 执行层（通道/队列/缓存/检查点/GPU 调度/一集流水线）
│   ├── api/                    [5] 对外 HTTP 接口
│   └── cli/                    [5] 命令行入口
│
│   （包根豁免层序、不是"层"）
│   ├── plugin/                 插件机制：manifest 能力 + **职位声明** / 注册 / 卸载 / 默认插件
│   └── plugins/                插件实现：core_crew（19 核心职位）· series_showrunner（总导演，第 20 职位）
├── tests/                      一键全量 + 架构守卫 + 跨层集成 + 发版工具
├── config/ · docs/ · research/ · assets/ · outputs/ · logs/
├── ARCHITECTURE.md · STRUCTURE.md · CHANGELOG.md · HANDOFF.md · README.md
└── pyproject.toml              打包配置（Apache-2.0，运行期零第三方依赖）
```

> **口径**：**11 个分层包** = `version.py` + `ir`/`governance`/`models`/`capability`/`compiler`/
> `agent`/`review`/`runtime`/`api`/`cli`；`config.py`/`net.py` 是包根模块，`plugin/`、`plugins/`
> 是包根豁免。架构守卫 `LAYER_ORDER` 共 **12 层**（`version`/`config` 为 0 层）。

> **本文只管"代码怎么分层"，不管"文件放哪"。**
> 目录职责、配置分类、新增文件的决策流程见 [`STRUCTURE.md`](STRUCTURE.md)。

> **测试放哪由依赖决定**：只依赖更低层的**单元测试**放 `src/little_crew/<层>/`；
> 需要跨层协作的**集成测试**放 `tests/`。
> 把集成测试放进包内会构成反向依赖，架构守卫会直接判定违规 ——
> 这个约束不是形式主义，它保证"包内测试"始终能反映该层的真实可独立测试性。

### 2.1 各层职责与边界

| # | 包 | 职责 | 明确**不做**什么 | 状态 |
|---|---|---|---|---|
| 0 | `ir` | IR 结构定义、六步规范化、内容哈希、种子派生、三级缓存键 | 不碰网络、不碰文件、不知道 ComfyUI 的存在 | ✅ 已实现 |
| 1 | `governance` | 模型授权事实登记与门禁判定（地区/营收/AUP/归属标注） | 不关心模型怎么跑、不管管线 | ✅ 已实现 |
| 2 | `models` | **模型规格与通道声明**：模型画像、能力/资源/成本/实测、任务档案 | 不含节点名（那是 `capability` 的事）、不做路由决策（那是 `compiler/router` 的事） | ✅ 已实现 |
| 2 | `capability` | `/object_info` 解析、能力矩阵、环境哈希、三态漂移检测、**ComfyUI 接口契约知识** | 不生成图、不做模型选型决策 | ✅ 已实现 |
| 3 | `compiler` | 编译规则表、拓扑排序、端口映射与类型强制、降级链、约束注册表、阈值联动、**模型路由** | 不发起执行、不写数据库 | ✅ 已实现 |
| 3 | `agent` | 三原语（Registry/Envelope/Blackboard）、R1–R4 层边界强制、有界推理循环 | 不含业务逻辑、不知道漫剧是什么 | ✅ 已实现 |
| 4 | `runtime` | **执行通道**（ComfyUI / HTTP）、任务队列与租约、三级缓存、渲染检查点、产物时效清单、GPU 调度、一集流水线 | 不做质量判定 | ✅ 已实现（3409/3409 套件覆盖） |
| 4 | `review` | 断言算子库（13 个算子）、硬/软门禁、跨模型盲读编排、返工闭环、交付证据链 | 不生成内容 | ✅ 已实现（3409/3409 套件覆盖） |
| 5 | `api` | HTTP 路由、可选 Bearer 鉴权、SSE 进度推送 | 不含业务逻辑（薄壳） | ✅ 已实现（3409/3409 套件覆盖） |
| 5 | `cli` | 命令行：探测环境、编译 IR、跑单镜、跑一集 | 同上 | ✅ 已实现（3409/3409 套件覆盖） |

> **状态口径**：11 个分层包**全部已实现**，测试覆盖以 `tests/run_all.py` 为准
> （2026-11-18 全量 **3409/3409 + 架构守卫 PASS**）—— 逐层项数不再手抄。

### 2.1.1 模型双通道：本地与 API 是**同一抽象的两个 endpoint**

这是"用户可选择模型 API / 本地双通道"的架构落点。

**设计要点：把"模型"与"通道"拆成两个正交维度。**

```
模型（干什么、擅长什么）        通道（在哪跑、怎么调）
  TaskKind      任务域            BackendKind.COMFYUI   本地节点图执行
  Capability    能力画像          BackendKind.HTTP      直连 HTTP
  ResourceProfile 资源画像        BackendKind.PROCESS   本地进程内（预留）
  CostProfile   成本画像
```

二者**正交**：加一个通道不改模型，加一个模型不改通道。

**关键判断：本地服务与云端 API 不是两种通道，是同一种通道的两个 endpoint。**

`D:\AI\local-gen` 暴露的是与云端等价的 OpenAI 兼容 HTTP 接口，因此它和
DeepSeek / 通义 走**同一段代码**（`runtime/channels/http.py`），只是 endpoint 不同。
只有 ComfyUI 因为需要"编译成节点图"才是**真正不同的通道**。

| | ComfyChannel | HttpChannel |
|---|---|---|
| 任务形态 | `CompiledJob.graph`（节点图） | `CompiledJob.request`（method/path/body） |
| 进度 | `/ws` 细粒度（帧/步） | 同步无中间进度；异步按轮询 |
| 中断 | `/interrupt` + 队列删除 | 同步**不可中断**（抛错，不静默忽略） |
| 对账 | `/history/{prompt_id}` 可回收 | 需持久化，进程内仅能同会话回收 |
| 是否计费 | 否（本地电费） | **远端计费 → 幂等去重是硬要求** |

**为什么这个区分重要**：`metered` 决定"重复提交"的后果。
本地重跑浪费 GPU 时间（数分钟）；云端重跑**重复计费**（真金白银）。
因此 `Channel.submit` 契约把幂等（R1）列为**第一条**。

**`endpoint` 留空的语义**：表示"用 `config/.env` 提供的默认值"，
便于换机器不改代码。此时本地性由 `Backend.is_local_by_default` 判定 ——
否则一个部署在 `127.0.0.1:8100` 的本地服务会被误判为云端 API，
导致"用户选本地"时它被错误排除。

**能力不足时的表现**：授权的硬约束在**路由阶段**生效（`compiler/router.py`），
能力不足在**编译阶段**生效（`compiler` 的降级链），
环境缺失在**探测阶段**生效（`capability` 的漂移检测）。
三者分层，任何一层都不越权替另一层做判断。

### 2.1.2 编译器必须自证"产出的图是完整的"

**这条约定来自一次真实的失败。**

首次端到端真机验证时，编译器产出的图**本地全绿**，提交给 ComfyUI 却被拒：

```json
{"node_errors": {
  "n_prompt": {"errors": [{"type": "required_input_missing", "details": "clip"}]},
  "n_lora":   {"errors": [{"type": "value_not_in_list",
                            "details": "lora_name: 'linwan_v3.safetensors' not in []"}]}
}}
```

两类根因，**都是"局部看都对、合起来是错的"**：

| 类别 | 局部为何"对" | 合起来为何错 |
|---|---|---|
| 必需端口留空 | 该端口 IR 没声明，编译器没理由自作主张 | 图中出现结构不完整的节点，ComfyUI 直接拒绝 |
| 生成引用缺失文件的节点 | 漂移检测**已经报了**缺失，也发了通知 | 通知发了，但**图没改** —— 节点照样生成 |

由此确立两条**编译期自证**义务：

**① 产出完整性终检**（`compile()` 的 3.5 步）

逐个节点对照**真实 spec** 校验必需端口齐备，缺则抛 `INCOMPLETE_GRAPH`。
判据只取**连线端口**（`PortSpec.is_link`）：

```
连线端口（MODEL/CLIP/LATENT/...）  缺失 -> 图不完整，ComfyUI 必拒 -> 报错
widget 端口（INT/FLOAT/STRING/COMBO）缺失 -> ComfyUI 用节点默认值 -> 不报错
```

若把 widget 也算缺陷，会逼着每个 IR 写全所有参数，与"IR 只表达语义"相悖。

**② 降级必须**改变图**，而不只是发通知**

"漂移检测发现了问题"与"编译器据此行动了"是两件事。
通知是给**人**看的，改图才是给**执行**用的。二者缺一即为静默错误。

| 情形 | 动作 |
|---|---|
| 可选节点的文件不可用 | **移除该节点** + 下游引用**重接到最近的存活祖先** |
| 必需端口的提供者缺失 | 按**端口类型**自动接线；接不上则报 `INCOMPLETE_GRAPH` |
| 必需规则的权重缺失 | 硬阻断（不假装能跑） |

重接时**做类型校验**：类型不符宁可留空 —— 留空会被 ComfyUI 拦下（显式失败），
错接是静默错误。**两害相权取其显。**

### 2.2 三点关键边界约定

**① `capability` 是唯一知道 ComfyUI 节点名的地方**

`UNETLoader`、`CLIPLoader`、`MiniMaxH3ImageToVideo` 这些字符串**只允许**出现在
`capability/` 与 `compiler/` 的规则表中。其他任何包出现节点名，都说明抽象泄漏了。

**② `governance` 是唯一知道模型授权的地方**

`Apache-2.0`、`excluded_regions`、`revenue_threshold_usd` 只允许出现在 `governance/`。
`runtime` 路由模型时**必须**调 `governance.LicenseGate.check()`，不得自行判断。

**③ `review` 不做生成，`runtime` 不做判定**

这是"不自我签收"原则在代码结构上的体现：产出与判定必须分属不同包，
从物理上杜绝"同一个模块既生成又判定"。

### 2.5 2026-11 新增模块（与入口对应）

| 模块 | 层 | 作用 | 入口 |
|---|---|---|---|
| `runtime/character_sheets.py` + `character_sheet_prompt.py` | runtime | 四视图设定板（12 槽模板 + 5 画风 + 比例档） | `--char-sheets` |
| `runtime/sudorelay_edits.py` | runtime | 图生图保图微调（只修细节、不改设计） | `--char-sheet-refine` |
| `review/sheet_qc.py` | review | 设定板 12 条 VLM 质检（fail 可信、pass ≠ 合格） | `--char-sheet-qc` |
| `review/cover_designer.py` | review | 封面设计师（拼图选帧 / 图生图生成 / ffmpeg 叠标题） | `--cover` |
| `runtime/post_production.py` | runtime | 后期统筹：字幕/转场/BGM/音轨策略/响度 → `post.plan` | 成片阶段自动 |
| `runtime/cloud_render.py` | runtime | 云端整集图生图（每镜锚点锁脸、并行、失败不阻断） | `--render-path cloud` |
| `runtime/run_options.py` | runtime | 运行选项公共装配（demo / CLI / API 同一份） | 三个入口 |
| `runtime/llm_crew.py` | runtime | 规则桩 ↔ 真实 LLM 的绑定（跨族纪律、成对替换） | `--llm` |
| `runtime/boundary_retake.py` | runtime | 边界重拍：`hint_from_diffs` + `run_retake_loop`（重试≤2，仍红升级人工） | `--retake-red` |
| `runtime/series_bible.py` | runtime | 系列台账：按集增量 + 跨进程合并锁（允许并行开场景视图） | 并行/多集 |
| `tools/cost_report.py` | tools | 从 workdir 提调用数并按单价算现金 | 成本报告 |
| `tools/compare_local_cloud.py` | tools | 同镜本地 vs 云端对照（不重跑云端） | B3 对照 |
| `tools/measure_tokens.py` | tools | 代表性调用实测 token 与成本 | 成本测算 |

> 依赖方向仍由 `tests/test_architecture.py` 机器强制：review(4) 不 import runtime(4+)；
> 公共逻辑下沉到 `runtime/run_options.py` 与 `net.py`，避免三处各写一份（历史教训：漂移）。

### 2.6 2026-11-18 新增：插件职位声明（全职业插件化 20/20）

**问题**：19 个剧组职位原先硬编码在 `agent/roster.py` 的 `_specs()` 里。
"新职业一律插件化"的纪律因此只在功能层成立，**职位层没有入口**。

**改法（单一来源 + 注册表驱动）**：

```
PluginManifest.positions        职位声明（AgentSpec 列表）+ default_roster 标志
        │
        ▼
PluginRegistry.positions() / default_roster() / position_owner()
        │                               │
        ▼                               ▼
agent/roster.py                  runtime/pipeline_graph.py（无限画布）
 · DEFAULT_ROSTER = 注册表中        · build_graph(roster=None) 默认读注册表
   default_roster=True 的职位        · 节点带 plugin / inDefaultRoster
 · positions() = 全量（含插件职位）     → 加载插件后画布自动多节点
        │
        ├── runtime/crew_profile.py（编制：MANDATORY 由 spec.mandatory 派生）
        └── runtime/position_order.py（依赖图：仍由 produces/requires + EXPLICIT_AFTER 推）
```

| 模块 | 作用 |
|---|---|
| `plugin/__init__.py` | `PluginManifest.positions` + `default_roster`；注册表职位索引（跨插件重复 `agent_id` 拒绝）；`DEFAULT_PLUGIN_MODULES` + `ensure_default_plugins()`（幂等） |
| `agent/crew_spec.py` | 类型单一来源：`Department/Stage/ExecutionKind/STAGE_ORDER/AgentSpec`（原样从 roster 迁出） |
| `agent/roster.py` | 不再硬编码职位：导入期确保默认插件 → `DEFAULT_ROSTER`（19 快照）+ `positions()`（运行时全量） |
| `plugins/core_crew.py` | 19 个核心职位（`default_roster=True`） |
| `plugins/series_showrunner.py` | 第 20 个职位：总导演/Showrunner（插件专属、按需启用，**不进**默认 19 职位名册） |

**20/20 口径**：全部 20 个职业都由插件 `positions` 声明（19 核心 + 1 总导演）。**插件化 ≠ 默认都跑**：白模预演为可选阶段、总导演系列层按需。

> ⚠️ **迁移边界**：本次只把**职位声明**（`AgentSpec`）搬进插件；职位**实现**（规则桩 / LLM / 工具绑定）
> 仍在 `agent/`、`runtime/`、`review/` 核心 —— **"实现迁移"是后续工作**（见 `docs/20 §C` 第 5 项）。
默认单集名册仍 19 —— 插件专属职位加载后才进注册表/画布，不影响既有单集流水线。

**边界与不变量**：
- 核心（`agent/` 等）只 import `little_crew.plugin`（机制，包根豁免），**不 import 具体插件**；
  默认插件的模块名只出现在机制层的 `DEFAULT_PLUGIN_MODULES` 一处（字符串，不做反向 import）；
- `DEFAULT_ROSTER` 是**模块级快照**：插件卸载不会改变它，保证默认流水线稳定；
- 插件清单校验：`provides` 与 `positions` 至少一个非空；职位条目必须有非空 `agent_id`；
- 自检：`runtime/core_crew_check.py`（50 项）+ `plugin_check` / `crew_profile_check` /
  `position_order_check` / `pipeline_graph_check` 扩展用例。

---

## 3. 依赖方向（机器强制）

```
          api ── cli
           │      │
           └──┬───┘
              ▼
      ┌───── runtime ─────┐
      │         │         │
      ▼         ▼         ▼
   review ──► agent ──►  ir  ◄── governance
                │        ▲
                ▼        │
            compiler ────┤
                │        │
                ▼        │
           capability ───┘
```

**允许的依赖边**（示例；完整清单由 `tests/test_architecture.py` 运行时打印）：

```
agent     -> ir
compiler  -> capability
compiler  -> ir
```

**禁止的反向依赖**（守卫会拦下并报 `R1 违反`）：

| 禁止 | 理由 |
|---|---|
| `ir` → 任何兄弟包 | `ir` 是基石。它一旦依赖别人，所有层都被绑死，且无法独立发布规范 |
| `capability` → `compiler` | 能力矩阵是"环境是什么样"，编译器是"怎么用它"。反过来就是循环 |
| `governance` → `capability` | 授权判定只关心模型与部署情形，与环境节点无关 |
| `compiler` → `runtime` | 编译器必须保持纯函数；一旦能发起执行就无法保证可复现 |
| 任何 → `api` / `cli` | 上层不得被下层依赖 |

### 3.1 为什么要有架构守卫

违反依赖方向**通常不影响功能**——代码照样跑、测试照样过。
所以功能测试**永远不会**发现架构退化。等发现时已经是一团泥球。

因此 `tests/test_architecture.py` 是独立的一类测试：它不测功能，只测架构。
三条规则：

- **R1** 下层不得 import 上层
- **R2** `ir` 不得 import 任何兄弟包（零依赖基石）
- **R3** 不得使用 `sys.path` 操控（禁止隐式路径依赖）

> **这条守卫不是形式主义**。本项目在统一架构时正是靠它发现了
> 原先 4 个模块同名平铺、靠 `sys.path.insert` 并列才能 import 的问题。

---

## 4. 层间契约

### 4.1 核心数据类型（已实现）

```
ir.canonical  ──►  normalize(graph) -> dict           规范化的 IR
                   content_hash(graph) -> "sha256:..." 语义哈希
                   cache_key(...) -> "t1:..."          三级缓存键
                   derive_seed(...) -> int             确定性种子

capability    ──►  probe_from_object_info(raw) -> CapabilityMatrix
                   matrix.catalog_hash() -> "sha256:..."
                   matrix.detect_drift(reqs) -> [Drift]

compiler      ──►  ComfyCompiler(matrix, rules).compile(ir) -> CompileResult
                   CompileResult{ graph, notices[], drifts[], graph_hash,
                                  threshold_adjustments, auto_injected }

governance    ──►  LicenseGate(context).check(model_id) -> LicenseVerdict
                   filter_allowed(ids, ctx) -> ([allowed], [verdicts])
                   collect_attributions(ids) -> [str]

agent         ──►  LayerRuntime(registry, blackboard).invoke(cap, payload, budget)
                   -> (CallResult, CallEnvelope)
```

### 4.2 尚未实现的层间契约

原「待实现的层间契约」一节列出的 runtime / review 接口已在 0.8.* 落地，不再算"待实现"；
实际类名与签名以代码为准（`runtime/episode.py` 的 `EpisodeRunner`、`runtime/cache.py` 的
`ContentCache`、`runtime/checkpoint.py` 的 `RenderCheckpoint`、`review/gate_runner.py` 的 `GateRunner`）。

仍**未实现**的是：

| 契约 | 状态 | 说明 |
|---|---|---|
| **反向编译**（执行图 → IR） | ❌ 未实现 | 当前只有 IR → 执行图单向；源码中无对应入口 |
| **图执行回读**（ComfyUI 实际执行结果结构化读回） | ❌ 未实现 | 当前按产物文件与通道消息回收 |

### 4.2.1 三条来自源码核实的 runtime 硬约束

这三点是核实 ComfyUI 内部机制后确定的，**必须体现在 runtime 实现里**
（依据见 `docs/01-平台设计文档.md` §7.8 与 `research/comfyui-internals/`）：

| # | 约束 | 违反后果 |
|---|---|---|
| **C1** | **命中平台的 T1/T2 仍不足以跳过提交** —— IR 变了但底层图大部分未变时，应照常提交，让 ComfyUI 的节点级缓存吃掉未变的祖先链 | 白跑一趟，浪费一次往返；缓存收益被低估 |
| **C2** | **平台命中与 ComfyUI 命中必须分开统计**。ComfyUI 通过 `execution_cached` 消息广播本次命中的节点列表 | 把 ComfyUI 的功劳算成平台的 → E7 缓存收益实验的量化指标失真，答辩时数据不可信 |
| **C3** | **编译结果的 `determinism_concerns` 必须被消费**。对确定性存疑的节点，runtime 在复用缓存前应核对，或至少在日志与交付证据里标记 | "以为重跑了其实没跑" —— 缺陷静默通过验收 |

```python
# C2 的接口形态（runtime 实现时照此写）
@dataclass
class CacheStats:
    platform_hits: int          # T1/T2/T3 命中，未提交
    comfyui_hits: int           # 已提交但 ComfyUI 全命中（execution_cached 覆盖全部节点）
    comfyui_partial: int        # 部分命中（祖先链被复用）
    misses: int                 # 真正发生计算

# C3 的接口形态
class CacheDecision:
    def may_reuse(self, prompt_id: str, ir_node_id: str) -> tuple[bool, str]:
        """返回 (是否可复用, 理由)。对 determinism_concerns 中的节点需额外核对。"""
```

### 4.3 数据流：一次镜头生成的完整链路

```
ShotComposerAgent (L2)
  │ 1. 产出一个镜头 IR
  ▼
ir.canonical.content_hash(ir) ──────────────► irHash
  │
  ▼
governance.LicenseGate.check(model) ────────► 授权通过？否则换模型
  │
  ▼
runtime.ContentCache.lookup(tier1_key) ─────► 命中？直接复用产物
  │ 未命中
  ▼
compiler.ComfyCompiler(matrix).compile(ir) ─► graph + notices + graphHash
  │                                            （含降级与阈值联动）
  ▼
runtime.RenderCheckpoint.record_submitted ──► prompt_id 落盘
  │
  ▼
ComfyClient.submit(graph) ──────────────────► ComfyUI
  │
  ▼
review.GateRunner.evaluate(artifact) ───────► KEEP / RETRY / ESCALATE
  │
  ▼
写回 Blackboard → 触发失效传播 → 更新产物时效清单
```

**这条链路上每一环都有对应的已实现或已定义接口**——这就是"架构统一"的实际含义。

---

## 5. 构建与运行

### 5.1 环境

```powershell
cd "<项目根>"
& ".\.venv\Scripts\python.exe" tests\run_all.py      # 方式一：用项目自带 venv（推荐）
& ".\.venv\Scripts\python.exe" -m pip install -e .   # 方式二：装为可编辑包
```

> 本机 `python` 与项目 `.venv` 都是 3.12.13；核心层零依赖，`.venv` 只装了 pip（不要污染系统 Python）。

### 5.2 跑测试

全量：**3409/3409 + 架构守卫 PASS**（2026-11-18 最终实跑 299.92s）。
套件清单与期望项数的**单一来源**是 [`tests/run_all.py`](tests/run_all.py) —— 本文不再抄写，
因为手抄清单**必然漂移**。

```powershell
python tests\run_all.py                 # 一键全量：功能套件 + 架构守卫
python tests\test_e2e_comfy.py          # 端到端真机（无 ComfyUI 时自动跳过）
python tests\test_agent_collab.py       # 多智能体协作
python tests\test_model_routing.py      # 模型路由与双通道
python tests\test_architecture.py       # 架构 + 存储守卫（非功能测试）
python -m little_crew.runtime.episode_check   # 单层自检示例（各层 check 模块）
```

> **为什么不用 pytest**：核心层刻意保持**零第三方依赖**（包括测试），任何只有 Python 3.12
> 的机器都能验证——包括离线环境与答辩现场；需要 httpx 等依赖时再引入，见 `pyproject.toml`。

### 5.3 编码约定

读写源码优先用编辑器工具；必须用脚本处理文本时，一律用 .NET 显式 UTF-8 编码、
绝对路径（`[System.IO.File]` 用进程工作目录，不是 PowerShell 的 `$PWD`）。
完整规则与"为什么"（曾损坏 4 个测试文件、pwsh 解析顺序）见 [`STRUCTURE.md`](STRUCTURE.md) §5。

---

## 6. 实施顺序

**已全部完成**（11 个分层包落地；2026-11-18 全量 3409/3409 + 架构守卫 PASS）。
各轮验收记录见 [`CHANGELOG.md`](CHANGELOG.md)；仍未实现的层间能力见 §4.2。

---

## 7. 待决策事项

| # | 事项 | 选项 | 影响 |
|---|---|---|---|
| D1 | `runtime` 的 ComfyUI 通信 | 自研 httpx/websockets vs 引入 `comfyui-mcp`（Apache-2.0） | 自研可控但工作量大；引入快但多一层依赖 |
| D2 | 状态存储 | PostgreSQL vs SQLite vs 纯文件 | 单机本地版 SQLite 足够；集群需 PG |
| D3 | `review` 的算子实现 | 纯 Python（Pillow/numpy）vs 调外部服务 | 已确认 numpy/Pillow 可用 |
| D4 | `api` 框架 | FastAPI vs 无框架 stdlib | 核心层零依赖原则是否延伸到 api 层 |
| D5 | 前端是否自研 | 自研 React 画布 vs 复用 TapCanvas 契约设计 | 后者可省数千小时 |

---

## 8. 变更记录

| 版本 | 日期 | 变更 |
|---|---|---|
| v1.0 | 2026-10-11 | 首版。确立双轴分层模型（代码分层 9 包 / 运行时分层 3 层）；完成包重构与统一命名空间；建立架构守卫；定义层间契约与实施顺序 |
| v1.1 | 2026-10-11 | 项目迁入 `小剧组·Little_Crew/`，脚手架从 `platform/` 上移至项目根；`src/` 只保留源码；§2 目录树与 §5 构建命令同步更新。**目录职责与配置规范移交 [`STRUCTURE.md`](STRUCTURE.md)**，本文专注代码分层 |
| v1.2 | 2026-10-11 | **ComfyUI 接口契约修正**（源码级核实，依据 `research/comfyui-internals/`）：① 新增 `capability/comfy_interfaces.py` 作为接口契约知识的唯一位置（失效钩子已知表 + 确定性三分类 + 端口类型表）；② 修正"种子需强制重算"的过度判断 —— 种子在 `inputs` 里，ComfyUI 签名已覆盖；③ 修复**把文件路径喂给 IMAGE 端口**的缺陷（新增 `image.file` 规则 + `_coerce_for_port` 自动注入 `LoadImage` + 路径派生确定性节点 id）；④ 环境哈希纳入钩子存在性（ABI 变化），新增 `FINGERPRINT_HOOK_CHANGED` 漂移；⑤ 新增 §4.2.1 三条 runtime 硬约束。测试 69 → 89 项 |
| v1.3 | 2026-10-11 | **降噪修正**：新增官方确定性节点白名单 `KNOWN_PURE_CLASS_TYPES` 与第三方节点在册表 `THIRD_PARTY_NODES_IN_USE`，区分"未收录"与"确实未知"；确定性存疑告警改为**按 `class_type` 去重**并声明影响范围。实测同一镜头图的告警由 **9 条降至 1 条**，且保留的那条是真实的（`IPAdapterAdvanced` 钩子未核实）。测试 89 → 94 项 |
| v1.4 | 2026-11-18 | 口径统一为 **11 个分层包 / 守卫 12 层**；§2.1 状态改为全部已实现；§2.5/§2.6 从文末移入 §2；删已实现的"待实现契约"与实施顺序表；测试计数口径改为指向 `tests/run_all.py` |


