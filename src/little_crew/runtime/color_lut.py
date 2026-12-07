"""按色彩预设生成 .cube LUT，供 FFmpeg lut3d 统一成片调色。"""
from __future__ import annotations

from pathlib import Path

SIZE = 17

#: (r 增益, g 增益, b 增益, 去饱和比例, 对比度, 提亮)
_PRESETS: dict[str, tuple[float, float, float, float, float, float]] = {
    "neutral": (1.0, 1.0, 1.0, 0.0, 1.0, 0.0),
    "warm_gold": (1.10, 1.03, 0.86, 0.05, 0.94, 0.02),
    "cool_cyan": (0.85, 1.02, 1.12, 0.05, 1.04, 0.0),
    "premium_gray": (1.0, 1.0, 1.0, 0.82, 0.90, 0.01),
    "ink_cyan": (0.82, 1.0, 1.05, 0.88, 1.16, -0.01),
    "blood_red": (1.22, 0.84, 0.84, 0.08, 1.18, 0.0),
}


def write_cube(path: Path, preset: str) -> Path:
    key = str(preset or "neutral").strip().lower()
    if key not in _PRESETS:
        raise ValueError(f"未知色彩预设：{preset}")
    gain_r, gain_g, gain_b, desat, contrast, lift = _PRESETS[key]
    lines = ["LUT_3D_SIZE 17", "DOMAIN_MIN 0 0 0", "DOMAIN_MAX 1 1 1"]
    for b in range(SIZE):
        for g in range(SIZE):
            for r in range(SIZE):
                red, green, blue = r / (SIZE - 1), g / (SIZE - 1), b / (SIZE - 1)
                luma = 0.2126 * red + 0.7152 * green + 0.0722 * blue
                red = red * (1 - desat) + luma * desat
                green = green * (1 - desat) + luma * desat
                blue = blue * (1 - desat) + luma * desat
                red = (red * gain_r - 0.5) * contrast + 0.5 + lift
                green = (green * gain_g - 0.5) * contrast + 0.5 + lift
                blue = (blue * gain_b - 0.5) * contrast + 0.5 + lift
                lines.append(f"{min(1, max(0, red)):.6f} {min(1, max(0, green)):.6f} {min(1, max(0, blue)):.6f}")
    path.write_text("\n".join(lines) + "\n", encoding="ascii")
    return path
