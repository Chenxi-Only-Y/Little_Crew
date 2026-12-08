# Little Crew 架构总纲

适用于 **0.9.1**。前端和 Python 后端同仓库独立构建。产品交互由同一套 React 工作台提供，可在浏览器或 Windows 桌面窗口使用。Python 后端管理执行、媒体和服务配置。 [前端规范](docs/22-前端架构与交互规范.md)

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

## 对话式总导演

| 层 | 边界 |
| --- | --- |
| Agent | 根据用户意图和工作台上下文提出制作计划、调度动作或节点提示词。可换文本模型，专业产物和审核意见由对应职业交付。 [决策与工具约定](src/little_crew/agent/workbench_director.py) |
| Harness | 每轮重读当前计划下的运行和预算，经白名单校验读取产物或生成单步/批量提案（`director_batch.py` 支持单次 1–40 项原子操作、`$ref` 引用与产物批量操作）。确认绑定画布快照与用户点选的节点范围（`selectedNodeIds`），并在空画布时自动将需求/分集表单路由到当前集；运行进入同一引擎接口，支持运行后失败/退回只读诊断（`director_diagnosis.py`）。 [调度与确认](src/little_crew/runtime/director_harness.py) · [批量编排](src/little_crew/runtime/director_batch.py) · [流式循环](src/little_crew/runtime/director_dialogue.py) |
| 对话 UI | 全站底部 AI 球（`DirectorCompanion.tsx`）可在任意页面唤醒小导，支持浮动框与右侧抽屉切换，恢复服务端会话与待确认动作；展示逐节点点选提案卡、来源卡、免确认开关（opt-in `autoRun`，不绕过高风险或审片门禁）、中途重规划续跑提示、导演备忘录与任务诊断卡片。 [总导演抽屉](frontend/src/features/canvas/DirectorDrawer.tsx) |

### 会话与上下文

总导演按 L0 权限与工具、L1 项目档案、L2 实时运行、L3 对话与结构化摘要、L4 关键词检索组织上下文。预算按状态 35%、对话 25%、规则与工具 20%、项目档案 10%、检索与输出 10% 划分，使用 UTF-8 字节估算。压缩状态时保留版本与运行标识，裁剪旧对话时保留全部待确认动作。系列目录中的 `project.memory.json` 记录确认后的风格、节奏、模型偏好、决策以及持久化导演备忘录（`directorNotes`，L1 最多注入 20 条）。 [上下文实现](src/little_crew/runtime/director_context.py)

问候、身份和进度使用快模型，画布状态由后端读取，确认和缺少关键参数的澄清由会话规则处理。待澄清项随计划版本写入审计，重复澄清展示可点击选项。需要全文资料时才检索输入剧本、生成的剧本与审片报告、系列资产、历史决策和随项目提供的指南。每段资料带来源编号与出处。 [对话路由](src/little_crew/runtime/director_conversation.py) · [资料检索](src/little_crew/runtime/director_retrieval.py)

| 模式 | 模型与权限 | 单轮输出上限 | 确认 |
| --- | --- | --- | --- |
| 对话 | 云端快模型，只读计划和项目状态 | 350 tokens | 已配置的快模型直接回复 |
| 编排 | 确定的请求直接产出结构化提案；支持批量画布变更（1–40 步）、读写节点提示词与资产绑定/登记 | 1,600 tokens | 云端分析费用、写操作与派活默认需确认（开启工作台「免确认」后仅自动应用非高风险提案） |
| 重分析 | 云端强模型，只读计划、状态或产物，按题目检索来源与深度诊断 | 3,000 tokens | 费用预估和范围先确认 |

自动按消息路由，输入框支持切换模式与执行策略（`smart` 智能优先 / `auto` 混合策略 / `fast` 仅规则），所选快模型、重分析模型、推理档位、模式与策略在 `localStorage` 跨对话/跨集持久化。每轮记录模式、输入上界和模型输出上限，超长请求在调用前拦截。快照、历史、附件和工具数据在云端发送前脱敏，服务商密钥仅用于认证请求。 [模式策略](src/little_crew/runtime/director_policy.py)

会话、原始消息、计划差异、操作结果与上下文哈希写入任务目录的 `director-sessions.sqlite3`。运行产物和执行证据仍由引擎记录，审计按会话联回任务。审计记录云端文本请求及供应商返回的 token 用量，实际费用由服务商结算。

工作台和小导通过同一个引擎服务派发与控制任务。任务记录按 runId 增量写入 `runs.sqlite3`，首次启动时从旧任务表导入。小导用画布身份读取运行历史，用计划哈希区分当前结果和上一版产物。应用回执按确认时的计划版本校验。 [引擎工作流服务](src/little_crew/runtime/engine_workflow_service.py) · [任务记录](src/little_crew/runtime/run_registry.py)

### 本机接口

| 接口 | 用途 |
| --- | --- |
| `POST /v1/director/session` | 按项目和分集创建或同步会话，默认 `propose`。 |
| `GET /v1/director/{id}/state` | 读取实时快照、计划版本、待确认项和关联任务。 |
| `POST /v1/director/{id}/message` | 接收带 `idempotencyKey`、`expectedPlanVersion` 的指令，或请求停止模型分析。 |
| `GET /v1/director/{id}/events` | SSE 返回模型、工具、确认卡和任务更新，支持 `Last-Event-ID`。 |
| `POST /v1/director/{id}/confirm` | 批准（支持 `selectedNodeIds`）、拒绝或记录画布应用回执。 |
| `GET /v1/director/{id}/audit` | 按游标回放会话事件、上下文和任务证据。 |
| `GET` / `POST /v1/director/{id}/notes` | 读取、写入与删除当前系列/分集的持久化导演备忘录。 |
| `POST /v1/director/episodes/preview` | 预览长剧本按集拆分或均分方案。 |
| `POST /v1/director/propose` · `confirm` · `model-offer` · `model-stream` | 无会话快速提案、确认及 NDJSON 模型流式接口。 |

派活默认由用户确认（或开启 opt-in「免确认」后仅自动确认非高风险提案），提交后以任务 ID 跟进后台执行。全渠道预算和文本单次费用上限已取消，不可越过红线：审片/合规门禁、高风险删除、凭据配置与交付批准工具绝不向模型开放，亦不可通过免确认跳过。外部 Director Protocol（MCP/HTTP）留待后续。 [会话实现](src/little_crew/runtime/director_session.py) · [验收用例](tests/test_director_sessions.py)

工作台统一使用引擎画布，旧模板标识在打开时映射到引擎模板。底部 AI 球（`DirectorCompanion.tsx`）全局常驻，浮动窗与右侧抽屉切换不丢会话，右侧栏独立占用空间并保持画布交互。输入 `@` 可搜索当前画布节点，也可以直接点选卡片；引用绑定真实节点 ID，由后端按当前画布校验。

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
| `review/` | 独立验收、视觉审查、返工与审片证据（与 `runtime/` 同层互不 import）。 |
| `runtime/` | 调用职业和工具，按引擎拆分在 `runtime/workflow_engines/`（`text`/`image`/`video`/`audio`/`previs`/`compose`/`review`），管理通道、缓存、检查点、并发、系列资产、工作区目录及小导服务。 |
| `api/`、`cli/` | HTTP 接口（70 条路由 + SPA 回退）和命令行自检。 |
| `desktop/` | Windows WebView 窗口宿主与同工作目录本机服务复用/生命周期管理。 |
| `plugin/`、`plugins/` | 插件注册机制及名册装填（层序豁免）。 |

桌面入口管理窗口及本机服务的起停。浏览器和桌面共用 HTTP API、前端静态托管和制作运行时。已运行的本机服务只有在工作目录身份一致时才会被桌面端复用。

依赖从入口走向运行时和核心。IR 处于底层。运行时将产物与规则交给审查层。具体允许依赖、根目录例外及工作区守卫由测试定义。 [架构守卫](tests/test_architecture.py)

## 职业、产物与执行通道

插件注册表管理 **15 个默认单集职位**（已包含合并入 `DEFAULT_ROSTER` 的道具设计师 `prop_designer`）与按需加载的系列总导演（共 16 个）。引擎画布通过 **8 引擎、25 产物**表达可见制作入口。白模、封面、场记的既有实现按分镜、后期、审片职责编排。`contracts/engines.json` 维护引擎与产物的映射，`workflow_contracts.json` 维护职业输入输出，`role_params.json` 维护整集参数，三契约与代码名册保持严格对齐。 [职业和产物映射](docs/23-职业与画布工作流.md) · [契约边界](docs/24-文件层次与前后端边界规范.md)

统一镜头 IR 描述适用渲染路径的镜头意图、时长、画面约束、参考和执行参数，编译层据环境能力生成对应图或请求。画布连线还校验产物类型，文本、资产和时间线分别有其结构校验。生成产物按适用链路进入技术检查、授权规则、视觉验收、连续性和交付。词句遵从与跨视图一致性仍需用产物核对。

同一职业可以调用主模型、创意提示词模型和视觉理解模型。视觉模型的结构化证据和生成模型的媒体由运行时记录，连线消费约定产物。系列资产索引和缓存供工作台复用，整集和系列流程仍保有独立交付及预算台账。 [模型与资产](docs/25-模型-参考素材与资产库.md)

应用版本用于发布和显示。IR、编译规则和能力协议版本由各自模块维护，影响对应缓存键。模型与权重版本随规格和产物记录。 [目录与配置](STRUCTURE.md)

