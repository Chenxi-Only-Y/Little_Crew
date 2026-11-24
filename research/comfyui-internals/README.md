# ComfyUI 内部机制原始来源

本目录存放从 ComfyUI 官方仓库直接获取的源码，用于**引用依据**。
不是本项目的代码，不参与构建，仅作证据留存。

| 文件 | 来源 | 抓取日期 |
|---|---|---|
| `execution.py` | `https://raw.githubusercontent.com/Comfy-Org/ComfyUI/master/execution.py` | 2026-10-11 |
| `caching.py` | `https://raw.githubusercontent.com/Comfy-Org/ComfyUI/master/comfy_execution/caching.py` | 2026-10-11 |
| `nodes_minimax_h3.py` | `https://raw.githubusercontent.com/Comfy-Org/ComfyUI/v0.31.1/comfy_extras/nodes_minimax_h3.py` | 2026-10-11 |

> ⚠️ 抓的是 `master` 分支快照，非固定 release。**行号可能随上游变化**，
> 引用时请以代码内容（类名/函数名）为准，不要只引行号。
> 许可：ComfyUI 为 GPL-3.0。本目录仅为阅读与研究目的留存，不被本项目 import 或分发。

---

## 关键机制索引（回答"本项目怎么用 ComfyUI 的架构"时的引用依据）

### 一、节点级输出缓存（跨 prompt 生效）

| 机制 | 位置 | 要点 |
|---|---|---|
| 缓存键 = **输入签名** | `caching.py` `CacheKeySetInputSignature` | 签名 = `[class_type, is_changed]` + **递归祖先签名** + 按名排序的输入值 |
| 签名**不含 prompt_id** | `caching.py:102-128` | 因此**不同 prompt 之间可命中同一缓存** |
| 签名默认**不含 node_id** | `caching.py:89-90` `include_node_id_in_input() -> False` | 图结构相同即命中（除非节点声明 `NOT_IDEMPOTENT`） |
| `IS_CHANGED` 逐节点失效 | `execution.py:70-106` `IsChangedCache` | 未声明 `IS_CHANGED` / `fingerprint_inputs` 的节点恒返回 `False` → 可缓存 |
| 缓存**跨 prompt 持久** | `execution.py:665-677` | `CacheSet` 在 `PromptExecutor.__init__` 中创建，`reset()` 仅构造时调用一次 |
| 每次 prompt 前清理 | `execution.py:758-760` | `cache.set_prompt(...)` + `cache.clean_unused()` |
| 命中结果会**广播** | `execution.py:766-774` | 发 `execution_cached` 消息，带 `nodes` 列表与 `prompt_id` |
| 缓存策略四选一 | `execution.py:114-154` `CacheType` | `CLASSIC`（HierarchicalCache，默认）/ `LRU` / `NONE` / `RAM_PRESSURE` |
| 子缓存 | `caching.py:343, 362` | `HierarchicalCache` 支持 `ensure_subcache_for(node_id, ...)` |
| 副作用风险提示 | `Caching.md`（上游文档） | 有副作用的节点需 `IS_CHANGED` 返回 `float("NaN")` 或随机值以强制重算 |

### 二、MiniMax H3 节点签名（编译规则表的真实依据）

来源 `nodes_minimax_h3.py`：

| 节点 | 输入 | 输出 |
|---|---|---|
| `EmptyMiniMaxH3LatentAV` | `width`(默认 1344) `height`(768) `length`(124, step 17) | `LATENT`（联合视频+音频） |
| `MiniMaxH3ImageToVideo` | `clip` `vae` `prompt` `width` `height` `length` + **可选** `first_frame` `last_frame` | `positive`(CONDITIONING) `LATENT` |
| `MiniMaxH3ReferenceToVideo` | `clip` `vae` + 参考图/视频/音频 | 同上 |
| `MiniMaxH3SigmaShift` | — | 协同设置 video/audio flow shift |
| `MiniMaxH3Extension` | — | 时长扩展 |

关键常量与约束（源码内）：

```python
FPS = 24
AUDIO_LATENT_FPS = 40

def align_frame_count(n):        # 帧数必须对齐到 17k+5 网格
    while n % 17 != 5: n += 1
    return n

def adapt_canvas(width, height): # 768 短边 + 768*1344 面积上限，逐轴 32 对齐
    ...
```

**两个反直觉事实**（源码级确认）：

1. `MiniMaxH3ImageToVideo` 的 `first_frame` 是 **optional** —— 不接即**纯文生视频**
   （节点名含 "ImageToVideo" ≠ 只能图生视频）
2. 帧数会被**静默吸附**到 17k+5 网格 → 声明的"7 秒"实际可能变成 7.29 秒，
   这会改变对白时间码与字幕卡点 → 平台必须产出 `SUBSTITUTED` 通知而非静默接受
