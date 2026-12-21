# Little Crew 架构总纲

适用于 **1.0.0-rc1**。前端和 Python 后端同仓库独立构建。产品交互由同一套 React 工作台提供，可在浏览器或 Windows 桌面窗口使用。Python 后端管理执行、媒体和服务配置。 [前端规范](docs/22-前端架构与交互规范.md)

## 请求与执行路径

```mermaid
flowchart LR
  UI["Web 工作台"] --> API["Python HTTP API"]
  CLI["CLI / 系列脚本"] --> Episode["整集流水线"]
  UI --> Chat["总导演对话抽屉"]
  Chat --> API
  API --> Harness["总导演 Harness"]
  Harness --> Director["总导演 Agent"]
  Harness --> Workflow["引擎画布执行器"]
  API --> Workflow
  API --> Episode
  API --> Settings["设置与外置程序管理"]
  Workflow --> Roles["职业与共享产物契约"]
  Episode --> Roles
  Roles --> Runtime["渲染、模型、白模、合成"]
  Runtime --> Review["门禁、审查与交付"]
  Runtime --> Media["媒体、系列资产与节点缓存"]
  Episode --> Series["章契约与预算台账"]
  Settings --> Runtime
```

| 入口 | 处理 |
| --- | --- |
| `POST /v1/engine-plan` → `POST /v1/engine-workflow` | 从剧本或画布配置生成并校验引擎计划。支持在 `POST /v1/engine-text-artifact` 直接写入或上传结构化剧本（`.txt`/`.md`/直采文本）并同步前置画布；`POST /v1/engine-input-versions` 核对输入摘要。确认后按节点依赖调用职业，互不冲突的单节点可并发执行并记录逐节点状态和缓存。 |
| `POST /v1/workflow` | 既有职业画布接口，校验职业、参数与产物连线后按依赖执行，继续服务其现有调用方。 |
| `POST /v1/plan` → `POST /v1/episode`（带 `plan`） | **先建画布再跑**：先返回计划（按编制/开关派生的产物视图），用户可关阶段/去职位；服务端校验依赖闭合后按计划执行。`GET /v1/runs/{id}/graph` 回填实时状态，`/pause`、`/resume` 在阶段边界等人工确认。 |
| `POST /v1/episode`、`little-crew episode` | 以剧本与运行选项为输入，按既有整集阶段编排。HTTP 任务通过 `runId` 提供状态、SSE 和交付清单。 |
| `tools/series_run.py` | 在系列目录运行多集。共享资产台账、章契约、预算和边界返工证据。 |
| `/v1/settings`、`/v1/providers`、`/v1/previs/*` | 管理本机服务、模型配置、工作台备份与白模预演。包含 `/v1/settings/workspace-archive*`。 |
| `/v1/workspaces/*`、`/v1/script-file/read` | 管理可选本机工作区媒体目录（`prepare`/`collect`/`rename`）及桌面/绝对路径剧本安全读取。 |

画布只消费运行范围内允许的产物和节点输入。分镜表产出后，以实际镜头和稳定标识扩展逐镜节点。剧本和节奏进入分镜依据，对已变化镜头重建绑定，对可复用结果保留缓存。整集流程按运行选项组装其阶段。 [HTTP 路由](src/little_crew/api/server.py) · [引擎画布](src/little_crew/runtime/engine_canvas.py) · [整集编排](src/little_crew/runtime/episode.py)

### 代码入口与职责

| 入口 | 具体实现 |
| --- | --- |
| HTTP 服务 | `api/server.py` 将请求分给 `*_routes.py`。传输、路径校验和任务处理各自由 `http_transport.py`、`api_paths.py`、`api_handlers.py` 负责。 |
| 编译与画布 | `compiler/compile_rules.py`、`compile_ports.py`、`compile_bindings.py` 处理编译约束。`runtime/engine_plan.py` 生成计划，`engine_canvas.py` 调用。 |
| 整集制作 | `episode.py` 保留阶段顺序，`episode_*.py` 分担镜头、审核、音视频和交付。启动和恢复都不单独向模型发送探活消息。 |
| 小导 | `director_harness.py` 组织会话轮次，提案、工具、观察和执行独立维护。目标、会话上下文、后台模型任务由 `director_goals.py`、`director_session_context.py` 和 `director_model_job.py` 管理。 |
| 工作台 | `engineDraft.ts` 管理草稿和恢复，`EngineInputFields.tsx` 呈现节点输入。`directorMessages.ts` 与 `DirectorResults.tsx` 分担消息处理和结果展示。 |

## 对话式总导演

| 层 | 边界 |
| --- | --- |
| Agent | 根据用户意图和工作台上下文提出制作计划、调度动作或节点提示词。可换文本模型，专业产物和审核意见由对应职业交付。 [决策与工具约定](src/little_crew/agent/workbench_director.py) |
| Harness | 每轮重读当前计划下的运行和预算，经白名单校验读取产物或生成单步/批量提案（`director_batch.py` 支持单次 1–40 项原子操作、`$ref` 引用与产物批量操作）。确认绑定画布快照与用户点选的节点范围（`selectedNodeIds`），并在空画布时自动将需求/分集表单路由到当前集；运行进入同一引擎接口，支持运行后失败/退回只读诊断（`director_diagnosis.py`）。 [调度与确认](src/little_crew/runtime/director_harness.py) · [批量编排](src/little_crew/runtime/director_batch.py) · [流式循环](src/little_crew/runtime/director_dialogue.py) |
| 对话 UI | 全局 `DirectorCompanion` 管理浮窗和侧栏。会话显示节点引用、轮次刻度、工具摘要、计划差异、自动化档位、任务进度与人工接管。[对话抽屉](frontend/src/features/canvas/DirectorDrawer.tsx) |

### 会话与上下文

总导演按 L0 权限与工具、L1 项目档案、L2 实时运行、L3 对话与结构化摘要、L4 关键词检索组织上下文。预算按状态 35%、对话 25%、规则与工具 20%、项目档案 10%、检索与输出 10% 划分，使用 UTF-8 字节估算。压缩状态时保留版本与运行标识，裁剪旧对话时保留全部待确认动作。系列目录中的 `project.memory.json` 记录确认后的风格、节奏、模型偏好、决策以及持久化导演备忘录（`directorNotes`，L1 最多注入 20 条）。 [上下文实现](src/little_crew/runtime/director_context.py)

当前对话使用 V2 工作流。模型结合快照选工具，后端校验参数、画布归属、计划版本、计费与风险。简短、标准、重分析配置轮数与输入输出上限。旧接口仍保留兼容策略，V2 使用统一的 `WORKFLOW_TOOLS`。具体上限、工具和用户可见行为见[小导会话与外部接入](docs/27-小导会话与外部接入.md)。

`goals` 跟踪用户目标、动作和运行。计划变更等待应用回执，异步派活等待运行结果，核验产物或记录诊断后再决定是否继续。外部 Harness 通过授权的客户端连接读取状态、提交提案并查询事件，客户端不能代替用户审批。剧组讨论记录与工作流依赖分开维护。

会话、原始消息、计划差异、操作结果与上下文哈希写入任务目录的 `director-sessions.sqlite3`。运行产物和执行证据仍由引擎记录，审计按会话联回任务。审计记录云端文本请求及供应商返回的 token 用量，实际费用由服务商结算。

工作台和小导通过同一个引擎服务派发与控制任务。任务记录按 runId 增量写入 `runs.sqlite3`，首次启动时从旧任务表导入。小导用画布身份读取运行历史，用计划哈希区分当前结果和上一版产物。应用回执按确认时的计划版本校验。 [引擎工作流服务](src/little_crew/runtime/engine_workflow_service.py) · [任务记录](src/little_crew/runtime/run_registry.py)

### 本机接口

画布、小导和资产库通过 `/v1/workflow-frames`、`/v1/workflow-videos`、`/v1/workflow-audio` 发送文件。仅这三个写入接口支持 `application/octet-stream`，仍执行鉴权、来源与长度检查。选段参数或剪辑素材标记由 `X-Little-Crew-Upload` 传入。服务端逐块落盘，在请求结束时清理临时文件。旧客户端可继续使用 JSON 内的 Base64，旧 JSON 音视频请求仍受原来的请求体上限约束。

| 接口 | 用途 |
| --- | --- |
| `POST /v1/director/session` | 按项目和分集创建或同步会话，默认 `propose`。 |
| `GET /v1/director/{id}/state` | 读取实时快照、计划版本、待确认项和关联任务。 |
| `POST /v1/director/{id}/message` | 接收带 `idempotencyKey`、`expectedPlanVersion` 的指令，或请求停止模型分析。 |
| `GET /v1/director/{id}/events` | SSE 返回模型、工具、确认卡和任务更新，支持 `Last-Event-ID`。 |
| `POST /v1/director/{id}/confirm` | 批准（支持 `selectedNodeIds`）、拒绝或记录画布应用回执。 |
| `POST /v1/director/{id}/season` | 小导同系列逐集 `inspect`、`preview`、`dispatch`。预览绑定会话、快照、目标和运行证据，手动确认后调用现有工作流，按票据防重复。 |
| `GET /v1/director/{id}/audit` | 按游标回放会话事件、上下文和任务证据。 |
| `GET` / `POST /v1/director/{id}/notes` | 读取、写入与删除当前系列/分集的持久化导演备忘录。 |
| `POST /v1/director/episodes/preview` | 预览长剧本按集拆分或均分方案。 |
| `POST /v1/director/propose` · `confirm` · `model-offer` · `model-stream` | 无会话快速提案、确认及 NDJSON 模型流式接口。 |

V2 在服务端对实际动作分级。自动化仅可自动应用符合条件的低风险操作，付费及高风险动作走确认，移除门禁直接拒绝。已取消工作台全渠道预算和文本单次费用前置条件。系列 CLI 另有可选预算策略。

工作台统一使用引擎画布，旧模板标识在打开时映射到引擎模板。底部 AI 球（`DirectorCompanion.tsx`）全局常驻，浮动窗与右侧抽屉切换不丢会话，右侧栏悬浮显示并保持画布交互。输入 `@` 可搜索当前画布节点，也可以直接点选卡片；引用绑定真实节点 ID，由后端按当前画布校验。

## 代码分层

后端按严格有向的 **13 个层**（`LAYER_ORDER`：`version` → `config` → `ir` → `governance` → `models` → `capability` → `compiler` → `agent` → `review` → `runtime` → `api` → `cli` → `desktop`）组织：

| 模块 | 职责 |
| --- | --- |
| `version.py`、`config.py` | 应用与协议版本号、环境与外部密钥路径解析。 |
| `ir/` | 统一镜头 IR、规范化、验证、哈希。 |
| `capability/` | 环境能力与 ComfyUI 接口描述、快照。 |
| `models/`、`governance/` | 模型规格、供应商和本地 HTTP 适配、授权规则。 |
| `compiler/` | 从 IR 和环境能力编译执行图或请求，检查图完整性和授权。 |
| `agent/`、`agent/roles/` | L1 编排、L2 职业（含 `prop_designer`）、L3 工具与小导协议定义。插件通过 `PluginManifest.positions` 声明名册和入口。 |
| `review/` | 独立验收、视觉审查、返工与审片证据（运行时可调用验收层，验收层不能反向依赖运行时）。 |
| `runtime/` | 调用职业和工具，按引擎拆分在 `runtime/workflow_engines/`（`text`/`image`/`video`/`audio`/`previs`/`compose`/`review`/`free`），管理通道、缓存、检查点、并发、系列资产、工作区目录及小导服务。 |
| `api/`、`cli/` | HTTP 接口、SPA 回退、命令行自检与 `director_mcp.py` 外部接入。 |
| `desktop/` | Windows WebView 窗口、本机服务生命周期和 `update.py` 离线更新。 |
| `plugin/`、`plugins/` | 插件注册机制及名册装填（层序豁免）。 |

桌面入口管理窗口及本机服务的起停。浏览器和桌面共用 HTTP API、前端静态托管和制作运行时。已运行的本机服务只有在工作目录身份一致时才会被桌面端复用。

依赖从入口走向运行时和核心。IR 处于底层。运行时将产物与规则交给审查层。具体允许依赖、根目录例外及工作区守卫由测试定义。 [架构守卫](tests/test_architecture.py)

## 职业、产物与执行通道

单集名册声明 **21 个职位**，系列另按需加载 `showrunner`。引擎目录含 **8 类引擎、25 种产物**，白模预演按插件状态启用。`contracts/engines.json` 维护引擎和产物，`workflow_contracts.json` 维护职业输入输出，`role_params.json` 维护参数。变更需核对代码名册和[职业表](docs/23-职业与画布工作流.md#引擎产物与职业)。

统一镜头 IR 描述适用渲染路径的镜头意图、时长、画面约束、参考和执行参数，编译层据环境能力生成对应图或请求。画布连线还校验产物类型，文本、资产和时间线分别有其结构校验。生成产物按适用链路进入技术检查、授权规则、视觉验收、连续性和交付。词句遵从与跨视图一致性仍需用产物核对。

同一职业可以调用主模型、创意提示词模型和视觉理解模型。视觉模型的结构化证据和生成模型的媒体由运行时记录，连线消费约定产物。系列资产索引和缓存供工作台复用，整集和系列流程仍保有独立交付及预算台账。 [模型与资产](docs/25-模型-参考素材与资产库.md)

应用版本用于发布和显示。IR、编译规则和能力协议版本由各自模块维护，影响对应缓存键。模型与权重版本随规格和产物记录。 [目录与配置](STRUCTURE.md)
