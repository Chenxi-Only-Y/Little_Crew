"""Wire families, not a catalogue of model IDs. Each connection owns its model list."""
from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

TEXT = ("text", "text.complete", "text.structured", "text.long_context", "text.reasoning", "vlm.judge")
IM = "image.t2i"
T, I, V = "video.t2v", "video.i2v", "video.r2v"
SPEECH = "audio.tts"
MUSIC = "audio.music"
REGIONS = ("cn-beijing", "ap-southeast-1", "cn-hongkong", "ap-northeast-1", "eu-central-1", "us-east-1")


@dataclass(frozen=True)
class Family:
    label: str
    base: str
    tasks: tuple[str, ...]
    catalog: str = ""
    refs: int = 0
    duration: tuple[int, int] = (1, 15)
    choices: tuple[int, ...] = ()
    note: str = ""


FAMILIES = {
    "bedrock.native": Family("AWS Bedrock Converse", "https://bedrock-runtime.us-east-1.amazonaws.com", TEXT,
        note="使用 Bedrock API Key 和带地域的运行时地址，模型 ID 可填推理配置 ID。"),
    "azure.native": Family("Azure OpenAI", "", (*TEXT, IM, SPEECH), "/models",
        note="填写资源的 HTTPS 地址，以 /openai/v1 结尾。模型 ID 使用部署名。"),
    "azure-speech.native": Family("Azure Speech", "https://eastasia.tts.speech.microsoft.com",
        (SPEECH,), "/cognitiveservices/voices/list", note="模型 ID 使用音色短名，可按区域获取。"),
    "volc-tts.native": Family("火山豆包语音", "https://openspeech.bytedance.com/api/v3",
        (SPEECH,), note="模型 ID 填资源 ID，配音节点填写音色 ID。"),
    "bailian-image.native": Family("百炼万相异步文生图", "https://dashscope.aliyuncs.com/api/v1",
        (IM,), "/models", note="使用异步 image-synthesis 接口。多模态生图请用百炼主连接。"),
    "imagen.native": Family("Google Imagen", "https://generativelanguage.googleapis.com/v1beta",
        (IM,), "/models", note="使用 predict 图像生成接口。"),
    "bailian.native": Family("阿里云百炼", "https://dashscope.aliyuncs.com/api/v1",
        (*TEXT, IM, T, I, V, SPEECH), "/models", 8, (2, 45)),
    "ark.native": Family("火山方舟", "https://ark.cn-beijing.volces.com/api/v3",
        (*TEXT, IM, T, I, V), "/models", 8, (4, 15)),
    "minimax.native": Family("MiniMax", "https://api.minimax.cn/v1",
        (*TEXT, IM, T, I, SPEECH, MUSIC), "", 1, (6, 10), (6, 10)),
    "zhipu.native": Family("智谱 BigModel", "https://open.bigmodel.cn/api/paas/v4",
        (*TEXT, IM, T, I), "/models", 0, (5, 10), (5, 10)),
    "kling.native": Family("可灵", "https://api.klingai.com/v1", (IM, T, I), "", 1, (5, 10), (5, 10),
        "密钥填 AccessKey:SecretKey 或有效 JWT。"),
    "vidu.native": Family("Vidu", "https://api.vidu.cn/ent/v2", (T, I), "", 0, (4, 8)),
    "siliconflow.native": Family("硅基流动", "https://api.siliconflow.cn/v1", (*TEXT, IM, T, I, SPEECH),
        "/models", 1, (5, 5), (5,)),
    "openai.native": Family("OpenAI", "https://api.openai.com/v1", (*TEXT, IM, T, I, SPEECH),
        "/models", 8, (4, 12), (4, 8, 12)),
    "openai.responses": Family("OpenAI Responses", "https://api.openai.com/v1", TEXT, "/models"),
    "google.native": Family("Google Gemini", "https://generativelanguage.googleapis.com/v1beta",
        (*TEXT, IM, T, I), "/models", 8, (4, 8), (4, 6, 8)),
    "xai.native": Family("xAI", "https://api.x.ai/v1", (*TEXT, IM, T, I), "/models", 1, (1, 15)),
    "runway.native": Family("Runway", "https://api.dev.runwayml.com/v1", (T, I), "", 0, (2, 10)),
    "luma.native": Family("Luma", "https://api.lumalabs.ai/dream-machine/v1", (T,), "", 0, (5, 9), (5, 9)),
    "bfl.native": Family("Black Forest Labs", "https://api.bfl.ai/v1", (IM,)),
    "stability.native": Family("Stability AI", "https://api.stability.ai/v2beta/stable-image", (IM,)),
    "ideogram.native": Family("Ideogram", "https://api.ideogram.ai/v1", (IM,)),
    "recraft.native": Family("Recraft", "https://external.api.recraft.ai/v1", (IM,)),
    "elevenlabs.native": Family("ElevenLabs", "https://api.elevenlabs.io/v1", (SPEECH,), "/models"),
    "fish.native": Family("Fish Audio", "https://api.fish.audio/v1", (SPEECH,)),
    "replicate.native": Family("Replicate", "https://api.replicate.com/v1", (IM, T, I), "/models", 0, (1, 15),
        note="模型 ID 采用作者/模型名，仅适用于接受标准 prompt、image、duration 参数的公开模型。"),
    "fal.native": Family("fal.ai", "https://queue.fal.run", (IM, T, I), "", 0, (1, 15),
        note="填端点 ID，仅适用于接受 prompt、image_url、duration 的任务。"),
}


def checked_base(protocol: str, url: str) -> str:
    base = url.rstrip("/")
    if protocol not in FAMILIES:
        return base
    parsed = urlsplit(base)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
            or parsed.query or parsed.fragment or parsed.port == 0 or "\\" in base):
        raise ValueError("原生通道请使用不含凭据、查询参数的 HTTPS 服务地址。")
    if protocol in ("bailian.native", "bailian-image.native"):
        host = parsed.netloc.lower()
        if not (host in {"dashscope.aliyuncs.com", "dashscope-intl.aliyuncs.com", "dashscope-us.aliyuncs.com"}
                or re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}\.(?:" + "|".join(REGIONS) + r")\.maas\.aliyuncs\.com", host)):
            raise ValueError("请核对百炼业务空间 ID 和地域。")
        if parsed.path not in ("", "/api/v1", "/compatible-mode/v1"):
            raise ValueError("百炼请填写业务空间地址，不要附加具体模型路径。")
        return "https://" + host + "/api/v1"
    return base


def check_model(protocol, mid, task):
    family = FAMILIES[protocol]
    if task not in family.tasks:
        raise ValueError(f"{family.label} 当前连接未适配任务 {task}，请选择匹配的协议。")
    if not re.fullmatch(r"[\w.-]+(?:[/:][\w.-]+)*", mid, flags=re.ASCII) or any(
            p in (".", "..") for p in re.split("[/:]", mid)):
        raise ValueError("请填写合法的服务端模型 ID。")


def native_path(protocol, task, mid):
    check_model(protocol, mid, task)
    if task in TEXT:
        if protocol == "bedrock.native":
            return f"/model/{mid}/converse"
        if protocol == "google.native":
            return f"/models/{mid}:generateContent"
        return "/responses" if protocol == "openai.responses" else "/chat/completions"
    # Media requests are built by the native channel only. No generic HTTP fallback.
    return "/native/" + task
