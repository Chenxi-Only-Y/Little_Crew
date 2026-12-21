"""Station ablation and real two-episode regressions, with no local service required."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from little_crew.runtime import comfy_inputs, comfy_plugin, comfy_profiles, comfy_workflows
from little_crew.runtime import director_comfy, frame_acceptance, frame_direction
from little_crew.runtime.director_creation import _ask
from little_crew.runtime.prompt_compiler import compact_composition


def trial():
    study = comfy_profiles._study()
    key, = [k for k, v in study["workflows"].items() if "portrait" in v]
    return dict(id=key, seed=study["seed"], inputModes=["layout", "multi"])


def test_counts_bound_to_graph_and_seed():
    spec = trial()
    report = comfy_profiles.measurements(spec)
    dual, portrait = report["layoutTrial"]["results"]
    assert dual == dict(references=2, samples=3, single=2, solo=0, identity=3, place=3, framing=2, action=1)
    assert portrait["references"] == 1 and portrait["place"] == 2
    assert "仅一人 0/3" in comfy_profiles.caution(report)
    assert not comfy_profiles.measurements(dict(spec, seed="0"))
    assert not comfy_profiles.measurements(dict(spec, id="comfyui:other"))
    assert not comfy_profiles.measurements(dict(spec, inputModes=["text"]))


def test_partial_or_repeated_evidence_is_not_a_trial(monkeypatch):
    spec = trial()
    data = deepcopy(comfy_profiles._study())
    monkeypatch.setattr(comfy_profiles, "_study", lambda: data)
    refs = data["workflows"][spec["id"]]
    refs["scenePortrait"][0]["solo"] = "pass"
    refs["portrait"][0] = refs["portrait"][1]
    assert not comfy_profiles.measurements(spec)


def test_prefer_capacity_only_for_series_and_probe_actual_encoder(monkeypatch):
    def option(key, count):
        return dict(id="comfyui:"+key, title=key, inputModes=["layout","multi"], maxImages=3,
                    layoutReferences=count)
    small, large = option("narrow", 0), option("large", 2)
    large.update(comfy_profiles.measurements(trial()))
    monkeypatch.setattr(comfy_plugin, "choices", lambda:[small, large])
    monkeypatch.setattr(comfy_workflows, "layout_preference", lambda:"")
    probes = []
    harness = SimpleNamespace(service_ready=lambda k: not probes.append(k))
    intent = {"episodes":["1","2"],"continuity":["character","scene"]}
    def select(data, **options):
        return director_comfy.choose(harness, data, "分集", 0, _ask, layout=True, **options)
    assert select(intent)["id"] == large["id"]
    assert "comfyui:large/multi" in probes
    assert select(dict(intent,imageService=small["id"]))["id"] == small["id"]
    assert select(intent,current=small["id"])["id"] == small["id"]
    tie = select({})
    assert tie["kind"] == "clarification" and "站台样本" in tie["reply"]
    harness.service_ready = lambda k: not k.endswith("/multi")
    assert select(intent)["kind"] == "clarification"
    monkeypatch.setattr(comfy_workflows, "layout_preference", lambda:small["id"])
    assert select(intent)["id"] == small["id"]
    harness.service_ready = lambda _:False
    assert select(intent)["kind"] == "clarification"


def test_reference_only_ablation_leaves_latents_intact():
    graph = {"1":{"class_type":"CLIPTextEncode","inputs":{"clip":["3",0],"text":"原文"}},
             "2":{"class_type":"EmptyLatentImage","inputs":{"batch_size":1}}}
    old = deepcopy(graph)
    for value in (True, 0, 3):
        with pytest.raises(ValueError):
            comfy_inputs.bind_visual(graph, {"prompt":"1"}, value)
    assert graph == old
    loaded = comfy_inputs.bind_visual(graph, {"prompt":"1"}, 2)
    assert graph["2"] == old["2"]
    assert graph["1"]["inputs"] == dict(clip=["3",0], prompt="原文", image1=[loaded[0],0], image2=[loaded[1],0])


@pytest.mark.parametrize("size,start,pose,target,end,held", [
    ("full", "右手垂在身前攥着未拆的白色信封，低头看信", "低头看信", "右后方的铁轨",
     "头转向右后方望向空铁轨", ["白色信封"]),
    ("close", "左手持带裂口的信纸，右手攥空信封，目光落在纸边裂口上", "低头看纸", "右后方铁轨尽头",
     "直起身，目光望向右后方铁轨尽头", ["信纸","白色信封"]),
])
def test_focus_stays_at_first_instant(size, start, pose, target, end, held):
    shot = {"characters":["甲"],"shotSize":size,"direction":{
        "startState":start,"endState":end,"startFacts":[{"character":"甲","pose":pose}],
        "startHoldings":[{"character":"甲","prop":p} for p in held],
        "eyeline":{"character":"甲","target":target,"visibility":"out","side":"right"}}}
    before = deepcopy(shot)
    decision = frame_direction.compile_frame(shot, {"params":{"comfyInput":"layout"}})
    assert shot == before
    assert decision["layout"]["pitch"] == decision["eyeline"]["axis"] == "down"
    assert decision["eyeline"]["target"] == held[0] and not decision["layout"]["side"]
    assert "铁轨" not in compact_composition(decision, None, start)
    assert "铁轨" not in frame_acceptance.brief(frame_acceptance.contract(shot, decision))
    assert not frame_direction.compile_frame(shot, {"sourceText":"望向右侧铁轨"}).get("gazeNote")


@pytest.mark.parametrize("opening,props", [
    ("低头看信号，拿着白色信封", ["白色信封"]),
    ("低头看信，拿着信纸和信封", ["信纸","信封"]),
    ("低头看路，拿着信纸", ["信纸"]),
    ("不再低头看信纸", ["信纸"]),
    ("低头看信纸，目光落在桌上", ["信纸"]),
])
def test_unclear_or_negated_focus_does_not_override(opening, props):
    assert not frame_direction._opening_focus(opening, set(props))
