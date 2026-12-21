# 小剧组 · Little Crew

**1.0.0-rc1 · 发布候选版**　｜　基于多智能体协作的 AIGC 漫剧生成平台

在一张画布上连接剧本、角色、场景、道具、镜头表、白模、首帧、视频与成片。启用白模插件后，工作台共提供 8 类引擎和 25 种产物，职业在后台承担制作和审核。可以手动搭建画布、让小导从剧本编排，或使用 CLI 和 HTTP API 执行既有整集流水线。

## 试用候选版

本版以作品、季、集组织画布，支持跨集引用已确认的角色、场景、道具、声线和画风。可以从一个自由创作节点开始，也可以让小导按剧本安排专业岗位。第一次试用建议先用「只建议」核对计划，云端模型按实际调用计费。

升级前先导出[工作台备份](docs/21-部署与外部服务.md#工作台备份与恢复)。当前已验证本地时间线合成和 OpenFilm 后台预览。剪映 MCP 在实机验收中等待账户权益确认，尚未验证最终导出。详见[候选版验收记录](docs/20-待办清单.md#候选版验收)。

## Windows 桌面端

解压 `LittleCrew-Windows-x64.zip`，打开其中的 `LittleCrew.exe`。工作台与小导在同一个桌面窗口运行，预演台和剪辑台按插件启用状态显示。发行包自带 Python 后端和前端构建产物，Windows 需要 Microsoft Edge WebView2 运行时。

**白模预演为可选插件，默认关闭。** 安装本机 Blender 后，在「设置 → 外置服务 → Blender 白模插件」中选择同一批构建的 `LittleCrew-Blender.zip` 并启用。无需解压。启用后可从导航或白模节点直连 Blender。

**剪辑工具按需启用。** 可在「设置 → 外置服务」中选择 OpenFilm 或剪映 MCP。没有启用剪辑工具时，默认流程停在逐镜视频。OpenFilm 桌面版配套同批次的 `LittleCrew-OpenFilm.zip`，剪映需单独安装客户端并授权。两者的工程、积分和导出状态分别管理。详见[预演、视频与剪辑](docs/26-预演-视频与剪辑.md)。

**本地生成**可选用 ComfyUI。安装对应程序、模型和 `LittleCrew-ComfyUI.zip` 后，在设置中验证工作流的输入与输出能力。插件包不含模型权重。

从源码构建便携包：

```powershell
.\tools\desktop\build.ps1
```

在仓库的 `outputs/desktop/` 下打开构建结果时，桌面端沿用仓库的模型设置、任务数据库和媒体目录。浏览器里的项目、分集和画布可通过「设置 → 工作台备份」导出，再在桌面端导入。换机器或移动便携包时，可用 `--workspace-root` 明确指定原工作目录。 [部署与外部服务](docs/21-部署与外部服务.md)

## 本地启动

需要 Python 3.12+、Node.js（建议 22 LTS）和 npm。视频预览及成片合成需要 FFmpeg。以下命令从仓库根目录运行。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev,runtime,media]"
.\.venv\Scripts\little-crew.exe serve --host 127.0.0.1 --port 8787
```

另开一个终端启动前端。

```powershell
cd frontend
npm ci
npm run dev
```

打开 [Little Crew](http://127.0.0.1:5173/)。在「设置 → 外置服务」登记本机程序。ComfyUI、出图和配音可由后端启动并探测端口，源码版检测到本机 Blender 后可直接点「启用」，预演时按需启动。供应商和模型在「设置 → 模型 API」登记，密钥写入仓库外。

单进程部署（后端同时托管前端构建产物）：

```powershell
npm --prefix frontend run build
.\.venv\Scripts\little-crew.exe serve --web frontend/dist
```

然后打开 [http://127.0.0.1:8787/](http://127.0.0.1:8787/)。细节与纯静态反代见 [部署与外部服务](docs/21-部署与外部服务.md)。

## 第一次试用

1. 在工作台新建作品，指定季和集。双击空白画布，选择「文字 → 更多用途 → 终稿剧本」。已有剧本可直接上传。原文已入库时，在本集小导发送“从资料库采用本集剧本”，核对后点「采用为终稿」。
2. 点终稿右端「＋」选择镜头表，确认连线。此时可以检查节点和模型，无需提交云端生成。
3. 想让小导搭图时，先选「只建议」，确认对话目标集。粘贴剧本后另起一行写「以这份剧本为终稿，搭到镜头表」。云端对话本身也可能计费。
4. 需要视频时，支持文生视频的通道可以跳过首帧。先做一镜，确认取材、时长、费用和结果后再扩大范围。

[小导与外部客户端](docs/27-小导会话与外部接入.md) · [场景与资产复用](docs/25-模型-参考素材与资产库.md) · [迁移和恢复](docs/21-部署与外部服务.md#工作台备份与恢复) · [近期变化](CHANGELOG.md)

## 选择制作入口

| 入口 | 操作与结果 |
| --- | --- |
| 手动搭画布 | 从项目菜单建季、建集，双击空白添加引擎。已有节点右端「＋」可直接选下游产物，双击连线确认删除。 |
| 小导（总导演） | 唤醒底部小导，粘贴剧本或从「＋」导入。检查计划差异和前置依赖，按风险确认。支持分集、节点引用、任务接管与外部客户端接入。 |
| 预演台与剪辑台 | 启用对应插件后，可从导航或对应节点直连 Blender、OpenFilm，或选用内置页面。预演台编辑三维白模并渲染单镜，也可以生成可编辑 Blender 工程。剪辑台汇集视频和音轨，剪辑并导出 MP4。 |
| 整集流水线 | 将剧本交给 CLI 或 `POST /v1/episode`，由后端按既有阶段编排。运行任务、报告和交付物可回到工作台查看。 |

```powershell
.\.venv\Scripts\little-crew.exe --version
.\.venv\Scripts\little-crew.exe doctor
.\.venv\Scripts\little-crew.exe episode --script 剧本.txt --render-path local --out outputs/episode
```

整集流水线支持显式开启逐场终稿概念图。系列脚本支持全剧与分集的图片预算、Tier3 场景上限。旧全渠道限额已停用。项目与画布保存在当前浏览器或桌面 WebView，并支持配置本机工作区根目录归纳各集媒体文件。更多信息见 [职业与画布工作流](docs/23-职业与画布工作流.md)。

## 文档

- [文档索引](docs/README.md) · [当前交接](HANDOFF.md) · [项目结构](STRUCTURE.md)
- [部署与外部服务](docs/21-部署与外部服务.md)说明路径启动、已有服务连接、密钥、桌面打包与容器部署。
- [架构总纲](ARCHITECTURE.md)、[前端规范](docs/22-前端架构与交互规范.md)和[文件层次边界](docs/24-文件层次与前后端边界规范.md)说明模块与契约边界。
- [职业与画布工作流](docs/23-职业与画布工作流.md)说明画布制作、小导编排与工作区目录。
- [模型、参考素材与资产库](docs/25-模型-参考素材与资产库.md)说明模型扫描、视觉解读、直接上传产物、网页搜图和跨集复用。
- [预演、视频与剪辑](docs/26-预演-视频与剪辑.md)说明三维操作、Blender 工程、镜头视频四档分辨率和时间线导出。
- [小导会话与外部接入](docs/27-小导会话与外部接入.md)说明粘贴剧本、自动化档位、任务回执和外部协作。
- [当前状态、验证与待办](docs/20-待办清单.md)统一记录功能状态、证据和验证缺口。
- [变更记录](CHANGELOG.md)保留版本历史。

## 验证

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_engine_canvas.py tests/test_node_workflow.py tests/test_director.py tests/test_director_sessions.py tests/test_director_agent.py tests/test_architecture.py tests/test_reference_search.py tests/test_edit_timeline.py
.\.venv\Scripts\python.exe tests/run_all.py
npm --prefix frontend run build
```

在项目根目录执行 `python tests/bump_version.py 1.0.0-rc1 1.0.0-rc1` 可核对仓库版本。前端构建完成后，在已安装桌面依赖的 Windows 环境中运行 `python tools/desktop/verify_ui.py --canvas --report outputs/canvas-check.json` 可用隔离工作区测试错误上传和编辑回退。更多用例见[验收脚本说明](tools/experiments/README.md)。

仅运行隔离回归可用 `python tests/pytest_offline.py` 和 `node --test "frontend/tests/*.test.mjs"`。完整入口 `tests/run_all.py` 还会执行核心自检与可选的 ComfyUI 真机测试，请区分成功和跳过。

`python tests/pytest_offline.py -m requires_ffmpeg tests` 只跑依赖 FFmpeg 的用例。首帧回归位于 `tests/frames/`。另可用 `python -m pytest tests/live_comfy.py -m live_comfy` 连本机 ComfyUI 测试真实推理。该命令可能占用显卡并生成图片，不随默认 pytest 收集。

如果系统 npm 缺少文件，可以给 `tools/desktop/build.ps1` 传入 `-NpmCli` 指定完整的 npm-cli.js 路径。它仅用于安装缺失的前端构建依赖。

Apache-2.0 许可。第三方模型及生成内容的授权依其供应商规则和素材权利核对。 [LICENSE](LICENSE)
