"""Offline paired camera study. No network transport. Use the configured video profile."""
from copy import deepcopy
import json
from little_crew.agent.shot_direction import normalize_direction

from station_video_ab import (FPS, MODEL, SELECTION, SIZE, cloud_detail, dry_submit, prepare_opening,
                              prepare_shot, registered_video_backend)


def beat(a, b, action, phase, **kwargs):
    return dict(startSec=a, endSec=b, action=action, phase=phase, **kwargs)


def mark(who, side, depth, **kwargs):
    return dict(who=who, side=side, depth=depth, **kwargs)


def study():
    return {
        "station": dict(
            characters=["林夏"], shotSize="medium_close", cameraMovement="static", lensMm=65,
            description="傍晚的空候车室。一名穿灰外套的成年女子林夏坐在木椅上，手里一封拆开的浅黄色信靠近镜头，脸在信后，侧窗柔光。",
            direction=dict(startState="信纸在左下，林夏的脸在右上，她低头读信。", endState="信仍在手里，她看向画外。",
                eyeline=dict(character="林夏", target="信", side="left", visibility="in"),
                propRefs=[dict(propId="letter", prop="信")],
                stage=dict(space="depth", marks=[mark("信","left","near"), mark("林夏","right","far")]),
                beats=[beat(0,1.5,"林夏读到最后一行，手指停住。","trigger"),
                       beat(2,3.5,"她眨一次眼，嘴角轻轻抿住。","react",focus=["信","林夏"]),
                       beat(3.5,5,"她抬眼望向窗外，缓缓呼气。","settle",look=["林夏","away"])])),
        "rain": dict(
            characters=["沈青","贺川"], shotSize="full", cameraMovement="truck_right", lensMm=35,
            description="雨廊外侧空地，成年武术演员对打。沈青穿深蓝练功服，贺川穿米白练功服。侧面全身，廊柱在两人身后，地面有浅水。",
            direction=dict(startState="沈青在左，贺川在右，各自前后脚站稳，架拳相对。",endState="两人仍然面对面，沈青收拳，贺川右脚在水中站稳。",
                actionIntent="contact",stage=dict(duel=["沈青","贺川"],distance="reach",travel=["沈青","right"],
                    marks=[mark("沈青","left","mid",facing="right"),mark("贺川","right","mid",facing="left")]),
                beats=[beat(0,1.2,"沈青右脚蹬地，左脚向前进半步，贺川屈膝架起左臂。","prepare"),
                       beat(1.2,2,"","commit",keyAction=True,speed="ease_out",tempo="burst",
                            exchange=["转胯送肩，右直拳打向胸前","左前臂迎上格挡，拳与前臂相碰后分开。"]),
                       beat(2,3.2,"贺川右脚后撤半步，落地屈膝接住重心，沈青收拳护住颊侧。","react"),
                       beat(3.2,5,"贺川稳住后抬眼，沈青随他调整拳架，双方保持对视。","settle")])),
        "cabin": dict(
            characters=["阿澄","老邵"], shotSize="medium_full",cameraMovement="handheld",lensMm=28,
            description="停靠的空列车内，两名成年替身演员排练格挡。阿澄穿橘色夹克，老邵穿黑夹克。狭窄过道，蓝色椅背，白色顶灯。",
            direction=dict(startState="阿澄在近处左边，老邵在右前方，面对面。",endState="老邵靠在蓝色椅背旁，双方前臂仍然相抵。",
                actionIntent="bind",stage=dict(duel=["阿澄","老邵"],space="depth",distance="reach",
                    marks=[mark("阿澄","left","near"),mark("老邵","right","far")]),
                beats=[beat(0,1.3,"阿澄跨上一步，右肩后引，老邵抬臂戒备。","prepare"),
                       beat(1.3,2.7,"","commit",exchange=["挥右臂横扫","竖起左前臂截住来势，双方前臂相抵。"],
                            keyAction=True,track=["阿澄","老邵"],tempo="burst"),
                       beat(2.7,5,"老邵重心后移半步，肩靠住椅背，手臂继续抵住。","settle")]))
    }


def pair(name, spec):
    new = dict(spec, shotId=name, sceneId=name, durationSec=5, cameraAngle="eye_level", stylePreset="live_action")
    new["direction"] = normalize_direction(spec["direction"], 5, spec["characters"])
    if len(new["direction"]["beats"]) != len(spec["direction"]["beats"]):
        raise ValueError("分镜动作不完整 " + name)
    old = deepcopy(new)
    old["direction"].pop("stage")
    for part in old["direction"]["beats"]:
        for key in ("phase", "track", "focus", "look", "speed", "tempo"):
            part.pop(key, None)
    return {"base":old, "staged":new}


def preflight():
    model, backend, _ = registered_video_backend(SELECTION, has_images=False)
    out = {}
    for name, spec in study().items():
        for arm, shot in pair(name,spec).items():
            node = dict(output="shot.video", visualBible={"stylePreset": "live_action"},
                        projectStyle="原创实拍风格，单一连续镜头，无对白，只有现场声。")
            active, notes = prepare_opening(node,shot)
            prepared, text = prepare_shot(node,active,None)
            detail = cloud_detail(model,{},prepared,text,5,SIZE,FPS,(),False,False,connection=backend)
            wire = dry_submit(detail,())
            if (wire["model"] != MODEL or wire["duration"] != 5 or wire["resolution"] != "720p"
                    or ("表演：" in wire["prompt"]) != (arm == "staged")
                    or any(wire["prompt"].count(b["action"]) != 1 for b in shot["direction"]["beats"])
                    or detail["compilation"]["motion"]["move"] != spec["cameraMovement"]):
                raise ValueError("预检失败 " + name)
            out[name+"-"+arm] = dict(shot=shot,wire=wire,compilation=detail["compilation"],warnings=notes+detail["warnings"])
        if out[name+"-base"]["wire"]["prompt"] == out[name+"-staged"]["wire"]["prompt"]:
            raise ValueError("两版指令相同")
    return out


if __name__ == "__main__":
    print(json.dumps(preflight(),ensure_ascii=False,indent=2))
