"""Local rehearsal of cut, performance and audio. No model calls."""
import shutil
import subprocess
from array import array

import pytest

from little_crew.agent.shot_direction import normalize_direction, video_prompt
from little_crew.agent.shot_motion import motion_cue
from little_crew.runtime.shot_handoff import resolve_opening, boundary_notes
from little_crew.runtime.shot_sound import edit_clock, plan_sound, voice_placement, voice_ranges
from little_crew.runtime.node_workflow_media import assemble_clips, media_path
from little_crew.runtime.generation_intent import ShotIntent
from little_crew.runtime.prompt_compiler import paired_video


def pair():
    first = dict(shotId="01", sceneId="station", shotSize="medium", cameraMovement="static",
                 durationSec=2, characters=["甲","乙"], cutOnAction=True, direction={
                     "endExpression":["乙","眼睑略垂"],"cutMotion":["甲","右手向上抬到一半"]})
    second = {**first, "shotId":"02", "cutOnAction":False, "direction":{"continuesPrevious":True}}
    return first, second


def test_one_hop_performance():
    first, second = pair()
    shot = resolve_opening({}, second, first)
    prompt = video_prompt("",shot,seconds=2)
    assert "乙眼睑略垂" in prompt and "甲右手向上抬到一半" in prompt
    assert "startExpression" not in second["direction"]
    assert "handoff" not in resolve_opening({}, {**second,"shotId":"03"},shot)
    for change in (dict(sceneId="other"), dict(characters=["丙"]), dict(direction={"continuesPrevious":False})):
        assert "handoff" not in resolve_opening({}, {**second, **change}, first)
    second["direction"].update(startExpression=["乙","含笑"], startState="甲已放下手")
    assert "handoff" not in resolve_opening({}, second, first)
    assert "handoff" not in resolve_opening({"freeCreation":True}, second, first)


def test_actor_mark_and_contact_conflict():
    first, second = pair()
    assert not normalize_direction({"endExpression":["丙","笑"],"cutMotion":["甲","a"*49]},2,["甲"])
    first["direction"]["endContact"]=["甲","乙","牵住","右手"]
    second["direction"]["startContact"]=["甲","乙","牵住","左手"]
    assert any("接触部位" in s for s in boundary_notes(first,second))


def test_motion_follows_beat_unless_locked():
    beats = [dict(startSec=i,endSec=i+1,action="看向门外") for i in range(3)]
    direction = normalize_direction(dict(moveOnBeat=2,beats=beats),3,[])
    shot = dict(direction=direction,cameraMovement="push_in")
    cue = motion_cue(shot,beats,3)
    assert (cue["startSec"],cue["endSec"]) == (1,2)
    assert motion_cue(shot,beats,3,referenced=True)["endSec"] == 3
    assert motion_cue({**shot,"manualMotion":True},beats,3)["endSec"] == 3
    assert "moveOnBeat" not in normalize_direction(dict(moveOnBeat=2,beats=beats + [{}]),3,[])


def test_project_style_is_not_a_manual_camera_override():
    from little_crew.runtime.workflow_engines.video import prepare_shot
    shot,_ = pair()
    node = dict(output="shot.video",projectStyle="暖色",params=dict(prompt="暖色"))
    assert not prepare_shot(node,shot,None)[0]["manualMotion"]
    node["params"]["prompt"] = "锁定机位"
    assert prepare_shot(node,shot,None)[0]["manualMotion"]


def test_cut_changes_shot_receipt():
    from little_crew.runtime.engine_node_cache import shot_signature
    first,_ = pair()
    assert shot_signature(first) != shot_signature(dict(first,cutOnAction=False))
    assert shot_signature(first) != shot_signature(dict(first,transition="fade"))


def test_lead_applies_to_ambience_only():
    first, second = pair()
    first["cutOnAction"] = False
    b = dict(startSec=0,endSec=1,sound="远处风声")
    second["direction"].update(soundLeadSec=.2,beats=[b])
    assert plan_sound(second,[b],native=True)["leadSec"] == .2
    assert not plan_sound(second,[b],native=True,silent=True)["leadSec"]
    assert not plan_sound(second,[dict(b,speaker="甲",line="你好")],native=True)["leadSec"]
    prompt,_ = paired_video(ShotIntent(first,2,()), ShotIntent(second,2,()), ("街头","树梢"),
                             "doubao-seedance-2.0",duration=4,audio=True)
    assert "从 1.8 秒渐入" in prompt


def test_voice_cannot_slide_or_be_truncated():
    line = dict(line="来了",speaker="乙",startSec=1.3,endSec=2)
    clip = dict(seconds=2,soundPlan=dict(lines=[line]))
    kinds = ["dissolve"]
    timeline, cues = edit_clock([clip,clip],kinds,.4)
    assert kinds == ["cut"] and cues[1]["startSec"] == 3.3
    for bad in (dict(speaker="甲"),dict(line="别走"),dict(end=1)):
        row = dict(line="来了",speaker="乙",start=0,end=.4)
        with pytest.raises(ValueError):
            voice_placement(dict(lineRanges=[dict(row,**bad)]), [line])


def _run(ff, *args):
    return subprocess.run([ff,"-nostdin","-loglevel","error",*args],check=True,capture_output=True).stdout


def _level(ff, path, at):
    pcm = _run(ff,"-ss",str(at),"-i",str(path),"-t","0.08","-ar","16000","-ac","1","-f","s16le","-")
    return max(map(abs,array("h",pcm)))


@pytest.mark.requires_ffmpeg
def test_real_mix_native_silent_ambient_and_voice(tmp_path):
    ff = shutil.which("ffmpeg")
    if not ff:
        pytest.skip("FFmpeg")
    clips = []
    for i in range(3):
        path = tmp_path / (str(i)*32 + ".mp4")
        tone = ["-f","lavfi","-i","sine=frequency=500:duration=1"] if i else []
        _run(ff,"-f","lavfi","-i","color=blue:s=96x64:r=24:d=1",*tone,"-c:v","libx264",str(path))
        clips.append(dict(video=path.name,sceneId="s",seconds=1,width=96,height=64,
                          soundPlan=dict(mode="native",lines=[],leadSec=.2 if i==1 else 0)))
    line = dict(speaker="甲",line="到了",startSec=.5,endSec=.9)
    clips[-1]["soundPlan"]["lines"] = [line]
    master = assemble_clips(tmp_path,ff,clips,None,None)
    video = media_path(tmp_path,master["video"])
    assert master["timeline"][1]["soundLeadSec"] == .2
    assert _level(ff,video,.1) < 50 and _level(ff,video,.88) > 200 and _level(ff,video,2.12) > 200
    wav = tmp_path / ("d"*32 + ".wav")
    _run(ff,"-f","lavfi","-i","sine=frequency=880:duration=0.3",str(wav))
    voice = dict(audio=wav.name,lineRanges=voice_ranges([wav],[dict(character="甲",text="到了")]))
    dubbed = assemble_clips(tmp_path,ff,clips,None,voice)
    video = media_path(tmp_path,dubbed["video"])
    assert _level(ff,video,1.5) > 200 and _level(ff,video,2.12) < 50 and _level(ff,video,2.55) > 200
    music = assemble_clips(tmp_path,ff,clips,dict(audio=wav.name),None)
    assert music["audioTracks"] == ["source","music"]
