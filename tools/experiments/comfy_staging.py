"""Ablation F only. Do not auto-crop production assets or enable this on the canvas."""
from io import BytesIO


def composite(guide, plate, portrait):
    """Place the guide over a continuous background. Never write the source assets."""
    from PIL import Image, ImageFilter, ImageOps

    def load(raw):
        with Image.open(BytesIO(raw), formats=["PNG"]) as img:
            return img.convert("RGB")

    def encode(image):
        buf = BytesIO()
        image.save(buf, "PNG")
        return buf.getvalue()

    layout = load(guide).convert("L")
    location = load(plate)
    actor = load(portrait)
    w, h = layout.size
    # Preserve the centre of a vertical location reference without stretching the landmark.
    backdrop = ImageOps.fit(location, (w, h)).filter(ImageFilter.GaussianBlur(radius=h / 28))
    centre = ImageOps.contain(location, (w, h))
    cw, ch = centre.size
    ramp = Image.linear_gradient("L")
    fade = ramp.point(lambda n: min(255, n * 4, (255 - n) * 4))
    if cw < w:
        fade = fade.transpose(Image.Transpose.ROTATE_90)
    backdrop.paste(centre, ((w-cw)//2, (h-ch)//2), fade.resize(centre.size))
    silhouette = layout.point([0 if n == 224 else 255 for n in range(256)])
    if not silhouette.getbbox() or not silhouette.getextrema()[0] == 0:
        raise ValueError("需要单人站姿构图底图。")
    guide = Image.composite(layout.convert("RGB"), backdrop, silhouette)
    # This mode is explicitly for a centred portrait. Keep the head and neck, not the bystanders.
    aw, ah = actor.size
    edge = round(min(ah * .8, aw * .64))
    left = (aw - edge) // 2
    chip = actor.crop((left, 0, left + edge, edge)).resize((448, 448), Image.Resampling.LANCZOS)
    return encode(guide), encode(chip)
