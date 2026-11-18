# 小剧组 · Little Crew

> **类型**：主文档 · 项目入口
> **时效**：2026-11-18 · 0.8.6
> **权威**：✅ 权威（入口/命令）；状态以 `docs/16` 为准
> **一句话**：快速上手、测试命令、环境要求；平台做"剧组职位 + 统一 IR + 可数验收"。

**当前版本 `0.8.6`**（正式发布）· Apache-2.0 · Python 3.12+

> 基于多智能体协作的 **AIGC 漫剧生成平台**：以 ComfyUI 节点化架构与 API 为执行底座，
> 自研统一中间表示（Unified IR），用**剧组职位组织智能体**、用**可数验收**代替自我签收。

> **当前状态（2026-11-18 · 0.8.6 已发布）**：**20 个职业**（全部插件声明 20/20：19 核心 + 总导演；白模/总导演按需、默认不跑）；
> 全量 **3409/3409 + 架构守卫 PASS**；60s 短片实测 **33 镜 / 202.5s / 8.5MB**，全云端一集 **≈¥1.65**。
> **边界**：角色身份度量（IPAdapter/ArcFace）未接入；真运动视频默认关。
> 详见 [`docs/16`](docs/16-当前状态与目标.md)、[`docs/12`](docs/12-答辩一页纸.md) 与 [`CHANGELOG.md`](CHANGELOG.md)「已知限制」。

---

> **密钥只在仓库外**：`D:\AI\ds.8\api key\little-crew.env`（或 `LC_SECRETS_FILE`）；`config/.env` 只放非密钥配置。详见 [`docs/21-部署与外部服务.md`](docs/21-部署与外部服务.md)。

## 这个项目要解决什么

AIGC 漫剧（动画短剧）生产有四个结构性困难：

| # | 困难 | 本质 |
|---|---|---|
| **P1** | 长程一致性崩塌 | 一集 60–120 镜，角色脸/服装/场景跨镜漂移；扩散模型无跨镜记忆 |
| **P2** | **编排粒度错配** | 创意决策是**语义级**的，扩散执行是**张量级**的，两者之间没有共享表示 |
| **P3** | 验收自证 | 出图的模型自己说"这张没问题"，错误逐帧累积无人拦截 |
| **P4** | 成本与重跑失控 | 单集数百次 GPU 生成，改一个参数导致全量重跑；中断即从头 |

**核心创新**：**双层同构 DAG + 统一 IR**，让语义约束与扩散执行共享同一份
可编译、可校验、可回溯的图结构——同时解决 P2、并为 P1/P3/P4 提供落地基础。

```
语义图（角色/镜头/连续性）  ←→  统一 IR  ←→  ComfyUI 节点图
```

---

## 快速开始

```powershell
cd "<项目根>"
python tests\run_all.py
```

预期输出（以实跑为准：2026-11-18 为 **3409/3409 + 架构守卫 PASS**，实跑 299.92s）：

```
 [v] …（全部功能套件；逐套件项数以 tests/run_all.py 为准）
 [v] 架构依赖守卫
结果：全部通过 —— 功能用例 3409/3409，外加架构守卫 PASS
```

**核心层运行期零第三方依赖**，只需 Python 3.12+。

### 端到端真机验证（需 ComfyUI 在跑）

```powershell
python tests\test_e2e_comfy.py
```

### 运维速查（2026-11-12 新增）

Windows 上用 `make.ps1`（与 `Makefile` 一一对应）：

```powershell
.\make.ps1 services      # 一键起 ComfyUI(8188) + TTS(8110)，等 20 秒跑自检
.\make.ps1 doctor        # 环境自检：服务/key/模型矩阵/磁盘/ffmpeg；有阻塞项退出码 2
.\make.ps1 test          # 全量测试 + 架构守卫
.\make.ps1 episode -Ep EF40   # 跑一集
.\make.ps1 lib           # 列出跑过的每一集（交付/镜数/时长/墙钟）
.\make.ps1 report -Ep EF40    # 生成该集报告页（输出绝对路径）
.\make.ps1 prune         # outputs 超过 2GB 才深度清理（没超不动）
.\make.ps1 stop          # 停服务并释放显存
```

容器里只跑**平台本体**（不含 ComfyUI/TTS/权重），外部服务用环境变量指过去：

```bash
docker build -t little-crew:0.8.6 .      # 实测镜像 269MB
docker run --rm -p 8787:8787 \
  -e COMFYUI_ENDPOINT=http://host.docker.internal:8188 \
  -e BREEZE_TTS_ENDPOINT=http://host.docker.internal:8110 \
  -v "$PWD/outputs:/app/outputs" little-crew:0.8.6
```

API 鉴权：**默认不鉴权**；设 `LITTLE_CREW_API_TOKEN` 后必须带 `Authorization: Bearer <token>`
（`/healthz` 免鉴权）。任务表落盘在 `outputs/.api-runs/runs.json`，重启不丢 runId。

覆盖「编译 → 提交 → WS 进度 → 回收 → 产物校验 → 对账」六段链路。**无 ComfyUI 时自动跳过**，
不会在他人机器上造成假失败。

---

## 文档地图（先读哪份）

| 我想…… | 读这份 |
|---|---|
| **快速了解项目全貌与决策依据** | [`docs/00-项目策划书.md`](docs/00-项目策划书.md) ← **从这里开始** |
| 知道**这个版本做了什么、当前限制** | [`CHANGELOG.md`](CHANGELOG.md) |
| **知道文件该放哪、配置怎么写** | [`STRUCTURE.md`](STRUCTURE.md) ← **动手前必读** |
| 知道代码怎么分层、依赖方向 | [`ARCHITECTURE.md`](ARCHITECTURE.md) |
| 知道平台要做什么、怎么实现 | [`docs/01-平台设计文档.md`](docs/01-平台设计文档.md) |
| 知道接哪些模型、怎么适配 | [`docs/02-模型调研与适配方案.md`](docs/02-模型调研与适配方案.md) |
| 知道同类项目做了什么、空白在哪 | [`docs/03-GitHub同类项目调研.md`](docs/03-GitHub同类项目调研.md) |

---

## 目录结构

```
Little_Crew/
├── src/little_crew/          【源码】唯一代码位置，按层组织（详见 ARCHITECTURE.md §2）
│   ├── version.py/config.py        [0] 版本单一来源 / 运行期配置
│   ├── ir/  governance/            [0]/[1] 统一 IR、模型授权门禁
│   ├── capability/  models/        [2] ComfyUI 能力矩阵 / 模型规格与通道
│   ├── compiler/  agent/           [3] IR → 执行图 / 名册与三层协议
│   ├── review/  runtime/           [4] 断言算子与门禁 / 通道·缓存·一集流水线
│   ├── api/  cli/                  [5] HTTP 接口 / 命令行
│   └── plugin/  plugins/           插件机制 / 插件实现（19 核心职位 + 总导演）
├── tests/                   【测试脚手架】runner + 架构守卫
├── config/                  【配置】project.toml · .env · env/ 快照
├── docs/                    【文档】设计 · 调研 · 规范
├── research/                【调研归档】只读，不参与构建
├── outputs/  logs/          【产物与日志】不入库
├── STRUCTURE.md             【结构规范】文件放哪、配置怎么写
├── ARCHITECTURE.md          【架构总纲】分层与依赖
└── pyproject.toml           【依赖配置】
```

**目录职责、配置五分类、新增文件决策流程** → 见 [`STRUCTURE.md`](STRUCTURE.md)

---

## 快速上手

```powershell
python -m little_crew.cli probe        # 1. 探测环境（两个通道是否可用、关键节点是否在位）
python -m little_crew.cli shot "一位穿米色风衣的少女走在白天的山间小路上"  # 2. 跑单镜
python -m little_crew.cli episode --limit 2   # 3. 跑一集（无 --script 时用内置样例剧本）
python -m little_crew.api                     # 4. 起 HTTP 服务（默认 127.0.0.1、默认不鉴权，勿轻易改）
```

**退出码是分类的**：`0` 成功 / `1` 业务失败 / `2` **环境不可用** / `3` 用法错误 ——
`1` 与 `2` 的区别让 CI 能分流"该修代码"与"该去装东西"。所有命令支持 `--json`。

---

## 实现状态

**11 个分层包全部 ✅ 已实现**：`version.py` + `ir` / `governance` / `models` / `capability` /
`compiler` / `agent` / `review` / `runtime` / `api` / `cli`；另有包根模块 `config.py` / `net.py`
与 `plugin` / `plugins` 包根豁免。**全量 3409/3409 + 架构守卫（依赖方向 + 存储规范）PASS**；
逐包项数以 `tests/run_all.py` 为准，本文不再抄写。

### ⚠️ 一处要如实说明的能力边界

`review` 的 **L2 一致性描述子**能抓配色/光照/构图漂移，但**测的不是身份**，只做 `audit`
（如实记录、不阻断）。完整负结果与边界见 [`docs/12`](docs/12-答辩一页纸.md) §四。

---

## 本机硬件约束（已实测，影响所有设计取舍）

| 项目 | 值 | 影响 |
|---|---|---|
| GPU | RTX 4060 Laptop **8 GB** | 同时只能加载一个模型 → **GPU 必须按模型分批调度** |
| **内存** | **15.8 GB** | ⚠️ **真正瓶颈**：无法训练角色 LoRA → **一致性必须参考图优先** |
| H3 视频时长 | **上限 10 秒**（12s 必 OOM，降分辨率无效） | 单镜时长上限 10s，>10s 自动拆段 |
| 单集 GPU 时间 | **4~7.5 小时**（60 镜） | 缓存/检查点/两阶段草稿是**生死线**，不是优化项 |
| 单集现金成本 | **≈ ¥1.65**（33 镜全云端，¥0.05/张） | 瓶颈是时间不是钱 |

详见 [`docs/02-模型调研与适配方案.md`](docs/02-模型调研与适配方案.md) 第 1 章与第 3 章。

---

## 许可

Apache-2.0（含专利授权，商业友好）。

**第三方合规**：引用项目执行三级分类，无 LICENSE 项目零代码引用；
模型权重授权由 `governance` 包代码强制，不依赖人工记忆。
详见 [`docs/01-平台设计文档.md`](docs/01-平台设计文档.md) §11.3–§11.4。
