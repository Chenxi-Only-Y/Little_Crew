import base64
import io
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from threading import Thread

import pytest

from little_crew.api.server import ApiServer, _Handler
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


def test_workflow_video_can_seek_using_http_byte_ranges(tmp_path, monkeypatch):
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path))
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.delenv("LITTLE_CREW_API_TOKEN", raising=False)
    name = "a" * 32 + ".mp4"
    root = tmp_path / "_workflow_media"
    root.mkdir()
    (root / name).write_bytes(b"0123456789")

    class MediaHandler(_Handler):
        api = ApiServer()

    with ThreadingHTTPServer(("127.0.0.1", 0), MediaHandler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        connection = HTTPConnection(*server.server_address, timeout=5)
        try:
            url = f"/v1/workflow-media/{name}"
            for headers, status, content_range, body in (
                ({}, 200, None, b"0123456789"),
                ({"Range": "bytes=4-6"}, 206, "bytes 4-6/10", b"456"),
                ({"Range": "bytes=7-"}, 206, "bytes 7-9/10", b"789"),
                ({"Range": "bytes=-2"}, 206, "bytes 8-9/10", b"89"),
                ({"Range": "bytes=10-"}, 416, "bytes */10", b""),
            ):
                connection.request("GET", url, headers=headers)
                reply = connection.getresponse()
                assert reply.status == status
                assert reply.getheader("Accept-Ranges") == "bytes"
                assert reply.getheader("Content-Range") == content_range
                assert reply.read() == body
        finally:
            connection.close()
            server.shutdown()
            thread.join()


def test_previs_reconstruction_agent_preserves_cast_across_shots(blender_extension):
    from little_crew.agent.messages import Shot, ShotList
    from little_crew.agent.orchestrator import CrewOrchestrator
    from little_crew.agent.roles import role_implementation

    shots = ShotList(frm="reference", to="storyboard_artist", shots=(
        Shot(frm="reference", to="storyboard_artist", shot_id="A", duration_sec=2, characters=("A", "B")),
        Shot(frm="reference", to="storyboard_artist", shot_id="B", duration_sec=2, characters=("B", "A")),
    ))
    actors = {"A": {"start": [-.4, 3], "end": [-.4, 5], "action": "walk"}, "B": {"start": [.4, 3]}}
    observations = {"A": {"actors": actors, "follow": True}, "B": {"actors": actors}}
    engine = CrewOrchestrator().bind("previs", role_implementation("previs", "reconstruct")())
    result = engine.run_stage("previs", "previs.layouts",
                              {"shot.list": shots, "previs.observations": observations})
    assert result.ok, result.error
    first, second = engine.blackboard.value("previs.layouts")
    assert first["motion"]["follow"] and not second["motion"]["follow"]
    assert first["motion"]["tracks"][0]["color"] == second["motion"]["tracks"][1]["color"]
    assert first["motion"]["tracks"][0]["endZ"] == 5


def test_previs_manual_space_survives_camera_changes_and_export():
    from little_crew.runtime.previs import layout_to_spec
    from little_crew.runtime.workflow_previs import edit_layout, _canvas_layout

    initial = {
        "shotId": "SH-room", "shot": {"shot_size": "full", "lens_mm": 38, "azimuth_deg": 0,
                                      "angle_deg": 8, "duration_sec": 3, "camera_movement": "static"},
        "subjects": [],
    }
    wall = {"label": "墙体", "x": 1.5, "z": 5, "w": 3, "d": .2, "h": 2.5, "elevation_m": .4, "rotation_deg": 35}
    placement = {"azimuth_deg": 0, "distance": 3}
    layout = edit_layout(initial, {"shot": {"azimuth_deg": 120}, "set": [wall], "placement": placement})
    assert not [issue for issue in layout["issues"] if issue["severity"] == "blocker"]
    spec, warnings = layout_to_spec(_canvas_layout(layout), out_dir="")
    assert spec["placement"] == placement and spec["set"] == [wall]
    assert spec["shot"]["azimuth_deg"] == 120 and warnings == []


def test_canvas_previs_defaults_to_articulated_subjects_and_keeps_motion():
    from little_crew.runtime.previs import layout_to_spec
    from little_crew.runtime.workflow_previs import _canvas_layout, edit_layout

    subject = {"who": "A", "x": 0.2, "z": 3.0, "height_cm": 168, "rotation_deg": 35}
    layout = _canvas_layout({"shotId": "SH-001", "shot": {"duration_sec": 2}, "subjects": [subject]})
    spec, _ = layout_to_spec(layout, out_dir="unused")
    assert spec["form"] == "articulated"
    assert spec["subjects"] == [subject]
    assert "motion" not in spec

    track = {"who": "A", "endX": 0.6, "endZ": 4.0, "action": "walk", "turn": 15}
    animated = _canvas_layout({**layout, "motion": {"tracks": [track], "follow": True}})
    spec, _ = layout_to_spec(animated, out_dir="unused")
    assert spec["motion"]["follow"] is True
    assert {key: spec["motion"]["tracks"][0][key] for key in track} == track

    swapped = edit_layout(animated, {"subjects": [{**subject, "who": "B"}]})
    spec, _ = layout_to_spec(swapped, out_dir="unused")
    assert spec["motion"]["tracks"] == []
    control, _ = layout_to_spec(animated, out_dir="unused", form="figure")
    assert control["form"] == "figure" and "motion" not in control


def test_storyboard_splits_multi_scene_script_into_batches():
    """镜头多时按场分批生成，避免整集 JSON 撞输出上限。"""
    from types import SimpleNamespace

    from little_crew.agent.roles.storyboard_artist import StoryboardArtistLlm

    plan = {"scenes": [{"sceneId": f"S0{i}", "shotBudget": 4} for i in range(1, 6)]}
    draft = SimpleNamespace(episode_id="E01", title="夜班便利店",
                            scenes=tuple({"scene_id": f"S0{i}", "text": "便利店夜班。"} for i in range(1, 6)))
    artist = StoryboardArtistLlm(client=object(), plan=plan)
    batches = artist._scene_batches(draft)
    assert len(batches) >= 2, batches
    assert sum(len(batch.scenes) for batch in batches) == 5
    single = SimpleNamespace(episode_id="E01", title="单场", scenes=(draft.scenes[0],))
    assert artist._scene_batches(single) == [single]


def test_storyboard_prompt_example_and_empty_optional_fields_pass_strict_validation():
    import json
    import re
    from types import SimpleNamespace

    from little_crew.agent.roles.storyboard_artist import STORYBOARD_SYSTEM, StoryboardArtistLlm

    sample = json.loads(re.search(r'\{\n  "shots": \[.*?\n\}', STORYBOARD_SYSTEM, re.S).group())
    first = {**sample["shots"][0], "sceneId": "S01"}
    second = {**first, "shotSize": "close", "special": "", "cameraRecipe": "",
              "cameraAngle": None, "transition": ""}
    draft = SimpleNamespace(scenes=({"scene_id": "S01"},))
    artist = StoryboardArtistLlm(client=object(), strict_schema=True)
    shots, problems = artist._to_shots({"shots": [first, second]}, draft)
    assert len(shots) == 2 and not problems, problems

    for key, value in (("special", "invalid"), ("cameraRecipe", "invalid"),
                       ("durationSec", 0), ("characters", "林晚"), ("description", "")):
        _, problems = artist._to_shots({"shots": [first, {**second, key: value}]}, draft)
        assert any(key in problem or key == "durationSec" and "时长" in problem for problem in problems), problems


def test_shot_direction_reaches_downstream_prompts_with_legacy_shots(tmp_path):
    from pathlib import Path
    from types import SimpleNamespace

    from little_crew.agent.messages import ShotList
    from little_crew.agent.roles.continuity_supervisor import cross_shot_audit
    from little_crew.agent.roles.post_production import build_plan
    from little_crew.agent.roles.previs import PrevisAgentLlm
    from little_crew.agent.roles.storyboard_artist import STORYBOARD_SYSTEM, StoryboardArtistLlm
    from little_crew.agent.shot_direction import video_prompt
    from little_crew.runtime.engine_node_cache import _restore, shot_signature
    from little_crew.runtime.node_workflow_roles import RoleRun, _render_first_frame

    draft = SimpleNamespace(episode_id="E01", scenes=({"id": "S01", "dialogue": [
        {"character": "林夏", "line": "你还在等他吗？"},
    ]},))
    original = {"sceneId": "S01", "durationSec": 4, "characters": ["林夏"], "description": "林夏站在门外。"}
    direction = {"startState": "右手握住门把手", "endState": "门保持打开", "beats": [
        {"startSec": 0, "endSec": 2, "action": "用右手推门", "sound": "门锁轻响"},
        {"startSec": 1, "endSec": 3, "action": "重叠的不合法动作"},
        {"startSec": 2, "endSec": 4, "speaker": "林夏", "line": "你还在等他吗？"},
    ]}
    storyboard = StoryboardArtistLlm(client=object())
    assert "严格 JSON" in STORYBOARD_SYSTEM and "endState" in STORYBOARD_SYSTEM
    assert "林夏：「你还在等他吗？」" in storyboard._build_prompt(draft)
    shots, problems = storyboard._to_shots({"shots": [{**original, "direction": direction}, original]}, draft)
    assert not problems
    assert "direction" not in shots[1].as_dict()
    listing = ShotList(frm="storyboard_artist", to="*", shots=tuple(shots), total_seconds=8)
    restored = _restore("shot.list", listing.as_dict())
    first = restored.shots[0].as_dict()
    assert len(first["direction"]["beats"]) == 2
    assert shot_signature(shots[0]) == shot_signature(restored.shots[0])
    assert shot_signature(first) != shot_signature({**first, "direction": {}})

    previs_prompt, previs_system = PrevisAgentLlm(client=object())._render(first)
    assert "右手握住门把手" in previs_prompt and "关节人偶" in previs_system
    sample = Path(__file__).resolve().parents[1] / "assets" / "demo" / "shot-01.jpg"
    requests = []
    run = RoleRun(engine=None, node={"params": {"prompt": "保留原自定义指令"}}, payload={}, media_root=tmp_path,
                  ffmpeg=None, render_image=lambda request: requests.append(request) or sample)
    _render_first_frame(run, restored, [])
    prompt = requests[0]["prompt"]
    assert "林夏站在门外" in prompt and "右手握住门把手" in prompt and "保留原自定义指令" in prompt
    assert "门保持打开" not in prompt and "门锁轻响" not in prompt
    prompt = video_prompt(original["description"], first, seconds=2, native_audio=True)
    assert "0–1 秒" in prompt and "门锁轻响" in prompt and "林夏：「你还在等他吗？」" in prompt
    assert "门保持打开" in prompt and "重叠的" not in prompt
    assert "门锁轻响" not in video_prompt(original["description"], first, seconds=2)
    post = build_plan({"shot.list": restored.shots})
    assert post["audioStrategy"] == "tts" and post["soundCues"][0]["sound"] == "门锁轻响"
    assert build_plan({"shot.list": restored.shots, "shot.music": {"audio": "explicit"}})["audioStrategy"] == "tts+bgm"
    second = shots[1].as_dict()

    def review(prompt, image, **options):
        assert "上镜结束：门保持打开" in prompt and image
        return '{"consistent":true,"issues":[]}'

    images = {row["shotId"]: str(sample) for row in (first, second)}
    audit = cross_shot_audit([first, second], images, client=SimpleNamespace(chat_image=review))
    assert audit["reviewedPairs"] == 1 and audit["performed"]


@pytest.mark.requires_ffmpeg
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


@pytest.mark.requires_ffmpeg
def test_all_episode_professions_execute_on_one_graph(film_extension, blender_extension, tmp_path, monkeypatch):
    from little_crew.agent.roster import DEFAULT_ROSTER
    from little_crew.runtime.node_workflow import ROLE_CONTRACTS
    from little_crew.runtime.node_workflow_media import ffmpeg_run

    pytest.importorskip("PIL")
    from PIL import Image

    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        pytest.skip("本地视频测试需要 FFmpeg")
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path))

    def synth_fixture(_text, output, **_options):
        ffmpeg_run(ffmpeg, ["-f", "lavfi", "-i", "sine=d=0.3", "-y", str(output)])
        return {"ok": True, "seconds": 0.3}

    monkeypatch.setattr("little_crew.runtime.tts_breeze.synth_server", synth_fixture)
    api = ApiServer()
    raw = io.BytesIO()
    Image.new("RGB", (64, 64), "gray").save(raw, "PNG")
    status, uploaded = api.route("POST", "/v1/workflow-frames",
                                 {"image": base64.b64encode(raw.getvalue()).decode("ascii")})
    assert status == 201, uploaded
    prop_ref = uploaded["frame"]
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
    job("prop", "prop_designer", "prop.image", "final", adoptReference=True, referenceImage=prop_ref)
    job("light", "gaffer", "lighting.plan", "space")
    job("shot", "storyboard_artist", "shot.list", "final", "character", "space", "light", "plan", "art")
    job("frame", "first_frame_designer", "shot.image", "shot", frame="demo:a")
    job("previs", "previs", "previs.layouts", "shot")
    job("schedule", "producer", "production.schedule", "shot")
    job("music", "composer", "shot.music", "shot")
    job("dialogue", "dialogue_editor", "shot.voice", "final")
    job("cover", "cover_designer", "cover.image", "frame")
    job("continuity", "continuity_supervisor", "continuity.report", "frame", "character", "shot")
    job("camera1", "camera_operator", "shot.video", "frame", seconds=1, fps=12)
    job("camera2", "camera_operator", "shot.video", "frame", seconds=1.5, fps=30)
    job("technical", "technical_reviewer", "review.precompose", "camera1", "camera2")
    job("pre-review", "review_board", "review.verdict", "shot")
    job("post-plan", "post_production", "post.plan", "final", "shot", "pre-review")
    job("master", "film_editor", "episode.master", "camera1", "camera2", "music", "post-plan", "technical")
    job("audit", "compliance_officer", "compliance.report", "master")
    job("review", "review_board", "review.verdict", "master", "continuity", "shot")

    assert {node["role"] for node in graph["nodes"] if "role" in node} == {role.agent_id for role in DEFAULT_ROSTER}
    status, catalog = api.route("GET", "/v1/crew", {})
    assert status == 200
    assert {role["id"] for role in catalog["roles"]} == set(ROLE_CONTRACTS) == {
        role.agent_id for role in DEFAULT_ROSTER
    }
    status, result = api.route("POST", "/v1/workflow", graph)
    assert status == 200, result
    nodes = result["nodes"]
    assert not {key: value for key, value in nodes.items() if value["status"] != "ready"}
    assert [section["title"] for section in nodes["planning"]["value"]["sections"]] == ["剧情结构", "文风"]
    assert nodes["frame"]["value"]["shotNumber"] == 1
    assert nodes["review"]["value"]["mediaJudgment"] == "unverified"
    assert len(nodes["review"]["value"]["mediaChecks"]) == 3
    assert len(nodes["audit"]["value"]["mediaChecks"]) == 3
    assert nodes["master"]["value"]["seconds"] == 2.5
    assert nodes["master"]["value"]["audioTracks"] == ["music"]
    assert "reviewIssues" in nodes["post-plan"]["value"]
    assert len(nodes["technical"]["value"]["reviewedVideoDigests"]) == 2

    old_roles = {"previs": "storyboard_artist", "cover": "post_production", "continuity": "review_board",
                 "technical": "review_board", "master": "post_production",
                 "dialogue": "audio_engineer", "music": "audio_engineer"}
    legacy_nodes = [{**node, "role": old_roles[node["id"]]} if node["id"] in old_roles else node
                    for node in graph["nodes"]]
    status, legacy = api.route("POST", "/v1/workflow", {**graph, "nodes": legacy_nodes})
    assert status == 200, legacy
    assert all(legacy["nodes"][node_id]["status"] == "ready" for node_id in old_roles), legacy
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


@pytest.mark.requires_ffmpeg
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


@pytest.mark.requires_ffmpeg
def test_one_shot_list_drives_independent_frame_designers_and_ordered_clips(film_extension, tmp_path, monkeypatch):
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
