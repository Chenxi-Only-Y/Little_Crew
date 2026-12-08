"""Audio-domain workflow runners (voice synthesis & music generation)."""

from __future__ import annotations

from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any

from little_crew.runtime import music_bed
from little_crew.runtime.node_workflow_media import ffmpeg_run, media_path, publish_media

if TYPE_CHECKING:
    from little_crew.runtime.node_workflow_roles import RoleRun


def _dialogue(run: RoleRun) -> dict:
    plan = run.payload.get("dialogue.plan") or run.run(
        "shot.voice", "shot.voice", variant="rules", max_line=run.params.get("maxLine", 60))
    if not plan["lines"]:
        raise ValueError("剧本没有对白，请在剧本里加入「角色：对白」")
    from little_crew.models.concurrency import local_model_slot
    from little_crew.runtime.tts_breeze import synth_server
    from little_crew.runtime.voice_track import join_wavs, synth_with_pauses

    root = run.directory()

    def synth(text, path, **kwargs):
        with local_model_slot():
            return synth_server(text, path, **kwargs)

    if run.params.get("voiceModel") == "sapi":
        from little_crew.runtime.tts_sapi import synth as synth_sapi

        def synth(text, path, *, voice="", **_):
            return synth_sapi(text, path, voice=voice)
    elif run.params.get("voiceModel") == "tts-http":
        from little_crew.runtime.canvas_models import canvas_tts

        synth = canvas_tts()
    if len(plan["lines"]) > 20:
        raise ValueError("单个对白节点最多合成 20 句，请按场拆分")
    with TemporaryDirectory(dir=root) as directory:
        clips = []
        # 音频参数（2026-11-24 P0）：情绪/语气与合成种子都传给 TTS。
        # `synth_with_pauses` 已支持 instruction/seed，不额外发明通道。
        _instruction = str(run.params.get("instruction") or "")
        _seed = run.params.get("seed")
        try:
            _seed_int = int(_seed) if _seed not in (None, "") else None
        except (TypeError, ValueError):
            _seed_int = None
        for i, line in enumerate(plan["lines"]):
            clip = Path(directory) / f"{i}.wav"
            speech = {"segments": line["segments"], "tailPause": line.get("tailPause", 0)} if "segments" in line else None
            result = synth_with_pauses(line["text"], clip, synth=synth,
                                       voice=run.params.get("voice", ""),
                                       instruction=_instruction, seed=_seed_int, plan=speech)
            if not result.get("ok"):
                raise ValueError(result.get("error") or "请检查 Breeze TTS 服务")
            clips.append(clip)
        joined = Path(directory) / "dialogue.wav"
        if len(clips) == 1:
            joined = clips[0]
        else:
            result = join_wavs(clips, joined, [0.2] * len(clips))
            if not result.get("ok"):
                raise ValueError(result.get("error") or "对白拼接失败")
        return {"audio": publish_media(root, joined, ".wav"), "lineCount": len(clips)}


def _composer(run: RoleRun) -> dict:
    root = run.directory(encode=True)
    run.payload["shot.list"] = run.payload["shot.list"].shots
    with TemporaryDirectory(dir=root) as directory:
        run.payload.update({"outDir": directory, "mood": run.node.get("sourceText") or run.params.get("text", "")})
        mode = run.params.get("musicModel", "")
        if mode == "cloud":
            from little_crew.runtime.canvas_models import canvas_music

            music = canvas_music
        else:
            music = partial(music_bed.resolve, mode=mode)
        track = run.run("shot.music", "shot.music", variant="rules", resolve_music=music, ffmpeg=run.ffmpeg)
        if not track.get("ok"):
            raise ValueError(track.get("error") or "生成音乐音轨失败")
        audio = Path(directory) / "music.wav"
        _seconds = run.params.get("seconds")
        try:
            _seconds = float(_seconds) if _seconds not in (None, "") else 180.0
        except (TypeError, ValueError):
            _seconds = 180.0
        ffmpeg_run(run.ffmpeg, ["-i", track["path"], "-t", str(_seconds), "-ar", "48000", "-ac", "1", str(audio)])
        return {"audio": publish_media(root, audio, ".wav"), "source": track["source"], "seconds": track["seconds"]}


def _audio(run: RoleRun) -> Any:
    """音频师：一个职业两个产物，按节点选的产物分派（2026-11-23 合并）。"""
    if reference := run.node.get("referenceAudio"):
        import wave

        url = "/v1/workflow-media/" + reference
        with wave.open(str(media_path(run.directory(), url)), "rb") as audio:
            seconds = audio.getnframes() / audio.getframerate()
        run.providers.append("audio_engineer/import")
        return {"audio": url, "seconds": seconds, "source": "uploaded"}
    if run.output == "shot.music":
        return _composer(run)
    return _dialogue(run)
