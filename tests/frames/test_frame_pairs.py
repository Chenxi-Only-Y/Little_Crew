"""Paired human preferences are evidence, never a proxy for production acceptance."""
from copy import deepcopy
from hashlib import sha256
import json
import sys

from PIL import Image
import pytest

from little_crew.runtime import frame_acceptance, frame_calibration
from little_crew.runtime.frame_blind_review import paired_sheet


@pytest.fixture
def pair(tmp_path):
    files, samples = {}, []
    shot = dict(shotId="s1", shotSize="medium", characters=["甲"], direction=dict(startState="甲站在桥边。"))
    c = frame_acceptance.contract(shot, {}, "<img onerror=alert(1)>")
    for color in ("red", "blue"):
        path = tmp_path / f"{color}.png"
        Image.new("RGB", (32, 24), color).save(path)
        image = sha256(path.read_bytes()).hexdigest()
        files[image] = path
        samples.append(dict(group="unseen-group", image=image, contract=deepcopy(c),
                            review=dict(verdict="pass", model="unseen-model", findings=[])))
    vote = dict(images=list(files), reviewer="reader", contractHash=c["hash"], choice=list(files)[0])
    return samples, files, vote


def test_paired_omits_scores_and_verifies_files(pair):
    samples, files, vote = pair
    page = paired_sheet(samples, files)
    assert page.count("data:image/jpeg;base64,") == 2
    assert all(k in page for k in files) and "两张都不合用" in page
    assert "unseen-" not in page and "<img onerror" not in page and "&lt;img onerror" in page
    assert vote["contractHash"] in page and "frame-pairs/v1" in page
    with pytest.raises(ValueError, match="两张"):
        paired_sheet(samples[:1], files)
    files[vote["choice"]].write_bytes(b"invalid")
    with pytest.raises(ValueError, match="指纹"):
        paired_sheet(samples, files)


def test_relative_preference_never_marks_usable(pair):
    samples, _, vote = pair
    other = dict(vote, reviewer="reader2", images=vote["images"][::-1], choice="neither")
    report = frame_calibration.calibrate(samples, preferences=[vote, other])
    row, = report.pop("preferences")
    assert row["disputed"] and row["counts"][vote["choice"]] == row["counts"]["neither"] == 1
    assert not report["labelled"] and report == frame_calibration.calibrate(samples)
    with pytest.raises(ValueError, match="重复"):
        frame_calibration.calibrate(samples, preferences=[vote, dict(other, reviewer=" reader ")])


@pytest.mark.parametrize("mutation", ["group", "contract", "hash", "other", "duplicate", "unknown"])
def test_reject_mismatched_pairs(pair, mutation):
    samples, files, vote = pair
    if mutation == "group":
        samples[1]["group"] = "other"
    elif mutation == "contract":
        samples[1]["contract"]["opening"] = "不同的开场"
    elif mutation == "hash":
        vote["contractHash"] = "x" * 64
    elif mutation == "other":
        vote["choice"] = "other"
    elif mutation == "duplicate":
        vote["images"][0] = vote["images"][1]
    else:
        vote["images"][0] = "0" * 64
    with pytest.raises(ValueError):
        frame_calibration.calibrate(samples, preferences=[vote])
    if mutation in ("group", "contract"):
        with pytest.raises(ValueError):
            paired_sheet(samples, files)


def test_legacy_and_pair_labels_in_one_cli(pair, tmp_path, monkeypatch, capsys):
    samples, _, vote = pair
    a, b = vote["images"]
    label = dict(reviewer="tester", contractHash=vote["contractHash"], split="fit", keep=False)
    batch = dict(format="frame-pairs/v1", labels=[dict(label, image=b)], preferences=[dict(vote, choice="tie")])
    paths = [tmp_path / f"{i}.json" for i in range(3)]
    for path, value in zip(paths, (samples, [dict(label, image=a)], batch)):
        path.write_text(json.dumps(value), "utf8")
    monkeypatch.setattr(sys, "argv", ["test", str(paths[0]), "--labels", str(paths[1]), "--labels", str(paths[2])])
    frame_calibration.main()
    result = json.loads(capsys.readouterr().out)
    assert result["labelled"] == 2 and result["preferences"][0]["counts"]["tie"] == 1
    assert all(row["expected"] is False for row in result["samples"])
