"""内置**第三方供应商目录**（2026-11-13）。

## 这是什么

对应界面上那个下拉框（「提供商：zai / openai / anthropic / kimi …」）：
每家供应商的**默认基址、协议、凭据变量名**在这里登记一次，
自定义 API 模式只需选供应商 + 填 key（或另填 baseUrl）即可。

```python
VENDORS["zai"] = Vendor(id="zai", display_name="智谱 AI (Z.AI)",
                        base_url="https://open.bigmodel.cn/api/paas/v4",
                        protocol="openai.images", key_env="ZAI_API_KEY")
```

## 三条纪律

1 **不内置任何 key**：只登记**变量名**（`key_env`），值在 `config/.env`。
   界面上那句"留空使用环境认证（ZAI_API_KEY）"就是这个意思。
2 **协议是枚举**（`PROTOCOLS`）：`openai.chat` / `openai.images` / `anthropic.messages`
   / `gemini.generate` / `comfyui`。写错直接报错，不猜。
3 **未核实的授权不因"是内置供应商"而放行** —— 授权核验与"供应商是否知名"无关。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from urllib.parse import urlsplit


# 88API documents generate_audio for these exact Seedance routes. Do not infer
# support from a display name or apply it to identically named third-party routes.
API_88_AUDIO_MODELS = frozenset({
    "doubao-seedance-2.0", "doubao-seedance-2.0-fast",
    "doubao-seedance-2.0-mini", "doubao-seedance-2.5",
})


def api_88_origin(base_url: str) -> str | None:
    try:
        url = urlsplit(base_url)
    except ValueError:
        return None
    if (url.scheme != "https" or url.path.rstrip("/") not in ("", "/v1")
            or url.query or url.fragment):
        return None
    host = url.netloc.lower()
    if host in {"88api.net", "www.88api.net", "api.88api.net"}:
        return "https://api.88api.net"
    if host == "us.88api.net":
        return "https://us.88api.net"
    if host in {"88api.ai", "www.88api.ai", "api.88api.ai"}:
        return "https://api.88api.ai"
    if host == "us.88api.ai":
        return "https://us.88api.ai"
    return None


def provider_base_url(base_url: str, protocol: str) -> str:
    origin = api_88_origin(base_url)
    if origin is None:
        return base_url
    if protocol in {"openai.chat", "openai.images"}:
        return origin + "/v1"
    if protocol in {"anthropic.messages", "gemini.generate"}:
        return origin
    return base_url

#: 支持的协议（决定请求路径 / 请求体 / 响应取值）
PROTOCOLS: dict[str, dict[str, str]] = {
    #: OpenAI 兼容的图像生成：POST {base}/images/generations
    "openai.images": {
        "path": "/images/generations",
        "body": '{"model": "{model}", "prompt": "{prompt}", "size": "{size}", "n": 1}',
        "response": "data.0.url",
        "artifact": "image",
        "task": "image.t2i",
    },
    #: OpenAI 兼容的对话补全：POST {base}/chat/completions
    "openai.chat": {
        "path": "/chat/completions",
        "body": '{"model": "{model}", "messages": {messages}, '
                '"temperature": {temperature}}',
        "body_json": '{"model": "{model}", "messages": {messages}, '
                     '"temperature": {temperature}, '
                     '"response_format": {"type": "json_object"}}',
        "response": "choices.0.message.content",
        "artifact": "text",
        "task": "text",
    },
    #: Anthropic 消息接口：POST {base}/v1/messages（鉴权头不同，通道层需支持）
    "anthropic.messages": {
        "path": "/v1/messages",
        "body": '{"model": "{model}", "max_tokens": {max_tokens}, '
                '"messages": [{"role": "user", "content": "{prompt}"}]}',
        "response": "content.0.text",
        "artifact": "text",
        "task": "text",
    },
    #: Gemini 生成接口（路径带模型名，通道层需支持）
    #: 通用自定义请求（2026-11-25）：图像/视频/音频厂商协议各异时，
    #: 由模型条目里的 path/bodyTemplate/responsePath 提供真实请求形状。
    "custom.request": {
        "path": "", "body": "", "response": "", "artifact": "", "task": "",
    },
    "gemini.generate": {
        "path": "/v1beta/models/{model}:generateContent",
        "body": '{"contents": [{"parts": [{"text": "{prompt}"}]}]}',
        "response": "candidates.0.content.parts.0.text",
        "artifact": "text",
        "task": "text",
    },
}


@dataclass(frozen=True)
class Vendor:
    """一家第三方供应商的默认档案。"""

    id: str
    display_name: str
    base_url: str
    #: 默认协议（可被单个模型覆盖）
    protocol: str
    #: 凭据环境变量名（**不是值**）
    key_env: str
    notes: str = ""
    #: 已知模型（可选）：只是"目录提示"，不保证可用
    models: tuple[str, ...] = field(default_factory=tuple)
    #: 分类（2026-11-25）：official=第三方/官方供应商（进第三方下拉）；
    #: relay=中转/聚合站、local=本机推理服务（放进"自定义模型 API"的快速模板）
    category: str = "official"
    #: 模型类型（2026-11-25）：text / image / video / audio（界面用标签展示）
    model_type: str = "text"


#: 内置供应商目录。**新增一家只需要在这里加一行。**
VENDORS: dict[str, Vendor] = {
    "zai": Vendor(
        id="zai",
        display_name="智谱 AI (Z.AI / BigModel)",
        base_url="https://open.bigmodel.cn/api/paas/v4",
        protocol="openai.images",
        key_env="ZAI_API_KEY",
        notes="图像：cogview-3-flash；对话：glm-4-flash 系列。协议为 OpenAI 兼容的子集。",
        models=("cogview-3-flash", "glm-4-flash"),
    ),
    "sudorelay": Vendor(
        id="sudorelay",
        display_name="Sudorelay（OpenAI 兼容中转）",
        base_url="https://api.sudorelay.com/v1",
        protocol="openai.images",
        key_env="SUDORELAY_API_KEY",
        notes="OpenAI 兼容中转。图像 gpt-image-2.x；对话同协议。"
              "实测：不带客户端 User-Agent 会被网关 403，通道需带 UA。",
        models=("gpt-image-2.6-sunburst", "gpt-image-2.5-sunburst"),
    ),
    "dashscope": Vendor(
        id="dashscope",
        display_name="阿里云百炼（通义）",
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        protocol="openai.chat",
        key_env="DASHSCOPE_API_KEY",
        notes="对话与语音走各自路径；图像为 wanx 系列。",
        models=("qwen3-max", "qwen3-tts-flash", "wanx-v1"),
    ),
    "deepseek": Vendor(
        id="deepseek",
        display_name="DeepSeek",
        base_url="https://api.deepseek.com",
        protocol="openai.chat",
        key_env="DEEPSEEK_API_KEY",
        notes="DeepSeek Flash 支持文本对话和多图理解。",
        models=("deepseek-flash", "deepseek-chat"),
    ),
    "moonshot": Vendor(
        id="moonshot",
        display_name="月之暗面 Kimi",
        base_url="https://api.moonshot.cn/v1",
        protocol="openai.chat",
        key_env="MOONSHOT_API_KEY",
        notes="对话为主；长上下文见长。",
        models=("moonshot-v1-8k",),
    ),
    "xiaomi": Vendor(
        id="xiaomi",
        display_name="小米 MiMo",
        base_url="https://api.xiaomimimo.com/v1",
        protocol="openai.chat",
        key_env="MIMO_API_KEY",
        notes="本项目跨族盲读的审核方之一（mimo-v2.6-flash）。",
        models=("mimo-v2.6-flash",),
    ),
    "openai": Vendor(
        id="openai",
        display_name="OpenAI",
        base_url="https://api.openai.com/v1",
        protocol="openai.images",
        key_env="OPENAI_API_KEY",
        notes="图像 gpt-image 系列；对话 gpt 系列。",
        models=("gpt-image-1", "gpt-4o-mini"),
    ),
    "anthropic": Vendor(
        id="anthropic",
        display_name="Anthropic",
        base_url="https://api.anthropic.com",
        protocol="anthropic.messages",
        key_env="ANTHROPIC_API_KEY",
        notes="**协议不是 OpenAI 兼容**（鉴权头 x-api-key + 版本头），通道层需单独支持。",
        models=("claude-sonnet-4-5",),
    ),
    "google": Vendor(
        id="google",
        display_name="Google Gemini",
        base_url="https://generativelanguage.googleapis.com",
        protocol="gemini.generate",
        key_env="GEMINI_API_KEY",
        notes="路径里带模型名；协议与 OpenAI 不同。",
        models=("gemini-2.5-flash",),
    ),
    "local-gen": Vendor(
        id="local-gen",
        display_name="本机 local-gen（零成本）",
        base_url="http://127.0.0.1:8100/v1",
        protocol="openai.images",
        key_env="LOCAL_GEN_API_KEY",
        notes="本地服务；与云端同协议，只是 endpoint 不同。",
        models=("z-image-turbo",),
    ),
}


def vendor(vid: str) -> Vendor | None:
    """按 id 取供应商档案（未知返回 None，不猜）。"""
    return VENDORS.get(str(vid or "").strip())


def protocol(pname: str) -> dict[str, str] | None:
    """按名称取协议预设（未知返回 None）。"""
    return PROTOCOLS.get(str(pname or "").strip())


def describe_vendors() -> list[dict]:
    """给 CLI / doctor 用：列出内置供应商（**不含 key 值**）。"""
    return [{
        "id": v.id,
        "displayName": v.display_name,
        "baseUrl": v.base_url,
        "protocol": v.protocol,
        "keyEnv": v.key_env,
        "models": list(v.models),
        "notes": v.notes,
        "category": v.category,
        "modelType": v.model_type,
    } for v in VENDORS.values()]


#: 第二批供应商目录（2026-11-25）：覆盖主流 OpenAI 兼容厂商与本地推理服务。
#: 只登记默认基址/协议/凭据变量名，不内置任何 key；未知字段不做猜测。
VENDORS.update({
    "azure-openai": Vendor(
        id="azure-openai", display_name="Azure OpenAI",
        base_url="", protocol="openai.chat", key_env="AZURE_OPENAI_API_KEY",
        notes="请填写部署地址（含 /openai/deployments/<deployment>）；API 版本用查询参数，见自定义设置。",
        models=("gpt-4o-mini",),
    ),
    "amazon-bedrock": Vendor(
        id="amazon-bedrock", display_name="Amazon Bedrock",
        base_url="", protocol="openai.chat", key_env="AWS_BEARER_TOKEN_BEDROCK",
        notes="原生 Bedrock 使用 SigV4，本项目未实现；请填写 OpenAI 兼容网关地址（如 Bedrock Access Gateway）。",
        models=(),
    ),
    "groq": Vendor(
        id="groq", display_name="Groq",
        base_url="https://api.groq.com/openai/v1", protocol="openai.chat",
        key_env="GROQ_API_KEY", notes="高速 OpenAI 兼容推理。",
        models=("llama-3.3-70b-versatile",),
    ),
    "together": Vendor(
        id="together", display_name="Together AI",
        base_url="https://api.together.xyz/v1", protocol="openai.chat",
        key_env="TOGETHER_API_KEY", notes="OpenAI 兼容，含开源图像模型。",
        models=("meta-llama/Llama-3.3-70B-Instruct-Turbo",),
    ),
    "openrouter": Vendor(
        id="openrouter", display_name="OpenRouter",
        base_url="https://openrouter.ai/api/v1", protocol="openai.chat",
        key_env="OPENROUTER_API_KEY", notes="聚合网关，模型名带厂商前缀。",
        models=("openai/gpt-4o-mini", "anthropic/claude-3.5-sonnet"),
    ),
    "mistral": Vendor(
        id="mistral", display_name="Mistral AI",
        base_url="https://api.mistral.ai/v1", protocol="openai.chat",
        key_env="MISTRAL_API_KEY", notes="OpenAI 兼容对话。",
        models=("mistral-large-latest",),
    ),
    "xai": Vendor(
        id="xai", display_name="xAI Grok",
        base_url="https://api.x.ai/v1", protocol="openai.chat",
        key_env="XAI_API_KEY", notes="OpenAI 兼容对话。",
        models=("grok-4",),
    ),
    "siliconflow": Vendor(
        id="siliconflow", display_name="SiliconFlow 硅基流动",
        base_url="https://api.siliconflow.cn/v1", protocol="openai.chat",
        key_env="SILICONFLOW_API_KEY", notes="国内 OpenAI 兼容聚合。",
        models=("deepseek-ai/DeepSeek-V3",),
    ),
    "minimax": Vendor(
        id="minimax", display_name="MiniMax",
        base_url="https://api.minimax.chat/v1", protocol="openai.chat",
        key_env="MINIMAX_API_KEY", notes="对话/语音；视频走各自路径。",
        models=("MiniMax-Text-01",),
    ),
    "baidu-qianfan": Vendor(
        id="baidu-qianfan", display_name="百度千帆",
        base_url="https://qianfan.baidubce.com/v2", protocol="openai.chat",
        key_env="QIANFAN_API_KEY", notes="OpenAI 兼容网关（v2）。",
        models=("ernie-4.5-turbo-128k",),
    ),
    "cohere": Vendor(
        id="cohere", display_name="Cohere",
        base_url="https://api.cohere.com/v2", protocol="openai.chat",
        key_env="COHERE_API_KEY", notes="Chat API 兼容 OpenAI 形态（部分字段不同）。",
        models=("command-r-plus",),
    ),
    "perplexity": Vendor(
        id="perplexity", display_name="Perplexity",
        base_url="https://api.perplexity.ai", protocol="openai.chat",
        key_env="PERPLEXITY_API_KEY", notes="OpenAI 兼容对话。",
        models=("sonar-pro",),
    ),
    "fireworks": Vendor(
        id="fireworks", display_name="Fireworks AI",
        base_url="https://api.fireworks.ai/inference/v1", protocol="openai.chat",
        key_env="FIREWORKS_API_KEY", notes="OpenAI 兼容推理。",
        models=("accounts/fireworks/models/llama-v3p3-70b-instruct",),
    ),
    "cerebras": Vendor(
        id="cerebras", display_name="Cerebras",
        base_url="https://api.cerebras.ai/v1", protocol="openai.chat",
        key_env="CEREBRAS_API_KEY", notes="OpenAI 兼容推理。",
        models=("llama-3.3-70b",),
    ),
    "nebius": Vendor(
        id="nebius", display_name="Nebius AI Studio",
        base_url="https://api.studio.nebius.com/v1", protocol="openai.chat",
        key_env="NEBIUS_API_KEY", notes="OpenAI 兼容推理。",
        models=(),
    ),
    "sambanova": Vendor(
        id="sambanova", display_name="SambaNova",
        base_url="https://api.sambanova.ai/v1", protocol="openai.chat",
        key_env="SAMBANOVA_API_KEY", notes="OpenAI 兼容推理。",
        models=(),
    ),
    "deepinfra": Vendor(
        id="deepinfra", display_name="DeepInfra",
        base_url="https://api.deepinfra.com/v1/openai", protocol="openai.chat",
        key_env="DEEPINFRA_API_KEY", notes="OpenAI 兼容推理。",
        models=(),
    ),
    "ollama": Vendor(
        id="ollama", display_name="本机 Ollama",
        base_url="http://127.0.0.1:11434/v1", protocol="openai.chat",
        key_env="OLLAMA_API_KEY", notes="本机 OpenAI 兼容服务；key 可留空。",
        models=("qwen2.5:7b",),
    ),
    "lmstudio": Vendor(
        id="lmstudio", display_name="本机 LM Studio",
        base_url="http://127.0.0.1:1234/v1", protocol="openai.chat",
        key_env="LMSTUDIO_API_KEY", notes="本机 OpenAI 兼容服务；key 可留空。",
        models=(),
    ),
    "vllm": Vendor(
        id="vllm", display_name="本机 vLLM",
        base_url="http://127.0.0.1:8000/v1", protocol="openai.chat",
        key_env="VLLM_API_KEY", notes="本机 OpenAI 兼容服务；key 可留空。",
        models=(),
    ),
})


#: 分类修正（2026-11-25）：中转/聚合站与本机推理服务不属于"官方供应商"，
#: 它们不占第三方下拉，只作为"自定义模型 API"的快速模板。
from dataclasses import replace as _replace

for _vid in ("sudorelay", "openrouter", "siliconflow"):
    if _vid in VENDORS:
        VENDORS[_vid] = _replace(VENDORS[_vid], category="relay")
for _vid in ("local-gen", "ollama", "lmstudio", "vllm"):
    if _vid in VENDORS:
        VENDORS[_vid] = _replace(VENDORS[_vid], category="local")


#: 图像 / 视频 / 音频第三方厂商入口（2026-11-25）：
#: 这些厂商协议各不相同，进第三方下拉；模型级端口由设置页填写，
#: 协议预置为 custom.request，用户按厂商文档填写模型级端口
#: （path/bodyTemplate/responsePath/artifactKind；异步任务再填 asyncTask/statusPath）。
IMAGE_VIDEO_AUDIO_PRESETS = {
    # 图片模型
    "stability": ("Stability AI", "https://api.stability.ai", "STABILITY_API_KEY", ("stable-image-core",)),
    "black-forest-labs": ("Black Forest Labs（黑森林 FLUX）", "https://api.bfl.ai", "BFL_API_KEY", ("flux-1.1-pro",)),
    "ideogram": ("Ideogram", "https://api.ideogram.ai", "IDEOGRAM_API_KEY", ("ideogram-v3",)),
    "recraft": ("Recraft", "https://external.api.recraft.ai", "RECRAFT_API_KEY", ("recraft-v3",)),
    "fal": ("Fal.ai（模型聚合）", "https://fal.run", "FAL_KEY", ("fal-ai/flux-pro",)),
    "replicate": ("Replicate（模型聚合）", "https://api.replicate.com/v1", "REPLICATE_API_TOKEN", ("black-forest-labs/flux-1.1-pro",)),
    "seedream": ("ByteDance Seedream（字节 Seedream）", "https://ark.cn-beijing.volces.com/api/v3", "ARK_API_KEY", ("doubao-seedream-3-0-t2i",)),
    "wanx": ("Alibaba Wanx（阿里通义万相）", "https://dashscope.aliyuncs.com", "DASHSCOPE_API_KEY", ("wanx2.1-t2i-turbo",)),
    # 视频模型
    "runway": ("Runway", "https://api.dev.runwayml.com/v1", "RUNWAY_API_KEY", ("gen4_turbo",)),
    "kling": ("Kling AI（快手可灵）", "https://api.klingai.com", "KLING_API_KEY", ("kling-v2",)),
    "luma": ("Luma AI（Dream Machine）", "https://api.lumalabs.ai/dream-machine/v1", "LUMA_API_KEY", ("ray-2",)),
    "pika": ("Pika", "https://api.pika.art", "PIKA_API_KEY", ("pika-2.2",)),
    "hailuo": ("MiniMax Hailuo（海螺视频）", "https://api.minimax.chat/v1", "MINIMAX_API_KEY", ("MiniMax-Hailuo-02",)),
    "seedance": ("ByteDance Seedance（字节 Seedance）", "https://ark.cn-beijing.volces.com/api/v3", "ARK_API_KEY", ("doubao-seedance-1-0-pro",)),
    "vidu": ("Vidu（生数科技）", "https://api.vidu.cn", "VIDU_API_KEY", ("vidu2.0",)),
    "wan-video": ("Alibaba Wan（阿里万相视频）", "https://dashscope.aliyuncs.com", "DASHSCOPE_API_KEY", ("wan2.2-t2v-plus",)),
    # 音频模型
    "elevenlabs": ("ElevenLabs", "https://api.elevenlabs.io/v1", "ELEVENLABS_API_KEY", ("eleven_multilingual_v2",)),
    "openai-audio": ("OpenAI Audio（OpenAI 语音）", "https://api.openai.com/v1", "OPENAI_API_KEY", ("gpt-4o-mini-tts",)),
    "azure-speech": ("Azure Speech（Azure 语音）", "https://eastasia.tts.speech.microsoft.com", "AZURE_SPEECH_KEY", ("zh-CN-XiaoxiaoNeural",)),
    "fish-audio": ("Fish Audio（渔声）", "https://api.fish.audio", "FISH_API_KEY", ("fish-speech-1.5",)),
    "volcengine-tts": ("Volcengine TTS（火山引擎语音）", "https://openspeech.bytedance.com", "VOLC_TTS_TOKEN", ("zh_female_shuangkuaisisi",)),
    "cosyvoice": ("Alibaba CosyVoice（阿里语音）", "https://dashscope.aliyuncs.com", "DASHSCOPE_API_KEY", ("cosyvoice-v2",)),
    "breeze-tts": ("Local Breeze TTS（本机 Breeze）", "http://127.0.0.1:8090/v1", "BREEZE_TTS_API_KEY", ("breeze-tts",)),
}
for _vid, (_name, _base, _key, _models) in IMAGE_VIDEO_AUDIO_PRESETS.items():
    _category = ("image" if _vid in ("stability", "black-forest-labs", "ideogram", "recraft",
                                    "fal", "replicate", "seedream", "wanx")
                 else "video" if _vid in ("runway", "kling", "luma", "pika", "hailuo",
                                          "seedance", "vidu", "wan-video")
                 else "audio")
    VENDORS[_vid] = Vendor(
        id=_vid, display_name=_name, base_url=_base, protocol="custom.request",
        key_env=_key, notes="图像/视频/音频厂商协议各异：在模型条目里填写端口（path/bodyTemplate/responsePath/artifactKind；异步再填 asyncTask/statusPath）。",
        models=_models, category="official", model_type=_category,
    )


#: 中国厂商展示名统一规则（2026-11-25 用户定）：
#: **英文在前、中文备注在后**（下拉按 A-Z 排，中文名不参与排序前缀）。
_DISPLAY_NAMES = {
    "zai": "Z.AI（智谱 BigModel）",
    "dashscope": "Alibaba DashScope（阿里云百炼）",
    "deepseek": "DeepSeek（深度求索）",
    "moonshot": "Moonshot AI（月之暗面 Kimi）",
    "xiaomi": "Xiaomi MiMo（小米）",
    "minimax": "MiniMax（稀宇科技）",
    "baidu-qianfan": "Baidu Qianfan（百度千帆）",
    "siliconflow": "SiliconFlow（硅基流动）",
    "local-gen": "local-gen（本机零成本）",
}
for _vid, _display in _DISPLAY_NAMES.items():
    if _vid in VENDORS:
        VENDORS[_vid] = _replace(VENDORS[_vid], display_name=_display)


# Keep compatible endpoints and their existing secret bindings unchanged.
from little_crew.models.native_protocols import FAMILIES

for _wire, _family in FAMILIES.items():
    _vid = _wire.replace(".", "-")
    PROTOCOLS[_wire] = dict(path="", body="", response="", artifact="", task="")
    _key = _vid.upper().replace("-", "_") + "_API_KEY"
    VENDORS[_vid] = Vendor(
        id=_vid, display_name=_family.label + " · 原生", base_url=_family.base,
        protocol=_wire, key_env=_key, notes=_family.note,
        model_type=_family.tasks[0].split(".")[0],
    )

# Model IDs come from the connected account or the user's explicit selection.
for _vid, _label, _base in (
    ("hunyuan", "腾讯混元", "https://api.hunyuan.cloud.tencent.com/v1"),
    ("stepfun", "阶跃星辰", "https://api.stepfun.com/v1"),
    ("baichuan", "百川智能", "https://api.baichuan-ai.com/v1"),
    ("nvidia-nim", "NVIDIA NIM", "https://integrate.api.nvidia.com/v1"),
    ("cohere-compat", "Cohere · OpenAI 兼容", "https://api.cohere.ai/compatibility/v1"),
):
    VENDORS[_vid] = Vendor(_vid, _label, _base, "openai.chat", _vid.upper().replace("-", "_") + "_API_KEY")
