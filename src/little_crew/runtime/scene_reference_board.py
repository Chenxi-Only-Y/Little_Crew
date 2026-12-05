"""Compose the scene reference board from an original, a plan and a camera grid."""
from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image, ImageDraw, ImageFont, ImageOps

from little_crew.runtime.node_workflow_media import publish_media


def compose_scene_reference(root: Path, original: Path, plan: Path, grid: Path) -> str:
    width, height, gap, line, caption = 2048, 1152, 24, 2, 32
    gray = (236, 235, 233)
    left_width = (width - gap) // 3
    right_x = left_width + gap
    column_width = (width - right_x - line) // 2
    row_height = (height - line) // 2
    board = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(board)
    for candidate in ("msyh.ttc", "simhei.ttf", "NotoSansCJK-Regular.ttc"):
        try:
            font = ImageFont.truetype(candidate, 19)
            labels = ("俯视空间结构图", "01 正面全景", "02 右侧全景", "03 背面全景", "04 高位鸟瞰")
            break
        except OSError:
            continue
    else:
        font = ImageFont.load_default()
        labels = ("FLOOR PLAN", "01 FRONT", "02 RIGHT", "03 REVERSE", "04 HIGH ANGLE")

    def tile(image: Image.Image, x: int, y: int, w: int, h: int, label: str, *, on_top: bool = False):
        board.paste(ImageOps.pad(image, (w, h - caption), method=Image.Resampling.LANCZOS, color=gray),
                    (x, y + caption if on_top else y))
        label_y = y if on_top else y + h - caption
        draw.rectangle((x, label_y, x + w - 1, label_y + caption - 1), fill=gray)
        draw.text((x + 12, label_y + caption // 2), label, fill=(38, 42, 44), font=font, anchor="lm")

    with Image.open(original) as first, Image.open(plan) as top, Image.open(grid) as angles:
        top_view = ImageOps.exif_transpose(top).convert("RGB")
        camera_grid = ImageOps.exif_transpose(angles).convert("RGB")
        x_mid, y_mid = camera_grid.width // 2, camera_grid.height // 2
        if min(x_mid, y_mid) < 2:
            raise ValueError("四机位图尺寸过小，无法拆成四格")
        tile(top_view, 0, 0, left_width, height, labels[0], on_top=True)
        views = (
            ImageOps.exif_transpose(first).convert("RGB"),
            camera_grid.crop((x_mid + 1, 0, camera_grid.width, y_mid - 1)),
            camera_grid.crop((0, y_mid + 1, x_mid - 1, camera_grid.height)),
            camera_grid.crop((x_mid + 1, y_mid + 1, camera_grid.width, camera_grid.height)),
        )
        for index, view in enumerate(views):
            row, column = divmod(index, 2)
            x = right_x + column * (column_width + line)
            y = row * (row_height + line)
            tile(view, x, y, column_width if not column else width - x, row_height, labels[index + 1])

    with TemporaryDirectory(dir=root) as directory:
        path = Path(directory) / "scene-reference.png"
        board.save(path)
        return publish_media(root, path, ".png")
