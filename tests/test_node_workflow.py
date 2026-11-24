import base64
import io

import pytest

from little_crew.api.server import ApiServer
from little_crew.runtime.video import find_ffmpeg


def test_canvas_instances_keep_their_own_inputs_and_one_output():
    status, response = ApiServer().route("POST", "/v1/workflow", {
        "nodes": [
            {"id": "scene-a", "role": "scene_designer", "output": "scene.library", "scene": 2},
            {"id": "scene-b", "role": "scene_designer", "output": "scene.library"},
            {"id": "shots", "role": "storyboard_artist", "output": "shot.list"},
            {"id": "a", "output": "script.final", "text": "[场1] 站台\n下雨。\n[场2] 车厢\n门开了。"},
            {"id": "b", "output": "script.final", "text": "[场1] 天台\n风吹过栏杆。"},
        ],
        "edges": [
            {"from": "a", "to": "scene-a"}, {"from": "b", "to": "scene-b"},
            {"from": "a", "to": "shots"}, {"from": "scene-a", "to": "shots"},
        ],
    })
    assert status == 200, response
    nodes = response["nodes"]
    assert all(node["status"] == "ready" for node in nodes.values()), nodes
    assert [row["space"] for row in nodes["scene-a"]["value"]["scenes"]] == ["门开了。"]
    assert [row["space"] for row in nodes["scene-b"]["value"]["scenes"]] == ["风吹过栏杆。"]
    assert nodes["shots"]["type"] == "shot.list"
    assert len(nodes["shots"]["value"]["shots"]) == 4


def test_failed_branch_is_reported_without_blocking_another_branch():
    status, response = ApiServer().route("POST", "/v1/workflow", {
        "nodes": [
            {"id": "a", "output": "script.final", "text": ""},
            {"id": "b", "output": "script.final", "text": "站台空无一人。"},
            {"id": "scene-a", "role": "scene_designer", "output": "scene.library"},
            {"id": "scene-b", "role": "scene_designer", "output": "scene.library"},
        ],
        "edges": [{"from": "a", "to": "scene-a"}, {"from": "b", "to": "scene-b"}],
    })
    assert status == 200, response
    assert response["nodes"]["a"]["status"] == "failed"
    assert response["nodes"]["scene-a"]["status"] == "blocked"
    assert response["nodes"]["scene-b"]["status"] == "ready"


def test_each_typed_input_has_a_single_source():
    status, response = ApiServer().route("POST", "/v1/workflow", {
        "nodes": [
            {"id": "a", "output": "script.final", "text": "站台。"},
            {"id": "b", "output": "script.final", "text": "天台。"},
            {"id": "scene", "role": "scene_designer", "output": "scene.library"},
        ],
        "edges": [{"from": "a", "to": "scene"}, {"from": "b", "to": "scene"}],
    })
    assert status == 400
    assert "只能连接一份产物" in response["error"]


def test_uploaded_frame_renders_through_camera_node(tmp_path, monkeypatch):
    image = pytest.importorskip("PIL.Image")
    if not find_ffmpeg():
        pytest.skip("本地视频测试需要 FFmpeg")
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path))
    api = ApiServer()

    def upload(color):
        raw = io.BytesIO()
        image.new("RGB", (96, 72), color).save(raw, "JPEG")
        encoded = base64.b64encode(raw.getvalue()).decode("ascii")
        status, response = api.route("POST", "/v1/workflow-frames", {"image": encoded})
        assert status == 201, response
        frame = response["frame"]
        status, contents = api.route("GET", f"/v1/workflow-media/{frame}", {})
        assert status == 200
        assert contents.startswith(b"\x89PNG")
        return frame

    graph = {
        "nodes": [
            {"id": "a", "output": "shot.image", "frame": upload("red")},
            {"id": "b", "output": "shot.image", "frame": upload("blue")},
            {"id": "camera-a", "role": "camera_operator", "output": "shot.video", "seconds": 1, "fps": 12},
            {"id": "camera-b", "role": "camera_operator", "output": "shot.video", "seconds": 1.5, "fps": 24},
            {"id": "unwired", "role": "camera_operator", "output": "shot.video"},
        ],
        "edges": [{"from": "a", "to": "camera-a"}, {"from": "b", "to": "camera-b"}],
    }
    status, response = api.route("POST", "/v1/workflow", graph | {"target": "camera-a"})
    assert status == 200
    assert set(response["nodes"]) == {"a", "camera-a"}
    assert response["nodes"]["camera-a"]["status"] == "ready", response

    status, response = api.route("POST", "/v1/workflow", graph)
    assert status == 200
    assert response["nodes"]["unwired"]["status"] == "blocked"
    clips = []
    for node, seconds, fps in (("camera-a", 1, 12), ("camera-b", 1.5, 24)):
        result = response["nodes"][node]
        assert result["status"] == "ready", result
        value = result["value"]
        assert value["seconds"] == pytest.approx(seconds, abs=0.08)
        assert value["fps"] == fps
        status, contents = api.route("GET", value["video"], {})
        assert status == 200
        assert contents[4:8] == b"ftyp"
        clips.append(value["video"])
    assert clips[0] != clips[1]


def test_all_episode_professions_execute_on_one_graph(tmp_path, monkeypatch):
    from little_crew.agent.roster import DEFAULT_ROSTER
    from little_crew.runtime.node_workflow import ROLE_CONTRACTS

    pytest.importorskip("PIL")
    if not find_ffmpeg():
        pytest.skip("本地视频测试需要 FFmpeg")
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path))
    graph = {
        "nodes": [
            {"id": "story", "output": "source.novel", "text": "[场1] 末班站台\n林夏：「信给你。」\n林夏上车。"},
        ],
        "edges": [],
    }

    def job(node_id, role, output, *sources, **params):
        graph["nodes"].append({"id": node_id, "role": role, "output": output, **params})
        graph["edges"].extend({"from": source, "to": node_id} for source in sources)

    job("draft", "screenwriter", "script.draft", "story")
    job("planning", "script_planner", "script.planning", "draft")
    job("final", "screenwriter", "script.final", "draft", "planning")
    job("plan", "producer", "episode.plan", "final")
    job("art", "production_designer", "art.bible", "final", "plan")
    job("space", "scene_designer", "scene.library", "final", "art")
    job("character", "character_designer", "character.sheet", "final")
    job("light", "gaffer", "lighting.plan", "space")
    job("shot", "storyboard_artist", "shot.list", "final", "character", "space", "light", "plan", "art")
    job("frame", "first_frame_designer", "shot.image", "shot", frame="demo:a")
    job("previs", "previs", "previs.layouts", "shot")
    job("schedule", "producer", "production.schedule", "shot")
    job("music", "audio_engineer", "shot.music", "shot")
    job("cover", "cover_designer", "cover.image", "frame")
    job("continuity", "continuity_supervisor", "continuity.report", "frame", "character", "shot")
    job("camera1", "camera_operator", "shot.video", "frame", seconds=1, fps=12)
    job("camera2", "camera_operator", "shot.video", "frame", seconds=1.5, fps=30)
    job("pre-review", "review_board", "review.verdict", "shot")
    job("post-plan", "post_production", "post.plan", "final", "shot", "pre-review")
    job("master", "post_production", "episode.master", "camera1", "camera2", "music", "post-plan")
    job("audit", "compliance_officer", "compliance.report", "master")
    job("review", "review_board", "review.verdict", "master", "continuity", "shot")

    assert {node["role"] for node in graph["nodes"] if "role" in node} == {role.agent_id for role in DEFAULT_ROSTER}
    api = ApiServer()
    status, catalog = api.route("GET", "/v1/crew", {})
    assert status == 200
    assert len(catalog["roles"]) == 17
    assert {role["id"] for role in catalog["roles"]} == {
        role_id for role_id in ROLE_CONTRACTS
    } == {role.agent_id for role in DEFAULT_ROSTER}
    status, result = api.route("POST", "/v1/workflow", graph)
    assert status == 200, result
    nodes = result["nodes"]
    assert not {key: value for key, value in nodes.items() if value["status"] != "ready"}
    assert [section["title"] for section in nodes["planning"]["value"]["sections"]] == ["剧情结构", "文风"]
    assert nodes["frame"]["value"]["shotNumber"] == 1
    assert nodes["review"]["value"]["mediaJudgment"] == "unverified"
    assert nodes["master"]["value"]["seconds"] == 2.5
    assert nodes["master"]["value"]["audioTracks"] == ["music"]
    assert "reviewIssues" in nodes["post-plan"]["value"]
    for node_id, field, signature in (("cover", "image", b"\x89PNG"), ("music", "audio", b"RIFF"),
                                      ("master", "video", b"ftyp")):
        status, body = api.route("GET", nodes[node_id]["value"][field], {})
        assert status == 200 and signature in body[:16]

    status, result = api.route("POST", "/v1/workflow", graph | {"target": "camera1", "downstream": True})
    assert status == 200, result
    assert {"master", "audit", "review"} <= result["nodes"].keys()
    assert "cover" not in result["nodes"]

    # 2026-11-23：旧的双审节点（dramaturge/story_editor 直连画布）已随旧画布删除。
    # 现在只有剧本策划一个审读节点，终稿走 screenwriter 的 final 产物。
    planning = [{"id": "planning", "role": "script_planner", "output": "script.planning"}]
    revised = {"nodes": [node for node in graph["nodes"] if node["id"] in {"story", "draft", "final"}] + planning,
               "edges": [{"from": source, "to": target} for source, target in (
                   ("story", "draft"), ("draft", "final"), ("draft", "planning"), ("planning", "final"))]}
    status, result = api.route("POST", "/v1/workflow", revised)
    assert status == 200 and result["nodes"]["final"]["status"] == "ready", result


def test_generated_first_frame_is_a_typed_camera_input(tmp_path):
    from little_crew.runtime.node_workflow import execute_node_workflow

    image = pytest.importorskip("PIL.Image")
    if not find_ffmpeg():
        pytest.skip("本地视频测试需要 FFmpeg")
    rendered = tmp_path / "renderer-output.jpg"
    image.new("RGB", (96, 72), "red").save(rendered, "JPEG")
    requests = []

    def render_image(body):
        requests.append(body)
        return rendered

    result = execute_node_workflow({
        "nodes": [
            {"id": "script", "output": "script.final", "text": "[场1] 站台\n列车进站。林夏上车。"},
            {"id": "board", "role": "storyboard_artist", "output": "shot.list"},
            {"id": "frame", "role": "first_frame_designer", "output": "shot.image",
             "params": {"prompt": "雨夜", "shotNumber": 2, "width": 640}},
            {"id": "camera", "role": "camera_operator", "output": "shot.video", "seconds": 1},
        ],
        "edges": [{"from": "script", "to": "board"}, {"from": "board", "to": "frame"},
                  {"from": "frame", "to": "camera"}],
    }, media_root=tmp_path / "workflow-media", render_image=render_image)
    assert result["nodes"]["frame"]["status"] == "ready", result
    assert result["nodes"]["camera"]["status"] == "ready", result
    assert "林夏上车" in requests[0]["prompt"] and "雨夜" in requests[0]["prompt"]
    assert requests[0]["width"] == 640


def test_incompatible_variant_connection_fails_before_running():
    graph = {
        "nodes": [
            {"id": "shot-list", "role": "storyboard_artist", "output": "shot.list"},
            {"id": "master", "role": "post_production", "output": "episode.master"},
        ],
        "edges": [{"from": "shot-list", "to": "master"}],
    }
    status, response = ApiServer().route("POST", "/v1/workflow", graph)
    assert status == 400
    assert "shot.list" in response["error"]


def test_one_shot_list_drives_independent_frame_designers_and_ordered_clips(tmp_path, monkeypatch):
    pytest.importorskip("PIL.Image")
    if not find_ffmpeg():
        pytest.skip("本地视频测试需要 FFmpeg")
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path))
    api = ApiServer()

    def unexpected_render(_body):
        pytest.fail("分镜师采用现有首帧时不能调用出图通道")

    monkeypatch.setattr(api, "_workflow_image", unexpected_render)
    graph = {
        "nodes": [
            {"id": "script", "output": "script.final", "text": "[场1] 车站\n列车进站。林夏上车。"},
            {"id": "shots", "role": "storyboard_artist", "output": "shot.list"},
            {"id": "reference", "output": "shot.image", "frame": "demo:b"},
            {"id": "first", "role": "first_frame_designer", "output": "shot.image", "frame": "demo:a"},
            {"id": "second", "role": "first_frame_designer", "output": "shot.image", "params": {"shotNumber": 2}},
            {"id": "camera1", "role": "camera_operator", "output": "shot.video", "seconds": 1},
            {"id": "camera2", "role": "camera_operator", "output": "shot.video", "seconds": 1},
            {"id": "master", "role": "post_production", "output": "episode.master"},
        ],
        "edges": [{"from": a, "to": b} for a, b in [
            ("script", "shots"), ("shots", "first"), ("shots", "second"), ("reference", "second"),
            ("first", "camera1"), ("second", "camera2"), ("shots", "camera2"),
            ("camera2", "master"), ("camera1", "master"),
        ]],
    }
    status, result = api.route("POST", "/v1/workflow", graph)
    assert status == 200
    nodes = result["nodes"]
    assert all(value["status"] == "ready" for value in nodes.values()), nodes
    assert nodes["first"]["value"]["frameSource"] == "sample"
    assert nodes["second"]["value"]["frameSource"] == "linked"
    assert nodes["camera2"]["value"]["shotId"] == nodes["second"]["value"]["shot"]["shotId"]
    timeline = nodes["master"]["value"]["timeline"]
    assert [clip["shotNumber"] for clip in timeline] == [2, 1]
    assert [(clip["start"], clip["end"]) for clip in timeline] == [(0, 1), (1, 2)]


def test_episode_cannot_create_two_shot_lists():
    status, result = ApiServer().route("POST", "/v1/workflow", {"nodes": [
        {"id": "shots-a", "role": "storyboard_artist", "output": "shot.list"},
        {"id": "shots-b", "role": "storyboard_artist", "output": "shot.list"},
    ]})
    assert status == 400
    assert "一集只使用一张镜头表" in result["error"]


def test_historical_combined_storyboard_frame_node_is_rejected(tmp_path):
    """2026-11-23：旧的「分镜师直接出首帧」节点已随旧画布删除。

    那时 `storyboard_artist` 声明过 `shot.breakdown` / `shot.image` 两个产物
    （契约里的 `legacyOutputs`）。现在首帧只由 `first_frame_designer` 产出，
    旧 ID 再提交应当**明确拒绝**，而不是悄悄按老语义跑。
    """
    from little_crew.api.server import ApiServer

    status, result = ApiServer().route("POST", "/v1/workflow", {
        "nodes": [
            {"id": "script", "output": "script.final", "text": "[场1] 车站\n列车进站。"},
            {"id": "old", "role": "storyboard_artist", "output": "shot.image", "frame": "demo:a"},
        ],
        "edges": [{"from": "script", "to": "old"}],
    })
    assert status == 400
    assert "不受支持" in result["error"]


def test_first_frame_designer_requires_a_shot_list(tmp_path):
    from little_crew.runtime.node_workflow import execute_node_workflow

    pytest.importorskip("PIL.Image")
    result = execute_node_workflow({
        "nodes": [
            {"id": "script", "output": "script.final", "text": "[场1] 车站\n列车进站。"},
            {"id": "new", "role": "first_frame_designer", "output": "shot.image", "frame": "demo:a"},
        ],
        "edges": [{"from": "script", "to": "new"}],
    }, media_root=tmp_path)
    assert result["nodes"]["new"]["status"] == "blocked"
    assert "shot.list" in result["nodes"]["new"]["error"]
