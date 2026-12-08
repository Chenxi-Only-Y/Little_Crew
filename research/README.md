# 研究证据归档（`research/`）

本目录是**可复核的实验证据**，不是代码、不参与构建。项目文档里引用的数字、图、结论，出处都在这里。

## 规矩

1. **只读归档**：任何被代码 `import` 的东西禁止放这里（`.gitignore` 与架构守卫会拦 `__init__.py`）。一次性脚本放仓库外的 `D:\AI\ds.8\附加脚本\scripts\`。
2. **证据与产物分开**：被文档引用的数字/图必须落在这里；一次跑的中间产物落 `outputs/`（可清理）。
3. **每个一级目录必须在下方索引里登记一行**（`tests/test_architecture.py` 的 `_check_research_index()` 强制）。新增目录时补一行，并尽量写清样本条件。
4. **第三方内容按 `.gitignore` 排除、README 必须入库**：`src-*/`（同类项目源码快照）、`research/comfyui-internals/*.py`（ComfyUI 源码，GPL）、`research/h3-controlnet/*.mp4|png`（官方样片）都只留 README 与结论，源码/媒体不入库。
5. **引用格式**：文档引用数字时给出「目录 + 样本条件（日期、模型、机器）」，不要只贴数。

## 索引

| 目录 | 内容 | 独立 README |
| --- | --- | --- |
| `agent-ab` | 单智能体 vs 多智能体的 A/B 对照（度量脚本 + 结果 JSON） | 无 |
| `audio-track` | 音轨与混流演示（成片 mp4、中间 JSON、脚本） | 有 |
| `blender-previs` | 白模预演（动作/机位 JSON、渲图、Blender 脚本） | 有 |
| `cast-consistency` | 配音音色一致性度量（脚本 + `runs.json`） | 有 |
| `character-sheets` | 角色设定板 A/B 图与批准记录（`approved.json`） | 无 |
| `comfyui-internals` | ComfyUI 官方源码快照（仅 README 入库，行号依据） | 有 |
| `consistency-calibration` | 一致性阈值标定（漂移图 + 度量脚本） | 有 |
| `demo` | 答辩演示素材（旧版流程截图、幻灯片） | 子目录有 |
| `deploy` | 容器构建与冒烟日志片段 | 子目录有 |
| `episodes` | 历史单集运行产物与证据图 | 子目录有 |
| `experiments` | 实验矩阵原始结果（A1/A2…、消融与盲判） | 子目录有 |
| `github-survey` | 同类项目源码调研（`src-*/` 快照不入库） | 无 |
| `h3-controlnet` | 官方 ControlNet 样片（媒体不入库） | 有 |
| `lighting-effect` | 灯光有无的 A/B 对照 | 有 |
| `llm-crew` | 真实 LLM 剧组整集运行（视频 + 报告） | 有 |
| `model-routing` | 模型路由的原始调用记录 | 无 |
| `model-survey` | 模型能力与自定义节点调研笔记 | 无 |
| `p0-2-control-ab` | 对照组 A/B（42 张图 + CSV） | 无 |
| `previs-ab` | 白模盲测设计（脚本 + 图 + `DESIGN.md`） | 无 |
| `regression` | 20 集回归语料与汇总（`summary.json`） | 无 |
| `retry-cost` | 重试成本统计 | 无 |
| `review-evidence` | 门禁报告证据（`gate_report.json`） | 有 |
| `scene-assets` | 场景资产调研笔记 | 无 |
| `script-batch` | 剧本批量生成记录 | 无 |
| `script-rounds` | 剧本闭环逐轮快照（154 个 `EF*.json`，一次性脚本轮次） | 无 |
| `series` | 系列运行（多集台账、边界返工证据、试点） | 子目录有 |
| `storyboard-model` | 分镜模型对比原始输出 | 无 |
| `threshold-calibration` | 65 分阈值的 10 次标定（详见本目录 README 及 `docs/00 §6.19`） | 有 |
| `token-usage` | 代表调用的 token 用量 | 无 |
| `tts-throughput` | TTS 吞吐（wav 样本 + 结果 JSON） | 无 |
| `video-mode` | 视频模式验收（片段 + `README.md`） | 有 |
| `vision-calib` | 视觉闸标定原始数据 | 无 |

## 已知缺口

- **18 个目录没有独立 README**（见上表"无"）。它们靠本索引 + 目录内文件自述；补 README 时请写清**样本条件**与**可复现命令**。
- `script-rounds/` 的 154 个 JSON 是脚本检查的逐轮快照，只对"当时怎么迭代的"有意义。归档策略未定：要么压成一份汇总后移出，要么保持现状并在此说明（现为后者）。
