# 项目结构与配置规范

适用于 **1.0.0-rc1**。项目源码位于 `D:\AI\ds.8\Little_Crew`。与项目无关的工具、临时脚本和材料放在仓库外的 `D:\AI\ds.8\附加脚本`；代码审计脚本与报告放 `D:\AI\ds.8\审计脚本`；API 凭据放 `D:\AI\ds.8\api key`。工作区根只保留这四个目录。

## 目录职责

| 目录 | 放什么 |
| --- | --- |
| `src/little_crew/` | **后端**：Python 包（13 个分层），包含职业、模型、编译、审查、运行时、CLI、API 与桌面宿主。 |
| `src/little_crew/desktop/` 与 `tools/desktop/` | Windows 窗口、本机服务生命周期和便携包构建。静态产物通过托管入口加载。 |
| `frontend/` | **前端**：单独构建的 React 应用。源码在 `src/`，公开演示素材在 `public/`，依赖和构建输出按忽略规则管理。 |
| `contracts/` | **前后端共享契约**。`engines.json`（`engine-canvas/v18`）维护引擎、产物、默认产物集合与模型预设，`workflow_contracts.json` 维护职业产物和连线，`role_params.json` 维护整集角色参数（由架构守卫做三契约对齐检查）。以仓库契约为唯一维护源。 |
| `config/` | 项目参数、供应商示例、模板与本机非敏感配置。 |
| `assets/` | 产品运行、样例或交付所需素材（角色库 `assets/characters/`、画布演示帧 `assets/demo/`）。 |
| `tests/` | 自动测试、架构守卫和全量套件入口。 |
| `tools/` | 随项目维护的批处理、系列运行与运维脚本。 |
| [tools/experiments/](tools/experiments/README.md) | 阶段性验收、模型对照与镜头复现。 |
| `tests/frames/` | 首帧编译、审片、遮挡和返修回归，随普通 pytest 一起收集。 |
| `docs/` | 当前产品、架构、部署、使用和状态文档，以及有出处的早期设计资料。 |
| `research/` | 可复核的历史实验、对照证据、演示与调研。 |
| `outputs/` | 运行输出、任务索引、报告和媒体，通常在版本控制之外。 |
| `logs/` | 本机运行日志目录。 |
| 顶层入口文档 | `README.md`、`STRUCTURE.md`、`ARCHITECTURE.md`、`HANDOFF.md`、`CHANGELOG.md`（均登记在 `ALLOWED_ROOT_ENTRIES` 白名单）。 |

具体目录与依赖由 [架构守卫](tests/test_architecture.py) 检查：后端分层方向、项目根白名单、`.gitignore` 作用范围、前后端边界、自检脚本登记。**规范没有机器检查就等于没有规范** —— 新增顶层目录或改动边界时，必须同步改 `STRUCTURE.md`、守卫白名单和本节。

完整规则（含命名、测试文件位置、数据落盘、仓库外目录）见 [文件层次与前后端边界规范](docs/24-文件层次与前后端边界规范.md)。

## 配置与运行数据

| 数据 | 位置 |
| --- | --- |
| 非敏感环境配置 | `config/.env`、部署环境变量。字段示例见 [模板](config/.env.example)。 |
| 凭据 | 仓库外的 env 文件。本机默认 `D:\AI\ds.8\api key\little-crew.env`，换机使用 `LC_SECRETS_FILE`。 |
| 模型目录与自定义供应商 | Python 中的模型规格及 `config/providers.custom.json`。 |
| 本机外置服务 | 设置页写入非敏感配置，路径按后端所在机器填写。部署的服务端点也可由环境配置提供。 |
| 单集状态与产物 | 工作目录下的 `delivery/`、`report/` 等。API 任务与小导会话数据库默认在 `outputs/.api-runs/`（`runs.sqlite3`、`director-sessions.sqlite3`）。 |
| 工作台媒体与缓存 | 输出根下的 `_workflow_media/`、`_engine_cache/`。白模渲染媒体与工程位于各自的布局或任务目录。 |
| 工作区媒体目录 | 可选根目录下的 `<项目名>/<集号>/角色…封面`（`runtime/workspace_folders.py`），仅归纳图片/视频/音频，不含在备份 ZIP 内。 |
| 工作台系列资产 | 默认在输出根的 `frontend-series/<seriesKey>/` 维护系列记录，媒体可位于工作台媒体目录；`project.memory.json` 存系列记忆与导演备忘。 |
| 系列运行 | 系列目录中维护 `series.json`、分集工作目录和运行汇总。 |
| 工作台项目和画布 | 浏览器或桌面 WebView 保存项目与单集索引（`lc-workspace-projects:2`）、草稿、布局及小导偏好。迁移后检查导入的画布和当前客户端设置。 |
| 外部剪辑工程 | 输出根下的 `_openfilm/` 保存独立工程和素材副本，迁移时单独复制。 |
| 清理隔离区 | 输出根下的 `.storage-quarantine/` 按批次保留待恢复的旧媒体和缓存。清理前核对其他浏览器草稿。 |
| 插件和工作流 | `contracts/director_workflows.json` 定义小导工作流模板。桌面白模插件随对应构建单独提供，与用户安装的 Blender、OpenFilm 分开管理。 |

本机建议使用一份项目虚拟环境。安装、启动和验证见 [README](README.md)。Windows 路径与端口发现见 [部署与外部服务](docs/21-部署与外部服务.md)。

## 版本号

- 应用版本从 `src/little_crew/version.py` 读取。发布时同步 `pyproject.toml`、`config/project.toml`、`frontend/package.json` 和锁文件里的根包条目，以及 README、文档索引与变更记录。
- `python tests/bump_version.py 1.0.0-rc1 1.0.0-rc1` 可核对当前版本的一致性。
- Python 包使用 PEP 440 写法，前端包使用 npm 的 SemVer 格式。
- IR、编译规则、能力目录和 ComfyUI 接口协议各自维护版本，变更时评估缓存。模型、权重、引擎版本保存在规格与产物证据中。
