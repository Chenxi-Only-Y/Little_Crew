from PIL import Image

from little_crew.agent.episode_showrunner import split_episode_scripts
from little_crew.runtime.engine_canvas import build_engine_plan, engine_workflow, reconcile_storyboard
from little_crew.runtime.node_workflow import execute_node_workflow
from little_crew.runtime.series_assets import list_assets
from little_crew.runtime.workflow_previs import scene_geometry


def test_time_transition_reuses_room_and_preserves_weather_and_explicit_pins():
    from little_crew.runtime.series_continuity import scene_binding
    first = scene_binding("内景·松木修琴室·午后")
    second = scene_binding("内景·松木修琴室·午后转傍晚")
    assert second == {**first, "time": "黄昏"}
    assert scene_binding("松木修琴室·白天 至 夜晚（雨后）") == {**first, "time": "夜晚", "weather": "雨后"}
    assert scene_binding("松木修琴室·转角")["location"] == "松木修琴室·转角"
    assert scene_binding("松木修琴室·午后转角")["id"] != first["id"]
    pinned = scene_binding("松木修琴室", "[地点] 松木修琴室·午后转傍晚")["id"]
    assert scene_binding("内景·松木修琴室·午后转傍晚", pinned_ids={pinned})["id"] == pinned


def test_series_split_binds_same_location_without_merging_different_rooms():
    episodes = split_episode_scripts(
        "[第1集] 车站\n[场1] 内景·老车站·候车厅·白天\n@林夏 在长椅旁等候。\n"
        "[第2集] 雨夜\n[场1] 内景·旧站大厅·雨夜\n[地点] 老车站·候车厅\n@林夏 推门入内。\n"
        "[场2] 内景·老车站·值班室·夜\n@林夏 敲门。"
    )
    plans = [
        build_engine_plan({"script": row["script"], "episodeId": f"E{index:02}",
                           "sceneContinuity": True, "shotMode": "storyboard"})
        for index, row in enumerate(episodes, 1)
    ]
    day, (night, office) = plans[0]["sceneBindings"][0], plans[1]["sceneBindings"]
    assert day["id"] == night["id"] != office["id"]
    assert day["version"] == night["version"] == 1
    assert day["occurrenceId"] != night["occurrenceId"]
    assert (day["time"], day["weather"]) == ("白天", "")
    assert (night["time"], night["weather"]) == ("夜晚", "雨天")


def test_shots_reuse_pinned_scene_reference_and_geometry_across_episodes(blender_extension, tmp_path):
    picture = tmp_path / "scene.png"
    Image.new("RGB", (160, 90), "steelblue").save(picture)
    series, media, cache = (tmp_path / name for name in ("series", "media", "cache"))
    calls = []

    def render(request):
        calls.append(request)
        return picture

    def run(request, **extra):
        plan = build_engine_plan(request)
        _, workflow = engine_workflow({"plan": request, "confirmedHash": plan["hash"], **extra})
        result = execute_node_workflow(workflow, series_dir=series, media_root=media, cache_dir=cache,
                                       render_image=render)["nodes"]
        assert all(row["status"] == "ready" for row in result.values()), result
        return plan, result

    def expand(episode, state):
        request = {"script": f"[场1] 候车厅·{state}\n@林夏 走到长椅旁。", "episodeId": episode,
                   "sceneContinuity": True, "shotMode": "storyboard",
                   "products": ["scene.image", "previs.layouts"]}
        plan, results = run(request)
        return reconcile_storyboard(request, plan, results[f"shot.list:{episode}"])["request"]

    first = expand("E01", "白天")
    first_plan = build_engine_plan(first)
    binding = first_plan["sceneBindings"][0]
    first_white = next(node for node in first_plan["nodes"] if node["artifact"] == "previs.layouts")
    shot_id = first_white["shotIdentity"]["id"]
    bench = {"label": "固定长椅", "x": 1, "z": 6, "w": 2, "d": .5, "h": 1}
    _, day = run(first, previsEdits={first_white["id"]: {shot_id: {
        "set": [bench], "placement": {"azimuth_deg": 0, "distance": 5},
        "shot": {"azimuth_deg": 0},
    }}})
    day_layout = day[first_white["id"]]["value"][0]
    dusk = expand("E02", "午后转傍晚")
    dusk_plan, dusk_nodes = run(dusk)
    dusk_binding = dusk_plan["sceneBindings"][0]
    assert dusk_binding["occurrenceId"] != binding["occurrenceId"]
    assert dusk_binding == {**binding, "time": "黄昏", "occurrenceId": dusk_binding["occurrenceId"]}
    reuse = next(v["value"] for k, v in dusk_nodes.items() if k.startswith("scene.image:"))
    assert reuse["seriesContinuity"]["mode"] == "reused"
    second = expand("E02", "雨夜")
    second_plan = build_engine_plan(second)
    second_white = next(node for node in second_plan["nodes"] if node["artifact"] == "previs.layouts")
    _, night = run(second, previsEdits={second_white["id"]: {second_white["shotIdentity"]["id"]: {
        "shot": {"azimuth_deg": 90},
    }}})
    night_layout = night[second_white["id"]]["value"][0]
    assert day_layout["set"] == night_layout["set"]
    assert day_layout["placement"] == night_layout["placement"] == {"azimuth_deg": 0, "distance": 5}
    assert day_layout["shot"]["azimuth_deg"] == 0 and night_layout["shot"]["azimuth_deg"] == 90
    assert day_layout["sceneBinding"]["id"] == night_layout["sceneBinding"]["id"] == binding["id"]
    assert night_layout["sceneBinding"]["weather"] == "雨天"
    assert day["scene.image:scene-1"]["value"]["image"] == night["scene.image:scene-1"]["value"]["image"]
    assert len(calls) == 1


def test_new_geometry_version_does_not_replace_existing_version(tmp_path):
    request = {"script": "[场1] 候车厅·白天\n@林夏 等车。", "episodeId": "E01", "shotMode": "storyboard",
               "sceneContinuity": True}
    original = build_engine_plan(request)["sceneBindings"][0]
    version = {**original, "version": 2}
    layout = {"shotId": "SH-01", "shot": {}, "subjects": [], "set": [{"label": "墙", "x": 0, "z": 6}]}
    old_set = scene_geometry(tmp_path, original, layout)
    new_set = scene_geometry(tmp_path, version, {**layout, "set": [{"label": "新墙", "x": 0, "z": 8}]})
    assert scene_geometry(tmp_path, original, {**layout, "set": [{"label": "覆盖"}]}) == old_set
    assert scene_geometry(tmp_path, version) == new_set
    versions = list_assets(tmp_path, tmp_path / "media")["sceneVersions"]
    assert build_engine_plan({**request, "episodeId": "E02", "sceneVersions": versions})["sceneBindings"][0]["version"] == 2
    assert build_engine_plan(request)["sceneBindings"][0] == original


def test_shot_look_keeps_explicit_changes_and_resets_one_field():
    from little_crew.runtime.workflow_engines.video import prepare_shot
    from little_crew.runtime.generation_preview import generation_preview

    req = {"episodeId": "E01", "sceneContinuity": True, "products": ["shot.image", "shot.video"],
           "script": ("[场1] 候车厅·雨夜\n[换装] @林夏 红雨衣。\n[发型] @林夏 马尾。\n[状态] @林夏 袖口湿透。\n"
                      "@林夏 和 @小何 到站。\n[场2] 候车厅·清晨\n[状态] @林夏 重置。\n@林夏 离开。")}
    plan = build_engine_plan(req)
    body = {"plan": req, "confirmedHash": plan["hash"]}
    _, graph = engine_workflow(body, validate_dispatch=False)
    shot = {"characters": ["林夏"], "description": "抬头", "durationSec": 4}
    for kind in ("shot.image", "shot.video"):
        nodes = [n for n in graph["nodes"] if n["output"] == kind]
        first, last = nodes[0], nodes[-1]
        prepared, intro = prepare_shot(first, shot, None)
        assert all(s in intro for s in ("红雨衣", "马尾", "袖口湿透", "夜晚", "雨天", "候车厅"))
        assert "袖口湿透" not in prepare_shot(first, {**shot, "characters": ["小何"]}, None)[1]
        _, outro = prepare_shot(last, shot, None)
        assert all(s in outro for s in ("红雨衣", "马尾", "清晨"))
        assert "袖口湿透" not in outro and "雨天" not in outro
        preview = generation_preview({**body, "target": first["id"], "shot": shot})
        assert preview["continuityFacts"] == prepared["continuityFacts"]
    other = build_engine_plan({**req, "episodeId": "E02", "script": "[场1] 候车厅·夜\n@林夏 去买票。"})
    assert not any(n.get("characterStates") for n in other["nodes"])


def test_direct_video_keeps_look_without_creating_a_frame():
    from little_crew.runtime.workflow_engines.video import prepare_shot

    req = {"episodeId": "E01", "products": ["shot.video"], "videoInput": "text",
           "script": "[场1] 站台·日\n[换装] @林夏 蓝外套。\n@林夏 望向车窗。"}
    plan = build_engine_plan(req)
    assert not any(n["artifact"] == "shot.image" for n in plan["nodes"])
    node = next(n for n in plan["nodes"] if n["artifact"] == "shot.video")
    assert "蓝外套" in prepare_shot(node, {"characters": ["林夏"], "description": "望向车窗"}, None)[1]


def test_frame_generation_uses_same_state_as_preview(tmp_path):
    from little_crew.runtime.generation_preview import generation_preview

    req = {"episodeId": "E01", "script": "[场1] 候车厅·雨夜\n[换装] @林夏 红雨衣。\n[状态] @林夏 袖口湿透。\n@林夏 等车。",
           "sceneContinuity": True, "products": ["shot.image"]}
    plan = build_engine_plan(req)
    target = next(n["id"] for n in plan["nodes"] if n["artifact"] == "shot.image")
    body = {"plan": req, "confirmedHash": plan["hash"], "target": target}
    _, graph = engine_workflow(body)
    image = tmp_path / "blue.png"
    Image.new("RGB", (96, 64), "blue").save(image)
    calls = []

    def render(request):
        calls.append(request)
        return image

    row = execute_node_workflow(graph, media_root=tmp_path / "media", cache_dir=tmp_path / "cache",
                                render_image=render)["nodes"][target]
    assert row["status"] == "ready", row
    value = row["value"]
    preview = generation_preview({**body, "shot": value["shot"]})
    assert len(calls) == 1
    assert "红雨衣" in calls[0]["prompt"] and "袖口湿透" in calls[0]["prompt"]
    assert value["generationDetails"][-1]["continuityFacts"] == preview["continuityFacts"]


def test_station_weather_variants_reuse_scene_and_generated_character_but_not_manual_edits(tmp_path):
    from little_crew.runtime.engine_canvas import digest
    from little_crew.runtime.series_continuity import scene_binding, look_prompt, shot_look

    long = "外景·青石火车站台·雨夜"
    short = "外景·青石站台·夜（雨刚停）"
    bound = scene_binding(long)
    assert bound["id"] == scene_binding(short)["id"]
    assert scene_binding(short)["weather"] == "雨后"
    assert "不沿用参考图中的降雨" in look_prompt(shot_look({"sceneBinding": scene_binding(short)}, {}))
    assert scene_binding("青石站台（东口）·夜")["location"].endswith("(东口)")
    different = scene_binding(short, "[地点] 青石站台")
    assert bound["id"] != different["id"]
    assert scene_binding(short, pinned_ids=[different["id"]])["id"] == different["id"]
    assert scene_binding("青石公交站台")["id"] != bound["id"]
    picture = tmp_path / "scene.png"
    Image.new("RGB", (160, 90), "steelblue").save(picture)
    calls = []

    def render(request):
        calls.append(request["prompt"])
        return picture

    def run(ep, heading, prompt):
        request = {"script": f"[场1] {heading}\n@林夏 抬头。", "episodeId": ep, "sceneContinuity": True,
                   "style": "清透手绘二维漫剧风格", "products": ["scene.image", "character.anchor_set"]}
        plan = build_engine_plan(request)
        anchor = next(n["id"] for n in plan["nodes"] if n["artifact"] == "character.anchor_set")
        edits = {anchor: {"prompt": prompt, "seriesPromptHash": digest("林夏，站台等车")}} if prompt else {}
        _, workflow = engine_workflow({"plan": request, "confirmedHash": plan["hash"], "edits": edits})
        result = execute_node_workflow(workflow, series_dir=tmp_path / "series", media_root=tmp_path / "media",
                                       render_image=render)["nodes"]
        assert all(row["status"] == "ready" for row in result.values()), result
        return result[anchor]["value"]["image"]

    first = run("E01", long, "")
    baseline = len(calls)
    assert baseline >= 2 and run("E02", short, "林夏，站台等车") == first
    assert len(calls) == baseline
    run("E03", short, "另画一版红裙")
    assert len(calls) > baseline
