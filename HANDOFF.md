# 交接与续跑

当前工作树的应用版本为 **0.9.0**。项目由同仓库的 Python 后端和 React 工作台组成。运行指南见 [README](README.md)，验证结果和待办见 [状态与待办](docs/20-待办清单.md)。

| 修改范围 | 维护位置 |
| --- | --- |
| 单集职业声明与执行入口 | `src/little_crew/agent/roles/`、`agent/roster.py` |
| 画布可连线的产物及执行 | `contracts/workflow_contracts.json`、`node_workflow.py`、`node_workflow_roles.py` |
| 既有整集任务及报告 | `runtime/episode.py`、`runtime/report_html.py`、`api/server.py` |
| 外置程序启动、设置与凭据 | `api/local_services.py`、`api/settings.py`、`config.py` |
| 系列运行、场景资产与费用 | `tools/series_run.py`、`runtime/series_bible.py`、`runtime/series_budget.py` |
| 页面、交互、媒体呈现 | `frontend/src/app/`、`frontend/src/features/`、`frontend/src/shared/` |

开发时先查看工作区已有改动。项目文件在本仓库，非项目的一次性脚本使用仓库外的 `D:\AI\ds.8\附加脚本`。真实凭据留在仓库外，换机通过 `LC_SECRETS_FILE` 指定凭据文件。版本与产物协议各有独立维护位置。 [项目结构](STRUCTURE.md)

部署资料记录了历史镜像的实测版本。提交、远端、标签或镜像状态以 Git 和部署环境实际结果为准。 [部署与外部服务](docs/21-部署与外部服务.md)
