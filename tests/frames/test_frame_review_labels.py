"""Calibration fixtures are synthetic and never written to a production review."""
from hashlib import sha256
import json
import sys

from PIL import Image
import pytest

from little_crew.runtime import frame_acceptance, frame_calibration as cal
from little_crew.runtime.frame_blind_review import sheet


def sample(kind="gate"):
    layout = dict(kind=kind, mode="guide", version="layout/v1", foreground=True, subject="晴",
                  headRange=[650, 850], locked=True, reason="景别")
    contract = frame_acceptance.contract(dict(shotId="S", characters=["晴"], shotSize="medium_full"),
                                         dict(layout=layout))
    finding = dict(sample="待审镜头首帧", checkId="camera", subject="晴", visibility="visible",
                   severity="major", fault="too_tight", impact="S1", problem="取景", lowestVisible="chest")
    review = dict(verdict="revise", findings=[finding], error="conflict",
                  geometry=dict(front="gate", lowestVisible="thigh", knees="unknown", headHeight=730))
    return dict(image="a"*64, group="S", contract=contract, review=review)


def label(s, name, **changes):
    return dict(image=s["image"], contractHash=s["contract"]["hash"], reviewer=name, split="fit", **changes)


def test_unscored_claims_remain_comparable_without_release_vote():
    s = sample()
    human = label(s, "A", facts=dict(front="gate", knees="complete", lowestVisible="calf", cameraGrade="S3"))
    r = cal.calibrate([s], [human])
    assert r["labelled"] == 0 and r["submissions"] == 1
    assert r["samples"][0]["score"] is None and r["profiles"]["normal"]["current"]["falseBlock"] is None
    v = r["observations"]["sources"]["vision"]
    assert v["front"]["same"] == 1 and v["lowestVisible"]["different"] == 1
    assert v["knees"]["unknown"] == 1 and v["knees"]["agreement"] is None
    assert v["cameraGrade"]["overrated"] == 1 and r["severity"]["comparable"] == 0
    assert r["bySplit"]["fit"]["sources"]["vision"] == v and not r["bySplit"]["holdout"]["sources"]


def test_independent_reviews_exclude_only_disputed_fields():
    s = sample()
    a = label(s, "A", keep=True, grade="S2", facts=dict(front="gate", lowestVisible="thigh"))
    b = label(s, "B", keep=False, grade="S2", facts=dict(front="gate", lowestVisible="knee"))
    r = cal.calibrate([s], [a,b])
    assert r["disputed"] == 1 and r["labelled"] == 0 and r["submissions"] == 2
    row = r["samples"][0]
    assert row["expected"] is None and row["humanGrade"] == "S2" and row["facts"] == {"front":"gate"}
    assert row["disputed"]["keep"] == {"A":True, "B":False}
    assert r["observations"]["raters"]["front"]["unanimous"] == 1
    assert r["observations"]["sources"]["vision"]["lowestVisible"]["labelled"] == 0
    with pytest.raises(ValueError):
        cal.calibrate([s],[a,dict(b, reviewer=" A ")])
    with pytest.raises(ValueError):
        cal.calibrate([s],[a,dict(b, split="holdout")])


@pytest.mark.parametrize("facts", [
    {}, {"front":"wrong"}, {"headBand":"inside"}, {"knees":"unknown"},
    {"knees":"complete","obstruction":"crop"}, {"knees":"complete","lowestVisible":"thigh"},
    {"cameraGrade":"U"}, {"grade":"pass"}, {"keep":True},
])
def test_invalid_facts_rejected(facts):
    s = sample()
    with pytest.raises(ValueError):
        cal.calibrate([s], [label(s, "a", facts=facts)])


def test_incompatible_independent_partial_votes_are_not_merged():
    s = sample()
    a = label(s, "A", facts={"knees":"complete"})
    b = label(s, "B", facts={"lowestVisible":"thigh"})
    row = cal.calibrate([s],[a,b])["samples"][0]
    assert not row["facts"] and set(row["disputed"]) == {"knees","lowestVisible"}


def test_close_and_shoulder_only_compare_like_observations():
    s = sample("close")
    l = label(s, "A", facts={"headBand":"inside","lowestVisible":"shoulder"})
    v = cal.calibrate([s],[l])["observations"]["sources"]["vision"]
    assert v["headBand"]["same"] == 1 and v["lowestVisible"]["different"] == 1
    s = sample("shoulder")
    s["review"]["geometry"] = dict(shoulder="left")
    s["review"]["localGeometry"] = dict(kind="shoulder", composition=dict(shoulder="right"))
    obs = cal.calibrate([s],[label(s, "A", facts={"shoulder":"left"})])["observations"]["sources"]
    assert obs["vision"]["shoulder"]["same"] == 1 and obs["local"]["shoulder"]["different"] == 1


def test_sheet_fields_and_duplicate_cli_inputs(tmp_path, monkeypatch):
    s = sample()
    file = tmp_path/"f.png"
    Image.new("RGB",(20,20)).save(file)
    s["image"] = sha256(file.read_bytes()).hexdigest()
    html = sheet([s], {s["image"]:file})
    for key in ("front", "lowestVisible", "knees", "obstruction", "cameraGrade", "grade"):
        assert f'data-key="{key}"' in html
    assert 'data-key="headBand"' not in html
    args = ["calibrate",str(tmp_path/"s.json")]
    (tmp_path/"s.json").write_text(json.dumps([s]), encoding="utf8")
    for reviewer in ("A", "B"):
        path = tmp_path/f"{reviewer}.json"
        path.write_text(json.dumps([label(s, reviewer, grade="S2")]), encoding="utf8")
        args.extend(["--labels", str(path)])
    report = tmp_path/"report.json"
    monkeypatch.setattr(sys, "argv", args+["--output", str(report)])
    cal.main()
    result = json.loads(report.read_text("utf8"))
    assert result["submissions"] == 2 and result["severity"]["unknown"] == 1
    with pytest.raises(FileExistsError):
        cal.main()
