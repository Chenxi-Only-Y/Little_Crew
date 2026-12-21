"""One optional paid text call per case. Default to replay, never submit video."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from little_crew import net
from little_crew.agent.llm import LlmClient, LLMError
from little_crew.agent.roles.storyboard_artist import StoryboardArtistLlm

CASES = {
    "romance": ("末班车", "外景·街边长椅·夜", ["林澈", "许禾"], 3, 12,
                "林澈和许禾并排坐在路灯下。许禾困得额角靠在林澈右肩。车灯掠过，林澈压低声音说：“车到了。”"
                "许禾轻轻应了一声“嗯……”，睁眼抬起头。林澈摊开右手，她把左手放进他掌心，两人牵着手站起。",
                [("林澈", "车到了。"), ("许禾", "嗯……")]),
    "action": ("雨后", "外景·石廊·日", ["唐宁", "陈川"], 2, 10,
               "两名成年武术演员在雨后的长廊近身对练。唐宁在画左，陈川在画右。陈川踏进半步扫腿，"
               "唐宁抬膝格挡，两人小腿短暂相碰。陈川收腿落地时重心偏向后脚，唐宁趁势向前抢回半步。"
               "陈川神情一紧，停住。两人始终没有换边。无对白，无特效。", []),
    "suspense": ("楼上", "内景·旧公寓走廊·夜", ["沈青"], 3, 12,
                 "沈青右手握着一把铜钥匙，在门外停住。屋里传来两下敲击声。她屏住呼吸，"
                 "手指收紧，目光移向门底。最后才看到门缝下的一道光被一双鞋的影子挡住。"
                 "门始终关着，看不到屋里的人。无对白。", []),
}


def scene_input(case):
    title, heading, cast, count, seconds, text, dialogue = CASES[case]
    scene = dict(scene_id="S01", sceneMode=case, heading=heading, characters=cast, text=text,
                 dialogue=[dict(character=c, line=line) for c, line in dialogue])
    return dict(episodeId="E01", title=title, scenes=[scene]), dict(
        strict_schema=True, fixed_counts={"S01": count}, max_shots=count,
        visual={"projectStyle": f"写实，连续时间，{count} 镜共 {seconds} 秒。"})


def save(path, obj):
    with path.open("x", encoding="utf8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)


class SingleRequest(LlmClient):
    def __init__(self, root):
        super().__init__("deepseek-flash", max_retries=0, timeout_s=300)
        self.root = root

    def chat_json(self, *args, **kwargs):
        kwargs["retry"] = False
        try:
            data = super().chat_json(*args, **kwargs)
        except LLMError as exc:
            # Preserve the actual stop reason and bypass the artist's retry/split paths.
            raise LLMError("single-" + exc.kind, "单次调用已结束", retryable=False) from exc
        save(self.root / "raw.json", data)
        return data

    def _post_with_retry(self, url, body, timeout_s):
        if (url != "https://api.deepseek.com/chat/completions" or self.max_retries != 0
                or body.get("max_tokens") != 32768 or body.get("thinking") != {"type": "enabled"}
                or body.get("model") != "deepseek-flash"):
            raise LLMError("limit", "模型或重试配置不符")
        try:
            save(self.root / "request.json", {k: body[k] for k in
                 ("model", "messages", "thinking", "reasoning_effort", "max_tokens") if k in body})
        except FileExistsError:
            raise LLMError("limit", "本题已提交，禁止重试") from None
        return super()._post_with_retry(url, body, timeout_s)


def check_request(script, options):
    """Capture the finalized provider body before transport. No simulated model answer."""
    client = LlmClient("deepseek-flash", api_key="offline", max_retries=0)
    artist = StoryboardArtistLlm(client=client, **options)
    with patch.object(client, "_post_with_retry", side_effect=LLMError("offline", "仅核对请求")) as post, \
            patch.object(client, "_stream_chat", side_effect=AssertionError("offline")):
        artist(envelope=SimpleNamespace(payload={"script.final": script}), runtime=None)
    post.assert_called_once()
    body = post.call_args.args[1]
    return {k:body[k] for k in ("model", "max_tokens", "thinking", "reasoning_effort") if k in body}


def run(case, base, live):
    folder = base / case
    script, options = scene_input(case)
    if live:
        folder.mkdir(parents=True, exist_ok=False)
        client = SingleRequest(folder)
        if not client.configured or client.spec.backends[0].insecure_tls or os.environ.get(net.ENV_NO_VERIFY):
            raise RuntimeError("请检查模型配置或 TLS")
        client.require_license()
        save(folder / "input.json", dict(script=script, options=options))
    else:
        recorded = json.loads((folder / "input.json").read_text(encoding="utf8"))
        script, options = recorded["script"], recorded["options"]
        if not (folder / "raw.json").exists():
            print(case, "无可回放的模型正文，仅核对当前请求参数", check_request(script, options))
            return None
        client = SimpleNamespace(call_log=[])
    artist = StoryboardArtistLlm(client=client, **options)
    if not live:
        artist._generate_storyboard = Mock(return_value=json.loads((folder / "raw.json").read_text(encoding="utf8")))
    result = artist(envelope=SimpleNamespace(payload={"script.final": script}), runtime=None)
    report = dict(ok=result.ok, rejections=artist.rejections, error=result.error_code,
                  usage=[{k:v for k,v in e.items() if k in ("servedModel","usage","elapsedMs","retries")}
                         for e in client.call_log])
    if result.ok:
        listing = result.output["shot.list"].as_dict()
        report.update(count=len(listing["shots"]), seconds=listing["totalSeconds"])
        if live:
            save(folder / "storyboard.json", listing)
    if live:
        save(folder / "result.json", report)
    print(case, json.dumps(report, ensure_ascii=False)[:550], flush=True)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--live", action="store_true", help="Paid, 3 text requests maximum. Use a new folder.")
    args = parser.parse_args()
    if args.live:
        args.folder.mkdir(parents=True, exist_ok=False)
    for name in CASES:
        run(name, args.folder, args.live)
