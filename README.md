# 小剧组 · Little Crew

**0.9.0 · Beta**　｜　基于多智能体协作的 AIGC 漫剧生成平台

在一张画布上连接剧本、场景与角色资产、镜头表、首帧、视频和成片。职业节点接收实际产物，以各自的参数执行，结果可以留在原卡片预览。也可以通过 CLI 或 HTTP API 运行既有整集流水线，生成报告和交付文件。

## 本地启动

需要 Python 3.12+、Node.js（建议 22 LTS）和 npm。视频预览及成片合成需要 FFmpeg。以下命令从仓库根目录运行。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev,runtime]"
.\.venv\Scripts\little-crew.exe serve --host 127.0.0.1 --port 8787
```

另开一个终端启动前端。

```powershell
cd frontend
npm ci
npm run dev
```

打开 [Little Crew](http://127.0.0.1:5173/)。进入「设置 → 外置服务」，填程序路径后保存。ComfyUI、出图和配音服务点击「启动连接」，由后端识别实际端口。Blender 在白模预演时按需启动。云服务凭据在「API 服务」配置，存放于仓库外。

单进程部署（后端同时托管前端构建产物）：

```powershell
npm --prefix frontend run build
.\.venv\Scripts\little-crew.exe serve --web frontend/dist
```

然后打开 [http://127.0.0.1:8787/](http://127.0.0.1:8787/)。细节与纯静态反代见 [部署与外部服务](docs/21-部署与外部服务.md)。

## 两种制作入口

| 入口 | 操作与结果 |
| --- | --- |
| 工作台 | 从项目菜单新建单集并选模板，或从空白画布双击添加职业。按类型连线，运行选中节点、节点和下游，或全画布。产物回到节点卡片，编辑器在画布底部。 |
| 整集流水线 | 将剧本交给 CLI 或 `POST /v1/episode`，由后端按既有阶段编排。运行任务、报告和交付物可回到工作台查看。 |

```powershell
.\.venv\Scripts\little-crew.exe --version
.\.venv\Scripts\little-crew.exe doctor
.\.venv\Scripts\little-crew.exe episode --script 剧本.txt --render-path local --out outputs/episode
```

整集流水线支持显式开启逐场终稿概念图。系列脚本支持全剧、分集、分类预算和 Tier3 场景上限。画布的项目列表、布局和草稿目前保存在当前浏览器。更多信息见 [职业与画布工作流](docs/23-职业与画布工作流.md)。

## 文档

- [文档索引](docs/README.md)用于查找运行、开发和研究资料。
- [部署与外部服务](docs/21-部署与外部服务.md)说明路径启动、已有服务连接、密钥和容器部署。
- [架构总纲](ARCHITECTURE.md)和[前端规范](docs/22-前端架构与交互规范.md)说明模块边界。
- [当前状态、验证与待办](docs/20-待办清单.md)统一记录功能状态、证据和验证缺口。
- [变更记录](CHANGELOG.md)保留版本历史。

## 验证

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_node_workflow.py tests/test_architecture.py tests/test_model_routing.py
.\.venv\Scripts\python.exe tests/run_all.py
npm --prefix frontend run build
```

全量后端套件含可选 ComfyUI 真机测试，以套件输出的实际执行和跳过结果为准。

Apache-2.0 许可。第三方模型及生成内容的授权依其供应商规则和素材权利核对。 [LICENSE](LICENSE)
