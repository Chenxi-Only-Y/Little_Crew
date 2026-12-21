"""Role instructions and the optional production notes carried by a shot."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from math import isfinite
import re
from typing import Any

from little_crew.agent.directing import ACTION_INTENTS
from little_crew.agent.shot_flow import flow_fields, performance_marks
from little_crew.agent.messages import MIN_INSERT_SECONDS, MIN_SHOT_SECONDS
from little_crew.ir.motion import Beat, MotionShot, Segment, valid_formation
from little_crew.ir.staging import BeatCue, Stage
from little_crew.ir.shot_lexicon import camera_pitch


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


def default_angle(size, action, cast, *, opening=False, direction=None, special=""):
    """Only for newly planned shots without an authored angle. Never alternate by shot number."""
    d = direction if isinstance(direction, Mapping) else {}
    if special in ("pov", "over_shoulder"):
        return "eye_level"
    eye = d.get("eyeline")
    if isinstance(eye, dict) and eye.get("visibility") == "in" and isinstance(cast, (list, tuple)):
        stage = Stage.parse({"stage": d.get("stage")}, cast)
        levels = {m.who: m.level for m in stage.marks}
        source, target = eye.get("character"), eye.get("target")
        if isinstance(source, str) and isinstance(target, str):
            height = levels.get(source), levels.get(target)
            if height in (("high", "low"), ("low", "high")):
                return "high_angle" if height[0] == "high" else "low_angle"
    if size == "insert" and re.search(r"低头看|俯看|俯视|平放在|摊在|掌心向上", str(d.get("startState") or "")):
        return "high_angle"
    if (d.get("continuesPrevious") is True
            or d.get("importance") == "emotion" or d.get("eyeline")):
        return "eye_level"
    if action == "run" and size in ("medium_full", "full", "long"):
        return "low_angle"
    if opening and cast and size in ("long", "extreme_long", "establishing", "full", "group_shot"):
        return "high_angle"
    return "eye_level"


def default_amplitude(size, action, move, direction):
    """Only fill an omitted value. A locked camera can still film vigorous action."""
    d = direction if isinstance(direction, Mapping) else {}
    if action == "run":
        return "large" if size in ("full", "long", "medium_full") and move == "follow" else "medium"
    if action == "walk" or d.get("actionIntent") or move in ("whip_pan", "fast_cut"):
        return "medium"
    if size in ("insert", "close", "extreme_close", "reaction") or d.get("importance") == "emotion":
        return "small"
    return "small" if move == "static" and action in ("stand", "sit") else "medium"


def blocking_framing(text: str, size: str, *, direction=None, authored=None) -> tuple[str, str, int, str]:
    """Respect a camera slate at the start of a shot, never numbers or dialogue in the story."""
    from little_crew.ir.shot_lexicon import canonical_angle, canonical_shot_size
    from little_crew.ir.visual_language import lens_for_size

    angle, lens = "eye_level", 50
    slate = re.match(r"^\s*【([^】\n]{1,60})】", text)
    if not slate or not text[slate.end():].strip():
        return size, angle, lens, text
    fields = {}
    for part in re.split(r"[、，,·\s]+", slate[1].strip()):
        if part in {"大远景", "远景", "全景", "中全景", "中景", "近景", "中近景", "特写", "大特写"}:
            key, value = "size", canonical_shot_size(part)
        elif part in {"过肩", "主观", "第一人称"}:
            key, value = "view", canonical_angle(part)
        elif part in {"平拍", "平视", "俯拍", "仰拍", "鸟瞰", "顶拍", "贴地", "蚁视", "荷兰角"}:
            key, value = "angle", canonical_angle("平视" if part == "平拍" else part)
        elif match := re.fullmatch(r"([0-9]{1,3})(?:mm|毫米)", part, re.I):
            key, value = "lens", int(match[1])
        else:
            return size, angle, lens, text
        if key in fields and fields[key] != value:
            raise ValueError("同一镜头的拍摄参数有冲突，请只指定一组景别、机位和焦距。")
        fields[key] = value
    size = fields.get("size", size)
    lens = fields.get("lens", lens_for_size(size))
    if not 8 <= lens <= 300:
        raise ValueError("分镜焦距需在 8–300 mm 之间。")
    if "view" in fields and "angle" in fields:
        pitch = camera_pitch(fields["view"], {"pitch": fields["angle"]})
        if not pitch:
            raise ValueError("过肩或主观视点可搭配平视、俯拍或仰拍。")
        if direction is not None:
            direction["pitch"] = pitch
    if authored is not None:
        authored.update(fields)
    return size, fields.get("view") or fields.get("angle", angle), lens, text[slate.end():].strip()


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
 "beats":[{"startSec":0,"endSec":2,"action":"可见动作和反应","speaker":"说话角色","line":"原句或连续原文片段","delivery":"仅对白拍的音色、气息或停顿","sound":"环境或道具声"}],
 "lightCue":"剧情需要时写变化的光源及落点",
 "endState":"最终站位、姿态、视线、持物、外观损伤、场景变化及未完动作",
 "endMarks":"双人换位时按 stage.marks 格式写落幅两人的 who、side、depth，下一镜同轴用 stage.axis=match",
 "eyeline":{"character":"角色名","target":"开场正在看的对象","side":"left 或 right，按观众画面","visibility":"in 或 out"},
 "pitch":"仅 cameraAngle 为 over_shoulder 或 pov 时可补 high_angle 俯拍、low_angle 仰拍或 eye_level 平视",
 "importance":"key / emotion / normal / transition / ambient",
 "actionIntent":"仅动作戏按可见事件选 contact 相碰后分开、bind 持续相抵、evade 错开未碰、stop 主动收住、chase 追逐、dance 舞蹈，其余省略",
 "criticalChecks":["本镜不能妥协的检查项"],
 "openingLight":{"source":"光源名","state":"on 或 off"},
 "endLight":"需接戏的光源写镜末状态，格式同 openingLight",
 "startFacts":[{"character":"角色名","wardrobe":"穿戴","injury":"可见伤痕","pose":"姿态","position":"相对固定物的位置"}],
 "endFacts":[{"character":"角色名","wardrobe":"外套湿透","pose":"右手抬至胸口"},{"propId":"letter","prop":"信","position":"桌面左侧"},{"environment":"窗户半开"}],
 "propRefs":[{"propId":"letter","prop":"信"}],
 "startHoldings":[{"character":"角色名","propId":"letter","prop":"信","hand":"right"}],
 "endHoldings":[{"character":"角色名","propId":"letter","prop":"信","hand":"right"}],
 "observer":"跟随谁看，限本场角色，可在画外，客观视点省略",
 "reveal":"观众新看到什么","blockingChange":"人物相对位置变化","keep":"跨切点必须保留的事实",
 "compositionIntent":"有意重复才填 hold 停留、echo 呼应或 symmetry 对称",
 "cutReason":"为什么在这里切到下一镜，以上项按需短写，勿重复画面描述",
 "music":"用户明确要求的配乐，未要求时省略"}
普通表演用 1 至 3 拍。动作戏按转折连续分拍，遵守本场动作要求，最多 12 拍。时间从本镜 0 秒起算，每段结束不超过 durationSec，区间不重叠。无对白时省略 speaker 与 line，无声音线索时省略 sound。多人对白按顺序分段，时长不足则拆为连续镜头，保持原句内容和顺序。对白、呼吸、脚步、衣物或环境声按实际需要填写，背景音乐需有明确要求。
importance 按导演意图选一个英文值：关键剧情或高潮 key，情绪或人物特写 emotion，普通叙事 normal，过渡 transition，无人的空镜 ambient。criticalChecks 只列导演或用户明确要求、或会改变剧情理解的必需项，从 opening、identity、setting、wardrobe、camera、anatomy、gaze、light、style 中选择，无额外要求可省略。不能为迁就生成难度降低重要性。
分镜先决定本镜叙事重点、景别与切点。startState 只写开场事实，后续变化只写进 beats 与 endState。剧情依赖门、窗或其他固定物时，写清人物在它的哪一侧，关键道具的位置写进 startFacts 的 position。开场确有局部遮挡时，在 startState 单独写一句「前景物或人物原名遮住角色原名的具体部位」，仅有站位关系时不推断遮挡。过肩镜头从肩后取景，主观镜头沿观察者视野取景，不同时要求观察者正脸入画。开场凝视是叙事重点时才写 eyeline，交给摄影确定视线轴。同场同向保持左右关系，反打交换方向。特写优先把远处目标留在画外。光源开关影响剧情时才填 openingLight，只写动作之前的状态。
同场时间连续写 continuesPrevious: true，跳时、回忆或空间切换写 false。用 endFacts 分项记录镜末需接续的可见状态，startFacts 只写本镜有意覆盖的项；只用本镜角色和 propRefs 中的真实道具，未出现的示例不要照抄。姿势用人物自身的左右，人物 position 以固定物为参照，不用画面左右。人物移位要交代动作，特写出画不等于离场。每镜仍要写出完整的 endFacts。
连续镜核对上镜收尾。有依据时，人物事实可另记 appearance、hair、emotion、relationship，道具事实可记 propState。剧情明确要求切点发生变化时用 continuityChange 简述依据。交付前核对视线、人数、时长、接触、持物和光线。"""

STORYBOARD_RULES += """
propRefs 只登记本镜实际可见且剧本有依据的关键道具，含无人持有的道具。用 startHoldings 与 endHoldings 标明镜头边界的持物状态。开场在地上、镜中才拿起的道具只写入 propRefs 和实际持有时的 endHoldings，不写入 startHoldings。双手插兜时不得同时持物。镜号、广播和旁白不列为出镜人物。角色名取本镜出场表，hand 只取 left、right 或 both。同一道具在不同镜头、propRefs 和持物字段中沿用同一个名称与 propId（字母、数字、下划线或短横线）。不知道时省略该条。若本镜开头有明确时间跳跃，写 continuesPrevious: false 并交代依据。换手发生在本镜内时写进 beats。"""

STORYBOARD_RULES += """
以下 direction 字段只在有明确意图时写。情绪转折用 startExpression / endExpression 各记一项 [人物,可见神态]，同场接戏沿用上镜收尾，变化写在节拍 acting 里。对白时用听者的目光或呼吸回应，留出反应时间。动作中切写 cutOnAction=true 和 direction.cutMotion=[人物,切点正在进行的动作及方向]，下一镜从中段接。只在主运镜由具体动作触发时用 moveOnBeat 指明从 1 开始的节拍序号，动作前后留稳。需要环境声先入时把声音写在下一镜首拍 sound，soundLeadSec 填 0.05 到 0.4 秒，仅限连续场景中的环境底声，口型与撞击声不提前。"""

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
    "空间和光线。按先后完成指定动作，听者保持自然反应。只执行本镜指定的主运镜。"
    "限制无故位移、肢体穿插、道具消失及额外切镜。"
)

SOUND_RULES = "环境音和动作音效与画面同步。仅在指定时加入配乐。"
DIALOGUE_RULES = (
    "按标注的时间和语气，由指定人物用原文语言清晰说出原对白，短应声也要听清。"
    "嘴部可见时口型同步，听者不跟读。人声优先于环境音和配乐。"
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
    for field in ("propRefs", "startHoldings", "endHoldings", "startFacts", "endFacts"):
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


def normalize_facts(rows: Any, characters: Sequence[str], props: Sequence[dict]) -> list[dict]:
    """Bound and split state by subject and field so one change never replaces the whole cast."""
    if not isinstance(rows, list):
        return []
    by_id = {item["propId"]: item["prop"] for item in props}
    facts = {}
    for row in rows[:24]:
        if not isinstance(row, Mapping):
            continue
        actor, key = row.get("character"), row.get("propId")
        if actor is not None:
            if not isinstance(actor, str) or actor not in characters:
                continue
            subject, fields = {"character": actor}, ("wardrobe", "pose", "position", "injury", "appearance", "hair", "emotion", "relationship")
        elif key is not None:
            if not isinstance(key, str) or key not in by_id or row.get("prop") != by_id[key]:
                continue
            subject, fields = {"propId": key, "prop": by_id[key]}, ("position", "propState")
        else:
            subject, fields = {}, ("environment",)
        for field in fields:
            text = row.get(field)
            if isinstance(text, str) and text.strip():
                facts[subject.get("character"),subject.get("propId"),field] = {**subject, field: text.strip()[:100]}
    return list(facts.values())[:16]


def contact_state(value: Any, characters: Sequence[str]) -> list[str] | None:
    """One sustained contact at a cut. [] deliberately clears a previous contact."""
    if not isinstance(value, list) or len(value) not in (0, 4):
        return None
    if not value:
        return []
    if not all(isinstance(v, str) and v.strip() and len(v) <= 24 and len(v.splitlines()) == 1 for v in value):
        return None
    actor, other, gesture, point = (v.strip() for v in value)
    if actor != other and actor in characters and other in characters:
        return [actor, other, gesture, point]
    return None


def contact_caption(value: Any) -> str:
    if isinstance(value, list) and len(value) == 4 and all(isinstance(v, str) for v in value):
        actor, other, gesture, point = value
        return f"{actor}{gesture}{other}的{point}"
    return ""


def normalize_direction(value: Any, duration: float, characters: Sequence[str], *,
                        dropped_exchanges: list[int] | None = None,
                        dropped_interactions: list[int] | None = None) -> dict:
    """Keep valid optional notes without changing the legacy shot contract."""
    if not isinstance(value, Mapping):
        return {}
    result = {key: value[key].strip()[:300] for key in ("startState", "endState", "cutReason", "music", "continuityChange")
              if isinstance(value.get(key), str) and value[key].strip()}
    result.update(flow_fields(value, characters))
    if value.get("importance") in ("key", "emotion", "normal", "transition", "ambient"):
        result["importance"] = value["importance"]
    if pitch := camera_pitch("over_shoulder", value):
        result["pitch"] = pitch
    event = value.get("actionIntent")
    if isinstance(event, str) and event in ACTION_INTENTS:
        result["actionIntent"] = event
    if valid_formation(value.get("formation"), characters):
        result["formation"] = value["formation"]
    marked = value.get("criticalChecks")
    if isinstance(marked, list):
        allowed = ("opening", "identity", "setting", "wardrobe", "camera", "anatomy", "gaze", "light", "style")
        if selected := [k for k in allowed if k in marked]:
            result["criticalChecks"] = selected
    if refs := normalize_prop_refs(value.get("propRefs")):
        result["propRefs"] = refs
    for key in ("startHoldings", "endHoldings"):
        if holdings := normalize_holdings(value.get(key), characters):
            result[key] = holdings
        elif value.get(key) == []:
            result[key] = []
    if isinstance(value.get("continuesPrevious"), bool):
        result["continuesPrevious"] = value["continuesPrevious"]
    if isinstance(value.get("pairWithPrevious"), bool):
        result["pairWithPrevious"] = value["pairWithPrevious"]
    for key in ("startFacts", "endFacts"):
        if facts := normalize_facts(value.get(key), characters, shot_prop_refs({"direction": result})):
            result[key] = facts
    # Retain explicit direction for preflight, including incomplete choices that need correction.
    for key, keys in (("eyeline", ("character", "target", "side", "visibility")),
                      ("openingLight", ("source", "state"))):
        if value.get(key):
            note = value[key]
            result[key] = {k: note[k].strip()[:80] for k in keys
                           if isinstance(note, Mapping) and isinstance(note.get(k), str)}
    stage = Stage.parse({**result, "stage": value.get("stage"), "actionIntent": event}, characters)
    if stage != Stage():
        result["stage"] = stage.as_dict()
    if value.get("shortInsert") is True and MIN_INSERT_SECONDS <= duration < MIN_SHOT_SECONDS:
        result["shortInsert"] = True
    if not stage.duel and not result.get("actionIntent"):
        for key in ("startContact", "endContact"):
            if (contact := contact_state(value.get(key), characters)) is not None:
                result[key] = contact
    raw_beats = value.get("beats")
    if not isinstance(raw_beats, list):
        return result
    beats = []
    previous_end = 0.0
    pending = set()
    interactions = {i for i, b in enumerate(raw_beats, 1) if isinstance(b, Mapping) and b.get("interaction")}
    if dropped_exchanges is not None:
        pending = {i for i, b in enumerate(raw_beats, 1) if isinstance(b, Mapping) and b.get("exchange")}
    for index, beat in enumerate(raw_beats[:12], 1):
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
        # Expand paired choreography once into the existing shot contract. A written
        # action takes priority, and a missing partner never implies a hit.
        pair = beat.get("exchange")
        if (stage.duel and "action" not in fields
                and (beat.get("keyAction") is True or beat.get("phase") in ("prepare", "commit", "react", "settle"))
                and isinstance(pair, list) and len(pair) == 2
                and all(isinstance(p, str) and 0 < len(p.strip()) <= 120 for p in pair)):
            clauses = [p.strip() if p.strip().startswith(actor) else actor + p.strip()
                       for actor, p in zip(stage.duel, pair)]
            if sum(map(len, clauses)) < 300:
                fields["action"] = "，".join(clauses)
                beat = {**beat, "action": fields["action"]}
        speaker, line = beat.get("speaker"), beat.get("line")
        if isinstance(speaker, str) and speaker.strip() in characters and isinstance(line, str) and line.strip():
            fields.update(speaker=speaker.strip(), line=line.strip())
            delivery = beat.get("delivery")
            if isinstance(delivery, str) and 0 < len(delivery.strip()) <= 40 and len(delivery.splitlines()) == 1:
                fields["delivery"] = delivery.strip()
        if fields:
            if fields.get("action") and beat.get("keyAction") is True:
                fields["keyAction"] = True
            if fields.get("action"):
                pending.discard(index)
                fields.update(BeatCue.parse(beat, stage, result, characters).as_dict())
                if fields.get("interaction"):
                    interactions.discard(index)
            beats.append({"startSec": start, "endSec": end, **fields})
            previous_end = end
    if dropped_exchanges is not None:
        dropped_exchanges.extend(sorted(pending))
    if dropped_interactions is not None:
        dropped_interactions.extend(sorted(interactions))
    # An ambiguous marker must not bias sampling toward an arbitrary action.
    for key in ("keyAction", "speed", "focus", "track"):
        if sum(key in beat for beat in beats) > 1:
            for beat in beats:
                beat.pop(key, None)
                if key == "keyAction":
                    beat.pop("tempo", None)
                    beat.pop("impact", None)
    if beats:
        result["beats"] = beats
        mark = value.get("moveOnBeat")
        if (type(mark) is int and len(beats) == len(raw_beats) and 1 <= mark <= len(beats)
                and beats[mark - 1].get("action")):
            result["moveOnBeat"] = mark
    return result


def first_frame_prompt(original: str, direction: Mapping[str, Any] | None = None) -> str:
    state = str((direction or {}).get("startState") or "")
    holding = holding_caption((direction or {}).get("startHoldings"))
    contact = contact_caption((direction or {}).get("startContact"))
    return "\n".join(part for part in (original, f"首帧状态：{state}" if state else "", FIRST_FRAME_RULES,
                                       f"开场接触：{contact}。" if contact and contact not in state else "",
                                       f"开场持物以此为准：{holding}。" if holding else "") if part)


def sound_cues(shot: Mapping[str, Any]) -> list[dict]:
    return [{"shotId": shot.get("shotId", ""), "startSec": beat["startSec"], "endSec": beat["endSec"], "sound": beat["sound"]}
            for beat in (shot.get("direction") or {}).get("beats", []) if beat.get("sound")]


def timed_beats(shot: Mapping[str, Any], seconds: float) -> list[dict]:
    """Map authored beat timing to the duration of the selected rendering backend."""
    planned = shot.get("durationSec")
    if type(planned) not in (int, float) or not 0 < planned or not isfinite(planned):
        return []
    return motion_segment(shot, seconds).beats()


def motion_segment(shot: Mapping[str, Any], seconds: float, *, direction=None) -> Segment:
    """Normalize the legacy optional fields once before entering the strict motion IR."""
    planned = shot.get("durationSec", seconds)
    cast = tuple(shot.get("characters") or ())
    d = direction if direction is not None else normalize_direction(shot.get("direction"), planned, cast)
    stage = Stage.parse(d, cast)
    beats = tuple(Beat(b["startSec"], b["endSec"], b.get("action", ""), b.get("speaker", ""),
                       b.get("line", ""), b.get("sound", ""), key_action=b.get("keyAction", False),
                       cue=BeatCue.parse(b, stage, d, cast), delivery=b.get("delivery", ""))
                  for b in d.get("beats", ()))
    return Segment(MotionShot(
        shot_id=shot.get("shotId") or "single", scene_id=shot.get("sceneId") or "",
        duration=planned, beats=beats, characters=cast, opening=d.get("startState", ""),
        ending=d.get("endState", ""), event=d.get("actionIntent", ""),
        formation=d.get("formation", ""), stage=stage,
        framing=shot.get("shotSize") or "", movement=shot.get("cameraMovement") or "",
        cut_on_action=shot.get("cutOnAction") is True), seconds)


def video_prompt(original: str, shot: Mapping[str, Any], *, seconds: float, native_audio: bool = False,
                 first_frame: bool = True, anchored: bool = False, beats=None, cue=None, referenced=False,
                 recovery=None, interval=None, lean=False, framing="", shared_style=False) -> str:
    from little_crew.agent.shot_motion import PATHS, motion_cue
    from little_crew.agent.shot_staging import beat_cue, performance_details, opening_cue, stage_for, style_cue, visible_duel
    from little_crew.ir.shot_lexicon import amplitude_prompt, angle_prompt, special_prompt
    from little_crew.ir.visual_language import (
        COLOR_PRESETS, LIGHTING_PRESETS, color_fragment, lighting_fragment, style_fragment,
    )

    direction = shot.get("direction") or {}
    if beats is None:
        beats = timed_beats(shot, seconds)
    spoken = any(b.get("line") for b in beats)
    rules = VIDEO_RULES if first_frame else VIDEO_RULES.replace("参考首帧和本镜初态", "本镜初态")
    if anchored:
        rules = "保持人物身份、服饰、道具和光线连续。"
    if recovery:
        # A performance marker alone does not establish contact. Prefer a written
        # physical response to another generic instruction about body mechanics.
        rules = ("保持人物、道具和光线连续。" if anchored else
                 "从" + ("参考首帧和" if first_frame else "") + "本镜初态连续演到镜末，保持人数、身份、服装、伤损、持物手和空间光线。")
        if not any(b.get("impact") for b in beats):
            rules += "承力即卸力，重心随势转移。" if direction.get("actionIntent") else "重心随动作连续转移。"
    elif visible_duel(shot):
        rules = rules.replace("听者保持自然反应", "双方动作衔接清楚")
    elif not spoken:
        rules = rules.replace("，听者保持自然反应", "")
    if lean and not recovery and not visible_duel(shot):
        rules = "保持人物身份、服饰、持物和空间连续。"
    elif visible_duel(shot) and beats and not (first_frame or referenced or recovery or shot.get("manualMotion")):
        rules = "按节拍承接双方动作，保持身份、服饰和光线连续，避免肢体穿插。"
    lines = [original] if interval else [original, f"【本镜 {seconds:g} 秒】", rules]
    if framing:
        lines.append("景别：" + framing)
    if not anchored and (props := shot_prop_refs(shot)):
        lines.append(("维持首帧中" if first_frame else "维持") + "这些道具的形制与材质，按剧情动作改变状态：" + "、".join(row["prop"] for row in props))
    if not anchored and (angle := shot.get("cameraAngle")):
        lines.append("机位角度：" + angle_prompt(angle, language="zh", direction=direction))
    if not anchored and float(shot.get("angleDeg") or 0) > 0:
        lines.append(f"角度数值：{float(shot['angleDeg']):g}°")
    if not anchored and shot.get("lensMm") not in (None, ""):
        lines.append(f"焦距：{int(shot['lensMm'])}mm")
    if not anchored and (lighting := shot.get("lighting")):
        lines.append("灯光：" + (LIGHTING_PRESETS.get(lighting, {}).get("label") or lighting_fragment(lighting)))
    light = flow_fields(direction, shot.get("characters") or ()).get("lightCue")
    if light and not shot.get("manualMotion") and light not in original:
        lines.append("光线变化：" + light)
    if not anchored and (color := shot.get("colorPreset")):
        # The image presets also describe light sources (e.g. sunlight for warm gold).
        # The shot's light cue and time of day are authoritative here.
        lines.append("色彩：" + (COLOR_PRESETS.get(color, {}).get("label") or color_fragment(color)))
    if not anchored and not shared_style and (style := shot.get("stylePreset")):
        lines.append("画风：" + style_fragment(style))
    if cue is None:
        cue = motion_cue(shot, beats, seconds, referenced=referenced)
    if not first_frame and not referenced and (opening := opening_cue(shot)):
        lines.append("开场调度：" + opening)
    if not shot.get("manualMotion") and not referenced:
        eye = direction.get("eyeline") or {}
        side = {"left": "左", "right": "右"}.get(eye.get("side"))
        actor, target = eye.get("character"), eye.get("target")
        if (side and actor in (shot.get("characters") or ()) and isinstance(target, str) and target
                and actor != target and shot.get("cameraAngle") != "pov"):
            where = "画外" if eye.get("visibility") == "out" else "画面"
            lines.append(f"开场视线：{actor}看向{where}{side}侧的{target}。")
    if not referenced and not shot.get("manualMotion"):
        if travel := stage_for(shot).travel:
            lines.append(travel[0] + ("向画左移动" if travel[1] == "left" else "向画右移动"))
        if style_hint := style_cue(shot, beats):
            lines.append("表演：" + style_hint)
    if cue:
        rhythm = "；" + cue["rhythm"] if cue["rhythm"] else ""
        offset = interval[0] if interval else 0
        start, end = offset + cue["startSec"], offset + cue["endSec"]
        if offset:
            cue = {**cue, "startSec": start, "endSec": end}
        before = f"{offset:g}–{start:g} 秒稳住机位；" if start > offset else ""
        path = cue["path"]
        if lean and cue.get("move") == "static" and path == PATHS["static"]:
            path = "锁定机位和焦距"
        lines.append(f"主运镜：{before}{start:g}–{end:g} 秒，{path}{rhythm}。")
    if (special := shot.get("special")) and special != cue.get("move"):
        lines.append("特殊镜头：" + special_prompt(special, language="zh"))
    amplitude = shot.get("motionAmplitude")
    if amplitude and not (lean and amplitude == "medium"):
        if amplitude == "small" and (lean or cue.get("move") not in (None, "static")):
            lines.append("表演幅度：细微")
        else:
            lines.append("动态幅度：" + amplitude_prompt(amplitude, language="zh"))
    opening = direction.get("startState") or ""
    if opening and opening not in original.splitlines():
        lines.append("起始状态：" + opening)
    if mark := performance_marks(shot, opening=True, paired=bool(interval and interval[0] > 0)):
        lines.append(mark)
    initial = contact_caption(direction.get("startContact"))
    final = contact_caption(direction.get("endContact"))
    if initial and initial not in opening:
        lines.append(("开场与镜末接触：" if initial == final else "开场接触：") + initial)
    for beat in beats:
        before = f"{beat['speaker']}：「{beat['line']}」" if beat.get("line") else ""
        if native_audio and before and beat.get("delivery"):
            before = f"（{beat['delivery']}）" + before
        sound = f"声音：{beat['sound']}" if native_audio and beat.get("sound") else ""
        annotation = beat_cue(beat, shot, cue, referenced=referenced)
        action = (annotation + "，" if annotation else "") + beat.get("action", "")
        if detail := performance_details(beat, shot):
            action = action.rstrip("。，") + "，" + detail
        parts = "。".join(part for part in (action, before, sound) if part)
        if parts:
            lines.append(f"{beat['startSec']:g}–{beat['endSec']:g} 秒：{parts}")
    if direction.get("endState"):
        lines.append("结束状态：" + direction["endState"])
    if mark := performance_marks(shot, opening=False):
        lines.append(mark)
    if final and (final != initial or initial in opening) and final not in (direction.get("endState") or ""):
        lines.append("镜末接触：" + final)
    for key, label in (("startHoldings", "开场"), ("endHoldings", "结束")):
        if holding := holding_caption(direction.get(key)):
            lines.append(f"{label}持物以此为准：{holding}。")
    if native_audio:
        if not interval:
            if spoken:
                lines.append(DIALOGUE_RULES)
            lines.append(SOUND_RULES)
        if direction.get("music"):
            lines.append("指定配乐：" + direction["music"])
    return "\n".join(part for part in lines if part)
