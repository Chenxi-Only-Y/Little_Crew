"""Optional CPU measurements. No model downloads or cloud calls in the review path."""
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
from threading import Lock

VERSION = "frame-landmarks/v1"
WEIGHTS = {
    "pose_landmarker_full": "5134a3aad27a58b93da0088d431f366da362b44e3ccfbe3462b3827a839011b1",
    "face_landmarker": "64184e229b263107bc2b804c6625db1341ff2bb731874b0bcc2fe6544e0bc9ff",
}
# Conservative exploratory cutoffs. None of these can grant a pass.
MIN_CONFIDENCE = 800
EDGE = 20
TOLERANCE = 65
_LOCK = Lock()


def _point(p):
    return [round(1000 * x) for x in (p.x, p.y, p.visibility or 0, p.presence or 0)]


def _model(mp, root, name):
    path = root / (name + ".task")
    if path.stat().st_size > 20_000_000:
        raise ValueError("model")
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != WEIGHTS[name]:
        raise ValueError("digest")
    opts = mp.tasks.BaseOptions(model_asset_buffer=raw)
    v = mp.tasks.vision
    if name == "face_landmarker":
        return v.FaceLandmarker.create_from_options(v.FaceLandmarkerOptions(base_options=opts, num_faces=2))
    return v.PoseLandmarker.create_from_options(v.PoseLandmarkerOptions(
        base_options=opts, num_poses=2, output_segmentation_masks=True))


def _read(path):
    from little_crew.runtime.node_workflow_media import MAX_FRAME_PIXELS
    from PIL import Image, ImageOps

    if path.stat().st_size > 64_000_000:
        raise ValueError("image")
    raw = path.read_bytes()
    with Image.open(BytesIO(raw)) as src:
        if src.width * src.height > MAX_FRAME_PIXELS:
            raise ValueError("size")
        pic = ImageOps.exif_transpose(src).convert("RGB")
        pic.thumbnail((1536, 1536))
    return pic, sha256(raw).hexdigest()


def _face_only(mp, root, image, out):
    """A close crop can lack a torso. Never infer a complete crown from a face box."""
    with _model(mp, root, "face_landmarker") as model:
        faces = model.detect(image).face_landmarks
        if len(faces) == 1:
            chin = round(1000 * faces[0][152].y)
            if 0 < chin <= 1000:
                return dict(out, state="partial", chin=chin,
                            summary=f"单脸下巴位于画高 {chin/10:g}%，缺少完整头顶轮廓")
    return dict(out, summary="未定位唯一头部轮廓")


def _measure(pic, digest, kind, root):
    import mediapipe as mp
    import numpy as np

    im = mp.Image(image_format=mp.ImageFormat.SRGB, data=np.asarray(pic))
    out = dict(version=VERSION, image=digest, kind=kind,
               backend="mediapipe/" + mp.__version__, state="unknown")
    with _model(mp, root, "pose_landmarker_full") as pose:
        result = pose.detect(im)
        if len(result.pose_landmarks) != 1 or not result.segmentation_masks:
            if kind == "close" and not result.pose_landmarks:
                return _face_only(mp, root, im, out)
            return dict(out, summary="无法定位唯一人物")
        joints = result.pose_landmarks[0]
        mask = result.segmentation_masks[0].numpy_view()
        lines = np.flatnonzero((mask >= .75).mean(axis=1) >= .02)
        if not len(lines):
            return dict(out, summary="人物轮廓不清")
        top = round(1000 * int(lines[0]) / pic.height)
        bottom = round(1000 * (int(lines[-1])+1) / pic.height)
        out.update(top=top, bottom=bottom, visibleSpan=bottom-top)
        out["joints"] = {name: _point(joints[i]) for i, name in (
            (0, "nose"), (11, "leftShoulder"), (12, "rightShoulder"), (23, "leftHip"),
            (24, "rightHip"), (25, "leftKnee"), (26, "rightKnee"), (27, "leftAnkle"), (28, "rightAnkle"))}
    if kind == "close":
        with _model(mp, root, "face_landmarker") as face:
            faces = face.detect(im).face_landmarks
            if len(faces) != 1:
                return dict(out, summary="无法定位唯一下巴")
            chin = round(1000 * faces[0][152].y)
            nose = out["joints"]["nose"]
            if (not 0 < chin <= 1000 or not top < nose[1] < chin or min(nose[2:]) < MIN_CONFIDENCE
                    or abs(round(faces[0][1].x * 1000) - nose[0]) > 120):
                return dict(out, summary="面部与人体定位不一致")
            out.update(chin=chin, visibleHead=chin-top)
            if len(faces[0]) >= 478:
                from little_crew.runtime.frame_composition import eyes
                out.update(eyes(faces[0]))
            if top <= EDGE:
                return dict(out, state="partial", summary=f"下巴位于画高 {chin/10:g}%，头顶贴边，完整头高待核对")
            return dict(out, state="measured", summary=f"轮廓顶部至下巴约占画高 {(chin-top)/10:g}%")
    if kind == "gate":
        knees = [out["joints"][k] for k in ("leftKnee", "rightKnee")]
        if not all(min(p[2:]) >= MIN_CONFIDENCE and EDGE < p[0] < 1000-EDGE and
                   0 < p[1] <= 1000 and hip[1] < p[1] and min(hip[2:]) >= MIN_CONFIDENCE
                   for p, hip in zip(knees, [out["joints"]["leftHip"], out["joints"]["rightHip"]])):
            return dict(out, state="partial", summary="双膝定位置信度不足，无法确认是否完整入镜")
        y = max(p[1] for p in knees)
        return dict(out, state="measured", kneeY=y,
                    summary=f"较低膝关节中心距下沿 {(1000-y)/10:g}%，关节中心不代表双膝完整")
    return dict(out, state="partial", summary=f"可见人物轮廓约占画高 {(bottom-top)/10:g}%")


def _active(path, fmt):
    from little_crew.runtime.frame_lines import viewport
    pic, digest = _read(path)
    if not fmt:
        return pic, digest, None
    output = fmt.get("output")
    if not isinstance(output, (tuple, list)) or len(output) != 2 or any(type(v) is not int or v <= 0 for v in output):
        raise ValueError("frame size")
    w,h = output
    rect = viewport((w,h), fmt)
    bounds = [round(v*1000/(w,h)[i%2]) for i,v in enumerate(rect)]
    crop = tuple(round(v*pic.size[i%2]/(w,h)[i%2]) for i,v in enumerate(rect))
    return pic.crop(crop), digest, bounds


def detect(path, contract, *, padded=False):
    root = os.environ.get("LITTLE_CREW_LANDMARK_DIR")
    if not root or len(contract.get("cast") or []) != 1:
        return None
    kind = ((contract.get("direction") or {}).get("layout") or {}).get("kind", "actor")
    missing = dict(version=VERSION, kind=kind, state="unknown")
    if padded and not isinstance(padded, dict):
        return dict(missing, summary="画面含填充边，跳过本地测量")
    try:
        with _LOCK:
            pic, digest, bounds = _active(Path(path), padded)
            directory = Path(root)
            try:
                local = _measure(pic, digest, kind, directory)
            except (ImportError, OSError, ValueError, RuntimeError, AttributeError, IndexError, OverflowError, TypeError):
                local = dict(missing, image=digest, summary="MediaPipe 不可用")
            if bounds:
                local["viewport"] = bounds
            if not (directory / "pose").is_dir():
                return local
            from little_crew.runtime.frame_composition import augment
            try:
                return augment(pic, directory / "pose", local, digest)
            except Exception:
                # The optional native libraries use distinct error hierarchies.
                # Preserve the original observation, never synthesize agreement.
                return dict(local, poseUnavailable=True,
                            composition={"notes": ["姿态复核不可用，请核对依赖和模型文件"]})
    except (ImportError, OSError, ValueError, RuntimeError, AttributeError, IndexError, OverflowError, TypeError):
        return dict(missing, summary="本地检测不可用，请检查模型、依赖与图片")


def conflict(report, layout):
    local = report.get("localGeometry")
    if local is None:
        return ""
    if not isinstance(local, dict) or local.get("version") != VERSION:
        return "本地测量版本不匹配"
    if local.get("state") not in ("unknown", "partial", "measured"):
        return "本地测量状态无效"
    evidence = report.get("inputs") or {}
    inputs = evidence.get("images") if isinstance(evidence, dict) else None
    if inputs and (not isinstance(inputs, list) or not isinstance(inputs[0], dict)):
        return "抽检素材记录不完整"
    if inputs and (local["state"] != "unknown" or "image" in local) and local.get("image") != inputs[0].get("sha256"):
        return "本地测量与当前首帧不匹配"
    obs = report.get("geometry") or {}
    if not isinstance(obs, dict):
        return "构图观测无效"
    kind = layout.get("kind")
    if local.get("kind") != (kind or "actor"):
        return "本地测量与本镜构图不匹配"
    if "composition" in local:
        from little_crew.runtime.frame_composition import compare
        if issue := compare(local, obs):
            return issue
    if local.get("state") == "unknown":
        return ""
    if kind == "close":
        box = obs.get("headBox")
        if not isinstance(box, list) or len(box) != 4 or not all(type(x) is int for x in box):
            return "缺少可比较的头部框"
        if type(local.get("chin")) is not int or abs(box[3]-local["chin"]) > TOLERANCE:
            return "下巴位置与本地检测不符"
        if local.get("state") == "measured":
            h = local.get("visibleHead")
            if type(h) is not int or abs(box[3]-box[1]-h) > TOLERANCE:
                return "头部占比与本地检测不符"
            lo, hi = layout["headRange"]
            if ((h < lo and box[3]-box[1] > hi) or (h > hi and box[3]-box[1] < lo)):
                return "头部取景方向与本地检测不符"
    if kind == "gate" and local.get("state") == "measured":
        y = local.get("kneeY")
        if type(y) is not int or not 0 < y <= 1000:
            return "膝关节数据无效"
        if obs.get("lowestVisible") in ("head", "chest", "waist", "thigh") and y < 950:
            return "可见膝关节与截幅记录不符"
        if obs.get("knees") == "complete" and y >= 1000-EDGE:
            return "膝关节贴近下沿，无法确认完整入镜"
    return ""


def correction(local, kind, fault):
    """Use measured geometry only for the same selected, independently supported change."""
    if not local or local.get("state") != "measured" or local.get("poseUnavailable"):
        return None
    if kind == "gate" and fault == "too_tight" and local["kneeY"] >= 950:
        return max(850, min(970, round(880000 / local["kneeY"])))
    if kind == "close" and local.get("visibleHead", 0) > 0:
        h = local["visibleHead"]
        if (fault == "too_tight" and h > 850) or (fault == "too_wide" and h < 650):
            return max(900, min(1100, round(750000 / h)))
    return None


def check(report, contract, image, *, padded=False, digest=None):
    """Attach the pixel check without changing model observations or unblocking a verdict."""
    local = detect(image, contract, padded=padded)
    checked = dict(report, localGeometry=local) if local else report
    layout = contract.get("direction", {}).get("layout") or {}
    issue = conflict(checked, layout)
    if (layout.get("gatePattern") == "regular/v1" or layout.get("kind") == "overlap") and padded is not True:
        from little_crew.runtime import frame_lines
        try:
            pic, actual, bounds = _active(Path(image), padded)
            pixels = frame_lines.measure(pic, actual, layout, local, bounds or [0,0,1000,1000])
            if pixels:
                checked = dict(checked, pixelGeometry=pixels)
                issue = issue or frame_lines.conflict(pixels, layout, report.get("geometry") or {}, digest)
        except (ValueError, OSError, ImportError, TypeError, KeyError):
            # A missing local dependency or unreadable raster cannot stand in for evidence.
            checked = dict(checked, pixelGeometryUnavailable=True)
    if digest and local and local.get("image", digest) != digest:
        issue = "抽检过程中首帧已变化"
    if issue:
        if "reviewDiagnostics" in checked:
            checked["reviewDiagnostics"] = dict(checked["reviewDiagnostics"], localConflict=True)
        checked["error"] = " · ".join(dict.fromkeys(filter(None, (report.get("error"), issue))))
        if checked["verdict"] == "pass":
            checked.update(reportedVerdict="pass", verdict="unverified")
    return checked
