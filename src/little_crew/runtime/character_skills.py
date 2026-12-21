"""Opt-in casting cards and a closed, single-character four-view compiler."""
from __future__ import annotations

from functools import lru_cache
import json
from pathlib import Path
import re

from little_crew.config import repo_root

MODES = ("design", "clean", "dream")
_CHOICES = ("请先选一个角色方向，再补充到角色设定中。"
            "① 清透灵秀 · 椭圆脸、清亮眉眼、轻薄叠穿  "
            "② 冷艳贵气 · 利落下颌、上挑眼、立领长衣  "
            "③ 鲜活时尚 · 菱形脸、饱满唇峰、短夹克")
_FACES = {"EA_SHARP": (3, 1, 1, 1), "EA_CLEAR": (5, 2, 2, 2),
          "LINEAR": (1, 6, 5, 5), "HEART": (2, 4, 2, 2),
          "SCULPTED": (6, 3, 3, 3), "DIAMOND": (4, 5, 6, 4)}
_FACE_PARTS = ("contour", "eyes", "nose", "lips")
_STYLE = ("hair", "build", "top", "silhouette", "palette", "shoes", "accessory")
_ENUMS = {"gender": ("MALE", "MALE_EA", "MALE_WESTERN", "FEMALE"),
          "contrast": ("CLEAR", "RICH"), "profile": ("FRESH", "COOL", "VIVID")}
_WORD = re.compile(r"[A-Za-z0-9]+(?:[-':][A-Za-z0-9]+)*")


@lru_cache
def _resource(relative: str) -> str:
    root = Path(__file__).with_name("skills")
    if not root.is_dir():
        root = repo_root() / "contracts" / "skills"
    return (root / relative).read_text(encoding="utf-8").strip()


@lru_cache
def _blocks() -> dict:
    return json.loads(_resource("character-four-view/references/blocks.json"))


def _english(value, key):
    if (not isinstance(value, str) or not re.search("[a-zA-Z]", value)
            or not re.fullmatch(r"""[a-zA-Z0-9 ,.'’"\-–—:;()]+""", value)
            or re.search(r"\b(?:BEGIN|END|MEDIUM|STYLING|CASTING|PROFILE|TBD|TODO)\b", value)
            or re.search(r"\b(?:placeholder|either|or)\b", value, re.I)):
        raise ValueError(f"角色字段 {key} 需要确定的英文描述，请修订角色设定。")
    return value.strip().rstrip(". ")


def _structure(card: dict) -> tuple:
    face = card.get("face")
    if isinstance(face, str) and face in _FACES:
        return _FACES[face]
    if isinstance(face, list) and len(face) == 4 and all(
        type(i) is int and 1 <= i <= len(_blocks()[part]) for i, part in zip(face, _FACE_PARTS)
    ):
        return tuple(face)
    raise ValueError("请为角色选择有效的骨相方案或四项独立五官。")


def _check_card(card: dict) -> None:
    if type(card.get("age")) is not int or not 18 <= card["age"] <= 120:
        raise ValueError("美型角色包仅适用成年人物，请核对数字年龄或改用常规设定。")
    for key, options in _ENUMS.items():
        if card.get(key) not in options:
            raise ValueError(f"角色设定缺少有效的 {key} 单选项。")
    _structure(card)
    for key in ("identity", "genre", "iris", "skin"):
        _english(card.get(key), key)
    style = card.get("styling")
    if not isinstance(style, dict) or set(style) - set(_STYLE) or type(card.get("uniform", False)) is not bool:
        raise ValueError("请核对角色造型与制服字段。")
    for key in _STYLE:
        if key != "accessory" or style.get(key, "") != "":
            _english(style.get(key), key)
    if re.search(r"\b(?:and|plus|with)\b.*\b(?:necklace|bracelet|earrings?|brooch|ring|pendant|watch)\b",
                 style.get("accessory", ""), re.I):
        raise ValueError("角色造型只保留一处配饰焦点。")
    if not 60 <= len(_WORD.findall(_styling(card))) <= 120:
        raise ValueError("造型段应为 60–120 个英文词，请只修订角色设定。")


def _styling(card):
    return " ".join(card["styling"][key].strip().rstrip(". ") + "." for key in _STYLE if card["styling"].get(key))


def check_batch(cards: list[dict]) -> None:
    for index, card in enumerate(cards):
        _check_card(card)
        for other in cards[:index]:
            if card["gender"].startswith("MALE") != other["gender"].startswith("MALE"):
                continue
            if sum(a != b for a, b in zip(_structure(card), _structure(other))) < 3:
                raise ValueError(f"{card['name']} 与 {other['name']} 骨相过近，请区分至少三项五官结构。")
            if card.get("uniform") and other.get("uniform"):
                continue
            def axis(row, key):
                return set(_WORD.findall(row["styling"][key].lower())) - {"a", "an", "the", "is", "wears", "she", "he"}
            if sum(axis(card, key) != axis(other, key) for key in ("top", "silhouette", "palette")) < 2:
                raise ValueError(f"{card['name']} 与 {other['name']} 造型过近，请区分领口、廓形、配色材质中至少两项。")


def compile_prompt(card: dict, mode: str, *, references=0, identity=False) -> str:
    _check_card(card)
    if mode not in ("clean", "dream"):
        raise ValueError("请选择清透或梦幻光学。")
    if identity and not references:
        raise ValueError("沿用身份需要绑定已确认的角色参考图。")
    b = _blocks()
    gender = card["gender"]
    person = "woman" if gender == "FEMALE" else "man"
    casting = (f"A {card['age']}-year-old {person} in a {card['genre'].strip().rstrip('.')} production. "
               + card["identity"].strip().rstrip(".") + ".")
    if identity:
        casting += " Preserve the identity and distinctive facial features of the person in the first reference."
    if references > int(identity):
        casting += " Use the remaining references for aesthetic cues only, without copying their identities." if identity else (
            " Use references for aesthetic cues only, without copying their identities.")
    face = card["face"]
    face_text = b["FACE_" + face] if isinstance(face, str) else "Facial architecture: " + " ".join(
        b[key][i - 1] for key, i in zip(_FACE_PARTS, face))
    branch = mode.upper()
    blocks = [
        b["MEDIUM"], casting, b["BEAUTY_FLOOR"], b[gender], face_text,
        f"The iris color is {_english(card['iris'], 'iris')}. " + b["EYE_LUSTRE"],
        b["CONTRAST_" + card["contrast"]], b["PROFILE_" + card["profile"]], _styling(card),
        b["WARDROBE_LOCK"], b["MATERIAL_FINISH"],
        b["SKIN"].removesuffix("Luminously cool white complexion.") + _english(card["skin"], "skin") + ".",
        b["MAKEUP_EA_MALE" if gender == "MALE_EA" else "MAKEUP"],
        b["OPTICS_" + branch], b["WHITE_LIGHT_" + branch], b["WHITE_SHEET"], b["NEGATIVE"],
    ]
    if mode == "clean":
        blocks.append(b["BACKLIGHT_GUARD"])
    prompt = "\n\n".join(blocks)
    count = len(_WORD.findall(prompt))
    if not 850 <= count <= 1100 or any(prompt.count(block) != 1 for block in blocks):
        raise ValueError(f"四视图提示词有重复模块或篇幅异常（{count} 词，要求 850–1100），请修订设定。")
    return prompt


def design(run, library: dict, script: str) -> dict:
    from little_crew.agent.roles.character_designer import character_id_for

    mode = run.node["characterSkill"]
    if mode not in MODES or not run.params.get("model"):
        raise ValueError("角色设计技能需要在角色设定中选择文本模型。")
    sheets = library["sheets"]
    names = [s["name"] for s in sheets]
    brief = (run.node.get("sourceText") or run.params.get("prompt") or "").strip()
    if re.fullmatch(r"(?:请|给我|帮我|画|设计|生成|一个|一位|个|位|的|\s)*(?:帅哥|美女)[。！! ]*", brief or script):
        raise ValueError(_CHOICES)
    facts = "\n".join((brief, run.node.get("creationBrief") or "", script))
    if mode == "dream" and re.search(r"(?:不要|不允许|无|排除|禁止|避免)(?:任何|强|明显)?(?:逆光|背光|光晕)", facts):
        mode = "clean"
    guide = _resource("character-design/SKILL.md").split("---", 2)[-1]
    task = dict(names=names, instructions=brief, brief=run.node.get("creationBrief"),
                script=script, art=(run.payload.get("art.bible") or {}).get("throughLine"))
    reply = run.design_json(guide + "\n" + _resource("character-design/references/design.md")
                            + "\n本轮只提交定妆卡。素材数据如下\n" + json.dumps(task, ensure_ascii=False))
    if not isinstance(reply, dict) or reply.get("clarify"):
        raise ValueError(_CHOICES)
    rows = reply.get("designs")
    if not isinstance(rows, list) or not rows or any(not isinstance(r, dict) or not isinstance(r.get("name"), str)
                                                      or not r["name"].strip() for r in rows):
        raise ValueError("角色设计师没有返回完整定妆卡。")
    by_name = {r["name"].strip(): r for r in rows}
    if len(rows) != len(by_name) or (names and set(names) != set(by_name)):
        raise ValueError("定妆卡与角色名单不一致，请检查漏人、重名或多余人物。")
    check_batch(rows)
    result = []
    for sheet in sheets or [{"name": n, "characterId": character_id_for(n), "kind": "character.sheet",
                             "aliases": [], "scenes": [], "notes": "", "overridden": []} for n in by_name]:
        name = sheet["name"]
        row = by_name[name]
        look = row.get("appearance")
        if not isinstance(look, str) or not look.strip():
            raise ValueError(f"缺少 {name} 的中文定妆说明。")
        evidence = [line for line in re.split(r"[。；;\n]", facts) if len(rows) == 1 or name in line]
        ages = set(re.findall(r"(?<!\d)(\d{1,3})\s*(?:周?岁|years? old|-year-old)", "\n".join(evidence), re.I))
        described_ages = re.findall(r"(?<!\d)(\d{1,3})\s*周?岁", look)
        if (len(ages) == 1 and row["age"] != int(next(iter(ages)))
                or described_ages and row["age"] not in map(int, described_ages)):
            raise ValueError(f"{name} 的定妆年龄不符合原文，请修订角色设定。")
        intent = brief if len(rows) == 1 else " ".join(s for s in evidence if name in s)
        gender_hints = set(re.findall(r"(男|女)(?:性|生|子|主角|主|士|人|青年|角色)", intent))
        if len(gender_hints) == 1 and ("女" in gender_hints) != (row["gender"] == "FEMALE"):
            raise ValueError(f"{name} 的性别与指定设定冲突，请核对。")
        card = {k: row[k] for k in ("name", "appearance", "age", "genre", "identity", "iris", "skin",
                                     "face", "styling", "uniform", *_ENUMS) if k in row}
        card.update(mode=mode, name=name)
        if mode != "design":
            compile_prompt(card, mode)
        result.append({**sheet, "appearance": {}, "promptFragment": look, "designCard": card})
    return {**library, "count": len(result), "sheets": result, "characterSkill": mode}


def render_sheet(run, sheet: dict, sheets: list[dict]) -> dict:
    from little_crew.runtime.node_workflow_media import publish_image, uploaded_images

    card = sheet["designCard"]
    if (sheet["name"] != card.get("name") or sheet.get("promptFragment") != card.get("appearance")
            or run.node.get("sourceText") or run.params.get("prompt")):
        raise ValueError("四视图只读取已校验的定妆卡。请把改动写入角色设定并重新运行设定，或切回常规出图。")
    check_batch([s["designCard"] for s in sheets if s.get("designCard")])
    images = uploaded_images(run.node)
    previous = run.payload.get("workflow.seriesReference")
    identity = bool(run.node.get("seriesAssetId") or run.node.get("characterReferenceUse") == "identity")
    if previous:
        reference = previous["value"]["image"].rsplit("/", 1)[-1]
        images = list(dict.fromkeys([reference, *images]))
        identity = True
    prompt = compile_prompt(card, card["mode"], references=len(images), identity=identity)
    image = run.image(prompt, reference_images=images or None, require_references=bool(images), four_view=True)
    details = run.generation_details[-1]
    details["stage"] = f"白底四视图 · {card['mode'].upper()} · {len(_WORD.findall(prompt))} 词"
    details["references"] = [f"图片 {i+1} · " + ("同一人物" if identity and not i else "审美参考")
                             for i in range(len(images))]
    run.providers.append("character_designer/character-four-view")
    return {"image": publish_image(run.directory(), image), "sheet": sheet,
            "fourView": {"mode": card["mode"], "identity": identity, "status": "candidate"}}
