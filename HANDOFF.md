# 小剧组 · 下一轮对话交接

## 1.0.0-rc1 发布交接

- 仓库主分支为 `main`，候选标签为 `v1.0.0-rc1`。使用 `python tests/bump_version.py 1.0.0-rc1 1.0.0-rc1` 核对元数据，Python 分发版本为 `1.0.0rc1`。
- 从 [候选版验收](docs/20-待办清单.md#候选版验收) 开始核对。优先完成剪映原任务的导出回收、跨供应商生成对照与长时间多集运行。等待用户操作或收单不明时，不自动重新提交。
- 升级前先备份工作台。每台机器分别安装外部程序、配置凭据并核对插件版本。历史记录中的绝对路径、构建编号及样本目录只用于定位当时的环境。

### 2026-12-21 · 全项目实机回归

证据位于 `outputs/acceptance/project-1221/`。ComfyUI 查询历史与回收素材需要分别编码任务号、文件名和子目录。Windows SAPI 的输入管道显式读取 UTF-8。回归见 `tests/test_desktop_unicode_roundtrip.py`。小导在空画布安排单镜视频时需要真正的视频节点，只有取材设置的提案会要求模型修正。剪映权益确认保留原任务，查询旧任务进度，不要重新提交。5 秒原创测试片为隔离时间线验证用，未作正式交付。

### 2026-12-21 · 工作台画布专项

画布直传剧本也会检查文件名和全文季集标题。无时间码的编号内景、外景标题可直接分场，普通编号笔记不分场。回归入口 `tests/test_canvas_import_release.py`。本机已安装前端依赖时可运行 `tools/experiments/canvas_link_check.py` 对照前后端接线；`tools/desktop/verify_ui.py --canvas` 走隔离 WebView2 错传和编辑流程。真实文本验收脚本 `tools/experiments/canvas_text_acceptance.py` 默认离线，显式 `--live` 才提交云端文本，参数为 outputs/acceptance 下的新目录。逐字遵从和串稿分别记录，前者仍存在模型差异。

### 2026-12-21 · 小导误操作与回执验收

见 [验收入口](docs/27-小导会话与外部接入.md#创作场景验收)。待确认提案与撤回在 director_pending.py，运行前检查和明确引用编辑在 director_preflight.py，正文与季集核对在 director_script_import.py。新增 tests/test_director_release.py。实测证据目录为 outputs/acceptance/director-release-1221。云端只测文本，未验证实际供应商视频扣费和素材生成质量。

### 2026-12-21 · 资料库剧本绑定

手动画布的终稿缺少正文时，运行前提示补充输入。小导发送“从资料库采用本集剧本”可预览本集原文，确认后复用已有终稿节点。见 `director_script_import.py` 和 `tests/test_director_script_import.py`。桌面验收 `verify_ui.py --library-script` 覆盖先吸收再导入的路径。

### 2026-12-20 · 文档理解与岗位交接

[入口、范围与上下文](docs/27-小导会话与外部接入.md#文档理解与岗位交接)。本地扫描、原文定位与冲突选择在 runtime/document_study.py，界面在 DocumentStudy.tsx 和 StoryBookPanel.tsx。tests/test_document_study.py 包含隔离资料与模型回放。30 万字验收用合成文本，不代表实际云端阅读准确率。

### 2026-12-20 · 文档上传适配

[支持格式和使用说明](docs/27-小导会话与外部接入.md#多格式文档导入)。文档仅在文件入口转成现有文本附件，沿用原有角色、剧本、资料和工作流逻辑。Windows 可对扫描页本机识别。桌面构建 20261220-223433-a0ee8142 的打包后测试记录见 outputs/acceptance/documents-1220/frozen-docs.json，覆盖 Word 新旧格式、混合 PDF、表格、演示、富文本与中文编码。

### 2026-12-20 · 已有终稿节点导入

小导的上传剧本绑定改为单节点确认，保留手动画布。见[附件导入说明](docs/27-小导会话与外部接入.md#把附件放入已有的终稿剧本节点)。入口在 runtime/director_script_import.py。tests/test_director_script_import.py 覆盖本地导入、历史附件、错误目标、确认重放和版本回执。桌面界面测试在隔离项目里检查已应用的原文。正式作品不会因测试而更改。

### 2026-12-20 · 预览语序、引用和镜头接戏

[使用说明](docs/27-小导会话与外部接入.md#引用与镜头接戏)。新增回归见 tests/test_director_continuity_fixes.py。原 12 题第 8、11 轮和预览语序变体只做离线重放，未追加云端调用。旧《晚风》片段镜头方向与站位存在风险，不能据旧样片断言新版生成质量。证据保存在 outputs/acceptance/continuity-fixes-1220。

### 2026-12-20 · 单节点变更预览和角色视角

上轮 12 题真实复测的原定考点通过 11 项，整段复核通过 9 项。第 4、6、7 题的预览、知识边界和答复问题已做离线回放，结果在 outputs/acceptance/perspective-1220/recorded-replay.json。视角筛选位于 runtime/director_perspective.py，测试入口是 tests/test_director_creation_eval.py。详见[使用与限制](docs/27-小导会话与外部接入.md#单节点预览和防剧透)。本轮未新增云端调用。

### 2026-12-20 · 小导创作对话回归

首轮 DeepSeek Flash 的 12 轮验收有 7 轮通过、1 轮部分通过、4 轮未通过。原记录在 outputs/acceptance/intelligence-1220/report.md。修复了目标校验、只读查图、短文本交付、历史轮次隔离、编排终点与跨集定位。本次只做离线回放，不能把工具回归结果计为云端通过率。复测入口见[创作场景验收](docs/27-小导会话与外部接入.md#创作场景验收)。

### 2026-12-20 · 小导第三至第五阶段

小导「任务与反馈」已接入按依赖拆分岗位、交付记录、失败单节点重试预览、可撤回的用户纠正。计划卡、任务中心和审计回放分别展示计划、实际状态和统计。详见[入口与核验范围](docs/27-小导会话与外部接入.md#第三至第五阶段--任务与反馈)。离线回放和隔离桌面测试不能证明真实模型命中率或供应商重试行为。

### 2026-12-20 · 小导目标理解和作品图谱

入口为小导 → 作品圣经 → 图谱，以及资料 → 检索设置。详见[使用说明与回归入口](docs/27-小导会话与外部接入.md#目标核对检索设置与作品图谱)。检索模型默认关闭。本轮验证采用隔离作品、模型回放和本机 HTTP 协议测试，未发起付费请求。

### 2026-12-20 · 小导资料吸收与检索

阅读[使用说明](docs/27-小导会话与外部接入.md#先吸收资料再安排制作)。核心入口为 `runtime/director_intake.py`、`director_knowledge.py`、`director_cognition.py` 与 `director_retrieval.py`。真实五份文件仅在临时项目离线回放，用户作品需由用户确认后入库。专项场景见 `tests/test_director_intelligence.py`。本轮未做付费模型对照，不能把离线回归通过率当作云端准确率。

### 2026-12-20 · 作品圣经

入口在小导「更多操作」。后端 `runtime/story_bible.py` 负责项目资料、时间边界与岗位输入，前端 `StoryBookPanel.tsx` 负责核对和版本提交。详见[跨集交接](docs/27-小导会话与外部接入.md#作品圣经与跨集交接)。离线回归覆盖 30 集时间边界和岗位交接，云端通读与实际生成一致性未实测。

### 2026-12-20 · 审计收尾

桌面构建 `20261220-152315-c6384065` 已完成空目录启动和本地替换。模块位置见[架构总纲](ARCHITECTURE.md#代码入口与职责)，脚本入口见[复现实验](tools/experiments/README.md)。本地验证记录位于 `outputs/acceptance/finish-1220/`。整集自检使用替身和本机 FFmpeg。真实联测覆盖 Blender、OpenFilm 导入与重开、ComfyUI 图像处理，以及剪映 MCP 工具发现。尚未完成付费云端返工、剪映积分剪辑和真实扩散模型推理验收。以下为各阶段历史记录。

### 2026-12-17 · 第三阶段 01–03

已实现[镜头时间映射和岗位技能分配](docs/skill-preview/运行接入.md)，工作台专业镜头接入 14 项规则，按实际需要选用。专项用例在 [test_motion_directing.py](tests/test_motion_directing.py)。这轮仅离线验证，未更新桌面包，未发起新的云端请求。下一步 04 做参考视频解析。现有视频参考可传给支持的模型，尚未提取导演知识。多镜映射是计划数据，07 再接合镜执行和实片切点。

### 2026-12-16 · 第三阶段已开始

已完成[视频首轮对照](docs/20-待办清单.md#第三至六阶段--从镜头到交付)。文生视频被供应商拦截，首帧版已取回 5 秒样片，升机偏早，未通过整组验收。两次视频提交均已使用，不重发。下一步核对可比样例、运镜落点和原声音轨，再决定六镜验收范围。

### 2026-12-16 · 第二阶段工程收尾

[制作路线与验收边界](docs/20-待办清单.md)已更新。《站台来信》完成两集六镜的首帧制作、跨集版本复用和局部重拍。离线核对 GPT Image 2.5 / 2.6 各六张，按新规则各三张带提示保留，严格通过均为零。工程执行已验证，画面连续性未通过。此次未重调云端、未生成视频。保留原始负例，下一阶段先验证同一分镜的文生视频和首帧生视频。

### 2026-12-15 · 审片模型切换与同图复审

工作台 review_board 的首帧抽检、视频抽检及成片审片默认使用 deepseek-flash。小导在用户要求抽检且未指定模型时使用该模型。已明确选定的模型和独立合规检查保留。仅复审原八张图片，未新增生图、视频或返工。报告见本机 outputs/acceptance/p0-frame-ab-20261215-01/deepseek-flash/index.html。八次均收到 deepseek-flash 回执，使用与上轮 MiMo 相同的参考图、候选图和审片要求，未把上轮意见提供给新模型。DeepSeek 通过两张，六张需修改。该结果不代表人工核定准确率。未重跑整季云端制作，未更新已安装的桌面包。

### 2026-12-15 · 《归灯》双模型四镜对照

本机报告 `outputs/acceptance/p0-frame-ab-20261215-01/index-v2.html`。四镜均复用 E01 的角色和码头图，按文件哈希验证。GPT Image 2.5 和 2.6 两个已配置通道各出 4 张，MiMo 逐图审 8 次，原判均为 revise。未返工、未出视频。单张生图均值约 72.5 秒与 64.4 秒，未固定种子，未获取费用，不据此认定模型优劣。首镜的灰蓝天光要求与暖色场景图有冲突，特写朝向与多光源归属存在误判。
本次代码接入分镜 eyeline、openingLight、摄影构图编译及小导复核分级。实测后修正仅经离线验证。inputs.json 记录当次实际输入，postfix-inputs.json 记录后续编译结果，verification-v2.json 记录原判与新分级。新策略保留原始结论，争议回到人工核对，不授予通过。真实出图对照调用生产图片接口与视觉抽检，未重跑云端分镜模型。需要新一轮授权再实测新版提示，不要重复运行 compare.py。

### 2026-12-15 · 第一阶段生成质量闭环

[小导连续制作](docs/27-小导会话与外部接入.md#连续制作到首帧)使用生产服务推进，统一回执判断见 director_followup.receipt。真实《归灯》验收位于本机 outputs/acceptance/p0-system-20261215-01/index.html。14 步运行成功，首帧 4/4，严格逐镜通过 0/4。独立对照判 revise。角色图实际复用，场景因“暮”被当成地点而发生漂移。已修复归一化、分镜视线与首帧事件时序。断网回放已确认新版能复用 E01 人物和场景，存档输出不能证明新画面通过。下一次真实测试需重新核验两集新图、视线、灯光和桥梁一致性，保留本轮原图。未自动执行付费返工，未进入视频阶段。旧验收目录中的脚本只适用于各自独立的工作区，切勿重复提交原任务。

2026-12-13 续。已实现[声线、画风与动态视频](docs/25-模型-参考素材与资产库.md#声线画风与动态视频)、工作台侧栏拖入、生成后参考图核验。离线验证见 `tests/test_series_profiles.py` 与 `frontend/tests/assetDrag.test.mjs`。真实供应商和已安装桌面版尚未实测。

2026-12-13 补充。[跨集资产操作](docs/25-模型-参考素材与资产库.md#跨集资产操作)已接入资产库和小导整季面板。离线测试见 `tests/test_asset_collection.py` 和 `frontend/tests/assetCollection.test.mjs`。桌面安装包与云端实拍尚未验收。

上轮记录 **2026-12-13**。当时新增[小导整季统筹](docs/27-小导会话与外部接入.md#整季统筹)，在隔离项目验证两集本地镜头表的提交和核验。尚未重新打包桌面端或调用付费模型。**当前没有正在等待续跑的交接任务。** 用户如果提出新需求，优先按新需求处理。仅说「继续」时，建议先核验下方的剧本粘贴场景。

### P0 任务执行与恢复 · 2026-12-14

已接入[任务中心与原视频取回](docs/21-部署与外部服务.md#任务中心与原视频取回)。本轮修改源码和前端构建，桌面安装包沿用原版本。88api 按外接模型 API 中转站处理。取回测试使用模拟渠道和临时工作区，未向付费服务提交生成。后续重点核验打包桌面端跨集跳转、后台续跑和真实回执的取回，接入其他异步渠道需分别验证查询与下载能力。保留已有工作区和密钥配置。

## 可直接发给下一轮的开场白

> 先读 `D:\AI\ds.8\Little_Crew\HANDOFF.md` 和 `docs/20-待办清单.md`。保留现有未提交改动和本机配置。若我没有另指定任务，先用隔离项目复核小导在空白集直接粘贴剧本、建立工作流、直接定稿和失败后继续的行为。核对原文、目标集、选中范围、版本和实际运行数。先用离线测试或模拟模型，遇到问题先复现再修复。报告通过项、未验证项和变更文件，不自动提交、发布或使用真实付费模型。

## 先确认工作现场

- 在仓库根目录执行 `git status --short --untracked-files=all` 和 `git describe --tags --always`。需要复现本次源码时，以 `v1.0.0-rc1` 标签为准，开发机后续变更单独检查。
- [变更记录](CHANGELOG.md)、[策划书](docs/00-项目策划书.md)和[待办清单](docs/20-待办清单.md)保留了不同阶段的验证范围。下方较早的构建号、回归数量和未完成项按各自记录日期解读。
- 保护已有改动、项目原稿和本机配置。密钥只保存在凭据存储中。对真实任务操作时，先核对工作区、目标季集、已有回执和本轮授权。

## 建议优先复核的用户场景

之前用户把剧本直接粘到小导，在末行写「这个剧本进行工作流搭建」。空白画布却返回「当前消息没有已上传的剧本文本附件」。当前源码已支持拆分首尾要求、读取粘贴稿，并在同会话、同计划版本的空画布上找回近期原稿。离线用例已通过，下一步重点是桌面端实际交互与模型调用路径。

1. 新建隔离测试集 E01，选择「只建议」。用[手册中的短稿](docs/27-小导会话与外部接入.md#从一段正文开始)，分别测试要求在正文之前、之后和长稿末尾。只用模拟模型时应记录为离线验证。操作真实界面前留意，云端对话本身也可能产生费用。
2. 核对要求从正文中分离，末句和换行保留。确认计划前检查目标集与必要前置。直接采用终稿时原文应保留，不能把「压成一场」之类的改稿要求写成剧本正文。已经明确不需要的草稿、审读或白模不应被强加。
3. 应用建图提案后核对仍在 E01、节点与选择一致、未额外派发制作任务。计划已应用、节点已运行、产物已核验是三个状态。镜头数以实际镜头表为准。
4. 对同一版本的旧失败记录回复「继续」，核对找回原稿。切集或修改画布后，检查不会误用另一集的稿件或执行过期确认卡。若有偏差，记录会话、计划版本、动作编号及实际回执，先排除旧桌面构建或错误工作目录。

**定位顺序**　输入与附件从 [DirectorComposer](frontend/src/features/canvas/DirectorComposer.tsx) 和 [directorInput](frontend/src/features/canvas/directorInput.ts) 查起。正文识别查 [pasted_script](src/little_crew/runtime/director_context.py)，历史稿、确认与执行回执查 [director_session](src/little_crew/runtime/director_session.py)，终稿和模板应用查 [director_batch](src/little_crew/runtime/director_batch.py)。先用下面的命令区分解析、会话与界面问题。

### 最小离线回归

在仓库根目录执行。2026-12-13 交接时实跑后端 10 项、前端 2 项通过。后端 10 项已包含在上轮 402 项中，勿重复累加。前端使用本机 Node.js 26.3.1，直接加载 TypeScript。

```powershell
$env:PYTHONPATH = "src"
$env:PYTHONDONTWRITEBYTECODE = "1"
$cases = @(
  "tests/test_director_sessions.py::test_pasted_script_can_build_current_canvas_without_upload"
  "tests/test_director_sessions.py::test_inline_manuscript_boundaries"
  "tests/test_director_manuscript.py"
)
$testRoot = Join-Path $env:TEMP ([guid]::NewGuid().ToString())
python -m pytest -q -o addopts="" -p no:cacheprovider --basetemp $testRoot $cases
node --test frontend/tests/nodeRunLocks.test.mjs
```

## 后续改动需保持的行为

| 范围 | 当前约定与易错点 |
| --- | --- |
| 小导与协作 | 浮窗、右侧栏共用会话，保留内联 `@` 引用和按轮刻度。V2 低风险自动限低风险画布编辑和本地单目标普通运行。授权内自动另含低风险本地批量、重试、返工和暂停、继续。整季调度单独手动确认。外部 Harness 绑定指定画布，换会话后核对授权。审片与合规独立。 |
| 画布与运行 | 从已有节点按引擎选下游具体产物。独立分支可并发，运行时锁定冲突写入目标。保留旧产物并标清新鲜度。暂停小导只阻止后续安排，已提交的任务须另查运行状态。 |
| 跨集与视频 | 同系列按地点 ID 和结构版本复用空间与参考。时段、天气、换装和机位可分别变化。文生视频可以跳过首帧及白模。88api 已受理时先查原任务，避免重复计费。 |
| 外部工具 | Blender 白模为默认关闭的可选插件。OpenFilm 取回独立 MP4 草稿，原多轨留在外部工程。迁移时另存外部工程和自选工作区媒体。 |
| 上线判断 | 仍需真机验收粘贴建图、两集人物与场景一致性、并发暂停与恢复、外部回传及审核后交付。按[待办清单](docs/20-待办清单.md)逐项记录证据。 |

## 本机入口

| 项目 | 本机记录 | 换机时核对 |
| --- | --- | --- |
| 工作目录 | `D:\AI\ds.8\Little_Crew` | 画布与任务依赖工作目录。先备份，避免误开空目录 |
| 桌面构建 | `D:\AI\LittleCrew-20261213-163001-b30e6d44\LittleCrew.exe` | 核对实际快捷方式目标和 `--workspace-root`。旧目录只供回查，无需镜像覆盖 |
| 白模 | `D:\Blender\blender.exe`，匹配插件在 `outputs/desktop/20261213-163001-b30e6d44/LittleCrew-Blender.zip` | 主程序默认不启用，检查本机 Blender 与匹配 ZIP 后由用户启用 |
| 剪辑 | `D:\OpenFilm\OpenFilm.exe`，本机 OpenFilm 桌面版 0.5.6 | 先在外置服务安装并启用同批次的 `LittleCrew-OpenFilm.zip`。打包脚本 `tools/desktop/pack_openfilm.py`，状态和加载入口 `runtime/openfilm_plugin.py`，回归 `tests/test_openfilm_plugin.py`。未启用时默认计划止于镜头视频。P0 通过 `openfilm_control.py` 对接 Film 版本编辑与原生导出队列。P1 由 `film_editor.py` 和 `FilmEditor.tsx` 提供剪点分析及实片复查，模型走小剧组配置，付费验证另行确认。P2 的 `film_editor_conform.py` 负责精剪副本、同步与版本核对，`film_editor_audio.py` 对接本地 Faster Whisper 并检测配乐重拍。叙事和混音分别见 `film_editor_story.py` 与 `film_editor_mix.py`。复查可选一次副本返修。P4 入口在 `FilmLab.tsx`，`film_editor_selection.py` 负责候选、实帧评分与 A/B，`film_editor_board.py` 负责独立预览审片，`filmRetake.ts` 将补拍草稿交给小导。服务动作是 `editor_inventory`、`editor_select`、`editor_verdict`，另存仍走 `editor_copy`。后台连接由 openfilm_studio.py 管理，桌面运行时无需开窗。面板编排依赖当前工作台挂载，收起可继续，离开页面无法自动续跑。P5 由小导 handoff_editor 委托，director_film.py 核对回传，FilmPilot.tsx 编排原生剪辑与独立复核。openfilm_pi.py 通过 ACP 驱动 Pi，film_gateway.py 区分自动任务与手动咨询，手动入口见 FilmGateway.tsx。补跑 tests/test_film_gateway.py 和 tests/test_director_sessions.py。打包版已用本机模拟供应商验证真实 Pi 和渲染，云端模型实测需单独确认，剪映 MCP 已接入设置和剪辑师委托，实际导出仍须核对任务回执。运行 `tests/test_openfilm*.py tests/test_film_editor*.py`，检查 `GET /v1/openfilm` 返回的 `mode` 是否为 `desktop`，确认桌面窗口已就绪 |

本机启动示例，其他机器需替换两处路径。

```powershell
& "D:\AI\LittleCrew-20261213-163001-b30e6d44\LittleCrew.exe" --workspace-root "D:\AI\ds.8\Little_Crew"
```

## 后续整链路验收顺序

1. 先看[策划书](docs/00-项目策划书.md)和[未发布变化](CHANGELOG.md)。以[职业与画布工作流](docs/23-职业与画布工作流.md)核对单集 21 职位、可选预演和视频取材。
2. 在隔离画布按[小导示例](docs/27-小导会话与外部接入.md)粘贴剧本。希望直接定稿时查原文落点、目标集、未勾选节点和计划版本。已应用只表示写入，不表示运行成功。
3. 用[两集车站示例](docs/25-模型-参考素材与资产库.md#地点版本与场次变化)核对同地点、不同房间、换装和天气。再检查独立节点并发、暂停、重启和局部续跑。
4. 外部工具按[预演与剪辑](docs/26-预演-视频与剪辑.md)分别检查。备份之外另存工作区媒体、OpenFilm 工程和自行另存的 Blender 工程。按[恢复验收](docs/21-部署与外部服务.md#恢复验收)验证。
5. 上线前仍需真机复测供应商、连续两集画面和成片交付，检查审片、合规和失败重试。发布版本以正式发布记录为准。

## 本轮复测

以下为 2026-12-13 上轮文档核验时的测试记录。在项目根目录运行，两组共 402 项通过。用新临时目录，避免复用已有任务库。架构守卫独立执行。

```powershell
$env:PYTHONPATH = "src"
$env:PYTHONDONTWRITEBYTECODE = "1"
$cases = (Get-ChildItem tests/test_director*.py).FullName
python -m pytest -q -p no:cacheprovider $cases tests/test_series_scene_binding.py tests/test_blender_plugin.py tests/test_openfilm.py tests/test_workbench_recovery.py tests/test_storage_cleanup.py tests/test_cancellation.py tests/test_run_registry.py --basetemp (Join-Path $env:TEMP ([guid]::NewGuid().ToString()))
python -m pytest -q -p no:cacheprovider tests/test_api_access.py tests/test_engine_canvas.py tests/test_model_routing.py tests/test_node_workflow.py tests/test_edit_timeline.py tests/test_desktop_host.py tests/test_layer4_audit_fixes.py tests/test_foundation_audit_fixes.py tests/test_model_duration.py --basetemp (Join-Path $env:TEMP ([guid]::NewGuid().ToString()))
python tests/test_architecture.py
python -m little_crew.cli.docs_check
```

本轮未重新打包。桌面程序、源码和文档分别标记版本。此前的验证只覆盖当时构建，真实云端和外部应用的交互仍需在目标机复核。

## 2026-12-12 增补 · 剧组动态

打开小导，点双气泡图标「剧组动态」。选问题节点和咨询对象，输入问题后点「发起讨论」。此时只记录问题。点「让两位讨论」查看所选模型和调用上限，确认后才开始云端文字讨论。两位职业共用小导所选模型，按各自职责、当前节点的文本节选和运行证据发言，不直接看图或视频。每次最多 480 输出 tokens，供应商按实际规则计费。暂停或停止会阻止后续轮次并丢弃迟到的回复，已经发出的请求仍可能计费。

- **运行与恢复**　`runtime/crew_bus.py` 从职业名册和引擎产物表匹配岗位。运行回调与小导会话同步都会检查失败节点，只有找到不同职业上游时才创建议题。会话重启后未完成的讨论按暂停处理，不自动续费。画布版本变化后原讨论由审计保留，旧版操作会被拒绝。
- **权限**　职业对话没有生产工具。出现返工或意见冲突时，点「交给小导」把节点引用和讨论编号放入草稿。用户发送后，小导按同一会话及版本读取问题与最近发言，再走现有提案、确认与门禁。归档结论仅在用户勾选共享时供同系列其他集参考，不直接改变资产。
- **存储与接口**　`director-sessions.sqlite3` 增量建表，`GET/POST /v1/director/{id}/crew` 读写协作信息，`crew-update` 通过原 SSE 通知前端。付费调用和返回用量分别记为 `crew-call`、`crew-usage`。外部插件重新加载工具列表后，先调用 `read_crew`，再以 `threadId`、`revision`、`expectedPlanVersion`、`idempotencyKey`、`message` 提交 `crew_comment`。
- **验证**　见 `tests/test_director_crew.py` 和 `tests/test_director_external.py`。浏览器走临时项目与模拟模型，尚未验证真实云端讨论的发言质量和实际账单。

## 2026-12-08 已完成（历史快照）

下文的 15 职位和「免确认」开关仅对应当时版本。现行名册与自动化规则见上方交接说明。

- **底层与架构**：0–6 层审计修复；`prop_designer` 并入 `core_crew.py` 与 `DEFAULT_ROSTER`；`tests/test_architecture.py` 新增职业/引擎三契约对齐守卫；`node_workflow_roles.py` 按引擎拆为 `runtime/workflow_engines/`。
- **小导**：批量画布操作（1–40 项原子变更）、运行失败/退回诊断、导演备忘录（`director/{id}/notes`、`project.memory.json`）、执行策略、提案卡逐节点点选、空白单集落到当前集计划（不另开新集）、模型/档位/模式/策略跨对话持久化。
- **直传与续跑**：`POST /v1/engine-text-artifact` 直传 `终稿剧本`/`剧本草稿`；展开新节点后提示「继续运行后续节点」；顶部与小导双向同步的「免确认」开关（高风险删除与审片门禁保持强制）。
- **并发与容错**：单节点忙锁 `isNodeBusy`（运行中其余空闲节点可切模型/改提示）、角色/场景云端节点并发、动态节点自动播种已配置云端出图模型、`character.sheet` 容错匹配。
- **文档**：全部 22 份 Markdown 与 `CHANGELOG.md` 已对齐 15 职位 / 13 层口径，修正旧编号与断链。

### 12 月 8 日验证记录（历史）

- 前端 `npm run check` + `npm run build` 通过。
- 后端：`test_director*.py` + `test_architecture.py` 共 132 passed；`test_engine_canvas.py` + `test_node_workflow.py` 共 128 passed。
- 文档守卫：`tests/test_architecture.py` PASS、`little_crew.cli.docs_check` 10/10、`tests/bump_version.py 0.9.1 0.9.1` PASS、22 份文档相对链接 0 断链。

## 环境须知

- Python 固定 `D:\Python\python.exe`；运行 `little_crew` CLI 或守卫需 `$env:PYTHONPATH = "src"`。
- `tests/test_architecture.py` 是独立脚本（`python tests/test_architecture.py`），不是 pytest 用例；它校验项目根白名单，**不要在仓库根遗留 `.pytest_tmp` 等临时目录**。
- PowerShell 5.1：命令串联用 `;`，不用 `&&`。

## 维护位置

后端相对路径从 `src/little_crew/` 起算，前端与契约从仓库根目录起算。

| 修改范围 | 维护位置 |
| --- | --- |
| 单集职业声明与执行入口 | `src/little_crew/agent/roles/`、`agent/roster.py` |
| 引擎计划与分镜/前置展开 | `contracts/engines.json`、`runtime/engine_canvas.py`、`frontend/src/features/canvas/ShowrunnerDialog.tsx` |
| 画布连线、执行、分引擎与缓存 | `contracts/workflow_contracts.json`、`runtime/node_workflow.py`、`runtime/workflow_engines/`、`runtime/engine_node_cache.py` |
| 小导编排、会话、批量与诊断 | `runtime/director_harness.py`、`director_session.py`、`director_batch.py`、`director_diagnosis.py`、`director_policy.py` |
| 外部客户端、剧组与地点绑定 | `cli/director_mcp.py`、`runtime/director_external.py`、`runtime/crew_bus.py`、`runtime/series_continuity.py` |
| 外部编辑与恢复 | `runtime/blender_live.py`、`runtime/openfilm.py`、`runtime/workspace_backup.py`、`runtime/storage_cleanup.py` |
| 既有整集任务及报告 | `runtime/episode.py`、`runtime/report_html.py`、`api/server.py` |
| 外置程序、供应商与可选模型 | `api/local_services.py`、`api/provider_settings.py`、`runtime/canvas_models.py`、`config.py` |
| 白模、视频、剪辑与工作区 | `runtime/blender/`、`runtime/video_operator.py`、`runtime/edit_timeline.py`、`runtime/workspace_folders.py` |
| 网页搜索与跨集素材 | `runtime/reference_search.py`、`runtime/series_assets.py`、`runtime/series_characters.py` |
| 系列运行、场景资产与费用 | `tools/series_run.py`、`runtime/series_bible.py`、`runtime/series_budget.py` |
| 页面、交互、媒体呈现 | `frontend/src/app/`、`frontend/src/features/`、`frontend/src/shared/` |

真实凭据留在仓库外（默认 `D:\AI\ds.8\api key\little-crew.env`，换机通过 `LC_SECRETS_FILE` 指定）；非项目一次性脚本放 `D:\AI\ds.8\附加脚本`。 [项目结构](STRUCTURE.md) · [文件边界](docs/24-文件层次与前后端边界规范.md)
