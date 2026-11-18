# 交接与续跑（HANDOFF）

> **类型**：主文档 · 交接
> **时效**：2026-11-18 · 0.8.6
> **权威**：✅ 权威（续跑入口）；状态以 [`docs/16`](docs/16-当前状态与目标.md) 为准
> **一句话**：上下文到上限 / 换智能体时先读这份——30 秒状态、环境、待做队列、关键文件、纪律与坑。

---

## 0. 交接目的

本项目（**小剧组 Little Crew**，多智能体 AIGC 漫剧生成平台，Python 3.12 + 纯标准库核心）已发布
**0.8.6** 并推送；本轮（2026-11-18）完成了 **#7 边界自动重拍闭环 / #8 并行台账锁 / B1 全职业插件化**
与一轮**全文档整理**。本文让下一个智能体**不读历史对话也能接手**。

**第一件事永远先做**（约 5 分钟）：

```powershell
$P = "D:\AI\ds.8\Little_Crew"; cd $P
$env:PYTHONPATH = "$P\src"; $env:PYTHONIOENCODING = "utf-8"
git status --porcelain            # 应为空
git log --oneline -5              # 看看到哪了
python tests\run_all.py           # 预期 3409/3409 + 架构守卫 PASS（约 4~5 分钟）
```

跑完再动任何代码。**不要**在没跑全量的情况下改东西。

---

## 1. 30 秒状态快照（2026-11-18）

| 项 | 值 |
|---|---|
| 版本 | **0.8.6**（版本线停在 0.8.*，**不要升 0.9/1.0**） |
| git | HEAD 以 `git log -1` 为准（交接文档提交）；origin/main = `c831b9a`；**2 个未推送提交**（见 §6） |
| tag | `v0.8.6` → `bb41496`，**已推送** |
| 测试 | **3409/3409 + 架构守卫 PASS**（2026-11-18 实跑 271.18s / 299.92s / 247.26s） |
| 工作区 | **dirty 0** |
| 镜像 | `little-crew:0.8.6`（**269MB**，ID `8648993f1b9a`）已构建并冒烟；运行时源码与 HEAD 一致（仅 `cli/docs_check.py` 一条测试断言在其后改过，见 §7） |
| 职业口径 | **20 个职业**，全部插件声明（20/20）= 19 核心 + 总导演；**白模/总导演按需、默认不跑**；代码 `DEFAULT_ROSTER` 仍 **19**（行为未变） |
| 文档 | `docs/` 已整理（10755→7586 行），索引 [`docs/README`](docs/README.md)；`docs/16` 是状态唯一权威 |

---

## 2. 环境与入口

```powershell
$P = "D:\AI\ds.8\Little_Crew"; cd $P
$env:PYTHONPATH = "$P\src"; $env:PYTHONIOENCODING = "utf-8"
$env:LITTLE_CREW_ALLOW_UNVERIFIED = "1"   # 只有调云端/LLM 时需要

# 全量套件 + 架构守卫（提交前必跑）
& "D:\Python\python.exe" -X utf8 tests\run_all.py
& "D:\Python\python.exe" -X utf8 tests\test_architecture.py

# 单套件（修哪里跑哪里）
& "D:\Python\python.exe" -X utf8 -m little_crew.runtime.series_bible_check
& "D:\Python\python.exe" -X utf8 -m little_crew.runtime.boundary_retake_check
& "D:\Python\python.exe" -X utf8 -m little_crew.runtime.core_crew_check
& "D:\Python\python.exe" -X utf8 -m little_crew.runtime.docs_check        # 文档图/素材/版本一致

# 文档相关守卫（各 10~13 项，很快）
& "D:\Python\python.exe" -X utf8 -m little_crew.cli.docs_check
& "D:\Python\python.exe" -X utf8 -m little_crew.cli.deploy_check
& "D:\Python\python.exe" -X utf8 -m little_crew.cli.secrets_check
```

| 资源 | 位置 |
|---|---|
| Python | `D:\Python\python.exe`（3.12；**核心零第三方依赖**，不要引入依赖） |
| 真实密钥 | `D:\AI\ds.8\api key\little-crew.env`（**仓库外**；`config/.env` 只放非密钥配置） |
| 一次性脚本 | `D:\AI\ds.8\附加脚本\scripts\YYYYMMDD_用途.py`（**不进项目**） |
| 产物/草稿 | `outputs/`（已 gitignore）；**证据进 `research/<主题>/`**（入库） |
| 镜像 | `docker build -t little-crew:0.8.6 --build-arg APK_MIRROR=mirrors.aliyun.com .` |

---

## 3. 已完成（不要重做）

- **0.8.6 全部**：插件化注册表 + 系列层（章契约/边界审/多集 runner）· 20 集云端回归 20/20 ·
  60s 短片全特性 · 口型/封面/交付标识/合规 · Docker 镜像 · 全量 3409/3409。
  细节见 [`CHANGELOG.md`](CHANGELOG.md) 0.8.*（**历史不改写**）。
- **#7 B2 自动重拍闭环**（`runtime/boundary_retake.py`）：`hint_from_diffs`（VLM/契约 diff→hint）+
  `run_retake_loop`（契约红不补拍、无判官不假装复审、**重试上限 2**、仍红升级人工）；
  接进 `series_run --retake-red --retake-max`；证据 `research/series/b2-retake-loop-2026-11-18/`；
  自检 `boundary_retake_check` **70/70**。
- **#8 并行写台账锁**（`runtime/series_bible.py`）：`_lock` / `locked_merge` / `merge_episode`
  （按集增量、跨进程锁、原子写、陈旧锁可破、usage 幂等）；真实 3 集并行 3/3、¥0.30、124.5s、
  0 丢更新；压测 1320 次 0 丢；证据 `research/series/ledger-lock-2026-11-18/`；自检 **44/44**。
- **B1 全职业插件化 20/20**：`PluginManifest.positions/default_roster`、`ensure_default_plugins()`；
  19 职位迁 `plugins/core_crew.py`、总导演在 `plugins/series_showrunner.py`；名册/编制/依赖图/
  无限画布读注册表；自检 `core_crew_check` **50/50**；`DEFAULT_ROSTER` 仍 19。
- **API 完成时间竞态修复**（`api/server.py`：先 `finished_at` 再写终态）+ `cli.check` **D15b** 守卫；
  `cli.check` 72/72。
- **镜像** `little-crew:0.8.6`（269MB）：`/healthz` 200、容器 roster=19、doctor blocking=0；
  证据 `research/deploy/2026-11-18/`。
- **文档整理**（`13d9d70`）：删过期附录（`附录A-小地图`、`04-云API` 并入 `03 §11.7`）、
  跨文档去重、口径统一（20 职业 / 交付率 85% / run() 944 行）；索引见 `docs/README`。

---

## 4. 待做队列（按优先级）

### A. 本轮遗留验证 4 项（唯一台账 [`docs/20`](docs/20-待办清单.md)「A. 本轮遗留」；非 bug，是覆盖/时效缺口）

| # | 项 | 现状缺口 | 预算 | 验收 |
|---|---|---|---|---|
| 1 | **B2 真机闭环** | 只到"真 VLM diff→hint（¥0.05）"+假判官/半真实循环；**补拍后真 VLM 复审 + 真云端出图补拍未端到端跑** | ≈¥0.3~0.5 | `series_run --plan … --boundary-vlm --retake-red` 真跑，`delivery/retake-loop.json` 有 attempt≥1 且 level=green（或升级人工证据齐全） |
| 2 | **#7×#8 组合真跑** | `--mode parallel --scene-views --retake-red --boundary-vlm` 没同时跑过 | ≈¥0.3 | 3 集并行 3/3、`run-summary.md` 重拍列有值、台账 0 丢 |
| 3 | **并行"生成新场景"** | #8 真实并行跑命中"场景全复用"（¥0 场景成本）；"两集同时新生成场景"未真跑 | ≈¥0.6~1.2 | `scene_views.json` 出 `generated>0` 且台账 scenes/usage 无丢 |
| 4 | **20 集回归重跑** | E0 数字仍是 **2026-11-16 旧代码**（20/20·1.0·¥6.90·2016s）；#7/#8/B1 后未重跑 | **¥6.9 / ≈34min** | `research/regression/<新日期>/` + 交付率/成本更新 `docs/16` |

### B. 人工挂起 6 项（按用户要求挂起，**不要擅自做**）

E1 用户盲判 · A1/A2 人工评分 · A9 视觉闸标注集 · 8 分钟真人录屏 · 人工 Gate 主观评分 · 答辩包定稿。

### C. 用户 2026-11-18 新提出 5 项（审计：**0 完成 / 4 未做 / 1 部分**；明细+验收在 [`docs/20`](docs/20-待办清单.md) §C）

| # | 项 | 状态 | 一句话 |
|---|---|---|---|
| 1 | 前端交互画布 / 无限画布 | ❌ 未做 | 只有后端图（pipeline.graph.json）+ 静态 SVG 导演台 + `studio` 单镜改渲；**交互式前端画布没有** |
| 2 | 20 集长剧全量跑 | ❌ 未做 | 最大系列 = **3 集**；20 集批量回归是 20 个**独立单集**，非长剧 |
| 3 | 系列预算 / Tier3 全剧上限 | ❌ 未做 | 只有每集 Tier3≤`hero_max` 与单集预算；**全剧上限 / 系列预算台账没有** |
| 4 | 每场"成图级概念图" | ⚠️ 部分 | 每场已有场景视图（Tier1 1 张 / Tier2 4 / Tier3 9），但没有"成图级（终稿级）概念图"档 |
| 5 | 19 核心职位实现迁移（B1 的另一半） | ❌ 未做 | B1 只迁**声明**（`AgentSpec`→`plugins/core_crew.py`）；实现（规则桩/LLM/工具绑定）仍在核心 |
### D. 等用户拍板的两件小事

1. **推送**：当前 1 个未推送提交（`13d9d70`）；**用户说"推"才推**（含 tag 如需）。
2. `config/project.toml` 的 version 仍是 `0.4.0-alpha.219`，与 `version.py`/`pyproject.toml` 的
   0.8.6 不一致（发版工具未同步）；要不要修由用户定。
3. 可选：若要求镜像与 HEAD 完全逐字节一致，重建镜像（运行时行为已一致，见 §7）。

---

## 5. 关键文件地图

| 领域 | 文件 |
|---|---|
| **状态/待办/索引** | `docs/16`（唯一权威状态）· `docs/20`（待办唯一台账）· `docs/README`（索引+写作纪律） |
| 设计/论文/成本 | `docs/01`（平台设计）· `docs/00`（论文主体+决策史）· `docs/22`（实验章）· `docs/附录C`（成本口径） |
| 答辩/部署 | `docs/12`（一页纸）· `docs/21`（镜像/外置服务/密钥边界）· `docs/13`、`docs/14`（两张图） |
| 架构 | `ARCHITECTURE.md`（分层/依赖）· `STRUCTURE.md`（文件放哪/配置分类）· `tests/test_architecture.py`（机器守卫） |
| #7 重拍 | `runtime/boundary_retake.py` · `runtime/boundary_retake_check.py` · `tools/series_run.py` |
| #8 台账锁 | `runtime/series_bible.py` · `runtime/episode.py`（场景视图回写段）· `runtime/series_bible_check.py` |
| B1 插件化 | `plugin/__init__.py` · `agent/crew_spec.py` · `agent/roster.py` · `plugins/core_crew.py` · `plugins/series_showrunner.py` · `runtime/core_crew_check.py` |
| 画布/编制/依赖 | `runtime/pipeline_graph.py` · `runtime/crew_profile.py` · `runtime/position_order.py` · `runtime/console.py` |
| 多集 runner | `tools/series_run.py`（`--mode serial/parallel/hybrid`、`--scene-views`、`--retake-red`、`--retake-max`） |
| 证据 | `research/series/b2-retake-loop-2026-11-18/` · `research/series/ledger-lock-2026-11-18/` · `research/deploy/2026-11-18/` |

---

## 6. git / 发布纪律

- 已推送：`origin/main` = `c831b9a`；`tag v0.8.6` = `bb41496`（远端已更新）。
- **未推送**：`13d9d70`（文档整理）+ 本交接提交（共 2 个，以 `git log origin/main..HEAD` 为准）。**推送只在用户明确说"推/同步"时做。**
- 提交粒度：一个任务一个 commit；提交前必须 **全量 `run_all.py` + 架构守卫 PASS**。
- 版本线固定 **0.8.***；镜像只在收尾/里程碑重建（不随每个提交 build）。
- 不把未验证/未跑通的东西写进提交或文档；失败如实写。

---

## 7. 已知坑与注意事项（踩过的，别再踩）

1. **`DEFAULT_ROSTER` 是 19 不是 20**：`20 个职业` 是"插件声明总数"（19 核心 + 总导演）。
   总导演/白模按需、默认不跑；**不要**为了凑 20 去改 `DEFAULT_ROSTER`（会破坏默认流水线与基线）。
2. **`/v1/capabilities` 的 `inChain=11`** 是"接口主链路声明口径"，与"20 职业均有实现"不矛盾；
   `roster=19` 是默认单集名册口径。别把三者混成一个数。
3. **混合渲染路径已删**：只有 `--render-path local|cloud` 显式选择；`--cloud-all/--cloud-shots`
   和 `runtime/cloud_policy.py` 都不存在了。文档里不要再写"默认混合"。
4. **镜像与 HEAD 的差异**：镜像构建于 `a5296aa`（API 竞态修复后）。之后只有
   `cli/docs_check.py` 的一条测试断言（"19 职位"→"20 职业"）改过，**运行时行为不变**；
   若发布要求完全一致再重建。
5. **API 任务完成时间**：`RunRegistry.start()._wrap()` 必须**先写 `finished_at`、再写终态**；
   `cli.check` D15b 是防回归守卫——**不要**把 `_save()` 挪回终态之前。
6. **台账锁是"近似锁"**：陈旧锁可破（300s）、破锁与活进程极端竞争理论可双持有；临界区毫秒级。
   跨集复用决策是**乐观**的（并行两集可能同时决定生成同一场景 → 只多花钱，不丢数据）。
7. **B2 黄项 = 人工**：VLM 拿不准（yellow）不触发重拍；只有 red 才走补拍循环。
8. **`series_run` 并行 + 场景视图**已安全（按集写+合并锁），但**先**确认台账无锁/临时文件残留
   （`series.json.lock` / `*.tmp`），异常退出后手工清理可救。
9. **`research/script-rounds/*.json`** 是真实跑的自动产物；跑完请 `git status` 检查并回滚
   非预期变更（`E100.json` 之类），别混进提交。
10. **文档纪律**：CHANGELOG 历史不改写；过程快照/过时读数可删（删除处留 1 行指针）；
    决策/负结果/实验数据必须保留；`docs/README` 头四行格式（类型/时效/权威/一句话）。
11. **密钥**：只在 `D:\AI\ds.8\api key\little-crew.env`；git/镜像/日志/截图都不得出现 key 值
    （`secrets_check` 守）。
12. **工作区**：一次性脚本放 `附加脚本/`；证据进 `research/`；`outputs/` 不进 git；
    根目录白名单由 `tests/test_architecture.py` 强制（新增顶层文件要同步白名单+`STRUCTURE.md`）。

---

## 8. 建议的接手顺序

1. 跑基线（§0）→ 确认 3409/3409 + 守卫 PASS。
2. 读 [`docs/16`](docs/16-当前状态与目标.md)（状态）+ [`docs/20`](docs/20-待办清单.md)（待办）+
   本文件 §7（坑）。
3. 问用户：**要不要推**（1 个 commit）、**要不要做遗留 4 项中的哪一项**（推荐顺序：
   20 集回归重跑 → #7×#8 组合 → B2 真机闭环 → 并行新生成场景）。
4. 每完成一项：全量 + 守卫 → 更新 `docs/16`（数字）/`docs/20`（勾选）→ commit。
5. 涉及云调用：先在报告里估成本（单镜 ¥0.05、VLM 一次 ≈¥0.01~0.05），**别超预算乱跑**。
6. 上下文快满时：更新本文件 §1/§4 → commit（`docs(handoff): …`）。

---

## 9. 规范与限制（红线，必须遵守）

### 密钥/安全
- API key 只在仓库外 `D:\AI\ds.8\api key\little-crew.env`；不得进仓库/镜像/日志/截图。
- `config/.env` 只放非密钥配置；`secrets_check` 必须通过。
- 不同步 `ds.8` 其他目录到别的电脑；只同步 `Little_Crew/`。

### 工作区
- 一次性脚本 → `D:\AI\ds.8\附加脚本\scripts\`（`YYYYMMDD_用途.py`），不进项目。
- 草稿/临时产物 → `outputs/` 或临时目录；项目只留产品代码/测试/文档/研究证据。
- `outputs/` 不进 git；证据进 `research/`；`research/script-rounds` 自动噪声要回滚。

### 版本/发布
- 版本线固定 **0.8.***；镜像只在收尾统一重建。
- 推送只在用户说"推/同步"或每天一次；不自动推。
- 每批改动：`tests/run_all.py` 全量 + 架构守卫必须 PASS；文档计数同步。

### 架构纪律
- 分层依赖：ir→governance→models/capability→agent/compiler→runtime/review→api/cli；
  `agent` 不得 import `runtime`；`review` 不得 import `runtime`。
- 新职业/功能**一律插件化**：接口+注册+可卸载；**插件化 ≠ 默认都跑**
  （白模预演可选、总导演系列层按需）。
- 插件只能依赖核心公开模块；核心不得 import 具体插件。

### 场景/章节纪律
- 九宫格 = **9 张分开生成** + 程序拼板，不在一张图里画九格。
- 正交平面图只作草图/ControlNet，不回灌 img2img。
- 档位由 LLM 读整部剧本决定（人工可覆盖）；Tier3 每集 ≤2 场。
- 总导演只读章名+章卡+边界契约，**不读章节正文**。
- 边界审 = 契约（机器）+ 画面（VLM）；红项只重拍边界镜；VLM 不是人脸同一性度量。

### 成本/诚实
- 单镜生图 ≈¥0.05；花钱动作先评估/记录；不无限重试（上限 2 次，仍红转人工）。
- 未真跑不得写"已验证"；失败/限制如实记录。
- 人工项（盲判/评分/录屏/答辩包）按用户要求挂起，不要擅自做。

---

## 10. 交接检查清单（下个 agent 逐项打勾）

- [ ] `git status` 空、`git log -3` 已看
- [ ] `tests/run_all.py` = 3409/3409 + 架构守卫 PASS
- [ ] `docs/16` / `docs/20` / 本文件 §7 已读
- [ ] 已确认：未推送 = 2（`13d9d70` + 交接提交），等用户指示
- [ ] 已确认：本轮遗留 4 项里用户要我做哪项（或不做）
- [ ] 已确认：不碰人工挂起 6 项 / 不改 CHANGELOG 历史 / 不自动推 / 不升版本
- [ ] 已确认：用户 2026-11-18 新提 5 项（4 未做/1 部分，见 §4 C）状态，等用户选做哪项
