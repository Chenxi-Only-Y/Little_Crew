"""Series archives share reusable media without conflating same-number canvases."""
from pathlib import Path

import pytest

from little_crew.runtime import workspace_folders as folders


FIRST = {"season": "S01", "episode": "E01", "boardId": "one"}
SECOND = {"season": "S02", "episode": "E01", "boardId": "two"}


def collect(root, row, media, product, title):
    asset = "/v1/workflow-media/" + "a" * 32 + ".png"
    result = folders.collect(root, row["season"], row["episode"],
                             [{"title": title, "type": product, "value": {"image": asset}}],
                             media, work={**row, "workId": "work"})
    return Path(result["files"][0])


def test_root_is_the_selected_directory_and_assets_are_shared(tmp_path):
    root = tmp_path / "《远灯》"
    media = tmp_path / "media"
    media.mkdir()
    (media / ("a" * 32 + ".png")).write_bytes(b"asset")
    info = folders.prepare_work(root, "work", [FIRST, SECOND])
    assert info["episodes"] == [str(root / season / "E01") for season in ("S01", "S02")]
    assert folders.prepare_work(root, "work", [FIRST, SECOND]) == info
    for season in ("S01", "S02"):
        assert (root / season / "E01" / "成片").is_dir()
        assert not (root / season / "E01" / "角色").exists()
    for product, category in [("character.anchor_set", "角色"), ("scene.image", "场景"), ("prop.image", "道具")]:
        first = collect(root, FIRST, media, product, "第一版")
        second = collect(root, SECOND, media, product, "沿用")
        assert first == second and second.parent == root / "共享资产" / category
        assert second.read_bytes() == b"asset"
    a = collect(root, FIRST, media, "shot.image", "第一镜")
    b = collect(root, SECOND, media, "shot.image", "第一镜")
    assert a.parent == root / "S01/E01/首帧" and b.parent == root / "S02/E01/首帧"
    folders.rename_episode({"root": root, "workId": "work", **SECOND, "newEpisode": "E09"})
    assert a.is_file() and (root / "S02/E09/首帧" / b.name).is_file()
    with pytest.raises(ValueError):
        collect(root, SECOND, media, "shot.image", "迟到的旧请求")
    assert not (root / "S02/E01").exists()


def test_work_and_episode_ownership(tmp_path):
    root = tmp_path / "work"
    folders.prepare_work(root, "work", [FIRST])
    with pytest.raises(ValueError, match="其他作品"):
        folders.prepare_work(root, "other", [SECOND])
    with pytest.raises(ValueError):
        folders.prepare_work(root / "nested", "other", [FIRST])
    assert not (root / "nested").exists()
    with pytest.raises(ValueError, match="画布"):
        folders.prepare_work(root, "work", [{**FIRST, "boardId": "different"}])
    with pytest.raises(ValueError):
        folders.rename_episode({"root": root, "workId": "other", **FIRST, "newEpisode": "E02"})
    assert not (root / "S02").exists()


@pytest.mark.parametrize("bad", [{"episode": ".."}, {"season": "S01/../S02"}, {"episode": "NUL"},
                                 {"boardId": ""}, {"episode": "S02/E01"}, {"season": "第一季"}])
def test_invalid_batch_stays_unbound(tmp_path, bad):
    root = tmp_path / "new"
    with pytest.raises(ValueError):
        folders.prepare_work(root, "work", [FIRST, {**SECOND, **bad}])
    assert not root.exists()


def test_batch_conflict_does_not_claim_user_directory(tmp_path):
    root = tmp_path / "old"
    file = root / "S02/E01/notes"
    file.parent.mkdir(parents=True)
    file.write_bytes(b"keep")
    with pytest.raises(ValueError):
        folders.prepare_work(root, "work", [FIRST, SECOND])
    assert not (root / "S01").exists() and not (root / ".little-crew-work").exists()
    assert file.read_bytes() == b"keep"
