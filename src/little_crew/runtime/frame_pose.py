"""Pinned, local-only YOLOX and SimCC inference for single-actor frame checks."""
from functools import lru_cache
from hashlib import sha256

WEIGHTS = {
    "detector": "ceb11c07298f95c50d7c5abeb906d03340c85f23aa79e3e66966e7fb6c307250",
    "rtmpose": "5c0a4bf67953e6d2ac43ce15e77dc9d5d354ae18430a47d2c5963a7bc5683e3c",
    "dwpose": "724f4ff2439ed61afb86fb8a1951ec39c6220682803b4a8bd4f598cd913b1843",
}
POINTS = {0: "nose", 1: "leftEye", 2: "rightEye", 5: "leftShoulder", 6: "rightShoulder",
          11: "leftHip", 12: "rightHip", 13: "leftKnee", 14: "rightKnee",
          15: "leftAnkle", 16: "rightAnkle", 31: "chin"}


@lru_cache(maxsize=3)
def _session(file, model, stamp):
    if stamp[0] > 160_000_000:
        raise ValueError("oversized model")
    raw = file.read_bytes()
    if sha256(raw).hexdigest() != WEIGHTS[model]:
        raise ValueError("unexpected model")
    import onnxruntime as ort
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.inter_op_num_threads = 1
    return ort.InferenceSession(raw, sess_options=options, providers=["CPUExecutionProvider"])


def _infer(root, model, pixels):
    import numpy as np

    path = root / (model + ".onnx")
    stat = path.stat()
    session = _session(path, model, (stat.st_size, stat.st_mtime_ns))
    tensor = np.ascontiguousarray(pixels.transpose(2, 0, 1)[None], dtype=np.float32)
    return session.run(None, {session.get_inputs()[0].name: tensor})


def _boxes(root, image):
    import cv2
    import numpy as np

    h, w = image.shape[:2]
    scale = 416 / max(w, h)
    width, height = max(1, int(w*scale)), max(1, int(h*scale))
    data = np.full((416, 416, 3), 114, dtype=np.uint8)
    data[:height, :width] = cv2.resize(image, (width, height))
    detected, classes = _infer(root, "detector", data)
    return [(row[:4] / scale, float(row[4])) for row, label in zip(detected[0], classes[0])
            if label == 0 and row[4] >= .3 and np.isfinite(row).all()]


def _pose(root, name, image, box):
    import cv2
    import numpy as np

    h, w = image.shape[:2]
    width, height = (192, 256) if name == "rtmpose" else (288, 384)
    center = (box[:2]+box[2:]) / 2
    zoom = max((box[2]-box[0])/width, (box[3]-box[1])/height)*1.25
    origin = center - np.array([width, height])*zoom/2
    transform = np.array([[1, 0, -origin[0]], [0, 1, -origin[1]]]) / zoom
    crop = cv2.warpAffine(image, transform, (width, height))
    px = (crop - (123.675, 116.28, 103.53)) / (58.395, 57.12, 57.375)
    x, y = _infer(root, name, px)
    # SimCC bins have twice the input resolution. Peak values are not probabilities.
    coords = np.column_stack((x[0].argmax(1), y[0].argmax(1))) * (zoom/2) + origin
    coords = np.rint(coords * [1000/w, 1000/h]).astype(int)
    scores = (x[0].max(1) + y[0].max(1)) / 2
    return {key: [int(coords[i, 0]), int(coords[i, 1]), round(1000*float(scores[i]))]
            for i, key in POINTS.items() if i < len(scores)}


def infer(root, image):
    """Both estimators get exactly the same BGR pixels and unrounded person box."""
    import numpy as np

    h, w = image.shape[:2]
    boxes = _boxes(root, image)
    out = {"count": len(boxes), "models": {}}
    if len(boxes) != 1:
        return out
    box, score = boxes[0]
    if score < .5 or min(box[2:]-box[:2]) < 10:
        return out
    out.update(box=np.rint(box * [1000/w, 1000/h, 1000/w, 1000/h]).astype(int).tolist(),
               detectionScore=round(score*1000))
    for name in ("rtmpose", "dwpose"):
        joints = _pose(root, name, image, box)
        out["models"][name] = dict(joints=joints)
    return out
