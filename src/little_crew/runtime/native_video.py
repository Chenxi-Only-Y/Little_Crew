"""Asynchronous cloud video adapters. Only render_video can create jobs."""
from __future__ import annotations

from hashlib import sha256
import json
from math import ceil
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from threading import Lock
from time import monotonic
from urllib.parse import urlsplit

from little_crew.models.native_protocols import FAMILIES, T, I, V
from little_crew.runtime import native_http as http
from little_crew.runtime.model_gateway import checkpoint, phase
from little_crew.runtime.node_workflow_media import ffmpeg_run, publish_media
from little_crew.runtime.video_operator import fit_video_frame

_LOCKS = tuple(Lock() for _ in range(32))


def protocols():
    return {name + "/v1" for name, f in FAMILIES.items() if T in f.tasks}


def _fingerprint(path):
    h = sha256()
    with path.open("rb") as stream:
        while block := stream.read(256 * 1024):
            checkpoint()
            h.update(block)
    return h.hexdigest()


class FailedJob(ValueError):
    """Provider confirmed the job terminated without media."""


def _status(row):
    state = str(row.get("status") or row.get("state") or row.get("task_status") or "").lower()
    if state in ("failed", "error", "canceled", "cancelled", "expired", "fail", "aborted", "rejected"):
        raise FailedJob("原视频任务失败或已过期，请到供应商控制台核对")
    return state


class Video:
    def __init__(self, wire, remote, *, minimum=None, maximum=None):
        self.wire = wire
        self.family = FAMILIES[wire]
        self.model = remote
        self.PROTOCOL = wire + "/v1"
        self.CHANNEL = wire.split(".")[0]
        low, high = self.family.duration
        self.low = max(low, minimum or low)
        self.high = min(high, maximum or high)
        self.modes = tuple(x for x in self.family.tasks if x in (T, I, V))
        if self.low > self.high or not self.modes:
            raise ValueError("请检查模型的视频类型和时长范围")

    @staticmethod
    def origin_for(endpoint):
        return endpoint

    def submission_duration(self, seconds):
        seconds = ceil(max(seconds, self.low))
        if self.family.choices:
            seconds = next((n for n in self.family.choices if n >= seconds), self.high + 1)
        if seconds > self.high:
            raise ValueError(f"所选视频模型无法提交该时长，单段上限 {self.high:g} 秒")
        return seconds

    def validate_inputs(self, title, modes, *, has_images, has_video):
        required = ([V] if has_video else []) + ([I] if has_images else [])
        if any(mode not in modes for mode in required or [T]):
            raise ValueError(f"{title} 未启用该视频取材方式，请在设置中确认模型能力")

    def uses_first_frame(self, model, count, has_video, reference_images):
        return count == 1 and not has_video and (not reference_images or V not in self.modes)

    def request_body(self, model, prompt, seconds, size, *, image_count, generate_audio=None):
        w, h = size
        if image_count > 1 and V not in self.modes:
            raise ValueError("该视频接口仅支持一张首帧，请移除多余参考图")
        tier = "4k" if min(size) >= 2160 else "1080p" if min(size) >= 1080 else "720p" if min(size) >= 720 else "480p"
        available = {"openai": {"720p", "1080p"}, "runway": {"720p"},
                     "zhipu": {"480p", "720p", "1080p"}, "xai": {"480p", "720p"},
                     "minimax": {"720p", "1080p"}, "google": {"720p", "1080p", "4k"},
                     "kling": {"720p", "1080p"}}
        if self.CHANNEL in available and tier not in available[self.CHANNEL]:
            raise ValueError(f"{self.family.label} 当前视频接口请选 {' / '.join(sorted(available[self.CHANNEL]))}")
        return dict(model=self.model, duration=self.submission_duration(seconds),
                    ratio="16:9" if w > h else "9:16" if h > w else "1:1", resolution=tier,
                    **({"generate_audio": generate_audio} if generate_audio is not None else {}))

    def upload_spec(self, path):
        video = path.suffix.lower() in (".mp4", ".mov")
        limit = (200 if video else 30) if self.CHANNEL == "bailian" else 16
        if not 0 < path.stat().st_size <= limit * 1024**2:
            raise ValueError(f"{self.family.label} 当前上传通道单个素材上限为 {limit} MB，请选段或压缩后再提交")

    def submit(self, base, key, prompt, opts, images, video, first, before_send=None):
        wire, kind, model = self.wire, self.CHANNEL, self.model
        h = http.auth(wire, key)
        duration, ratio, resolution = opts["duration"], opts["ratio"], opts["resolution"]
        audio = opts.get("generate_audio")
        common = dict(model=model, prompt=prompt, duration=duration)
        def send(path, payload, extra=None):
            if before_send:
                before_send()
            return http.call(base + path, {**h, **(extra or {})}, payload)
        if kind == "bailian":
            media = []
            for path in images:
                url = http.data_uri(path) if path.stat().st_size <= 5 * 1024**2 else http.oss(base, h, model, path)
                media.append(dict(type="first_frame" if first else "reference_image", url=url))
            if video:
                media.append(dict(type="reference_video", url=http.oss(base, h, model, video)))
            extra = {"X-DashScope-Async": "enable"}
            if any(m["url"].startswith("oss://") for m in media):
                extra["X-DashScope-OssResourceResolve"] = "enable"
            params = dict(reference_task_type="reference" if media and not first else "auto",
                          resolution=resolution.upper(), ratio="adaptive" if first else ratio, duration=duration)
            if audio is not None:
                params["audio"] = audio
            body = dict(model=model, input={"prompt": prompt, **({"media": media} if media else {})}, parameters=params)
            return send("/services/aigc/video-generation/video-synthesis", body, extra)["output"]["task_id"]
        if kind == "ark":
            content = [dict(type="text", text=prompt)]
            for path in images:
                content.append(dict(type="image_url", image_url={"url": http.data_uri(path)},
                                    role="first_frame" if first else "reference_image"))
            if video:
                content.append(dict(type="video_url", video_url={"url": http.data_uri(video)}, role="reference_video"))
            body = dict(model=model, content=content, resolution=resolution, duration=duration, ratio=ratio)
            if audio is not None:
                body["generate_audio"] = audio
            return send("/contents/generations/tasks", body)["id"]
        if kind == "openai":
            size = {"720p": ("1280x720", "720x1280"), "1080p": ("1920x1080", "1080x1920")}[resolution]
            data, headers = http.multipart(dict(model=model, prompt=prompt, seconds=str(duration),
                                                size=size[ratio == "9:16"]), [("input_reference", p) for p in images])
            return send("/videos", data, headers)["id"]
        image = http.data_uri(images[0]) if images else ""
        if kind == "minimax":
            return send("/video_generation", dict(**common, resolution=resolution.upper(),
                        **({"first_frame_image": image} if image else {})))["task_id"]
        if kind == "zhipu":
            size = {"480p": "854x480", "720p": "1280x720", "1080p": "1920x1080"}[resolution]
            return send("/videos/generations", dict(**common, size=size, **({"image_url": image} if image else {}),
                        **({"with_audio": audio} if audio is not None else {})))["id"]
        if kind == "kling":
            body = dict(model_name=model, prompt=prompt, duration=str(duration), mode="pro" if resolution=="1080p" else "std")
            if image:
                body["image"] = image.split(",", 1)[1]
            else:
                body["aspect_ratio"] = ratio
            if audio is not None:
                body["sound"] = "on" if audio else "off"
            return send("/videos/" + ("image2video" if image else "text2video"), body)["data"]["task_id"]
        if kind == "vidu":
            body = dict(**common, resolution=resolution)
            if image:
                body["images"] = [image]
            else:
                body["aspect_ratio"] = ratio
            return send("/img2video" if image else "/text2video", body)["task_id"]
        if kind == "runway":
            body = dict(model=model, promptText=prompt, duration=duration, ratio="1280:720" if ratio=="16:9" else "720:1280")
            if image:
                body["promptImage"] = image
            return send("/image_to_video" if image else "/text_to_video", body)["id"]
        if kind == "xai":
            return send("/videos/generations", dict(**common, aspect_ratio=ratio, resolution=resolution,
                        **({"image": {"url": image}} if image else {})))["request_id"]
        if kind == "google":
            instance = dict(prompt=prompt)
            if image:
                instance["image"] = {"bytesBase64Encoded": image.split(",")[1], "mimeType": image.split(";")[0][5:]}
            body = dict(instances=[instance], parameters=dict(aspectRatio=ratio, durationSeconds=duration, resolution=resolution))
            name = send(f"/models/{model}:predictLongRunning", body)["name"]
            if not name.startswith(f"models/{model}/operations/"):
                raise ValueError("无法核对 Google 视频任务")
            return name.split("/")[-1]
        if kind == "luma":
            return send("/generations", dict(model=model, prompt=prompt, aspect_ratio=ratio,
                        duration=f"{duration}s", resolution=resolution))["id"]
        if kind == "siliconflow":
            return send("/video/submit", dict(model=model, prompt=prompt, **({"image": image} if image else {})))["requestId"]
        if kind in ("replicate", "fal"):
            data = {"prompt": prompt, "duration": duration}
            if image:
                data["image" if kind=="replicate" else "image_url"] = image
            if kind=="replicate":
                return send(f"/models/{model}/predictions", {"input": data})["id"]
            return send("/" + model, data)["request_id"]
        raise ValueError("该协议未实现视频提交")

    def poll(self, base, key, task, has_images):
        h = http.auth(self.wire, key)
        kind = self.CHANNEL
        def read(path, payload=None):
            return http.call(base + path, h, payload)
        if kind == "bailian":
            row = read("/tasks/" + task)["output"]
            if _status(row) == "succeeded":
                return row.get("video_url") or row["results"][0]["url"]
        elif kind == "ark":
            row = read("/contents/generations/tasks/" + task)
            if _status(row) == "succeeded":
                return row["content"]["video_url"]
        elif kind == "minimax":
            row = read("/query/video_generation?task_id=" + task)
            if _status(row) == "success":
                fid = http.token(row["file_id"])
                return read("/files/retrieve?file_id=" + fid)["file"]["download_url"]
        elif kind == "zhipu":
            row = read("/async-result/" + task)
            if _status(row) == "success":
                return row["video_result"][0]["url"]
        elif kind == "kling":
            row = read("/videos/" + ("image2video/" if has_images else "text2video/") + task)["data"]
            if _status(row) == "succeed":
                return row["task_result"]["videos"][0]["url"]
        elif kind == "vidu":
            row = read("/tasks/" + task + "/creations")
            if _status(row) == "success":
                return row["creations"][0]["url"]
        elif kind == "runway":
            row = read("/tasks/" + task)
            if _status(row) == "succeeded":
                return row["output"][0]
        elif kind == "openai":
            if _status(read("/videos/" + task)) == "completed":
                return base + "/videos/" + task + "/content"
        elif kind == "google":
            row = read(f"/models/{self.model}/operations/" + task)
            if row.get("done"):
                return row["response"]["generateVideoResponse"]["generatedSamples"][0]["video"]["uri"]
        elif kind == "xai":
            row = read("/videos/" + task)
            if _status(row) in ("done", "completed"):
                return row["video"]["url"]
        elif kind == "luma":
            row = read("/generations/" + task)
            if _status(row) == "completed":
                return row["assets"]["video"]
        elif kind == "siliconflow":
            row = read("/video/status", {"requestId": task})
            if _status(row) == "succeed":
                return row["results"]["videos"][0]["url"]
        elif kind == "replicate":
            row = read("/predictions/" + task)
            if _status(row) == "succeeded":
                return row["output"]
        elif kind == "fal":
            path = "/" + "/".join(self.model.split("/")[:2]) + "/requests/" + task
            if _status(read(path+"/status")) == "completed":
                return read(path)["video"]["url"]
        return None

    def render_video(self, root, ffmpeg, *, origin, key, prompt, seconds, size, fps, images, video,
                     silent, node_id, native_audio, reference_images, board, request_seconds=None, **_):
        opts = self.request_body(self.model, prompt, request_seconds or seconds, size, image_count=len(images),
                                 generate_audio=False if silent else True if native_audio else None)
        if video and V not in self.modes:
            raise ValueError("所选通道不支持参考视频")
        first = self.uses_first_frame(self.model, len(images), bool(video), reference_images)
        paths = [*images, *([video] if video else [])]
        for p in paths:
            self.upload_spec(p)
        fingerprint = [self.PROTOCOL, origin, key, self.model, node_id, board, prompt, opts, first,
                       [_fingerprint(p) for p in paths]]
        digest = sha256(json.dumps(fingerprint, sort_keys=True).encode()).hexdigest()
        pending = root / "_native_jobs" / (digest + ".txt")
        pending.parent.mkdir(parents=True, exist_ok=True)
        with _LOCKS[int(digest[:2], 16) % len(_LOCKS)]:
            checkpoint()
            if pending.exists():
                task = pending.read_text("ascii")
                if task == "!unknown":
                    phase("unverified", pending=digest)
                    raise ValueError("上次提交是否受理未知，请先核对供应商任务记录，不会重复提交")
            else:
                def before_send():
                    checkpoint()
                    phase("unverified", pending=digest)
                    with pending.open("x", encoding="ascii") as stream:
                        stream.write("!unknown")

                try:
                    task = http.token(self.submit(origin, key, prompt, opts, images, video, first, before_send))
                except http.Rejected:
                    pending.unlink(missing_ok=True)
                    phase("rejected")
                    raise
                except (KeyError, IndexError, TypeError) as exc:
                    raise ValueError("提交未返回有效任务号，请核对供应商记录，未重发") from exc
                phase("polling", task_id=task, pending=digest)
                stage = pending.with_suffix(".tmp")
                stage.write_text(task, encoding="ascii")
                stage.replace(pending)
        return self.retrieve_video(root, ffmpeg, origin=origin, key=key, task_id=task, seconds=seconds,
                                   size=size, fps=fps, silent=silent, pending_digest=digest, has_images=bool(images))

    def retrieve_video(self, root, ffmpeg, *, origin, key, task_id, seconds, size, fps, silent, pending_digest, has_images):
        task = http.token(task_id)
        if not re.fullmatch("[a-f0-9]{64}", pending_digest):
            raise ValueError("缺少原生任务回执")
        pending = root / "_native_jobs" / (pending_digest + ".txt")
        def forget():
            with _LOCKS[int(pending_digest[:2], 16) % len(_LOCKS)]:
                if pending.exists() and pending.read_text("ascii") == task:
                    pending.unlink()
        phase("polling", task_id=task, pending=pending_digest)
        deadline = monotonic()+1800
        while True:
            checkpoint()
            try:
                url = self.poll(origin, key, task, has_images)
            except FailedJob:
                forget()
                phase("rejected")
                raise
            except (KeyError, IndexError, TypeError) as exc:
                raise ValueError("查询结果缺少有效视频地址，保留原任务以便取回") from exc
            if url:
                break
            if monotonic() >= deadline:
                raise ValueError("视频仍在处理，请稍后从任务中心取回")
            http.wait()
        phase("downloading")
        if not isinstance(url, str):
            raise ValueError("视频地址格式无效")
        headers = {}
        if self.CHANNEL == "openai" or (self.CHANNEL == "google" and urlsplit(url).netloc == urlsplit(origin).netloc):
            headers = http.auth(self.wire, key)
        with TemporaryDirectory(dir=root) as directory:
            source, out = Path(directory)/"native.mp4", Path(directory)/"output.mp4"
            http.transfer(url, headers, destination=source, limit=512*1024**2, timeout=300)
            checkpoint()
            phase("processing")
            ffmpeg_run(ffmpeg, ["-xerror", "-abort_on", "empty_output_stream", "-protocol_whitelist", "file",
                "-f", "mov", "-i", str(source), "-map", "0:V:0", "-vf", f"{fit_video_frame(size)},fps={fps}",
                *(["-an"] if silent else ["-map", "0:a:0?", "-af", "apad"]), "-t", str(seconds),
                "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-movflags", "+faststart", str(out)])
            checkpoint()
            result = publish_media(root, out, ".mp4")
            phase("ready", media=result)
            forget()
            return result
