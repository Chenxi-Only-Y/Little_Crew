"""Optional, advisory measurements for a single illustrated character and its reference sheet."""
import math
import os
from pathlib import Path

from little_crew.runtime import frame_landmarks as landmarks


def ratios(points, size):
    """Measure only visible spans. Oblique portraits use vertical proportions, never face width."""
    def xy(i):
        pt = points[i]
        return pt.x * size[0], pt.y * size[1]

    def distance(i, j):
        return math.dist(xy(i), xy(j))

    def visible(indices):
        return all(.01 < points[i].x < .99 and .01 < points[i].y < .99 for i in indices)

    if not visible((33, 263, 133, 362, 1, 152, 13)):
        return None
    left, right = distance(33, 1), distance(263, 1)
    span = distance(33, 263)
    if span < 60 or min(left, right) < .45 * max(left, right) or not max(left, right):
        return None
    # Project onto the normal of the eye line. Do not compare foreshortened horizontal distances.
    x, y = xy(33)
    dx, dy = xy(263)[0] - x, xy(263)[1] - y

    def height(i):
        a, b = xy(i)
        return ((b - y) * dx - (a - x) * dy) / span

    chin = height(152)
    if not 0 < height(1) < height(13) < chin or chin < 60:
        return None
    result = {"nose": height(1) / chin, "lip": height(13) / chin}
    if min(left, right) >= .72 * max(left, right) and visible((234, 454, 172, 397)):
        width = distance(234, 454)
        if width >= 80:
            result.update(jaw=distance(172, 397) / width, eyes=span / width,
                          eyeWidth=(distance(33, 133) + distance(362, 263)) / (2 * width))
    return span, result


def _measure(mp, model, pic, sheet):
    import numpy as np

    def detect(part):
        image = mp.Image(image_format=mp.ImageFormat.SRGB, data=np.asarray(part))
        return model.detect(image).face_landmarks

    faces = detect(pic)
    if len(faces) == 1:
        return ratios(faces[0], pic.size)
    if not sheet:
        return None
    # A turnaround sheet may have a large portrait next to multiple full-length views.
    # Require a single dominant portrait, independent of its similarity to the target.
    values = [v for f in faces if (v := ratios(f, pic.size))]
    if not faces and pic.width > 1.25 * pic.height:
        for x in (0, pic.width // 2):
            part = pic.crop((x, 0, x + pic.width // 2, pic.height))
            found = detect(part)
            if len(found) == 1 and (value := ratios(found[0], part.size)):
                values.append(value)
    values.sort(key=lambda v: -v[0])
    if values and (len(values) == 1 or values[0][0] > 1.8 * values[1][0]):
        return values[0]
    return None


def compare(target, reference, hashes, padded=False):
    root = os.environ.get("LITTLE_CREW_LANDMARK_DIR")
    if not root:
        return None
    try:
        import mediapipe as mp
        with landmarks._LOCK:
            pic, digest, _ = landmarks._active(Path(target), padded)
            ref, other = landmarks._read(Path(reference))
            if [digest, other] != list(hashes):
                return {"summary": "测量图片指纹已变化", "stale": True}
            with landmarks._model(mp, Path(root), "face_landmarker") as model:
                a = _measure(mp, model, pic, False)
                b = _measure(mp, model, ref, True)
            if not a or not b:
                return {"summary": "没有可比的清晰面部，未计算比例"}
            frontal = "jaw" in a[1] and "jaw" in b[1]
            keys = (("jaw", "下颌宽"), ("eyes", "双眼外缘距离"), ("eyeWidth", "单眼平均宽")) if frontal else (
                ("nose", "眼线至鼻尖"), ("lip", "眼线至上唇"))
            return {"summary": "占脸宽比例" if frontal else "占眼线至下巴高度比例（转脸仅对照纵向）", "ratios": [
                {"label": label, "frame": round(100 * a[1][k], 1), "reference": round(100 * b[1][k], 1)}
                for k, label in keys]}
    except Exception:
        # Native libraries vary by platform. Measurements cannot overrule the review.
        return {"summary": "本地面部测量不可用"}


def attach(report, contract, samples, proof, padded=False):
    actors = (report.get("characterComparison") or {}).get("actors", [])
    if len(actors) != 1 or len(contract["cast"]) != 1 or actors[0]["view"] not in ("正脸", "侧脸"):
        return
    idx = actors[0]["ref"] - 1
    hashes = [proof["images"][i]["sha256"] for i in (0, idx)]
    result = compare(samples[0][1], samples[idx][1], hashes, padded)
    if result:
        report["faceRatios"] = result
        if result.get("stale"):
            report.update(error=result["summary"], verdict="unverified")
