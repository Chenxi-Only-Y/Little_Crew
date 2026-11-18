# 交接与续跑（HANDOFF）

> **类型**：主文档 · 交接
> **时效**：2026-11-18 · 0.8.6
> **权威**：✅ 权威（续跑入口）；状态以 [`docs/16`](docs/16-当前状态与目标.md) 为准
> **一句话**：上下文到上限时先读这份——当前状态、待做队列、规范与限制、关键文件。

## 当前状态

- 版本：**0.8.6**（版本线停在 0.8.*，不升 0.9/1.0）；tag **`v0.8.6` 已推送**；已完成项见 [`CHANGELOG.md`](CHANGELOG.md) 0.8.* 与 [`docs/16`](docs/16-当前状态与目标.md)
- HEAD：**以 `git log --oneline -1` 为准**（本文件不写死哈希）；最后一个**代码**提交是 `fix(api)`（API 完成时间竞态修复），其后为收口/文档提交
- 未推送提交：**以 `git log origin/main..HEAD` 为准**（本文件不写死 origin 哈希）
- 全量：**3409/3409 + 架构守卫 PASS**（2026-11-18 最终实跑 **299.92s**）
- dirty：**0**
- 镜像：**`little-crew:0.8.6`（269MB）**，二次重建后重新冒烟通过：`/healthz` 200、容器 roster=19、doctor blocking=0（证据 `research/deploy/2026-11-18/`）\n- 文档：2026-11-18 完成一轮整理（docs 合计 ~9100→~4100 行；删 `附录A-小地图.md`、`04-云API接入调研` 并入 `03 §11.7`；口径统一为 **20 个职业**（全部插件声明 20/20，白模/总导演按需、默认不跑）。索引见 `docs/README`

## 待做队列

1. **本轮遗留验证 4 项**（非阻塞；名称与验收方式见 `docs/20`「本轮遗留」）：
   B2 自动循环真机闭环 ≈¥0.3~0.5 · #7×#8 组合真跑 ≈¥0.3 ·
   并行"生成新场景" ≈¥0.6~1.2 · 20 集批量回归重跑 **¥6.9 / ≈34min**（E0 数字仍是 2026-11-16 旧代码）
2. **人工挂起 6 项**（按用户要求挂起）：E1 用户盲判 · A1/A2 人工评分 · A9 视觉闸标注集 ·
   8 分钟真人录屏 · 人工 Gate 主观评分 · 答辩包定稿

## 规范与限制（必须遵守；之前口头约定）

### 密钥/安全
- API key 只在 `D:\AI\ds.8\api key\little-crew.env`；**不得进仓库/镜像/日志/截图**
- `config/.env` 只放非密钥配置；`secrets_check` 必须通过
- 不同步 `ds.8` 其他目录到别的电脑；只同步 `Little_Crew/`

### 工作区
- 一次性脚本放 `D:\AI\ds.8\附加脚本\scripts\`，不进项目；草稿/产物放 `outputs/`，证据进 `research/`
- `outputs/` 不进 git；`research/script-rounds` 自动噪声要回滚（如 E100.json）
- 项目根白名单、脚本去处与证据归档判据 → [`STRUCTURE.md`](STRUCTURE.md) §1.0

### 版本/发布
- 版本线固定在 **0.8.***；镜像只在项目收尾统一重建（不随每个补丁重建）
- 推送只在用户说“推送/同步”或每天一次；不自动推
- 每批改动：`tests/run_all.py` 全量 + 架构守卫必须 PASS；文档计数同步

### 架构纪律
- 分层依赖：ir→governance→models/capability→agent/compiler→runtime/review→api/cli
- `agent` 不得 import `runtime`；`review` 不得 import `runtime`
- 新职业/功能**一律插件化**：接口+注册+可卸载；**插件化 ≠ 默认都跑**（白模预演可选、总导演系列层按需），默认不影响默认单集 19 职位
- 插件只能依赖核心公开模块；核心不得 import 具体插件

### 场景/章节纪律
- 九宫格 = **9 张分开生成** + 程序拼板，不在一张图里画九格
- 正交平面图只作草图/ControlNet，不回灌 img2img
- 档位由 LLM 读整部剧本决定（人工可覆盖）；Tier3 每集 ≤2 场
- 总导演只读章名+章卡+边界契约，**不读章节正文**
- 边界审 = 契约（机器）+ 画面（VLM）；红项只重拍边界镜；VLM 不是人脸同一性度量

### 成本/诚实
- 单镜生图 ≈¥0.05；花钱动作先评估/记录；不无限重试（上限 2 次，仍红转人工）
- 未真跑不得写“已验证”；失败/限制如实记录
- 人工项（盲判/评分/录屏/答辩包）按用户要求挂起

## 关键文件

- 门禁报告：`<workdir>/delivery/gate.report.json`
- 场景台账：`series/series.json`；shot 记录：`assets/shots/<shotId>/shot.json`
- **#7 边界重拍**：`runtime/boundary_retake.py`（`hint_from_diffs` / `run_retake_loop`）· `runtime/boundary_retake_check.py` · `tools/series_run.py`（`--retake-red`）
- **#8 台账锁**：`runtime/series_bible.py`（`_lock` / `locked_merge` / `merge_episode`）· `runtime/episode.py` 回写段
- **B1 插件化**：`plugin/__init__.py`（`positions` / `ensure_default_plugins`）· `plugins/core_crew.py`（19 核心职位）· `plugins/series_showrunner.py`（第 20 职位）· `agent/crew_spec.py` · `agent/roster.py`
- 待办清单：`docs/20-待办清单.md`；本轮证据：`research/series/b2-retake-loop-2026-11-18/`、`research/series/ledger-lock-2026-11-18/`

## 纪律（收口三条）

- 新职业/功能一律插件化（接口+注册+可卸载；部分职业默认不跑：白模 previs、总导演 showrunner）
- 版本 0.8.*；镜像只在收尾重建
- 不把未验证的补丁混进提交；失败要如实写

> 最后更新：2026-11-18 · 下次交接前请更新「当前状态」与「待做队列」。
