"""Build a local side-by-side player from the two saved jobs. No network access."""
import argparse
from hashlib import sha256
from html import escape
import json
from pathlib import Path
import subprocess

from little_crew.runtime.video_88api import _failure_reason


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def probe(path, binary, fingerprint):
    with path.open("rb") as src:
        digest = sha256()
        for chunk in iter(lambda: src.read(1024**2), b""):
            digest.update(chunk)
    if digest.hexdigest() != fingerprint:
        raise ValueError(f"视频指纹不符 {path.name}")
    streams = json.loads(subprocess.check_output([
        binary, "-v", "error", "-count_frames", "-show_entries",
        "stream=codec_type,codec_name,width,height,duration,avg_frame_rate,nb_read_frames",
        "-of", "json", str(path)]))["streams"]
    video = next(s for s in streams if s["codec_type"] == "video")
    return dict(video, sha256=fingerprint, audio=[s for s in streams if s["codec_type"] == "audio"])


def describe(info):
    sound = "有音轨" if info["audio"] else "无音轨"
    return (f"{info['width']} × {info['height']} · {float(info['duration']):.3f} 秒 · "
            f"{int(info['nb_read_frames'])} 帧 · {sound}")


def report(root, binary):
    pair = read(root/"verified.json")["E02-3"]
    cards, results = [], {}
    for mode in ("text", "frame"):
        case, folder = pair[mode], root/mode
        result = read(folder/"result.json")
        sent = read(folder/"submitted.json")
        prompt = case["wire"]["prompt"]
        if sent["prompt"] != sha256(prompt.encode()).hexdigest():
            raise ValueError("提交的提示与预检记录不匹配")
        if "file" not in result:
            diag = folder/"diagnosis.json"
            reason = _failure_reason(read(diag)) if diag.is_file() else ""
            reason = reason or "未取得视频，请查看原任务回执。"
            results[mode] = dict(error=reason, elapsed=result["wallSec"], promptHash=sent["prompt"])
            cards.append(f"""<article><h2>{escape(case['stage'])}</h2>
<div class="missing"><span>未取得视频</span><p>{escape(reason)}</p></div>
<p>耗时 {result['wallSec']} 秒 · 未重新提交</p>
<details><summary>提交提示词 · {len(prompt)} 字符</summary><pre>{escape(prompt)}</pre></details></article>""")
            continue
        name = Path(result["file"]).name
        raw = probe(folder/"native.mp4", binary, result["native"])
        export = probe(folder/name, binary, result["sha256"])
        results[mode] = dict(native=raw, export=export, elapsed=result["wallSec"], promptHash=sent["prompt"])
        cards.append(f"""<article><h2>{escape(case['stage'])}</h2>
<video playsinline muted preload="auto" src="{mode}/{escape(name)}"></video>
<button class="sound" type="button">播放此路声音</button>
<p>画布　{describe(export)}</p>
<p><a href="{mode}/native.mp4">原片</a>　{describe(raw)}</p>
<details><summary>提交提示词 · {len(prompt)} 字符</summary><pre>{escape(prompt)}</pre></details></article>""")
    motion = pair["frame"]["compilation"]["motion"]
    if motion != pair["text"]["compilation"]["motion"]:
        raise ValueError("运镜不一致")
    html = PAGE.replace("<!--cards-->", "".join(cards)).replace("<!--path-->", escape(motion["path"]))
    with (root/"media.json").open("x", encoding="utf8") as f:
        json.dump(results, f, indent=2, ensure_ascii=False)
    with (root/"index.html").open("x", encoding="utf8") as f:
        f.write(html)
    return results


PAGE = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>站台来信 · 同镜对照</title>
<style>
*{box-sizing:border-box}body{background:#121315;color:#fafafa;font:15px/1.55 system-ui,"Microsoft YaHei",sans-serif;margin:0 auto;padding:4vw;max-width:1660px;font-variant-numeric:tabular-nums}
main{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:24px}
h1{font-size:clamp(28px,4vw,52px);letter-spacing:-.04em;margin:8px 0}h2{font-size:18px}
small,p,summary{color:#babdc4}p{margin:7px 0}a{color:#fff}summary{cursor:pointer}
pre{white-space:pre-wrap;font:inherit;line-height:1.8}video,.missing{display:block;width:100%;aspect-ratio:16/9;background:black;border-radius:10px;margin-bottom:18px}
.missing{background:#202124;display:grid;align-content:center;padding:8%}.missing span{font-size:22px}
nav{display:flex;gap:12px;align-items:center;flex-wrap:wrap;margin:24px 0}
button{font:inherit;border:none;border-radius:20px;padding:7px 16px;cursor:pointer;color:inherit;background:#303236}
button:first-child{background:#f8f8f8;color:#151515}input{accent-color:white;flex:1;min-width:140px}
@media(max-width:760px){main{grid-template-columns:1fr}nav{position:sticky;top:0;background:#121315;z-index:1;padding:12px 0}}
</style>
<header><small>第三阶段　/　E02　镜头 03　/　Seedance 2.0 Fast</small>
<h1>站台来信 · 同镜对照</h1><p>0–3 秒保持机位，3–5 秒<!--path-->。</p></header>
<nav><button id="play">同步播放</button><input type="range" min="0" max="5" step="0.01" value="0" aria-label="定位时间">
<output>0.00 / 5 s</output><button data-t="0">开场</button><button data-t="1.4">折信</button>
<button data-t="3">升机</button><button data-t="4.95">落点</button></nav>
<main><!--cards--></main>
<p id="note">默认静音，可打开原片核对音轨。两种取材使用同一分镜和运镜，提示词按输入形式编译。</p>
<script>
const videos=[...document.querySelectorAll('video')], [a,b]=videos;
const play=document.querySelector('#play'), bar=document.querySelector('input'), out=document.querySelector('output');
const label=b?'同步播放':'播放';
if(!a){document.querySelector('nav').hidden=true;document.querySelector('nav').style.display='none'}
if(!b){play.textContent=label;document.querySelector('#note').textContent='样片不足，无法比较两条路径的画面质量。'}
const sounds=[...document.querySelectorAll('.sound')];
sounds.forEach((button,i)=>button.onclick=()=>{
  const enable=videos[i].muted;
  videos.forEach((v,j)=>{v.muted=!(i===j&&enable);sounds[j].textContent=v.muted?'播放此路声音':'静音'});
});
function stop(){videos.forEach(v=>v.pause());play.textContent=label}
function show(t){bar.value=t;out.textContent=t.toFixed(2)+' / 5 s'}
function seek(t){stop();videos.forEach(v=>v.currentTime=t);show(t)}
bar.oninput=()=>seek(+bar.value);
document.querySelectorAll('[data-t]').forEach(x=>x.onclick=()=>seek(+x.dataset.t));
play.onclick=async()=>{if(!a.paused)return stop();if(a.currentTime>=4.98)seek(0);
try{await Promise.all(videos.map(v=>v.play()));play.textContent='暂停'}catch{stop();out.textContent='请检查文件'}};
if(a){
a.ontimeupdate=()=>{if(!a.paused){show(a.currentTime);if(b && Math.abs(a.currentTime-b.currentTime)>.09)b.currentTime=a.currentTime}};
a.onended=()=>{stop();show(5)};
}
</script></html>"""


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("--ffprobe", default="ffprobe")
    args = parser.parse_args()
    for mode, item in report(args.directory, args.ffprobe).items():
        print(mode, item["error"] if "error" in item else (describe(item["native"]), describe(item["export"])))
