"""Station AB replay. Offline by default. One durable debit per group, shot and evaluation."""
from concurrent.futures import ThreadPoolExecutor
from email import policy
from email.parser import BytesParser
from hashlib import sha256
from pathlib import Path
import json
import os
import sys
from threading import local
import time
from types import SimpleNamespace
from urllib.parse import urlsplit

from little_crew import net
from little_crew.models.concurrency import backend_slot
from little_crew.runtime.canvas_models import registered_image_backend, supports_multipart_edit
from little_crew.runtime.frame_finish import publish_frame
from little_crew.runtime.sudorelay_edits import edit_image

BASE = Path(__file__).resolve().parents[2] / "outputs/acceptance"
SOURCE = BASE / "p31-final-01"
ROOT = BASE / "station-cloud-ab-01"
MODELS = {"25": "gpt-image-2.5-sunburst", "26": "gpt-image-2.6-sunburst"}
REVIEWER = "deepseek-flash"
SIZE = "1536x1024"
ACTIVE = local()
KEYS = [f"E{e:02}-{i}" for e in (1, 2) for i in (1, 2, 3)]


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def save(path, data):
    with path.open("x", encoding="utf8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def digest(raw):
    return sha256(raw).hexdigest()


def fingerprint(path):
    return digest(path.read_bytes())


def prepare():
    rows = {}
    for row in read(SOURCE / "proof.json"):
        if row["sample"] == "takeover":
            continue
        ep = row["episode"]
        key = f"{ep}-{row['number']}"
        assert key not in rows and fingerprint(SOURCE / row["image"]) == row["imageHash"]
        src = SOURCE / (row["sample"] + ".json")
        value = read(src)["result"]["nodes"][row["node"]]["value"]
        inputs = value["visualReview"]["inputs"]["images"]
        assert inputs[0]["sha256"] == row["imageHash"]
        if key in ("E01-1", "E02-3"):
            src = BASE / "p31-replay-01" / (ep + ".json")
            value = read(src)["result"]["nodes"][row["node"]]["value"]
        g = value["generationDetails"][-1]
        assert g["shotId"] == row["shot"] == g["acceptance"]["shotId"]
        assert len(inputs) == 3
        refs = []
        for info in inputs[1:]:
            p = SOURCE / "out/_workflow_media" / Path(info["file"]).name
            assert fingerprint(p) == info["sha256"]
            refs.append(p)
        assert [fingerprint(p) for p in refs] == [
            "696a89478e1c37b36d1e0f19fef3c757fdb67ce150e189b1aeda258d5ef2e7b6",
            "2a08675aea2fc4fefda06314215365740e63178b5465cfd7e027b327c87b2055"]
        rows[key] = dict(shot=row["shot"], source=str(src.relative_to(BASE)), scene=row["sceneId"],
                         version=row["sceneVersion"], time=row["time"], prompt=g["prompt"],
                         promptHash=digest(g["prompt"].encode()), contract=g["acceptance"],
                         images=[p.name for p in refs], hashes=[fingerprint(p) for p in refs])
    assert list(rows) == KEYS and len({(r["scene"], r["version"]) for r in rows.values()}) == 1
    ROOT.mkdir(exist_ok=True)
    path = ROOT / "cases.json"
    if not path.exists():
        save(path, rows)
    assert rows == read(path)
    return rows


def guard(event, args):
    if event != "urllib.Request":
        return
    url, body, headers, method = args
    kind, group, key, expected = ACTIVE.request
    assert group in MODELS
    debit = ROOT / f"sent-{kind}-{group}-{key}.json"
    if kind == "image" and method == "GET" and debit.exists():
        uri = urlsplit(url)
        if uri.scheme != "https" or not uri.hostname or uri.username or uri.port not in (None, 443):
            raise ValueError("Unexpected download")
        import ipaddress
        import socket
        if not all(ipaddress.ip_address(a[4][0]).is_global for a in socket.getaddrinfo(uri.hostname, 443)):
            raise ValueError("Unexpected media address")
        return
    assert method == "POST"
    entry = dict(sent=time.time(), sha256=digest(body))
    if kind == "image":
        assert url == "https://api.sudocode.chat/v1/images/edits" and key in KEYS
        hdr = next(v for k, v in headers.items() if k.lower() == "content-type")
        msg = BytesParser(policy=policy.default).parsebytes(b"Content-Type: "+hdr.encode()+b"\r\n\r\n"+body)
        fields = {"images": []}
        for part in msg.iter_parts():
            k = part.get_param("name", header="Content-Disposition")
            data = part.get_payload(decode=True)
            if k == "image[]":
                fields["images"].append(digest(data))
            else:
                assert k not in fields
                fields[k] = data.decode()
        assert fields == expected and fields["model"] == MODELS[group] and fields["n"] == "1"
        entry.update(model=fields["model"], promptHash=digest(fields["prompt"].encode()),
                     hashes=fields["images"], size=fields["size"])
    else:
        assert kind == "vision" and key in KEYS + ["joint", "transition"]
        assert url == "https://api.deepseek.com/chat/completions"
        req = json.loads(body)
        assert req["model"] == REVIEWER and req.get("n", 1) == 1
        parts = [p for m in req["messages"] if isinstance(m["content"], list) for p in m["content"]]
        assert sum(p["type"] == "image_url" for p in parts) == expected
        entry.update(model=REVIEWER, count=expected)
    save(debit, entry)
    print("sent", kind, group, key, flush=True)


def generate(group, key, row, backend):
    dest = ROOT / f"{group}-{key}"
    if dest.exists() or (ROOT / f"sent-image-{group}-{key}.json").exists():
        return
    dest.mkdir()
    model = MODELS[group]
    raw = dest / "raw.png"
    refs = [SOURCE / "out/_workflow_media" / name for name in row["images"]]
    ACTIVE.request = "image", group, key, dict(model=model, prompt=row["prompt"], n="1",
                                                size=SIZE, images=row["hashes"])
    try:
        with backend_slot(backend, model):
            result = edit_image(refs, row["prompt"], model=model, size=SIZE, out_path=raw, timeout_s=480)
        if not result["ok"]:
            save(dest / "failure.json", dict(seconds=result.get("seconds"),
                 error=result["error"].split("https:")[0][:140]))
            print(group, key, "failed", read(dest / "failure.json"), flush=True)
            return False
        details = [dict(parameters=dict(width=1024, height=576))]
        run = SimpleNamespace(directory=lambda: dest, frame_patch=None, generation_details=details)
        frame = dest / Path(publish_frame(run, raw)).name
        save(dest / "result.json", dict(image=frame.name, hash=fingerprint(frame), rawHash=fingerprint(raw),
             seconds=result["seconds"], model=model, format=details[0]["frameFormat"]))
        print("saved", group, key, result["seconds"], flush=True)
        return True
    finally:
        ACTIVE.request = None


def main():
    if not __debug__ or os.environ.get(net.ENV_NO_VERIFY):
        raise ValueError("TLS and assertions required")
    sys.addaudithook(guard)
    cases = prepare()
    backends = {}
    for group, model in MODELS.items():
        b = registered_image_backend("registry-image:" + model, "first_frame_designer", 2)
        assert supports_multipart_edit(b) and b.request_model == model and not b.insecure_tls
        backends[group] = b
    print("Ready:", len(cases), "shots with identical inputs per pair", flush=True)
    if sys.argv[1:] == ["--generate"]:
        with ThreadPoolExecutor(max_workers=2) as pool:
            for key, row in cases.items():
                jobs = [pool.submit(generate, group, key, row, b) for group, b in backends.items()]
                outcome = [job.result() for job in jobs]
                if outcome == [False, False]:
                    break


if __name__ == "__main__":
    main()
