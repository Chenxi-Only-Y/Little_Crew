# Little Crew 架构总纲

适用于 **0.9.0**。前端和 Python 后端同仓库独立构建。产品交互统一在 Web 工作台，执行、媒体和服务配置由 Python 后端提供。 [前端规范](docs/22-前端架构与交互规范.md)

## 请求与执行路径

```mermaid
flowchart LR
  UI["Web 工作台"] --> API["Python HTTP API"]
  CLI["CLI / 系列脚本"] --> Episode["整集流水线"]
  API --> Workflow["画布执行器"]
  API --> Episode
  API --> Settings["设置与外置程序管理"]
  Workflow --> Roles["职业与共享产物契约"]
  Episode --> Roles
  Roles --> Runtime["渲染、模型、白模、合成"]
  Runtime --> Review["门禁、审查与交付"]
  Episode --> Series["系列资产、章契约与预算台账"]
  Settings --> Runtime
```

| 入口 | 处理 |
| --- | --- |
| `POST /v1/workflow` | 接收节点、参数、产物连线和可选目标。校验依赖与输出类型，按拓扑序调用职业，返回逐节点状态。浏览器保存画布本身，媒体由后端落盘和提供。 |
| `POST /v1/plan` → `POST /v1/episode`（带 `plan`） | **先建画布再跑**：先返回计划（按编制/开关派生的产物视图），用户可关阶段/去职位；服务端校验依赖闭合后按计划执行。`GET /v1/runs/{id}/graph` 回填实时状态，`/pause`、`/resume` 在阶段边界等人工确认。 |
| `POST /v1/episode`、`little-crew episode` | 以剧本与运行选项为输入，按既有整集阶段编排。HTTP 任务通过 `runId` 提供状态、SSE 和交付清单。 |
| `tools/series_run.py` | 在系列目录运行多集。共享资产台账、章契约、预算和边界返工证据。 |
| `/v1/settings`、`/v1/previs/*` | 管理同机服务和白模编辑。路径启动由后端执行，白模预览可回到所属节点。 |

两条制作路径复用职业与执行能力。画布执行直接消费用户所连的产物。整集流程仍根据运行选项自行决定阶段和顺序。 [HTTP 路由](src/little_crew/api/server.py) · [画布执行](src/little_crew/runtime/node_workflow.py) · [整集编排](src/little_crew/runtime/episode.py)

## 代码分层

| 模块 | 职责 |
| --- | --- |
| `ir/` | 统一镜头 IR、规范化、验证、哈希。 |
| `capability/` | 环境能力与 ComfyUI 接口描述、快照。 |
| `models/`、`governance/` | 模型规格、供应商和本地 HTTP 适配、授权规则。 |
| `compiler/` | 从 IR 和环境能力编译执行图或请求，检查图完整性和授权。 |
| `agent/`、`agent/roles/` | L1 编排、L2 职业、L3 工具的协议与职业定义。插件通过 `PluginManifest.positions` 声明名册和入口。 |
| `review/` | 独立验收、视觉审查、返工与审片证据。 |
| `runtime/` | 调用职业和工具，管理模型通道、缓存、检查点、并发及产物。整集阶段由这里组装。 |
| `api/`、`cli/` | 对外接口和命令行。 |
| `plugin/`、`plugins/` | 插件注册机制及已有兼容导入。 |

依赖从入口走向运行时和核心。IR 处于底层。运行时将产物与规则交给审查层。具体允许依赖、根目录例外及工作区守卫由测试定义。 [架构守卫](tests/test_architecture.py)

## 职业、产物与执行通道

`agent/roster.py` 读取插件注册表，管理默认单集 17 职位及已加载的系列职位（2026-11-23：导演助理并入制片主任、对白剪辑与作曲合并为音频师）。职业定义提供身份、部门、职责和能力声明。画布每个节点实例选择一个产物类型，`contracts/workflow_contracts.json` 定义它能接入的产物，**前后端共用同一份**（后端运行期、前端构建期）。型号、服务地址与执行实现交给模型适配和运行时。 [职业表和示例连线](docs/23-职业与画布工作流.md) · [文件层次规范](docs/24-文件层次与前后端边界规范.md)

统一 IR 描述镜头意图、时长、画面约束、参考和执行参数。靠近执行时按环境能力编译，图或 HTTP 请求交给相应通道。产物进入尺寸、时长、技术及授权规则检查，再按链路进行视觉、连续性、审片与交付。可超过单一节点的全局编排、硬规则和交付证据记录仍由相应运行时阶段负责。

应用版本用于发布和显示。IR、编译规则和能力协议版本由各自模块维护，影响对应缓存键。模型与权重版本随规格和产物记录。 [目录与配置](STRUCTURE.md)
