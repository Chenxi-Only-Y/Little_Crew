"""确定性视觉语言词库：角度/灯光/色彩/画风/焦距/运镜组合。"""
from __future__ import annotations

from typing import Any

ANGLE_PRESETS: dict[str, dict[str, Any]] = {
    "bird_eye_90": {"label": "大俯拍", "deg": 90, "prompt": "overhead 90 degrees, looking straight down"},
    "high_45": {"label": "俯拍45°", "deg": 45, "prompt": "high angle 45 degrees"},
    "eye_level": {"label": "平视", "deg": 0, "prompt": "eye level, neutral"},
    "low_40": {"label": "仰拍30-45°", "deg": 40, "prompt": "low angle 30-45 degrees"},
    "worm_90": {"label": "大仰拍贴地", "deg": 90, "prompt": "worm's-eye view, ground level looking up"},
    "dutch_20": {"label": "荷兰角20°", "deg": 20, "prompt": "dutch angle 20 degrees, tilted horizon"},
}

LIGHTING_PRESETS: dict[str, dict[str, str]] = {
    "front": {"label": "顺光", "prompt": "frontal flat lighting, everything visible"},
    "side_45": {"label": "侧光45°", "prompt": "side light 45 degrees, one side bright one side dark"},
    "rembrandt_45": {"label": "伦勃朗侧后45°", "prompt": "Rembrandt lighting, side-back 45 degrees, triangle under eye"},
    "backlit": {"label": "逆光轮廓", "prompt": "backlight, rim light silhouette"},
    "top": {"label": "顶光", "prompt": "top light from directly above, eye sockets shadowed"},
    "bottom": {"label": "底光", "prompt": "underlighting from below, upward shadows"},
}

COLOR_PRESETS: dict[str, dict[str, Any]] = {
    "warm_gold": {"label": "暖金调", "prompt": "warm golden tones, nostalgic sunlight",
                  "temperature": "warm", "saturation": "medium", "contrast": "soft"},
    "neutral": {"label": "中性写实", "prompt": "neutral realistic color, natural",
                "temperature": "neutral", "saturation": "medium", "contrast": "medium"},
    "cool_cyan": {"label": "冷青调", "prompt": "cool cyan tones, distant and cold",
                  "temperature": "cool", "saturation": "medium", "contrast": "medium"},
    "premium_gray": {"label": "高级灰", "prompt": "desaturated premium gray, low saturation",
                     "temperature": "neutral", "saturation": "low", "contrast": "low"},
    "ink_cyan": {"label": "单色墨青", "prompt": "monochrome ink cyan, ink-wash feeling",
                 "temperature": "cool", "saturation": "low", "contrast": "high"},
    "blood_red": {"label": "血红高饱和", "prompt": "blood red high saturation, oppressive",
                  "temperature": "warm", "saturation": "high", "contrast": "high"},
}

STYLE_PRESETS: dict[str, dict[str, str]] = {
    "guoman_3d": {"label": "3D 半写实国漫", "prompt": "3D 半写实国漫，东方人物造型，细腻皮肤与织物质感，电影级立体光影"},
    "game_cg": {"label": "次世代游戏CG", "prompt": "next-gen game CG, high-poly 3D, realistic fabric, cinematic lighting, 8K"},
    "anime_3d": {"label": "二次元三维漫剧", "prompt": "3D anime render, soft cartoon materials, stylized hair, rim light"},
    "live_action": {"label": "影视真人写实", "prompt": "photorealistic live action, natural skin texture, realistic lens"},
    "oil_painting": {"label": "厚重油画", "prompt": "thick oil painting, visible brush strokes, rich color layers, canvas texture"},
    "cold_cinema": {"label": "冷调电影", "prompt": "cold cinematic film, Kodak grain, muted colors, shallow depth of field"},
    "jp_healing": {"label": "日系治愈胶片", "prompt": "Japanese healing film, soft backlight, low saturation, grainy"},
    "dunhuang": {"label": "敦煌壁画", "prompt": "Dunhuang mural, mineral pigments, gold linework, ancient oriental patterns"},
    "new_chinese": {"label": "新中式平涂", "prompt": "modern Chinese flat illustration, clean silhouette, muted palette"},
    "guofeng_anime": {"label": "治愈动画童话风", "prompt": "healing animation, round soft faces, warm colors, fairy-tale light"},
    "oriental_ink": {"label": "写意东方插画", "prompt": "oriental ink illustration, flowing lines, negative space, poetic"},
    "korean_webtoon": {"label": "清新淡彩韩漫", "prompt": "Korean webtoon, clean line art, low saturation pastel"},
    "retro_opera": {"label": "复古戏曲动画", "prompt": "retro Chinese opera animation, flat colors, traditional patterns"},
    "hk_film": {"label": "怀旧港式胶片", "prompt": "Hong Kong retro film, warm yellow, slight vignette, grainy"},
}

LENS_BY_SIZE: dict[str, int] = {
    "extreme_long": 24, "long": 24, "establishing": 24, "full": 35,
    "medium_full": 50, "medium": 50, "two_shot": 50, "group_shot": 50,
    "medium_close": 85, "close": 105, "reaction": 105, "extreme_close": 135,
}

MOVE_RECIPES: dict[str, dict[str, Any]] = {
    "opening_establish": {"label": "开场交代", "moves": ["pull_out", "crane_up"], "special": ""},
    "emotion_burst": {"label": "情绪爆发", "moves": ["push_in"], "special": "slow_motion"},
    "chase": {"label": "打斗追逐", "moves": ["handheld"], "special": "whip_pan"},
    "hero_entrance": {"label": "人物出场", "moves": ["orbit", "crane_up"], "special": ""},
    "transition_cut": {"label": "转场切换", "moves": ["whip_pan"], "special": "fast_cut"},
    "ending_hold": {"label": "结尾留白", "moves": ["pull_out"], "special": "slow_motion"},
}


def _canon(table: dict, value: Any) -> str:
    key = str(value or "").strip()
    if not key:
        return ""
    if key in table:
        return key
    lowered = key.lower()
    for name, entry in table.items():
        if name.lower() == lowered or entry.get("label") == key or entry.get("title") == key:
            return name
    raise ValueError(f"未知视觉语言项：{key}")


def canonical_angle(value: Any) -> str:
    return _canon(ANGLE_PRESETS, value)


def canonical_lighting(value: Any) -> str:
    return _canon(LIGHTING_PRESETS, value)


def canonical_color(value: Any) -> str:
    return _canon(COLOR_PRESETS, value)


def canonical_style(value: Any) -> str:
    return _canon(STYLE_PRESETS, value)


def canonical_recipe(value: Any) -> str:
    return _canon(MOVE_RECIPES, value)


def _fragment(table: dict, value: Any, canonical) -> str:
    key = canonical(value) if value else ""
    return table[key]["prompt"] if key else ""


def angle_fragment(value: Any, *, language: str = "zh") -> str:
    key = canonical_angle(value) if value else ""
    if not key:
        return ""
    entry = ANGLE_PRESETS[key]
    return f"{entry['label']}（{entry['deg']}°）：{entry['prompt']}" if language == "zh" else entry["prompt"]


def lighting_fragment(value: Any, *, language: str = "zh") -> str:
    return _fragment(LIGHTING_PRESETS, value, canonical_lighting)


def color_fragment(value: Any, *, language: str = "zh") -> str:
    return _fragment(COLOR_PRESETS, value, canonical_color)


def style_fragment(value: Any) -> str:
    return _fragment(STYLE_PRESETS, value, canonical_style)


def lens_for_size(size: Any) -> int:
    return LENS_BY_SIZE.get(str(size or ""), 50)


def recipe_fragment(value: Any) -> str:
    key = canonical_recipe(value) if value else ""
    if not key:
        return ""
    entry = MOVE_RECIPES[key]
    moves = " + ".join(entry["moves"])
    special = f" + {entry['special']}" if entry.get("special") else ""
    return f"{entry['label']}：{moves}{special}"


def visual_bible_text(style_preset: Any = "", lighting: Any = "", color_preset: Any = "",
                      extra: str = "") -> str:
    """把项目/节点视觉圣经压成一行提示词；未知值静默跳过。"""
    parts = []
    for value, fn in ((style_preset, style_fragment),
                      (lighting, lighting_fragment),
                      (color_preset, color_fragment)):
        try:
            text = fn(value) if value else ""
        except ValueError:
            text = ""
        if text:
            parts.append(text)
    if extra:
        parts.append(str(extra))
    return "；".join(parts)
