# 复现实验

这里保留可重跑的验收、供应商对照和镜头研究脚本。日常运维入口留在上一级。画面样例、镜头描述和评审记录位于 [镜头研究](../../docs/skill-preview/)。实验脚本不由桌面版启动。

在项目根目录用 PowerShell 运行离线示例，需要 Python 开发依赖。调度演练还需要 FFmpeg 与 ffprobe。

```powershell
$env:PYTHONPATH = "$PWD/src;$PWD/tools"
python -B tools/experiments/camera/study-04/inspect_episode.py
python -B tools/experiments/episode_dispatch_acceptance.py
```

第一条从钢琴场景复核配额、镜头交接、约束和错误输入。第二条用测试素材模拟第 9 镜失败，核对跨集运行、断点恢复、重用数量和重复请求拒绝。报告写在 `outputs/acceptance/`。

| 目录或文件 | 用途 |
| --- | --- |
| `camera/study-*` | 运镜、站位、打戏及短镜头衔接，编号与文档样例一致 |
| `comfy_*` | 本机工作流、队列与重启测试，部分会占用显卡 |
| `station_*`、`phase*` | 分阶段对照、复审、回放与报告 |
| `director_route_bench.py` | 小导选路测试 |
| `director_creation_eval.py` | 小导原 12 轮及四组补充题，共 50 项。默认离线，`--live` 会产生模型费用。 |
| `canvas_link_check.py` | 在项目根目录运行，比较 TypeScript 连线判断与后端编译结果，需先安装前端依赖。 |
| `canvas_text_acceptance.py` | 指定 `outputs/acceptance/` 下的新目录，核对独立节点、缓存和剧本交接。加 `--live` 会按实际文本用量计费。 |

部分脚本会在导入或启动时发出真实请求。先查看输入、写入位置和费用边界，避免整目录执行。
