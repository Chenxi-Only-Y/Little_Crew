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
| `audio-track` | 音轨与混流演示（成片 mp4、中间 JSON、脚本） | [查看](audio-track/README.md) |
| `blender-previs` | 白模预演（动作/机位 JSON、渲图、Blender 脚本） | [查看](blender-previs/README.md) |
| `cast-consistency` | 配音音色一致性度量（脚本 + `runs.json`） | [查看](cast-consistency/README.md) |
| `character-sheets` | 角色设定板 A/B 图与批准记录（`approved.json`） | 无 |
| `comfyui-internals` | ComfyUI 官方源码快照（仅 README 入库，行号依据） | [查看](comfyui-internals/README.md) |
| `consistency-calibration` | 一致性阈值标定（漂移图 + 度量脚本） | [查看](consistency-calibration/README.md) |
| `demo` | 答辩演示素材（旧版流程截图、幻灯片） | 子目录有 |
| `deploy` | 容器构建与冒烟日志片段 | 子目录有 |
| `episodes` | 历史单集运行产物与证据图 | 子目录有 |
| `experiments` | 实验矩阵原始结果（A1/A2…、消融与盲判） | 子目录有 |
| `github-survey` | 同类项目源码调研（`src-*/` 快照不入库） | 无 |
| `h3-controlnet` | 官方 ControlNet 样片（媒体不入库） | [查看](h3-controlnet/README.md) |
| `lighting-effect` | 灯光有无的 A/B 对照 | [查看](lighting-effect/README.md) |
| `llm-crew` | 真实 LLM 剧组整集运行（视频 + 报告） | [查看](llm-crew/README.md) |
| `model-routing` | 模型路由的原始调用记录 | 无 |
| `model-survey` | 模型能力与自定义节点调研笔记 | 无 |
| `p0-2-control-ab` | 对照组 A/B（42 张图 + CSV） | 无 |
| `previs-ab` | 白模盲测设计（脚本 + 图 + `DESIGN.md`） | 无 |
| `regression` | 20 集回归语料与汇总（`summary.json`） | 无 |
| `retry-cost` | 重试成本统计 | 无 |
| `review-evidence` | 门禁报告证据（`gate_report.json`） | [查看](review-evidence/README.md) |
| `scene-assets` | 场景资产调研笔记 | 无 |
| `script-batch` | 剧本批量生成记录 | 无 |
| `script-rounds` | 剧本闭环逐轮快照（154 个 `EF*.json`，一次性脚本轮次） | 无 |
| `series` | 系列运行（多集台账、边界返工证据、试点） | 子目录有 |
| `storyboard-model` | 分镜模型对比原始输出 | 无 |
| `threshold-calibration` | 65 分阈值的 10 次标定（详见本目录 README 及 `docs/00 §6.19`） | [查看](threshold-calibration/README.md) |
| `token-usage` | 代表调用的 token 用量 | 无 |
| `tts-throughput` | TTS 吞吐（wav 样本 + 结果 JSON） | 无 |
| `video-mode` | 视频模式验收（片段 + `README.md`） | [查看](video-mode/README.md) |
| `vision-calib` | 视觉闸标定原始数据 | 无 |

## 如何回查原始证据

2026-12-13 整理。目录内的样本、截图和运行报告保留当时的版本与条件。与当前产品比较时，先查[工作树验证范围](../docs/20-待办清单.md)。历史试验使用的职业数、预算规则和外置服务不直接套用在当前版本。

| 主题 | 证据入口 | 使用限制 |
| --- | --- | --- |
| 协作与返工 | [对照设计](agent-ab/DESIGN.md)、[汇总](agent-ab/SUMMARY.md)、[后续对照](p0-2-control-ab/NEXT.md) | 区分实验计划、机器结果和人工评分 |
| 地点、定妆与白模 | [场景调研](scene-assets/2026-11-17-survey.md)、[定妆记录](character-sheets/approved.json)、[预演对照](previs-ab/DESIGN.md)、[预演汇总](previs-ab/SUMMARY.md) | 视觉效果需回看原图。当前地点绑定另查[跨集手册](../docs/25-模型-参考素材与资产库.md#地点版本与场次变化) |
| 剧本、分镜和路由 | [剧本批次](script-batch/raw.json)、[逐轮记录](script-rounds/)、[分镜结果](storyboard-model/raw.json)、[模型路由](model-routing/raw.json) | 保留当次输入与模型条件。154 份逐轮 JSON 用于回查迭代 |
| 视觉与语音 | [视觉标定](vision-calib/raw.json)、[命令行吞吐](tts-throughput/result_cli.json)、[服务吞吐](tts-throughput/result_server.json) | 不同采样方式与并发条件分别比较 |
| 成本与重试 | [代表调用](token-usage/2026-11-13-代表调用.json)、[原表](retry-cost/TABLE.md)、[修订表](retry-cost/TABLE-v2.md) | 结合[成本测算](../docs/附录B-成本测算.md)核对价格日期 |
| 分集与并发 | [台账锁](series/ledger-lock-2026-11-18/README.md)、[边界重拍](series/b2-retake-loop-2026-11-18/README.md)、[批量回归](regression/2026-11-16/summary.md) | 这些样本与当前工作树的定向测试分开统计 |
| 交付与演示 | [演示清单](demo/2026-11-16/README.md)、[样片说明](episodes/最后一班/final-2026-11-16/README.md)、[部署快照](deploy/2026-11-18/README.md) | 旧界面和镜像按记录日期展示 |

### 补充样本与分集记录

- [样片制作笔记](episodes/最后一班/production-notes.md) · [白模参数证据](blender-previs/p3-evidence/README.md) · [实验汇总](experiments/2026-11-16/summary.md)
- [场景多视角](experiments/2026-11-17-scene-views/README.md) · [Tier3 触发频率](experiments/2026-11-17-scene-views/tier3-freq/README.md) · [后续批量回归](regression/2026-11-16-post046/summary.md)
- [三章试点](series/三章试点/run-summary.md) · [迷你系列](series/最后一班-迷你/run-summary.md) · [半实测边界重拍](series/b2-retake-loop-2026-11-18/semi-real-run-summary.md)
- [并发实验汇总](series/ledger-lock-2026-11-18/run-summary.md) · [对应系列运行结果](series/ledger-lock-2026-11-18/series/run-summary.md)

## 第三方调研快照

以下是上游说明文档的存档。原文中的相对图片、脚本和站内链接以各自源仓库为根，部分资源未随快照收录。保留原文用于对照，缺图或缺页时按右列定位。上游后续内容可能已变化。调研结论见[同类项目](../docs/03-GitHub同类项目调研.md)与[模型调研](../docs/02-模型调研与适配方案.md)。

| 本地快照 | 上游仓库 |
| --- | --- |
| [8dw4522b9k-cyber__comfyui_LLM_party_arc](github-survey/8dw4522b9k-cyber__comfyui_LLM_party_arc.md) | [8dw4522b9k-cyber/comfyui_LLM_party_arc](https://github.com/8dw4522b9k-cyber/comfyui_LLM_party_arc) |
| [Agions__novella](github-survey/Agions__novella.md) | [Agions/novella](https://github.com/Agions/novella) |
| [anymouschina__TapCanvas](github-survey/anymouschina__TapCanvas.md) | [anymouschina/TapCanvas](https://github.com/anymouschina/TapCanvas) |
| [ChrisChen667788__wind-comic](github-survey/ChrisChen667788__wind-comic.md) | [ChrisChen667788/wind-comic](https://github.com/ChrisChen667788/wind-comic) |
| [fandongxu056-prog__ai-comic-studio](github-survey/fandongxu056-prog__ai-comic-studio.md) | [fandongxu056-prog/ai-comic-studio](https://github.com/fandongxu056-prog/ai-comic-studio) |
| [jiel71365__ComfyUI-H3-Prompt-Builder](github-survey/jiel71365__ComfyUI-H3-Prompt-Builder.md) | [jiel71365/ComfyUI-H3-Prompt-Builder](https://github.com/jiel71365/ComfyUI-H3-Prompt-Builder) |
| [oskey__Go-Ai-Studio](github-survey/oskey__Go-Ai-Studio.md) | [oskey/Go-Ai-Studio](https://github.com/oskey/Go-Ai-Studio) |
| [oskey__kt-ai-Studio](github-survey/oskey__kt-ai-Studio.md) | [oskey/kt-ai-Studio](https://github.com/oskey/kt-ai-Studio) |
| [ProgramaGrueso__OpenCineAgent](github-survey/ProgramaGrueso__OpenCineAgent.md) | [ProgramaGrueso/OpenCineAgent](https://github.com/ProgramaGrueso/OpenCineAgent) |
| [qiukaihui__comfyui-auto-drama](github-survey/qiukaihui__comfyui-auto-drama.md) | [qiukaihui/comfyui-auto-drama](https://github.com/qiukaihui/comfyui-auto-drama) |
| [wanshuiyin__ARIS-Movie-Director](github-survey/wanshuiyin__ARIS-Movie-Director.md) | [wanshuiyin/ARIS-Movie-Director](https://github.com/wanshuiyin/ARIS-Movie-Director) |
| [Work-Fisher__ComfyUI-Novel-Director](github-survey/Work-Fisher__ComfyUI-Novel-Director.md) | [Work-Fisher/ComfyUI-Novel-Director](https://github.com/Work-Fisher/ComfyUI-Novel-Director) |
| [YiIimini__NiliX](github-survey/YiIimini__NiliX.md) | [YiIimini/NiliX](https://github.com/YiIimini/NiliX) |
| [YYC-Cube__YYC3-AI-Family-Comic-Drama](github-survey/YYC-Cube__YYC3-AI-Family-Comic-Drama.md) | [YYC-Cube/YYC3-AI-Family-Comic-Drama](https://github.com/YYC-Cube/YYC3-AI-Family-Comic-Drama) |
| awesome-minimax-H3（原文见右侧链接） | [wildminder/awesome-minimax-H3](https://github.com/wildminder/awesome-minimax-H3) |
| [comfyui-5090-model-bench](model-survey/comfyui-5090-model-bench.md) | [lifeidle/comfyui-5090-laptop-minimax-h3-wan2.2-nvfp4](https://github.com/lifeidle/comfyui-5090-laptop-minimax-h3-wan2.2-nvfp4) |
