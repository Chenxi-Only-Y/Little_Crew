"""Opt-in, local three-shot recovery test. Exit the test worker after receipt #2, drop download #3."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import comfy_canvas_smoke as smoke


def save(path, value):
    with path.open("x", encoding="utf8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)


def wait(api, rid):
    from little_crew.runtime.run_registry import RunState
    run = api.runs.get(rid)
    deadline = time.monotonic() + 1300
    while run.state not in RunState.TERMINAL:
        if time.monotonic() > deadline:
            raise SystemExit(f"Timeout waiting for {rid}. No resubmission.")
        time.sleep(.3)
    return run


def install_probe(base, child):
    from little_crew.runtime import comfy_jobs as jobs
    original = jobs._request
    log = base / "traffic.jsonl"
    count = 0 if child else sum(json.loads(line)["path"] == "/prompt" for line in log.read_text().splitlines())
    lost = False

    def request(endpoint, path, body=None, **kwargs):
        nonlocal count, lost
        if path == "/prompt":
            count += 1
            if count > (2 if child else 3):
                raise AssertionError("Unexpected generation blocked")
        with log.open("a", encoding="utf8") as stream:
            stream.write(json.dumps({"path": path.split("?")[0], "submitCount": count}) + "\n")
        if child and count == 2 and path.startswith("/history/"):
            # This process owns only the disposable sandbox. The provider is never stopped.
            print("Simulated worker exit after", path, flush=True)
            os._exit(73)
        if not child and count == 3 and path.startswith("/view?") and not lost:
            lost = True
            raise ValueError("Simulated interrupted download")
        return original(endpoint, path, body, **kwargs)
    jobs._request = request


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--submit", action="store_true", required=True)
    parser.add_argument("--workflow", type=Path, required=True)
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    base = args.output.resolve()
    if base.exists() or not __debug__:
        parser.error("Use a new folder and enable assertions")
    smoke.isolate(base)
    os.environ["TMP"] = os.environ["TEMP"] = str(base.parent)
    if args.worker:
        install_probe(base, True)
        sys.argv = [__file__, str(base), "--submit", "--workflow", str(args.workflow), "--triptych", "--layout"]
        smoke.main()
        raise SystemExit("Expected simulated interruption")
    started = time.monotonic()
    child = subprocess.run([sys.executable, "-B", __file__, *sys.argv[1:], "--worker"])
    if child.returncode != 73:
        raise SystemExit(f"Worker returned {child.returncode}, no automatic retry.")
    from little_crew.api.server import ApiServer
    install_probe(base, False)
    api = ApiServer()
    source, = api.runs.all()
    assert source.state == "interrupted", source.state
    body = json.loads((base / "request.json").read_text("utf8"))
    keys = list(body["edits"])
    seen = {}
    for index in (2, 3):
        key, = source.unsettled_jobs()
        assert key in keys and key not in seen
        rid = source.run_id
        save(base / f"interrupted-{index}.json", source.as_dict())
        assert api.route("POST", "/v1/engine-workflow", {**body, "recoverFrom": rid})[0] == 400
        url = f"/v1/tasks/{rid}/retrieve"
        status, reply = api.route("POST", url, {"nodeId": key})
        assert status == 202, reply
        recovered = wait(api, reply["runId"])
        assert recovered.state == "succeeded" and recovered.result["versionSaved"], recovered.as_dict()
        assert api.route("POST", url, {"nodeId": key})[1]["runId"] == recovered.run_id
        seen[key] = recovered.result["media"]
        save(base / f"retrieved-{index}.json", recovered.as_dict())
        for k, job in source.receipts.items():
            if job.get("taskId"):
                save(base / (job["taskId"] + ".json"), {f: job.get(f) for f in
                     ("taskId", "requestHash", "workflow", "model", "phase")} | {"node": k})
        api = ApiServer()
        retry = {**body, "recoverFrom": rid}
        assert api.route("POST", "/v1/engine-workflow", {**retry, "boardId": "changed"})[0] == 400
        status, reply = api.route("POST", "/v1/engine-workflow", retry)
        assert status == 202, reply
        print("Recovered", key, "resuming", reply["runId"], flush=True)
        source = wait(api, reply["runId"])
        assert api.route("POST", "/v1/engine-workflow", retry)[0] == 409
        save(base / f"resume-{index}.json", source.as_dict())
        assert source.state == ("failed" if index == 2 else "succeeded"), source.error
    nodes = source.result["nodes"]
    assert all(nodes[k]["value"]["image"] == path for k, path in seen.items())
    assert len({nodes[k]["handoff"]["shotId"] for k in keys}) == 3
    assert len({nodes[k]["handoff"]["job"]["taskId"] for k in keys}) == 3
    assert all(nodes[k]["cacheHit"] for k in keys)
    submitted = sum(json.loads(x)["path"] == "/prompt" for x in (base / "traffic.jsonl").read_text().splitlines())
    assert submitted == 3
    hashes = {k: hashlib.sha256((base / "out/_workflow_media" /
              Path(nodes[k]["value"]["image"]).name).read_bytes()).hexdigest() for k in keys}
    report = {"submitted": submitted, "retrieved": len(seen), "seconds": round(time.monotonic() - started, 1),
              "sha256": hashes, "planHash": body["confirmedHash"]}
    save(base / "report.json", report)
    print(report)


if __name__ == "__main__":
    main()
