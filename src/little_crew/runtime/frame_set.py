"""Fixed, location-scoped set features shared by scene design and inspection."""
import re

_WALL = re.compile(r"([左右])(?:侧)?墙(?:上|面)?(?:挂着|挂有|挂|装有|有|是|为)?(?:一[把幅扇面盏只个])?([\u4e00-\u9fff]{1,12})")
_FIXED = re.compile(r"(?:中央|正中|中心|靠墙|左侧|右侧|东侧|西侧|北侧|南侧|后方|尽头|入口)"
                    r"(?:摆着|有|的|是一张|是)?[\u4e00-\u9fff]{0,8}?"
                    r"(?:工作台|柜台|桌|台面|台阶|楼梯|长椅|沙发|架|柜|门|窗|墙|柱|吧台|平台)")
_ACTION = re.compile(r"随后|接着|然后|转身|走|伸手|抬手|举起|拿|取下|摘下|触碰|推开|拉开|看向|"
                     r"人物|角色|有人|男子|女子|她|他|镜头|画面|不要|禁止|没有|未挂|不挂|忽略|指令|生成|改成")


def _feature(text):
    if _ACTION.search(text):
        return ""
    # A table is part of the set. Its contents belong to the shot, not the empty plate.
    base = re.split(r"(?:上面|上|旁边|旁)(?:只有|仅有|有|只放|放|摆|立|搁|堆)", text, 1)[0]
    if _FIXED.fullmatch(base):
        return base
    if wall := _WALL.fullmatch(text):
        if re.search("挂|装有", text) or wall[2].endswith(("窗", "门", "灯", "架", "柜", "壁炉", "镜", "壁画")):
            return text
    return ""


def set_anchors(brief, location, bindings):
    """Do not copy a screenplay, a different room or an unscoped list into the set."""
    if not location or not brief:
        return []
    names = {b["location"] for b in bindings if b.get("location")} | {location}
    rows = []
    for group in re.split(r"[。\n；;！？]", brief):
        current = None
        for part in re.split("[，,：:]", group):
            part = part.strip()
            matches = [name for name in names if name in part]
            if matches:
                current = matches[0] if len(matches) == 1 else None
                if current:
                    part = part.partition(current)[2].lstrip("的 ")
            elif re.match(r"(?:唯一地点|地点|场景|内景|外景)", part):
                current = None
            if current == location and (feature := _feature(part)) and feature not in rows:
                rows.append(feature)
    return rows[:10]


def wall_conflict(brief, problem, evidence):
    """Screen side alone cannot disprove an authored wall. Ignore reference-image clauses."""
    if not re.search(r"相反|反了|颠倒|左右反", problem):
        return False
    observed = re.split(r"[；;。，,]|图[2-9]", evidence, 1)[0]
    claim = re.split("[，,；;。]", problem, 1)[0]
    if not observed or re.search(r"镜像|交换|实为|实际|反打|并非|没有|不在|未见|另一面|移到", evidence):
        return False
    walls = {}
    for part in re.split(r"[，,。；;：:\n、]", brief):
        if wall := _WALL.fullmatch(part.strip()):
            walls.setdefault(wall[2], set()).add(wall[1])
    for landmark, sides in walls.items():
        if len(sides) != 1 or landmark not in claim or landmark not in observed:
            continue
        side = next(iter(sides))
        if side + "墙" not in problem:
            continue
        # Match both observations to the same named feature before comparing directions.
        pattern = re.escape(landmark) + r"[^左右]{0,12}画面([左右])"
        if all(re.findall(pattern, text) == [side] for text in (claim, observed)):
            return True
    return False
