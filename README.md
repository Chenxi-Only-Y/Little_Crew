# 小剧组 · Little Crew

**0.9.1 · Beta**　｜　基于多智能体协作的 AIGC 漫剧生成平台

在一张画布上连接剧本、角色、场景、道具、镜头表、白模、首帧、视频与成片。工作台提供 8 类引擎和 25 种产物，职业在后台承担制作和审核。可以手动搭建画布、让总导演从剧本编排，或使用 CLI 和 HTTP API 执行既有整集流水线。

## Windows 桌面端

解压 `LittleCrew-Windows-x64.zip`，打开其中的 `LittleCrew.exe`。工作台、预演台、剪辑台与小导在同一个桌面窗口运行。发行包自带 Python 后端和前端构建产物，Windows 需要 Microsoft Edge WebView2 运行时。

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

打开 [Little Crew](http://127.0.0.1:5173/)。在「设置 → 外置服务」登记本机程序。ComfyUI、出图和配音可由后端启动并探测端口，Blender 在预演时按需启动。供应商和模型在「设置 → 模型 API」登记，密钥写入仓库外。

单进程部署（后端同时托管前端构建产物）：

```powershell
npm --prefix frontend run build
.\.venv\Scripts\little-crew.exe serve --web frontend/dist
```

然后打开 [http://127.0.0.1:8787/](http://127.0.0.1:8787/)。细节与纯静态反代见 [部署与外部服务](docs/21-部署与外部服务.md)。

## 选择制作入口

| 入口 | 操作与结果 |
| --- | --- |
| 手动搭画布 | 从项目菜单新建单集并选模板，或双击空白添加引擎。选中节点后指定产物、添加素材和选择模型。匹配的产物可自动连线，也可手动连接。 |
| 小导（总导演） | 从全站底部 AI 球唤醒小导，输入需求、粘贴/上传剧本或导入系列分集，支持批编排、直接上传剧本/媒体成品、逐节点点选确认或免确认直接运行。 |
| 预演台与剪辑台 | 从导航或对应节点进入独立页面。预演台编辑三维白模并渲染单镜，也可以生成可编辑 Blender 工程。剪辑台汇集视频和音轨，剪辑并导出 MP4。 |
| 整集流水线 | 将剧本交给 CLI 或 `POST /v1/episode`，由后端按既有阶段编排。运行任务、报告和交付物可回到工作台查看。 |

```powershell
.\.venv\Scripts\little-crew.exe --version
.\.venv\Scripts\little-crew.exe doctor
.\.venv\Scripts\little-crew.exe episode --script 剧本.txt --render-path local --out outputs/episode
```

整集流水线支持显式开启逐场终稿概念图。系列脚本支持全剧、分集、分类预算和 Tier3 场景上限。项目与画布保存在当前浏览器或桌面 WebView，并支持配置本机工作区根目录归纳各集媒体文件。更多信息见 [职业与画布工作流](docs/23-职业与画布工作流.md)。

## 文档

- [文档索引](docs/README.md) · [当前交接](HANDOFF.md) · [项目结构](STRUCTURE.md)
- [部署与外部服务](docs/21-部署与外部服务.md)说明路径启动、已有服务连接、密钥、桌面打包与容器部署。
- [架构总纲](ARCHITECTURE.md)、[前端规范](docs/22-前端架构与交互规范.md)和[文件层次边界](docs/24-文件层次与前后端边界规范.md)说明模块与契约边界。
- [职业与画布工作流](docs/23-职业与画布工作流.md)说明画布制作、小导编排与工作区目录。
- [模型、参考素材与资产库](docs/25-模型-参考素材与资产库.md)说明模型扫描、视觉解读、直接上传产物、网页搜图和跨集复用。
- [预演、视频与剪辑](docs/26-预演-视频与剪辑.md)说明三维操作、Blender 工程、镜头视频四档分辨率和时间线导出。
- [当前状态、验证与待办](docs/20-待办清单.md)统一记录功能状态、证据和验证缺口。
- [变更记录](CHANGELOG.md)保留版本历史。

## 验证

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_engine_canvas.py tests/test_node_workflow.py tests/test_director.py tests/test_director_sessions.py tests/test_director_agent.py tests/test_architecture.py tests/test_reference_search.py tests/test_edit_timeline.py
.\.venv\Scripts\python.exe tests/run_all.py
npm --prefix frontend run build
```

全量后端套件含可选 ComfyUI 真机测试，以套件输出的实际执行和跳过结果为准。

Apache-2.0 许可。第三方模型及生成内容的授权依其供应商规则和素材权利核对。 [LICENSE](LICENSE)

