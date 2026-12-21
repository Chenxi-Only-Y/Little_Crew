"""Offline/local regression for the two station openings with conflicting closing eyelines."""
import json
from pathlib import Path
import sys
import shutil
import argparse
from comfy_season_smoke import isolate, save, wait, local_only, guarded_submit, post, fingerprint


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('base', type=Path)
    parser.add_argument('dest', type=Path)
    parser.add_argument('--submit', action='store_true')
    args = parser.parse_args()
    root, dest = args.base.resolve(), args.dest.resolve()
    if not __debug__ or dest.is_relative_to(root):
        parser.error("Use assertions and a fresh separate destination")
    sys.addaudithook(local_only)
    isolate(dest)
    from little_crew.runtime import comfy_jobs
    from little_crew.runtime.engine_canvas import build_engine_plan
    from little_crew.runtime.frame_direction import compile_frame
    from little_crew.api.server import ApiServer

    def read(name):
        return json.loads((root/(name+".json")).read_text("utf8"))

    rows = [r for r in read("proof") if r["sample"]!="takeover"]
    assert len(rows) == 6
    changes = []
    for r in rows:
        ep = r["episode"]
        shots = read(ep+"-4")["result"]["nodes"]["shot.list:"+ep]["value"]["shots"]
        shot = shots[r["number"]-1]
        assert shot["shotId"] == r["shot"]
        old = read(r["sample"])["result"]["nodes"][r["node"]]["value"]["generationDetails"][-1]
        assert fingerprint(root/r["image"]) == r["imageHash"]
        node = {"params":{"comfyInput":"layout","prompt":read(ep+"-4-context")["edits"][r["node"]]["prompt"]}}
        new = compile_frame(shot, node)
        if old["frameDecision"].get("eyeline") != new.get("eyeline"):
            assert new["eyeline"]["axis"] == "down" and new["gazeNote"]
            changes.append((r,new["eyeline"]))
    print("Updated openings",[(r["episode"],r["number"],g["target"]) for r,g in changes],flush=True)
    assert [(r["episode"],r["number"]) for r,g in changes] == [("E01",1),("E02",3)]
    if not args.submit:
        return
    dest.mkdir(parents=True,exist_ok=False)
    for part in ("config/extensions/comfyui","out","runs"):
        shutil.copytree(root/part,dest/part)
    save(dest/"preset.json",read("preset"))
    api = ApiServer()
    attempts = guarded_submit(comfy_jobs,dest,True)
    for r,g in changes:
        ep = r["episode"]
        ctx = read(ep+"-4-context")
        key = r["node"]
        edit = ctx["edits"][key]
        edit.pop("visionModel",None)
        edit.pop("vision",None)
        req = ctx["request"]
        body = dict(plan=req,seriesKey=ctx["seriesKey"],boardId=ctx["boardId"],
                    confirmedHash=build_engine_plan(req)["hash"],edits=ctx["edits"],target=key,
                    reuseInputs=True,force=True)
        save(dest/(ep+"-input.json"),body)
        result = post(api,"/v1/engine-workflow",body)
        run = wait(api,result["runId"])
        save(dest/(ep+".json"),run.as_dict())
        if run.state != "succeeded":
            raise RuntimeError(str(run.as_dict().get("error") or (run.result or {}).get("reason"))[:480])
        value = run.result["nodes"][key]["value"]
        gen = value["generationDetails"][-1]
        assert gen["frameDecision"]["eyeline"] == g and "铁轨" not in gen["prompt"]
        print(ep,gen["frameDecision"]["eyeline"],value["image"],flush=True)
    assert len(attempts)==2


if __name__=="__main__":
    main()
