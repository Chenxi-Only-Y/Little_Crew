import json

from PIL import Image

from little_crew.runtime import generation_quality as quality, media_history
from little_crew.runtime.node_workflow_media import publish_image


def test_quality_series_and_recommendation(tmp_path):
    picture = tmp_path / "source.png"
    Image.new("RGB", (32, 32), "red").save(picture)
    node = {"id": "a", "output": "shot.image", "params": {
        "imageService": "registry-image:m", "promptStrategy": "explore", "width": 1024, "sourceText": "private"}}
    for i, rating in enumerate(("good", "good", "poor", None, "good")):
        board = "E02" if i == 2 else "E01"
        value = {"image": publish_image(tmp_path, picture), "creativeSelection": 2, "creativeVariants": ["a", "b", "c"],
                 "generationDetails": [{"stage": "文生图", "model": "M", "prompt": "private",
                                        "references": ["图"] if i == 4 else []}],
                 "visualReview": {"verdict": ["pass", "unverified", "revise", "pass", "pass"][i],
                                  "findings": [{"category": "costume"}]}}
        result = {"status": "ready", "type": "shot.image", "value": value, "seconds": i + 1}
        rev = media_history.save(tmp_path, tmp_path, board, node, result, str(i))
        assert media_history.read(tmp_path, tmp_path, board, node, rev)["settings"] == {"width": 1024}
        quality.register(tmp_path, "series", board, node, rev, result)
        if rating:
            quality.feedback(tmp_path, tmp_path, "series", board, node, rev, rating, ["action"] if rating == "poor" else [])
        quality.register(tmp_path, "series", board, node, rev, result)
    data = quality.summary(tmp_path, "series", "E01", "shot.image")
    assert data["scope"] == "series"
    rows = {s["mode"]: s for s in data["rows"]}
    row = rows["文生图"]
    assert row["recommended"] and (row["rated"], row["good"], row["count"]) == (3, 2, 4)
    assert (row["checked"], row["passed"], row["unverified"]) == (3, 2, 1)
    assert row["strategies"]["explore2"] == {"good": 2, "rated": 3}
    assert row["issues"] == {"action": 1}
    assert row["medianSeconds"] == 2.5 and row["medianCostCny"] is None
    assert not rows["参考图生图"]["recommended"]
    assert quality.summary(tmp_path, "other", "E01", "shot.image")["rows"] == []
    assert quality.summary(tmp_path, "series", "E01", "scene.image")["rows"] == []
    facts = quality.director_facts(data)
    assert facts["samples"][0]["recommended"] and "private" not in json.dumps(facts)
    assert "private" not in "".join(p.read_text(encoding="utf8") for p in (tmp_path / "quality").rglob("*.json"))


def test_video_measures_final_stage_only(tmp_path):
    node = {"id": "n", "output": "shot.video", "params": {"videoModel": "registry-video:x"}}
    result = {"type": "shot.video", "value": {"generationDetails": [
        {"model": "Image", "stage": "文生图"}, {"model": "Video", "stage": "首帧生视频"}]}}
    quality.register(tmp_path, None, "board", node, "cache", {**result, "cacheHit": True})
    quality.register(tmp_path, None, "board", {**node, "adoptReference": True}, "upload", result)
    quality.register(tmp_path, None, "board", node, "series", {**result, "evidence": {"implementations": ["series/reused-reference"]}})
    quality.register(tmp_path, None, "board", node, "real", result)
    data = quality.summary(tmp_path, None, "board", "shot.video")
    assert len(data["rows"]) == data["rows"][0]["count"] == 1
    assert data["rows"][0]["model"] == "Video" and quality.director_facts(data) == {}


def test_grouped_repair_requires_complete_matching_evidence():
    import pytest

    report = {"model": "vision", "verdict": "revise", "samples": ["首帧", "道具参考"],
              "findings": [{"sample": "首帧", "problem": "变色", "category": "prop"}]}
    pointer = {"report": "visualReview", "index": "all"}
    finding = quality.selected_finding({"value": {"visualReview": report}}, pointer)
    passed = {**report, "verdict": "pass", "findings": []}
    for patch in ({"samples": ["首帧"]}, {"model": "new"}, {"samplingIssues": ["缺帧"]}):
        assert quality.compare_repair(finding, {"visualReview": {**passed, **patch}})["status"] == "unverified"
    for patch in ({"verdict": "pass"}, {"verdict": "unverified"}, {"samples": ["道具参考"]},
                  {"findings": []}, {"samplingIssues": ["缺帧"]}):
        with pytest.raises(ValueError):
            quality.selected_finding({"value": {"visualReview": {**report, **patch}}}, pointer)
