"""Role instructions and the optional production notes carried by a shot."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from math import isfinite
import re
from typing import Any


SCREENWRITER_RULES = """【给分镜和对白制作的剧本补充规则】
保留关键事件、人物关系、信息揭示顺序和原文关键台词。标出说话者及听者的可见反应，沿用原有 dialogue 结构和原句顺序。长句交给分镜按语义停顿安排，别为凑时长自行删改。
在场次正文交代会延续的身体状态、服装破损、人物持物及其变化。写清伤口、开门、拿取、交换等动作的结果。把回忆、梦境和现实的进入点与返回点写明确。参考图已有的外观只在已提供可核实信息时采用，画外内容依剧本。"""

STORYBOARD_PACE = {
    "fast": "紧凑，在动作或信息转折处切镜，优先展现决定性的反应",
    "steady": "稳健，均衡交代动作、空间和人物反应",
    "slow": "舒缓，多保留环境、视线变化和表演停顿",
}


def blocking_action(text: str, fallback: str = "stand") -> str:
    if re.search(r"奔跑|快跑|跑向|跑过|跑到|冲向|冲出|冲进|追赶|追上|狂奔|\b(?:runs?|running|sprints?)\b", text, re.I):
        return "run"
    if re.search(r"走向|走过|走进|走出|走到|走上|走下|走开|走来|迈步|踱步|靠近|后退|\b(?:walks?|walking|steps?)\b", text, re.I):
        return "walk"
    if re.search(r"原地|站在|站着|驻足|停下|等车|坐着|静坐", text):
        return "stand"
    return fallback if fallback in {"walk", "run"} else "stand"


def blocking_camera(text: str) -> str | None:
    for pattern, move in (
        (r"固定机位|镜头固定|静止机位", "static"), (r"环绕|绕拍", "orbit"),
        (r"左摇|向左摇", "pan_left"), (r"右摇|向右摇", "pan_right"),
        (r"左移|向左平移", "truck_left"), (r"右移|向右平移", "truck_right"),
        (r"机位升高|升起|摇臂上升", "crane_up"), (r"机位下降|摇臂下降", "crane_down"),
        (r"跟拍|跟镜|镜头跟随", "follow"), (r"拉远|后拉", "pull_out"),
        (r"镜头推进|相机推进|推近|缓慢推进", "push_in"),
    ):
        if re.search(pattern, text):
            return move
    return None


STORYBOARD_RULES = """【拍摄调度与接戏补充规则】
优先级为剧情准确、人物一致、动作连贯、生成稳定、镜头美感。先核对本镜出场名单与数量，区分主角和背景人物。听者只做有依据的反应，默认视线有明确对象。场景内延续左右关系、视线、动作方向与人距，需要跨轴时先用中性机位或明确运镜重建关系。
景别服从叙事。全景给重心和位移，中景给互动和手部，特写给视线、呼吸与微表情。每镜选一种主运镜，动作、视线、对白、情绪或信息变化提供切镜依据。动作写准备、执行、结果，接触写哪只手、接触点、方向和物体最终状态。
按需使用多人对话、情绪特写、动作冲突、追逐移动、古装奇幻、悬疑、梦境或回忆。复杂动作可拆镜，追逐明确路线和相对距离，特效写出现到消散的次序，悬疑延后展示尚未揭露的信息，回忆与现实分开记录。只改指定镜头时，检查紧邻镜头的衔接，保留其他剧情。
保留原镜头表及字段。description 写首帧能观察到的画面信息。新分镜用 direction 记录本镜拍摄说明，未知或无关的键省略：
{"startState":"人物位置、朝向、视线、外观、持物、场景和时间的起始状态",
 "beats":[{"startSec":0,"endSec":2,"action":"该时间段的可见表演或物理动作","speaker":"说话角色","line":"原句或连续原文片段","sound":"与动作同步的环境或道具声"}],
 "endState":"最终站位、姿态、视线、持物、外观损伤、场景变化及未完动作",
 "propRefs":[{"propId":"letter","prop":"信"}],
 "startHoldings":[{"character":"角色名","propId":"letter","prop":"信","hand":"right"}],
 "endHoldings":[{"character":"角色名","propId":"letter","prop":"信","hand":"right"}],
 "cutReason":"下一镜承接的事件、动作、视线或场景切换依据",
 "music":"用户明确要求的配乐，未要求时省略"}
beats 通常写 1 至 3 段关键表演。时间从本镜 0 秒起算，每段结束不超过 durationSec，区间不重叠。无对白时省略 speaker 与 line，无声音线索时省略 sound。多人对白按顺序分段，时长不足则拆为连续镜头，保持原句内容和顺序。对白、呼吸、脚步、衣物或环境声按实际需要填写，背景音乐需有明确要求。
下一连续镜先核对上一镜 endState，在 startState 保留其中仍可见的变化。场次、时间或剧情发生变化时写明依据。交付前自检视线、人数、时长、物理接触、持物、光线和状态交接，严重问题在相关镜内修复，仍按原 JSON 输出。"""

STORYBOARD_RULES += """
propRefs 只登记本镜实际可见且剧本有依据的关键道具，含无人持有的道具。用 startHoldings 与 endHoldings 标明镜头边界的持物状态。角色名取本镜出场表，hand 只取 left、right 或 both。同一道具在不同镜头、propRefs 和持物字段中沿用同一个名称与 propId（字母、数字、下划线或短横线）。不知道时省略该条。若本镜开头有明确时间跳跃，写 continuesPrevious: false 并交代依据。换手发生在本镜内时写进 beats。"""

PREVIS_RULES = """【白模调度补充规则】
以当前镜头首态摆关节人偶。按出场表布置左右、进深、朝向、道具位置和出入口，给动作留出可达空间。对话保留正反打的视线轴，追逐按剧情保持运动方向，身体接触按明确接触点留距离。先按剧本与参考资料定位，经确认的接戏状态优先。
只输出现有布局字段，已确定的景别、运镜和时长作输入。若有角色朝向可在 subjects 写 rotation_deg（度，0 面向相机，按白模坐标旋转）；已知高度差可写 elevation_m（米）。动作段用于检查首态与空间可行性，角色动画沿用系统已有的结构化走位输入。"""

ART_RULES = """【美术与道具补充规则】
锁定年代、建筑材质、关键道具外形和主色。道具有可操作结构和稳定摆放位置；持有、移动、损坏或消失须由剧情触发。古装或奇幻保留服装层次、饰品位置和道具结构，特效描述保留人物与道具可辨识的轮廓。沿用现有场次和美术字段。"""

SCENE_RULES = """【场景档案补充规则】
在 space 写清固定空间、出入口和门窗位置、关键家具或道具的相对方位，能从剧本确认时写入时间、天气及窗、灯等可见光源位置。保留已知的环境材质。连续戏沿用同一份基础布局，变化跟随剧本事件。梦境或回忆按各自场次记录其空间和时间。"""

SCENE_IMAGE_RULES = (
    "以场景档案或参考图为准，保留建筑结构、出入口、门窗、主要家具的相对位置和材质，"
    "画面中可辨认关键道具与固定可见光源。"
)

SCENE_LOCK_RULES = """【参考锁定模式】
严格执行场景一致性约束：参考图中室内本体的形态、结构、比例、层高、墙体与梁柱关系、门窗洞口位置、
场地规划与空间布局、动线关系、家具陈设与软装系统、装饰细节、材质表现（PBR）、色彩体系、
主光方向与阴影朝向、体积光与光比、天气及时间段，均须保持绝对一致。
【全要素锁定】室内本体 · 家具与陈设 · 材质 · 灯光 · 周边环境（含窗外可见的山体、天空、云层）全部锁定。
【严禁行为】禁止重新设计室内；禁止改变结构、比例或层高；禁止增减任何室内体量或家具；
禁止改变环境布局、背景元素、景观系统；禁止新增或删除门窗、楼梯。
【唯一许可】仅允许摄影机机位发生移动。
【统一摄影参数】50mm 焦段镜头；统一曝光、白平衡、动态范围、景深、色彩风格与构图逻辑；
景别变化只靠机位距离实现，不更换镜头、不改变透视强度。"""

SCENE_REFERENCE_TEMPLATE = f"""单张室内设计展示板，左右分区，中间 24px 白色间隔带，整体浅灰底。
【画幅】16:9，输出不低于 2K。

{SCENE_LOCK_RULES}

【左区｜宽 1/3，通栏高】该空间的正交俯视结构图：90° 垂直顶视，墙体剖切可见内部，
保留原场景空间布局、梁柱结构、主要家具陈设、门窗与出入口、动线关系，
家具按真实尺度排布，地面材质分区清晰，均匀漫射照明，专业建筑室内方案分析图风格，
顶部留窄标签条。

【右区｜宽 2/3】2×2 四宫格，同一场景的四个机位，白色细线分格，每格下方留窄标签条，
条内标注数字与分镜名称，顺序严格为：
 1 正面全景 · 平视人眼高度，完整呈现室内整体形态，主视角
 2 侧面全景 · 向右转 90°，展示侧向体量关系、整体轮廓与空间纵深
 3 背面全景 · 反向机位 180°，完整展示背面结构与布局
 4 45° 高位鸟瞰 · 同时展示立面与总体布局，总览英雄视角

左右两区必须是同一空间：结构、比例、家具、材质、色彩、光向、时段完全一致，
四格与俯视图逐项对应，无错位、无透视跳变、无重复结构。
不添加人物；画面无多余文字。

【画面质量】室内摄影 · 室内可视化 · ArchViz Presentation Board · 竞赛级室内表现图 ·
商业广告级视觉 · 电影级环境设计；超高清 8K、HDR、极致锐度、真实室内材质、PBR 材质系统、
空间层次丰富、超清晰细节、统一渲染质量；
避免过度锐化、色偏、噪点、碎块、畸变、重复结构与透视错误。"""

CHARACTER_RULES = (
    "按角色资料和已提供的参考图锁定可辨识的脸型、年龄、体型、发型、服装层次和配饰位置。"
    "全身与面部均为同一角色，参考里已明确的视觉设定保持一致。"
)

CHARACTER_REFERENCE_TEMPLATE = """【构图】
横向宽幅，干净的浅灰影棚背景，背景与地面自然衔接，无道具。
左侧约占四成半为同一角色的大幅正面头肩特写：完整露出头部轮廓、面部、耳饰、脖颈与锁骨，
头顶保留少量空间，不裁发顶/帽饰/角。角色正对镜头，头部端正，双眼平视，无歪头。
右侧依次并列正面全身、严格侧面全身、背面全身三个视图，三者等高、脚底齐平，
从头顶（含发饰/帽饰/角）到鞋底完整入画，不裁鞋子。站姿自然，双臂放松垂于体侧，无手势。
四个视图必须属于同一角色：脸型、五官、肤色、发型、服装结构、配饰完全一致。

【灯光与质感】
大面积柔光自正前上方照射，辅以极轻轮廓光；脚下仅有浅淡接触阴影；
低饱和、克制配色；清晰细腻，材质细节可辨（织物纹理、金属高光、皮革哑光、发丝层次）；
无文字、无水印、无标签、无边框、无信息栏。

四个视图为同一角色，脸型五官肤色发型服装结构与配饰完全一致。

【负面词】
换脸、跨视图五官漂移、不同角色混入、裁切头部或鞋底、文字、水印、标签、边框、信息栏。"""

CHARACTER_VARIABLE_SLOTS = (
    "身份、画风、脸型骨相、眼睛、眉鼻唇、皮肤、发型、首饰、上衣、下装、鞋、场景光"
)

LIGHT_RULES = """【连续灯光补充规则】
用 keyLight 记录主光源相对固定场景的位置、方向、明暗和投影关系，用 colorTemp、contrast 和 timeOfDay 锁定色温、反差与时间。换机位时光源仍锚定同一扇窗或灯，按机位如实呈现光影。日夜、色温或主光变化要有剧情依据，在 note 标记变化原因。"""

FIRST_FRAME_RULES = (
    "生成这一镜开始时的单帧。按出场名单和场景资料保持人数、身份、服装、站位、视线、"
    "道具归属、伤损和主光方向一致。动作只呈现起始姿势，后续变化留给视频。"
)

VIDEO_RULES = (
    "从参考首帧和本镜初态连续过渡到结束状态。维持角色数量、身份、服装、伤损、持物手、"
    "空间和光线。按先后完成可见动作及接触，听者保持自然反应。只执行本镜指定的主运镜。"
    "限制无故位移、肢体穿插、道具消失及额外切镜。"
)

AUDIO_RULES = (
    "按说话者与时间顺序使用原对白，听者保持倾听。保留指定呼吸、脚步、衣物、环境音和动作音效，"
    "声音与触发动作同步。背景音乐仅在明确要求时加入。"
)

REVIEW_RULES = """【分镜验收补充规则】
在原有检查项内核对剧情与已有原句、时长和时间段、关键动作的执行过程、人物和道具初末态、复杂运镜与生成稳定性。连续镜核对出场人数、左右轴线、视线、光源和伤损继承，换场或时间跳跃按明确剧情依据判断。指出镜号、证据、问题和可执行修正。缺少剧本、画面、完整时间轴或音频证据时，把相应项写为待核实，不推断未观察到的事实。"""

CROSS_SHOT_RULES = (
    "结合已给的衔接记录核对持物手、伤口、污渍、衣物破损、光影与可见表演状态。"
    "有明确换场或时间跳跃时按新场起始设定判断。只依据定格能验证的内容，音轨和完整动作留待视频检查。"
)

SAMPLE_REVIEW_RULES = (
    "如有可见证据，注明手与道具接触、明显穿模或脸部形变所在位置。每次只检查这一张，"
    "跨镜身份变化、时间顺序、对白、音效和口型不能由单张定格确认。"
)


def normalize_prop_refs(value: Any) -> list[dict[str, str]]:
    if not isinstance(value, list):
        return []
    result = []
    for row in value[:36]:
        if not isinstance(row, Mapping):
            continue
        key, name = row.get("propId"), row.get("prop")
        if isinstance(key, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", key) and isinstance(name, str) and 1 <= len(name.strip()) <= 80:
            item = {"propId": key, "prop": name.strip()}
            if item not in result:
                result.append(item)
    return result


def shot_prop_refs(shot: Mapping[str, Any]) -> list[dict[str, str]]:
    direction = shot.get("direction") or {}
    return normalize_prop_refs([
        *normalize_prop_refs(direction.get("propRefs")),
        *normalize_holdings(direction.get("startHoldings")),
        *normalize_holdings(direction.get("endHoldings")),
    ])


def disambiguate_prop_ids(shots: Sequence[Any]) -> dict[tuple[str, str], str]:
    """Keep a model's unambiguous IDs and split IDs reused for distinct names."""
    from hashlib import sha256

    names_by_id: dict[str, set[str]] = {}
    for shot in shots:
        direction = shot.get("direction") if isinstance(shot, Mapping) else None
        if isinstance(direction, Mapping):
            for field in ("propRefs", "startHoldings", "endHoldings"):
                for row in normalize_prop_refs(direction.get(field)):
                    names_by_id.setdefault(row["propId"], set()).add(row["prop"])
    used_ids = set(names_by_id)
    replacements = {}
    for original, names in sorted(names_by_id.items()):
        if len(names) < 2:
            continue
        for name in sorted(names):
            suffix = sha256(f"{original}\n{name}".encode("utf-8")).hexdigest()[:20]
            candidate = f"prop-{suffix}"
            while candidate in used_ids:
                candidate += "-1"
            used_ids.add(candidate)
            replacements[original, name] = candidate
    return replacements


def remap_direction_props(direction: Any, replacements: Mapping[tuple[str, str], str]) -> Any:
    if not replacements or not isinstance(direction, Mapping):
        return direction
    updated = dict(direction)
    for field in ("propRefs", "startHoldings", "endHoldings"):
        if isinstance(rows := direction.get(field), list):
            updated[field] = [
                {**row, "propId": replacements[row["propId"], row["prop"].strip()]}
                if isinstance(row, Mapping) and isinstance(row.get("prop"), str) and isinstance(row.get("propId"), str)
                and (row["propId"], row["prop"].strip()) in replacements else row
                for row in rows
            ]
    return updated


PROP_DECLARATION = r"(?m)^[ \t]*(?:\[道具\]|【道具】)[ \t:：]*([^\r\n]*)"


def declared_props(text: str) -> list[str]:
    return list(dict.fromkeys(name.strip() for row in re.findall(PROP_DECLARATION, text)
                              for name in re.split(r"[、，,；;。]", row) if name.strip()))


def prop_refs_in_description(names: Sequence[str], description: str) -> list[dict[str, str]]:
    from hashlib import sha256

    return normalize_prop_refs([
        {"propId": "prop-" + sha256(name.encode("utf-8")).hexdigest()[:16], "prop": name}
        for name in dict.fromkeys(name.strip() for name in names if isinstance(name, str) and name.strip())
        if name in description
    ])


def normalize_holdings(value: Any, characters: Sequence[str] | None = None) -> list[dict]:
    if not isinstance(value, list):
        return []
    from little_crew.agent.roles.character_designer import character_id_for

    holdings = {}
    for row in value[:12]:
        if not isinstance(row, Mapping):
            continue
        character, prop_id, prop, hand = (row.get(key) for key in ("character", "propId", "prop", "hand"))
        if not all(isinstance(v, str) for v in (character, prop_id, prop, hand)):
            continue
        character, prop = character.strip(), prop.strip()
        if (not 1 <= len(character) <= 80 or not 1 <= len(prop) <= 80
                or characters is not None and character not in characters
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", prop_id)
                or hand not in ("left", "right", "both")):
            continue
        holdings[prop_id] = {"characterId": character_id_for(character), "character": character,
                             "propId": prop_id, "prop": prop, "hand": hand}
    return list(holdings.values())


def apply_opening_holdings(shot: Mapping[str, Any], edits: Sequence[dict]) -> dict:
    direction = dict(shot.get("direction") or {})
    changes = normalize_holdings(list(edits), shot.get("characters") or ())
    if not changes:
        return dict(shot)
    holdings = {row["propId"]: row for row in normalize_holdings(direction.get("startHoldings"))}
    holdings.update((row["propId"], row) for row in changes)
    direction["startHoldings"] = list(holdings.values())
    return {**shot, "direction": direction}


HAND_NAMES = {"left": "左手", "right": "右手", "both": "双手"}


def holding_caption(value: Any) -> str:
    return "，".join(f"{row['character']}用{HAND_NAMES[row['hand']]}持「{row['prop']}」"
                    for row in normalize_holdings(value))


def normalize_direction(value: Any, duration: float, characters: Sequence[str]) -> dict:
    """Keep valid optional notes without changing the legacy shot contract."""
    if not isinstance(value, Mapping):
        return {}
    result = {key: value[key].strip()[:300] for key in ("startState", "endState", "cutReason", "music")
              if isinstance(value.get(key), str) and value[key].strip()}
    if refs := normalize_prop_refs(value.get("propRefs")):
        result["propRefs"] = refs
    for key in ("startHoldings", "endHoldings"):
        if holdings := normalize_holdings(value.get(key), characters):
            result[key] = holdings
    if value.get("continuesPrevious") is False:
        result["continuesPrevious"] = False
    raw_beats = value.get("beats")
    if not isinstance(raw_beats, list):
        return result
    beats = []
    previous_end = 0.0
    for beat in raw_beats[:12]:
        if not isinstance(beat, Mapping):
            continue
        start, end = beat.get("startSec"), beat.get("endSec")
        if (type(start) not in (int, float) or type(end) not in (int, float)
                or not previous_end <= start < end <= duration):
            continue
        start, end = round(start, 2), round(end, 2)
        if start >= end:
            continue
        fields = {key: beat[key].strip()[:300] for key in ("action", "sound")
                  if isinstance(beat.get(key), str) and beat[key].strip()}
        speaker, line = beat.get("speaker"), beat.get("line")
        if isinstance(speaker, str) and speaker.strip() in characters and isinstance(line, str) and line.strip():
            fields.update(speaker=speaker.strip(), line=line.strip())
        if fields:
            beats.append({"startSec": start, "endSec": end, **fields})
            previous_end = end
    if beats:
        result["beats"] = beats
    return result


def first_frame_prompt(original: str, direction: Mapping[str, Any] | None = None) -> str:
    state = str((direction or {}).get("startState") or "")
    holding = holding_caption((direction or {}).get("startHoldings"))
    return "\n".join(part for part in (original, f"首帧状态：{state}" if state else "", FIRST_FRAME_RULES,
                                       f"开场持物以此为准：{holding}。" if holding else "") if part)


def sound_cues(shot: Mapping[str, Any]) -> list[dict]:
    return [{"shotId": shot.get("shotId", ""), "startSec": beat["startSec"], "endSec": beat["endSec"], "sound": beat["sound"]}
            for beat in (shot.get("direction") or {}).get("beats", []) if beat.get("sound")]


def timed_beats(shot: Mapping[str, Any], seconds: float) -> list[dict]:
    """Map authored beat timing to the duration of the selected rendering backend."""
    planned = shot.get("durationSec")
    if type(planned) not in (int, float) or not 0 < planned or not isfinite(planned):
        return []
    direction = normalize_direction(shot.get("direction"), planned, shot.get("characters") or ())
    return [{**beat, "startSec": round(beat["startSec"] * seconds / planned, 3),
             "endSec": round(beat["endSec"] * seconds / planned, 3)} for beat in direction.get("beats", [])]


def video_prompt(original: str, shot: Mapping[str, Any], *, seconds: float, native_audio: bool = False) -> str:
    from little_crew.ir.shot_lexicon import amplitude_prompt, angle_prompt, move_prompt, special_prompt
    from little_crew.ir.visual_language import (
        color_fragment, lighting_fragment, recipe_fragment, style_fragment,
    )

    direction = shot.get("direction") or {}
    lines = [original, f"【本镜 {seconds:g} 秒】", VIDEO_RULES]
    if props := shot_prop_refs(shot):
        lines.append("维持首帧中这些道具的形制与材质，按剧情动作改变状态：" + "、".join(row["prop"] for row in props))
    if angle := shot.get("cameraAngle"):
        lines.append("机位角度：" + angle_prompt(angle, language="zh"))
    if shot.get("angleDeg") not in (None, ""):
        lines.append(f"角度数值：{float(shot['angleDeg']):g}°")
    if shot.get("lensMm") not in (None, ""):
        lines.append(f"焦距：{int(shot['lensMm'])}mm")
    if lighting := shot.get("lighting"):
        lines.append("灯光：" + lighting_fragment(lighting))
    if color := shot.get("colorPreset"):
        lines.append("色彩：" + color_fragment(color))
    if style := shot.get("stylePreset"):
        lines.append("画风：" + style_fragment(style))
    if recipe := shot.get("cameraRecipe"):
        lines.append("运镜组合：" + recipe_fragment(recipe))
    if move := shot.get("cameraMovement"):
        lines.append("主运镜：" + move_prompt(move, language="zh"))
    if special := shot.get("special"):
        lines.append("特殊镜头：" + special_prompt(special, language="zh"))
    if amplitude := shot.get("motionAmplitude"):
        lines.append("动态幅度：" + amplitude_prompt(amplitude, language="zh"))
    if direction.get("startState"):
        lines.append("起始状态：" + direction["startState"])
    for beat in timed_beats(shot, seconds):
        before = f"{beat['speaker']}：「{beat['line']}」" if beat.get("line") else ""
        sound = f"声音：{beat['sound']}" if native_audio and beat.get("sound") else ""
        parts = "。".join(part for part in (beat.get("action"), before, sound) if part)
        if parts:
            lines.append(f"{beat['startSec']:g}–{beat['endSec']:g} 秒：{parts}")
    if direction.get("endState"):
        lines.append("结束状态：" + direction["endState"])
    for key, label in (("startHoldings", "开场"), ("endHoldings", "结束")):
        if holding := holding_caption(direction.get(key)):
            lines.append(f"{label}持物以此为准：{holding}。")
    if native_audio:
        lines.append(AUDIO_RULES)
        if direction.get("music"):
            lines.append("指定配乐：" + direction["music"])
    return "\n".join(part for part in lines if part)
