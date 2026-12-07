# 交接与续跑

交接日期为 **2026-12-07**。当前应用版本为 **0.9.1**，由 Python 后端和 React 工作台组成。工作台通过引擎和产物创建节点，后端按职业执行。小导负责对话、编排和调度，预演台和剪辑台有各自的页面。

**当前适合 Windows 单机定向内测。** 正式发布仍需完成供应商视频通道复核，以及一次独立审片通过后的实际成片交付。当前工作树干净；本地只保留 `main`，指向 v0.9.1 发布提交，标签 `v0.9.1` 与 `main` 已推送远端，远端 `rollback/after-ab` 已删除。接手前先看 `git status --short` 和最近提交，不要回退到旧基线。 [运行指南](README.md) · [变更记录](CHANGELOG.md#091--2026-12-07) · [上线验收底稿](outputs/_release-audit-20261205/上线验收报告.md)

## 2026-12-07 续跑（最新，先看本节）

> 2026-12-05 及更早记录保留为历史；本节是当前最新状态，冲突时以本节为准。完整交接底稿见 [docs/27 小导编排与工作区交接](docs/27-小导编排与工作区交接.md)。

### 本轮改动

| 范围 | 当前行为 |
| --- | --- |
| 项目菜单 | 顶部「＋ 新建季」；每个季标题右侧「＋」新建该季单集；展开后的「新建单集」保留。 |
| 单集号 | 允许中文、字母、数字、横线、下划线；内部计划自动换成安全 ID，避免后端节点 ID 校验失败。 |
| 工作区 | 可选根目录；`<根>/<项目名>/<集号>/角色…封面` 只收图片/视频/音频；项目改名移动季目录，集号改名移动集目录，只改标题不动目录。 |
| 系列分集 | 从小导一次拆多集，同一系列项目下各集独立画布/计划/运行；创建时可指定工作区，批量准备同季每集目录。 |
| 小导资产 | 可直接把图片登记为人物/场景/道具资产，或采用人物资产到当前集，不必先建参考图节点；自动归档只收人物锚点、场景图、道具图。 |
| 剧本导入 | 编排弹窗支持上传、绝对路径读取、桌面端系统文件选择；上传文本附件后「导入剧本并编排」自动预填。 |
| 编排弹窗 | 固定头/页签/底部，正文单一滚动；打开和切换模式回首屏；产物改卡片；画风只保留一个下拉，创建时不再固定灯光/色彩。 |
| 下拉与滚动 | 原生 `<select>` 全部改为黑曜石自定义菜单；按鼠标位置优先滚内层，到边界回主内容；菜单外滚轮先收起菜单，不串滚画布。 |
| 窗口拖动 | 导航空白处和工作台标题空白处可拖原生窗口；标题按钮在拖动层之上，项目菜单可正常打开。 |

### 验证与产物

- 前端 `npm run check` + `npm run build` 通过；后端全量 `pytest tests` 通过；`tests/test_architecture.py` 架构/边界守卫 PASS。日志在 `outputs/_handoff-20261207/`。
- 实际从首页 → 工作台 → 唤醒小导 → 导入剧本并编排：首屏 `scrollTop=0`，正文滚轮后 `scrollTop=300`；画风下拉滚动并选中成功，弹窗保持打开。
- 最新安装包：`outputs/desktop/20261207-193411-8396a463/LittleCrew-Windows-x64.zip`（27,237,648 B，SHA256 `33D96C56…D5DC`）；`--smoke-test` 通过，安装后 `/healthz` 返回 0.9.1。安装目录 `D:\AI\LittleCrew`，工作区根 `D:\AI\ds.8\Little_Crew`。
- 架构守卫额外确认：项目根白名单、前后端只经 `contracts/`、文档编号连续且全部索引；本轮新增源码均在 `frontend/src/`、`src/little_crew/`、`tests/`、`docs/` 内。工作区根 `D:\AI\ds.8` 现在只保留 `附加脚本/`、`审计脚本/`、`api key/`、`Little_Crew/`；临时探针和根目录历史产物已整理到 `附加脚本/scripts|media|logs|misc/20261207_根目录整理/`，没有把临时脚本或报告写进仓库。

### 已知未完成

1. 没有季级小导统筹多集；当前每集一个线程，建议一次只跑一集。
2. 没有 `generate_image` / `edit_image` 快捷任务；小导仍通过画布节点间接生图。
3. 资产版本、收藏、最近使用、哈希去重、孤儿媒体清理未实现。
4. 视频上传为动态资产、场景/道具资产的跨集采用（不只人物）未完成。
5. 旧草稿/旧计划的中文集号、旧工作区目录、旧自动归档条目需要逐项兼容验证。

### 接手顺序

1. 先看 `git status --short`；正常情况下工作树干净，本地 `main` 在 v0.9.1 发布提交。
2. `backup/p4-p5` 实验分支已删除，其快照提交仍可通过 Git reflog 找回；不要回退到旧 main。
3. 用当前工作树重建 Windows x64 包，不要用旧包测新改动。
4. 真机回归：项目菜单切换/新建季/集、工作区目录改名、系列分集、画风下拉滚动、编排弹窗首屏与正文滚动、小导对话滚动、窗口拖动。
5. 测试通过后再更新 `CHANGELOG.md`、`HANDOFF.md` 和 `docs/27`。

## 2026-12-05 晚间续跑（历史）


> 下方「本轮已落地 / 两集实测 / 验证与发布物 / 接手顺序」保留为当日白天记录；本节是续跑后的最新状态，冲突时以本节为准。

### 本轮修复（均带回归测试）

| 问题 | 修改位置 | 说明 |
| --- | --- | --- |
| 88api 参考图上传与成片下载 403 | `runtime/video_88api.py` | 根因是 Cloudflare 对 Python-urllib 默认 UA 返回 `error code: 1010`，不是账号/权限问题。`_open()` 统一补浏览器 UA。H3 原成片已下载验证（887,961 B / 4.458s / 1344×768 h264+aac）；4s 图生视频完整链路复测成功（见下方运行记录）。 |
| 系列连续性记账字段污染缓存指纹 | `runtime/engine_node_cache.py` | 复用系列资产时值里带 `seriesContinuity`，参与指纹后，系列归档新资产会让上游 `scene.image` 指纹变化、所有下游 `shot.image` 缓存键失效——即「E01 局部重拍后仅复用审片受阻」的根因。`_fingerprint` 排除该字段。测试 `test_retake_keeps_downstream_reuse_when_series_assets_are_archived`。 |
| 模型分镜漏填 `characters` | `runtime/node_workflow_roles.py` | E02 首镜角色为空触发审片 major（update_binding）。规则分镜本来给每镜填场次角色，模型路径漏填时按场次剧本 `@角色` 兜底补齐。测试 `test_model_shot_list_fills_scene_cast_when_characters_missing`。 |
| 画布镜头边缘淡变导致成片接缝单帧纯黑 | `runtime/video_operator.py`、`runtime/node_workflow_roles.py`、`runtime/engine_canvas.py` | `render()` 默认 0.12s 首尾淡入淡出，cut 拼接处出现单帧纯黑（E02 终审 blocker「5.00s 纯色」）。新增 `fade` 参数（`fade<=0` 时省略 fade 滤镜），画布片段传 `fade=0.0`；`shot.video` 引擎版本升到 v4 使旧片段重渲。测试 `test_canvas_shots_have_no_black_frame_at_cut`。 |
| 自检 C1 误判 `probe --json` | `cli/check.py` | 自检把 stdout/stderr 合流捕获，而设计是告警走 stderr、stdout 保持纯 JSON；本地自定义供应商同名告警会让 C1 假红并少跑 2 项。新增 `_run_cli_split()`，C1/C4 分开捕获。 |

### 验证与产物

- 全量自检：**pytest 222 passed**；`tests/run_all.py` **3598/3598 通过，架构守卫 PASS**（最后一次复跑 367s）。日志：`outputs/_handoff-20261205/selfchecks.log`、`pytest.log`、`pytest.xml`。
- 新便携包：`outputs/desktop/20261205-192346-16ad88b4/LittleCrew-Windows-x64.zip`，27,141,597 B，SHA256 `BFBDDC22…97B7`；解包 `--smoke-test` 冷启动 PASS。**旧包 `20261205-172212` 早于本轮全部修复，不要再用于测试。**
- H3 运行记录：原 t2v 任务 `task_ckZwAtzxlFrm0Htfodh4Z6srxQ3qg16v` 已取回成片；图生视频复测任务 `task_YG43r9ylijiOWyk5XutIfP1dm6E9Rav5`（4s，854×480，316,434 B，218.3s 全链路通过）。
- 两集样本复核（隔离目录 `outputs/_handoff-20261205/e01e02-paid/`，原样本 `outputs/_release-fixes-20261205/cloud-8e9823ea` 未改）：
  - E01：复审 `review.precompose=PASS`，成片 9.0s / 327,299 B，终审 **pass**（issues 空）。
  - E02：`characters` 已补全、跨集道具复用 `propReusedE01ToE02=true`；复审 PASS，成片 10.0s / 220,914 B；终审 **revise**（只剩手部/手指类 warning，无 blocker；黑帧 blocker 已消除，接缝帧实测亮度 82.9）。
  - 交付件：`outputs/_handoff-20261205/e01e02-paid/delivery/{E01,E02}-master.mp4`（含接缝/手部证据帧）。完整记录：`outputs/_handoff-20261205/two-episode-recheck.md`。
- 付费调用记录（供对账）：H3 4s 生成 1 次；云端 gpt-image-2.6 约 10 张（含两轮缓存策略重试与少量诊断误触发）；MiMo 审片/终审约 8 次。以 88api / Sudorelay / 小米账单为准。
- 最终包恢复演练（2026-12-05 22:10）：用 `portable-final` 的 `LittleCrew.exe --restore-archive handoff-workspace.zip --smoke-test` 退出 0；恢复目录含 `workspace.json`（1 项目 / 1 画布）、工作台媒体、系列资产、`runs.sqlite3`，服务与页面自检 PASS。
- 工作树与快照（**发布收口，2026-12-05 22:00**）：本轮改动已提交到分支 `rollback/after-ab`：
  - `312f0c2` `feat: ... (handoff baseline)` —— 交接基线，236 文件 +30172/−5458（等价于快照 v1 的全量工作树）；
  - `92d242d` `fix: ...` —— 本轮 5 项修复 + 3 条回归测试 + CHANGELOG；
  - HEAD 为本文档收口提交。快照 `refs/backup/handoff-20261205` 已前移到收口提交（恢复方法见 `outputs/_handoff-20261205/git-snapshot.txt`）。
  - **未推送**：`origin/main` 仍不含上述提交；推送需确认网络与远端凭据后再做。

### 已接受为残余的已知问题（2026-12-05 决定）

| 编号 | 现象 | 证据 | 判定 | 决定 |
| --- | --- | --- | --- | --- |
| KI-2026-12-05-01 | E02 成片终审 `revise`：1s / 5s / 9s 处手部、手指细节不自然 | `outputs/_handoff-20261205/e01e02-paid/delivery/E02-master.mp4`、`E02-t1-hand-crop-v2.png`；终审运行 `33dc871e6397`（黑帧修复后）、`b3d01001f792`（手部定向重画后） | 无 blocker；硬门禁 `review.precompose=PASS`，成片 10.0s / 220,914 B 可播放、可交付 | **已接受为残余（放行）**：不阻塞本轮内测交付，不继续整帧重画；下一轮用局部编辑/换镜专门修复，不再靠重 roll |

说明：2026-12-05 先因「5.00s 纯黑」被 blocker 判 `reject`，修掉画布接缝黑帧后复审通过并降为 `revise`；随后又做了一次带手部提示的定向重画（1 张云端图 + 复审），VLM 仍判 `revise` 且列出更多手部 warning，据此决定接受为残余。完整记录见 `outputs/_handoff-20261205/known-issues.md`。

### 遗留与下一步

1. **E02 手部（KI-2026-12-05-01）**：已接受为残余、不阻塞内测；下一轮用专门的「手部修复」流程（参考图局部编辑或人工换镜），不要再靠整帧重画碰运气。
2. **浏览器手工项**：`settings → 工作台备份 → 导入已恢复的画布` 的点击步骤仍未在真实浏览器验证过；后端入口/数据结构已用 API 验证通过（见 `restored-canvas-check.log`）。
3. **国际网络依赖**：88api / Sudorelay / MiMo 均需代理（本机 FlClash，WinINET 配置 127.0.0.1:7890，需 TUN 或显式 `HTTPS_PROXY`）。代理关闭时云端验收不可做。
4. 正式发布已收口到本地提交（`312f0c2` 基线 + `92d242d` 修复 + 文档收口提交），CHANGELOG 已补本轮条目；最终包恢复演练已通过。剩余：① 推送远端（需确认网络与远端凭据）；② 浏览器手工导入画布。

## 本轮已落地

| 范围 | 当前行为 |
| --- | --- |
| 首页 | 五个分页点保留。滚轮或点击圆点时，下一屏从下方覆盖当前屏。系统开启减少动态效果时使用较短的翻页过渡。 |
| TLS 与 CLI | 内置 GLM 恢复 TLS 证书校验。可用 `LITTLE_CREW_SSL_CA_BUNDLE` 补充受信任的 CA。同名模型和 TLS 告警输出到 stderr，`probe --json` 的 stdout 供机器读取。 |
| 运行恢复 | 新启动的画布任务保存续跑范围和输入签名。服务重启后工作台显示「确认续跑」，重用仍有效的缓存。计划或参数变化时要求重新确认当前计划。同一中断任务仅接受一次续跑提交。 |
| 工作台迁移 | 设置页可导出完整 ZIP，含画布、工作台媒体、系列资产、白模工程、节点缓存、运行记录和小导数据库。恢复到独立目录后导入画布清单，并重新配置模型连接。 |
| 剪辑交付 | 剪辑台有「导出草稿」和「导出交付 MP4」。交付出口使用独立的合成前检查，并核对所用视频的内容摘要。节点有失败或阻塞时，运行会显示失败并保留已完成的结果。 |
| 道具连续性 | 固定镜头数的计划识别剧本中唯一明确声明的道具，保持既有节点 ID，按命名身份复用系列资产。分镜驱动模式仍按镜头表中的道具身份编排。 |

小导继续使用与画布相同的引擎运行接口。付费调度、计划版本校验和独立审片在本轮仍是实际执行条件。此前取消的系列全渠道预算与文本单次费用上限不属于本轮修复。 [部署与迁移](docs/21-部署与外部服务.md#工作台备份与恢复)

## 两集实测

实际使用 DeepSeek Flash 分镜、GPT Image 2.6 生图及本机 FFmpeg 生成可审的镜头片段。采用虚构剧本并独立保存，原有项目未参与测试。

| 检查 | 结果与运行记录 |
| --- | --- |
| E01 | `a36606f5cea7` 产出 5 秒和 3 秒两镜，峰值 3 节点并发。分镜模型额外返回了镜头条目，固定计划实际执行两镜。首次 VLM 调用失败，交付被拦截。 |
| E02 | `ecca6a4d6b3b` 产出两个 5 秒镜头，实际复用了 E01 的角色和场景。旧固定分支重新出了道具图，本轮已修复该分支，跨集道具复用已通过离线回归。 |
| 定向返工与复审 | `01552ab0b08a` 仅重新生成 E01 第一镜的首帧，并与 E02 的工作重叠。E01 紧接返工的仅复用审片仍因上游缓存不匹配受阻。E02 的 MiMo 复审 `570f0b1ce58a` 实际抽检了 4 个画面，结果为需修改，未取得正式成片。 |
| H3 图生视频 | `ac75ec39ba6b` 路由到 88api，参考图预上传返回 HTTP 403，未走到生成提交。 |
| H3 文生视频 | `50cb4e749e53` 已提交且收到供应商完成状态，成片下载返回 HTTP 403，本机无交付件。重新测试前先查原任务和下载权限，原供应商任务引用留在测试目录的 `outputs/_workflow_media/_88api_jobs/`。 |

当前工作台配置显示 Seedance 2.0、2.0 Fast、2.0 Mini、Seedance 2.5、Magi-2 和 MiniMax H3 均支持图片输入。Seedance 2.0 和 2.5 也支持参考视频。上述能力来自可选模型目录，其他 88api 模型尚未实测本次出错的参考图上传接口。 [隔离运行目录](outputs/_release-fixes-20261205/cloud-8e9823ea/)

## 验证与发布物

- 当前源码 **219 项 pytest、77 项 CLI 自检、55 项 HTTP 接口自检通过**。架构守卫、TypeScript 和 Vite 生产构建也已通过。 [pytest](outputs/_release-fixes-20261205/verified-pytest.log) · [CLI](outputs/_release-fixes-20261205/cli-recheck.log) · [HTTP](outputs/_release-fixes-20261205/api-surface-handoff.log) · [架构](outputs/_release-fixes-20261205/architecture-final.log)
- 迁移演练把约 53 MB 的完整 ZIP 恢复到新目录，找回 4 段 MP4、系列资产和 5 条运行记录。回归另外验证了 SQLite、恢复后路径重定位、续跑去重和审片门禁。 [迁移演示包](outputs/_release-fixes-20261205/migration-smoke.zip) · [迁移演示目录](outputs/_release-fixes-20261205/migration-smoke-restored/)
- npm 生产依赖扫描未报告漏洞。桌面构建环境的 pip 由 25.0.1 更新到 26.3，OSV 复扫 25 个已安装 Python 包未返回告警。该升级发生在本机打包环境，新机器建虚拟环境后仍需核对 pip 版本。 [Python 复扫记录](outputs/_release-fixes-20261205/python-dependency-audit-upgraded.json)
- 最近生成的 Windows x64 ZIP 是 `20261205-172212-8c4d8c7b`，时间早于最后的固定镜数道具修复。上一轮便携包通过解包冷启动，这个 ZIP 的冷启动与恢复演练尚未单独记录。发给测试人员前应从当前源码重新构建，并用独立目录复测。 [最近的便携包](outputs/desktop/20261205-172212-8c4d8c7b/LittleCrew-Windows-x64.zip) · [构建日志](outputs/_release-fixes-20261205/windows-build.log)

## 接手顺序

1. 用当前工作树重建 Windows x64 包，验证冷启动、从 ZIP 恢复、浏览器画布导入和正式导出门禁。构建机可用仓库现有 wheelhouse。发布版从可追溯提交重建并签名。
2. 在 88api 查 H3 原任务和素材访问权限。优先验证已有成片能否下载，再确认是否有必要发起新的付费生成。先用短镜头复测图生视频上传到下载的完整链路。
3. 保留两集样本，复核 E01 局部重拍后上游缓存的复用问题，确认 E02 的需修改项得到处理。下一轮实际验收包括修订后复审、正式交付下载，以及真实云端固定镜数道具复用。
4. 完整自检的最近一次全套记录仍是修复前基线。个别套件已重新通过，正式发布前需要在统一环境再跑完整自检。Docker 默认命令、对外鉴权和多人隔离仍有独立验收项。 [修复前全套记录](outputs/_release-audit-20261205/selfchecks.log) · [部署资料](docs/21-部署与外部服务.md)

## 维护位置

| 修改范围 | 维护位置 |
| --- | --- |
| 单集职业声明与执行入口 | `src/little_crew/agent/roles/`、`agent/roster.py` |
| 引擎计划与分镜展开 | `contracts/engines.json`、`runtime/engine_canvas.py`、`frontend/src/features/canvas/ShowrunnerDialog.tsx` |
| 画布连线、执行、产物缓存 | `contracts/workflow_contracts.json`、`runtime/node_workflow.py`、`runtime/node_workflow_roles.py` |
| 既有整集任务及报告 | `runtime/episode.py`、`runtime/report_html.py`、`api/server.py` |
| 外置程序、供应商与可选模型 | `api/local_services.py`、`api/provider_settings.py`、`runtime/canvas_models.py`、`config.py` |
| 白模、视频、剪辑 | `runtime/blender/`、`runtime/video_operator.py`、`runtime/edit_timeline.py` 和对应制作台组件 |
| 网页搜索与跨集素材 | `runtime/reference_search.py`、`runtime/series_assets.py`、`runtime/series_characters.py` |
| 系列运行、场景资产与费用 | `tools/series_run.py`、`runtime/series_bible.py`、`runtime/series_budget.py` |
| 页面、交互、媒体呈现 | `frontend/src/app/`、`frontend/src/features/`、`frontend/src/shared/` |

开发时先查看工作区已有改动。项目文件在本仓库，非项目的一次性脚本使用仓库外的 `D:\AI\ds.8\附加脚本`。真实凭据留在仓库外，换机通过 `LC_SECRETS_FILE` 指定凭据文件。版本与产物协议各有独立维护位置。 [项目结构](STRUCTURE.md)

部署资料记录了历史镜像的实测版本。提交、远端、标签或镜像状态以 Git 和部署环境实际结果为准。 [部署与外部服务](docs/21-部署与外部服务.md)

