# 交接与续跑

交接日期为 **2026-12-08**。当前应用版本为 **0.9.1**，由 Python 后端和 React 工作台组成。工作台通过 8 引擎、25 产物创建节点，后端按 15 个默认单集职位（+ 按需加载 `showrunner`）执行。小导负责对话、批量/单集编排和调度诊断，预演台和剪辑台有各自的页面。 [运行指南](README.md) · [状态与待办](docs/20-待办清单.md) · [变更记录](CHANGELOG.md#091--2026-12-07)

**当前适合 Windows 单机定向内测。** 正式发布仍需完成真机供应商全套流水线回归、以及一次独立审片通过后的实际成片交付。

## 2026-12-08 当前工作树续跑

> 基于 `main`（`2dd940b`，v0.9.1）叠加本轮未提交工作树改动（详见 `CHANGELOG.md` 2026-12-08 工作树补记）。2026-12-05 及更早历史交接见 [变更记录](CHANGELOG.md)。

### 本轮关键改动

- **底层审计与模块拆分**：`prop_designer` 并入 `core_crew.py` 与 `DEFAULT_ROSTER`（默认单集职位 15 个），`tests/test_architecture.py` 新增六方契约对齐守卫；`runtime/node_workflow_roles.py` 按引擎拆出 `runtime/workflow_engines/{text,image,video,audio,previs,compose,review}.py`；补齐 0–6 层审计修复。
- **小导编排与持久体验**：新增批量画布操作（`director_batch.py`，1–40 项原子变更）、运行失败/退回诊断（`director_diagnosis.py`）、持久化导演备忘录（`director/{id}/notes` 与 `project.memory.json`）、执行策略（智能/自动/快速）、提案卡逐节点点选 pills、空白单集自动落到当前集计划（防误开新集），以及小导模型/档位/模式/策略跨对话持久化。
- **直接上传成品与工作流续跑**：`POST /v1/engine-text-artifact` 与前端支持 `终稿剧本`/`剧本草稿` 直接上传 `.txt`/`.md` 或采用描述为产物；定稿/角色设定或分镜展开新节点后，工作台与小导提示「继续运行后续节点」；顶部与小导新增双向同步的「免确认」开关（仅跳过非高风险确认，高风险删除与审片门禁保持强制）。
- **并发、空闲选模与角色定妆容错**：拆出单节点忙锁 `isNodeBusy`，运行一节点期间其余空闲节点可自由切模型/改提示；未缓存 `source` 剧本上游支持 `reuseInputs=True` 并发运行角色/场景节点，动态展开节点自动播种已配置的云端出图模型；`character.sheet` 容错匹配模型返回的角色名并按单角色规则兜底。

### 验证与安装包状态

- 前端 `npm run check` + `npm run build` 通过（exit 0）。
- 后端关键回归：`test_director.py` + `test_director_sessions.py` + `test_director_agent.py` + `test_architecture.py` **132 passed**；`test_engine_canvas.py` + `test_node_workflow.py` **128 passed**。
- 桌面端最新构建产出位于 `outputs/desktop/20261208-225139-64eb7e80/LittleCrew`（以及对应 `.zip`）。
- **待处理环境动作**：向安装目录 `D:\AI\LittleCrew` 镜像覆盖时，因用户桌面仍有旧版 `LittleCrew.exe`（PID 29020）运行，29 个可执行与 DLL 文件被占用（前端静态资源已同步，后端 Python 代码打在 `LittleCrew.exe` 内）；需关闭运行中的 `LittleCrew` 窗口后再执行 `robocopy /MIR`。

### 接手顺序

1. 先确认工作区未提交改动与 `D:\AI\LittleCrew` 同步状态：若需测试桌面端，先关闭已开窗口再从 `outputs/desktop/20261208-225139-64eb7e80/LittleCrew` 镜像覆盖。
2. 完整产品能力基线、验证流水与 11 项已知遗留见 [状态与待办](docs/20-待办清单.md)。
3. 在真机环境端到端复核：空白集经小导编排不另开集、未选节点保持剔除、终稿剧本直传触发前置展开、角色/场景资产并发生成与运行时切空闲节点模型、中途重规划续跑与免确认切换。
4. 全部验收完后收口提交，并更新 `CHANGELOG.md`。

## 维护位置

| 修改范围 | 维护位置 |
| --- | --- |
| 单集职业声明与执行入口 | `src/little_crew/agent/roles/`、`agent/roster.py` |
| 引擎计划与分镜/前置展开 | `contracts/engines.json`、`runtime/engine_canvas.py`、`frontend/src/features/canvas/ShowrunnerDialog.tsx` |
| 画布连线、执行、分引擎与缓存 | `contracts/workflow_contracts.json`、`runtime/node_workflow.py`、`runtime/workflow_engines/`、`runtime/engine_node_cache.py` |
| 小导编排、会话、批量与诊断 | `runtime/director_harness.py`、`director_session.py`、`director_batch.py`、`director_diagnosis.py`、`director_policy.py` |
| 既有整集任务及报告 | `runtime/episode.py`、`runtime/report_html.py`、`api/server.py` |
| 外置程序、供应商与可选模型 | `api/local_services.py`、`api/provider_settings.py`、`runtime/canvas_models.py`、`config.py` |
| 白模、视频、剪辑与工作区 | `runtime/blender/`、`runtime/video_operator.py`、`runtime/edit_timeline.py`、`runtime/workspace_folders.py` |
| 网页搜索与跨集素材 | `runtime/reference_search.py`、`runtime/series_assets.py`、`runtime/series_characters.py` |
| 系列运行、场景资产与费用 | `tools/series_run.py`、`runtime/series_bible.py`、`runtime/series_budget.py` |
| 页面、交互、媒体呈现 | `frontend/src/app/`、`frontend/src/features/`、`frontend/src/shared/` |

真实凭据留在仓库外（默认 `D:\AI\ds.8\api key\little-crew.env`，换机通过 `LC_SECRETS_FILE` 指定）；非项目一次性脚本放 `D:\AI\ds.8\附加脚本`。 [项目结构](STRUCTURE.md) · [文件边界](docs/24-文件层次与前后端边界规范.md)
