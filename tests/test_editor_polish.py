"""Local integration tests for editable cut decisions. No network or paid services."""
from copy import deepcopy
from math import sqrt
from array import array
import shutil
import wave

import pytest

from little_crew.runtime import editor_backend, editor_polish, editor_takes, film_editor_audio
from little_crew.runtime.node_workflow_media import ffmpeg_run, media_path, probe_media


@pytest.fixture
def studio(tmp_path, monkeypatch):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("FFmpeg unavailable")
    monkeypatch.setattr(editor_backend, "require_enabled", lambda: None)
    monkeypatch.delenv("LITTLE_CREW_ASR_DIR", raising=False)
    root = tmp_path / "media"
    root.mkdir()
    def generate(n, *, sound=True, color="teal"):
        name = n*32 + ".mp4"
        audio = ["-f", "lavfi", "-i", "sine=f=400:d=3", "-c:a", "aac"] if sound else []
        ffmpeg_run(ffmpeg, ["-f","lavfi","-i",f"color=c={color}:s=160x96:r=24:d=3", *audio,
                            "-c:v","libx264","-pix_fmt","yuv420p",str(root/name)])
        return dict(id=n, source="/v1/workflow-media/"+name, label="镜头"+n, start=.5, end=2.5, volume=1, fade=False)
    def wav(n):
        name = n*32 + ".wav"
        ffmpeg_run(ffmpeg, ["-f","lavfi","-i","sine=f=300:d=4","-ar","48000","-ac","2",str(root/name)])
        return "/v1/workflow-media/"+name
    def run(clips, audio=None, existing=None, sources=None, **opts):
        body = dict(timeline=dict(ratio="16:9", clips=clips, audio=audio or [], captions=existing or []),
                    sources=sources or [], options=opts)
        original = deepcopy(body)
        result = editor_polish.polish(body, root, tmp_path / "cache")
        assert body == original
        seconds, picture, track = probe_media(ffmpeg, media_path(root, result["video"]),formats="mov,mp4,m4a,3gp,3g2,mj2")
        assert picture and track and abs(result["seconds"] - seconds) < .1
        return result
    return root, generate, wav, run


@pytest.mark.requires_ffmpeg
@pytest.mark.parametrize("kind,at", [("J",1.72),("L",2)])
def test_real_sound_bridge_preserves_picture_clock(studio, kind, at):
    root, generate, _, run = studio
    result = run([generate("a"),generate("b")], split=kind)
    assert result["seconds"] == 4
    bridge, = result["timeline"]["audio"]
    assert bridge["at"] == at and bridge["end"] == .28 and bridge["label"].startswith(kind+"-cut")
    with wave.open(str(media_path(root,bridge["source"]))) as track:
        assert abs(track.getnframes()/track.getframerate()-.28)<.01


@pytest.mark.requires_ffmpeg
def test_action_cut_and_dialogue_are_protected(studio):
    _, generate, _, run = studio
    a,b = generate("a"),generate("b")
    a["cutOnAction"] = True
    result = run([a,b], speed=1.15, split="J", transition="fade", pace="brisk")
    assert result["timeline"]["clips"] == [a,b] and not result["timeline"]["audio"]
    assert all("锁定原速" in n for n in result["notes"][:2])


@pytest.mark.requires_ffmpeg
def test_silent_speed_and_hold(studio):
    _, generate, _, run = studio
    row = generate("a",sound=False)
    result = run([row], speed=.85, transition="auto", story="auto")
    clip, = result["timeline"]["clips"]
    assert clip["source"] != row["source"] and clip["fade"] and 2.3 < result["seconds"] < 2.4
    assert "收束" in result["notes"][0]


@pytest.mark.requires_ffmpeg
def test_voice_fill_only_missing_with_subtitles_and_music(studio):
    root, generate, wav, run = studio
    a,b = generate("a"), generate("b",sound=False)
    voice,music = wav("c"),wav("d")
    track = dict(source=music, track="music", label="曲", at=0, start=0, end=4, id="song", volume=.4)
    sources = [dict(source=voice,track="voice",lineRanges=[])]
    for i,clip in enumerate((a,b)):
        line = dict(speaker="林",line=["等一下。","车到了。"][i])
        sources[0]["lineRanges"].append(dict(start=i,end=i+.6,**line))
        sources.append(dict(source=clip["source"],soundPlan=dict(mode="native",
                            lines=[dict(startSec=1,endSec=1.9,**line)])))
    result = run([a,b], audio=[track], sources=sources, voice="fill", captions="lines", split="L", mix="strong")
    edit = result["timeline"]
    assert [c["start"] for c in edit["captions"]] == [.5,2.5]
    assert [c["text"] for c in edit["captions"]] == ["等一下。","车到了。"]
    bgm,fill = edit["audio"]
    assert fill["source"] == voice and fill["at"] == 2.5 and fill["start"] == 1
    assert bgm["source"] != music and edit["clips"][0]["volume"] == 1
    with wave.open(str(media_path(root, bgm["source"]))) as file:
        def rms(at):
            file.setpos(round(at*file.getframerate()))
            data = array("h",file.readframes(4800))
            return sqrt(sum(x*x for x in data)/len(data))
        assert .16 < rms(.8)/rms(.1) < .20
    sources[0]["lineRanges"][1]["line"]="错误原句"
    with pytest.raises(ValueError,match="台词"):
        run([a,b],sources=sources,voice="fill")


@pytest.mark.requires_ffmpeg
def test_local_transcript_tracks_second_clip_and_respects_manual_captions(studio,monkeypatch):
    _,generate,_,run=studio
    monkeypatch.setattr(film_editor_audio,"transcribe",lambda ffmpeg, entries:
                        {c["id"]:[(0,.55,"短句")] for c,_ in entries})
    manual=dict(id="private",text="保留这句",start=0,end=.7)
    result=run([generate("a"),generate("b")],existing=[manual],captions="recognize")
    assert [c["text"] for c in result["timeline"]["captions"]]==["保留这句","短句"]
    assert result["timeline"]["captions"][1]["start"]==2


@pytest.mark.requires_ffmpeg
def test_compare_only_eligible_versions(studio, monkeypatch):
    root,generate,_,run=studio
    row=generate("a",sound=False,color="black")
    other=generate("b",sound=False)
    group=editor_takes._group
    def versions(clip,path,matches,cache,media):
        g=group(clip,path,matches,cache,media)
        g["takes"].append(dict(path=media_path(root,other["source"]),url=other["source"],
                               version="approved",blocked=False,sha="other"))
        return g
    monkeypatch.setattr(editor_takes,"_group",versions)
    result=run([row],takes="best")
    assert result["timeline"]["clips"][0]["source"]==other["source"]
    assert result["comparison"][0]["versions"][0]["excluded"]


@pytest.mark.requires_ffmpeg
def test_transcript_rejects_ambient_hallucination_and_wrong_words(studio, monkeypatch):
    _, generate, _, run = studio
    a, b = generate("a"), generate("b")
    sources = [dict(source=a["source"], soundPlan=dict(mode="native", lines=[])),
               dict(source=b["source"], soundPlan=dict(mode="native", lines=[
                   dict(startSec=.5,endSec=1.2,speaker="许",line="嗯……")]))]
    def transcript(ffmpeg, entries):
        assert [r["id"] for r,_ in entries] == ["b"]
        return {"b":[(0.,1.,"嗯"), (1.1,1.5,"You")]}
    monkeypatch.setattr(film_editor_audio,"transcribe",transcript)
    result=run([a,b],sources=sources,captions="recognize")
    item, = result["timeline"]["captions"]
    assert item["text"] == "嗯" and item["start"] == 2 and item["end"] == 2.7
