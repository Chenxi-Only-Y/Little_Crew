"""Translate a storyboard camera choice into one timed, observable movement."""
from little_crew.ir.shot_lexicon import canonical_move, move_prompt
from little_crew.ir.visual_language import MOVE_RECIPES
from little_crew.ir.staging import SPEEDS
from little_crew.agent.shot_staging import TRACKING, recovery_window, visible_duel


PATHS = {
    "static": "锁定机位和焦距，让画内动作带动节奏",
    "push_in": "定焦向前移动，主体逐渐放大，前后景产生视差",
    "pull_out": "定焦向后移动，主体占比减小，逐步露出周边环境",
    "zoom_in": "机位不动，逐渐加长焦距收紧画幅，透视不变",
    "zoom_out": "机位不动，逐渐缩短焦距展开画幅，透视不变",
    "dolly_zoom": "机位推进同时缩短焦距，保持主体大小，背景向纵深展开",
    "rise": "保持俯仰角，机位垂直上升，背景相对画框下移",
    "fall": "保持俯仰角，机位垂直下降，背景相对画框上移",
    "truck_left": "定焦向左平移，近景比远景更快向右滑过",
    "truck_right": "定焦向右平移，近景比远景更快向左滑过",
    "orbit": "与主体保持等距，沿一段圆弧移动，让背景横向展开",
    "follow": "从后方跟随主体，随步速调整机位，保持跟拍距离",
    "handheld": "手持跟随动作重心，保留轻微呼吸起伏",
}
EDIT_MOVES = {"fast_cut", "slow_motion", "long_take"}


def motion_cue(shot, beats, seconds, *, referenced=False, offset=0):
    recipe = MOVE_RECIPES.get(str(shot.get("cameraRecipe") or ""))
    try:
        move = canonical_move(shot.get("cameraMovement"))
    except ValueError:
        move = str(shot.get("cameraMovement") or "")
    notes = []
    if recipe and not move:
        move = recipe["moves"][0]
        notes.append(f"按「{recipe['label']}」选择主运镜。")
    if not move:
        return {}
    path = PATHS.get(move) or move_prompt(move, "zh")
    if recipe:
        skipped = [move_prompt(m, "zh").split("，")[0] for m in recipe["moves"] if m != move]
        if skipped:
            notes.append(f"保留主运镜，未叠加「{recipe['label']}」的{'、'.join(skipped)}。")
    actions = [b for b in beats if b.get("action")]
    start, end = 0, seconds
    rhythm = ""
    if move not in EDIT_MOVES | {"static", "whip_pan"}:
        if move in {"push_in", "pull_out", "zoom_in", "zoom_out", "rise", "fall", "tilt_up", "tilt_down"} and actions:
            # A reveal follows the last visible action, not an unrelated trailing sound cue.
            end = actions[-1]["endSec"]
            if end - actions[-1]["startSec"] >= 1:
                start = actions[-1]["startSec"]
        if shot.get("cutOnAction"):
            end, rhythm = seconds, "保持动势到切点"
        else:
            rhythm = "随动作起势，落稳后保持构图" if end < seconds else "起步轻，镜末减速落稳"
    window = next((b for b in actions if b.get("speed") in SPEEDS), None)
    switch = next((b for b in actions if b.get("track")), None)
    # One continuous camera path. An explicit speed, tracking handoff or cut wins.
    recovery = recovery_window(shot, beats) if move == "steadicam" and not (window or switch) else None
    if recovery:
        key = next(b for b in actions if b.get("keyAction"))
        start, end = actions[0]["startSec"], actions[-1]["endSec"]
        path = "稳定器在轴线同侧随步贴近，保留双方轮廓" if start < key["startSec"] else "稳定器同侧跟拍"
        rhythm = f"{offset + key['startSec']:g}–{offset + key['endSec']:g} 秒稳住交会处，随后随重心回落收稳"
        return dict(move=move, path=path, startSec=start, endSec=end, rhythm=rhythm, decisions=notes)
    if referenced or shot.get("manualMotion"):
        if window or switch:
            notes.append("沿用参考视频或手写指令，略过自动变速与跟拍换人。")
    else:
        if visible_duel(shot) and any(b.get("keyAction") for b in actions):
            if move in ("truck_left", "truck_right"):
                path = path.split("，")[0] + "，交锋时从无遮挡一侧看清双方动作"
            elif move in ("handheld", "follow", "steadicam"):
                path += "，交锋时稳住双方动作交汇处"
        if window:
            if move in EDIT_MOVES | {"static", "whip_pan"}:
                notes.append("当前主运镜不支持独立速度曲线，沿用原机位。")
            elif shot.get("cutOnAction"):
                notes.append("动作中切镜，主运镜保持到切点。")
            elif switch and move in TRACKING and switch is not window:
                notes.append("跟拍交接跨出变速区间，保留完整跟拍。")
            else:
                start, end = window["startSec"], window["endSec"]
                rhythm = SPEEDS[window["speed"]] + ("，随后保持构图" if end < seconds else "")
        if switch and move not in TRACKING:
            notes.append("当前机位不跟拍，略过跟拍换人。")
        mark = (shot.get("direction") or {}).get("moveOnBeat")
        # For an unmarked push, reveal the actor's response when it happens,
        # rather than pushing into an unrelated final hold.
        if (mark is None and not (window or switch or shot.get("cutOnAction") or shot.get("locked") or shot.get("special"))
                and move in ("push_in", "zoom_in") and not visible_duel(shot)
                and not any(b.get("focus") for b in actions)
                and not (shot.get("direction") or {}).get("locked")
                and not ((shot.get("direction") or {}).get("sceneView") or {}).get("authored")):
            reactions = [b for b in actions if b.get("acting") and (b.get("phase") == "react" or b.get("keyAction"))]
            if len(reactions) == 1:
                from little_crew.agent.shot_flow import face_visible
                beat = reactions[0]
                actor = beat["acting"][0]
                if beat["endSec"] - beat["startSec"] >= 1 and face_visible(shot, actor):
                    start, end = beat["startSec"], beat["endSec"]
                    rhythm = "随反应收稳" + ("，随后保持构图" if end < seconds else "")
                    notes.append(f"主运镜跟随{actor}的表情变化。")
        if (type(mark) is int and 1 <= mark <= len(beats) == len(shot["direction"].get("beats") or ())
                and beats[mark - 1].get("action") and not (window or switch or visible_duel(shot))
                and move not in EDIT_MOVES | {"static", "whip_pan"}):
            target = beats[mark - 1]
            start = target["startSec"]
            end = seconds if shot.get("cutOnAction") else target["endSec"]
            rhythm = "保持动势到切点" if shot.get("cutOnAction") else (
                "动作落定后保持构图" if end < seconds else "随动作收稳")
            notes.append(f"主运镜跟随第 {mark} 拍。")
    return dict(move=move, path=path, startSec=start, endSec=end, rhythm=rhythm, decisions=notes)
