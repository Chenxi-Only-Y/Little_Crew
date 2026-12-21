"""Offline P2 dispatch exercise using local test patterns and the real canvas registry."""
from __future__ import annotations

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
import time
from unittest.mock import patch
from uuid import uuid4

from little_crew.agent.llm import note_usage
from little_crew.api.server import ApiServer
from little_crew.models.spec import Backend, BackendKind
from little_crew.runtime import engine_canvas, engine_node_cache, node_workflow
from little_crew.runtime.node_workflow_media import ffmpeg_run, publish_image, publish_media
from little_crew.runtime.video import find_ffmpeg


def payload(episode, count):
    shots = [dict(shotId=f"{episode}-{n:02d}", sceneId=f"SC-{episode}-001", durationSec=5,
                  shotSize="medium", cameraMovement="static", characters=["林夏"], action="stand",
                  description=f"站台 · 第 {n} 个调度样本") for n in range(1, count+1)]
    listing = engine_node_cache._restore("shot.list", dict(episodeId=episode, shots=shots, totalSeconds=5*count))
    request = dict(script="[场1] 站台\n@林夏 等车。", episodeId=episode, shotMode="storyboard",
                   products=["shot.image", "shot.video"])
    proposal = engine_canvas.reconcile_storyboard(request, engine_canvas.build_engine_plan(request),
                                                   {"value": listing.as_dict()})
    return dict(plan=proposal["request"], confirmedHash=proposal["plan"]["hash"],
                boardId="accept-" + episode, parallelism=2), listing


def start(api, body):
    code, reply = api.route("POST", "/v1/engine-workflow", body)
    assert code == 202, reply
    return api.runs.get(reply["runId"])


def wait(api, run):
    deadline = time.monotonic() + 180
    while run.state in ("pending", "running") and time.monotonic() < deadline:
        time.sleep(.05)
    assert run.state not in ("pending", "running"), run.stage
    return api.route("GET", "/v1/tasks/" + run.run_id, {})[1]["tasks"][0]


def exercise(directory):
    first, a = payload("E01", 30)
    second, b = payload("E02", 3)
    calls, lock = [], Lock()
    backend = Backend(BackendKind.HTTP, endpoint="http://127.0.0.1:8188", request_model="offline")
    frame = Path(__file__).resolve().parents[2] / "assets/demo/shot-01.jpg"
    sample = directory / "sample.mp4"
    ffmpeg_run(find_ffmpeg(), ["-f", "lavfi", "-i", "testsrc2=size=128x72:rate=24:duration=5",
                               "-c:v", "libx264", "-pix_fmt", "yuv420p", str(sample)])

    def simulate(run):
        episode = run.node["episodeId"]
        number = run.params.get("shotNumber")
        with lock:
            item = [episode, run.output, number]
            calls.append(item)
            fail = item == ["E01","shot.image",9] and calls.count(item) == 1
        if run.output == "shot.list":
            note_usage("fixture", {"prompt_tokens": 600, "completion_tokens": 400, "cost_cny": .02})
            return a if episode == "E01" else b
        if fail:
            raise ValueError("模拟第 9 镜首帧失败")
        root = run.directory(encode=False)
        shot_id = run.node["shotIdentity"]["id"]
        if run.output == "shot.image":
            return dict(image=publish_image(root,frame), shotId=shot_id, shotNumber=number)
        assert run.output == "shot.video" and run.payload["shot.image"].is_file()
        return dict(video=publish_media(root,sample,".mp4"), shotId=shot_id, shotNumber=number, seconds=5, fps=24)

    with patch.dict(os.environ, LITTLE_CREW_OUT_ROOT=str(directory/"out"), LITTLE_CREW_RUNS_DIR=str(directory/"runs")), \
            patch("little_crew.models.http_image.select_image_backend", return_value=backend), \
            patch.dict(node_workflow.ROLE_RUNNERS, {name: simulate for name in (
                "storyboard_artist", "first_frame_designer", "camera_operator")}):
        api = ApiServer()
        r1, r2 = start(api, first), start(api, second)
        before, other = wait(api,r1), wait(api,r2)
        print([(r["state"], r.get("error","")[:130], r["production"]["counts"]) for r in (before,other)], flush=True)
        assert r1.state == "failed" and r2.state == "succeeded"
        assert r2.created_at <= r1.finished_at and r1.created_at <= r2.finished_at
        assert len(before["production"]["roots"]) == 1
        assert before["production"]["coverage"][-1]["missing"] == [9]
        assert before["production"]["costs"]["input"] == 600
        # Hide the shared cache only inside the disposable test workspace.
        cache = directory/"out"/"_engine_cache"
        for file in cache.glob("*.json"):
            file.rename(file.with_suffix(".offline"))
        api = ApiServer()
        count = len(calls)
        retry = dict(first,recoverFrom=r1.run_id)
        resumed = start(api, retry)
        after = wait(api,resumed)
        print(after["state"], after.get("error","")[:140], calls[count:], flush=True)
        assert after["state"] == "succeeded"
        assert calls[count:] == [["E01","shot.image",9],["E01","shot.video",9]]
        assert after["production"]["coverage"][-1]["ready"] == 30
        assert after["production"]["reused"] == 60
        assert after["production"]["episodeCosts"]["runs"] == 2
        assert after["production"]["costs"]["input"] == 600
        assert after["production"]["costs"]["confirmedCny"] == .02
        assert api.route("POST","/v1/engine-workflow",retry)[0] == 409
        return dict(mode="offline-fixtures", first=before, independent=other, resumed=after, rerendered=calls[count:])


def main():
    base = Path(__file__).resolve().parents[2] / "outputs" / "acceptance"
    base.mkdir(exist_ok=True,parents=True)
    with TemporaryDirectory(dir=base, prefix="dispatch-") as directory:
        report = exercise(Path(directory))
    path = base / ("episode-dispatch-" + uuid4().hex[:8] + ".json")
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2),encoding="utf8")
    print(path)


if __name__ == "__main__":
    main()
