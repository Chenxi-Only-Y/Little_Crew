import json
from contextlib import contextmanager
from threading import Condition
from time import monotonic, sleep
from types import SimpleNamespace
from urllib.request import Request, urlopen

import pytest

from little_crew.api.server import ApiServer, Run, episode_series_dir, serve
from little_crew.runtime.director_task import task_snapshot
from little_crew.agent.messages import ScriptDraft
from little_crew.runtime.engine_canvas import build_engine_plan, digest, workflow_board_identity
from little_crew.runtime import node_workflow_roles


def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path / "outputs"))
    api = ApiServer()
    plan = {"episodeId": "E01", "manual": True, "additions": [
        {"id": "board", "artifact": "shot.list", "position": {"x": 0, "y": 0}},
        {"id": "audit", "artifact": "review.precompose", "position": {"x": 310, "y": 0}},
        {"id": "master", "artifact": "episode.master", "position": {"x": 620, "y": 0}},
    ]}
    target = "shot.list:manual-board"
    context = {"request": plan, "selected": target,
               "edits": {target: {"sourceText": "[场1] 车站\n@林夏 等车。车灯亮起。"}}}
    return api, context, target


def propose(api, context, text):
    return api.route("POST", "/v1/director/propose", {"message": text, "context": context})


def confirm(api, context, proposal, *, allowed=True):
    return api.route("POST", "/v1/director/confirm", {
        "id": proposal["id"], "context": context, "confirmed": allowed,
    })


def test_director_splits_series_into_independent_storyboard_plans(tmp_path, monkeypatch):
    api, _, _ = setup(tmp_path, monkeypatch)
    first = "[场1] 站台\n[道具] 怀表\n@林夏 握紧怀表。车灯亮起。"
    second = "[场1] 车厢\n@林夏 在车厢坐下。她看向窗外。"
    status, preview = api.route("POST", "/v1/director/episodes/preview", {
        "script": f"# 第一集 末班车\n{first}\n[第2集] 来信\n{second}",
    })
    assert status == 200, preview
    assert preview["episodes"] == [{"title": "末班车", "script": first, "sceneCount": 1},
                                   {"title": "来信", "script": second, "sceneCount": 1}]
    assert not api.runs.all()

    for index, episode in enumerate(preview["episodes"], 1):
        code = f"E{index:02d}"
        request = {"episodeId": code, "script": episode["script"], "shotMode": "storyboard",
                   "products": ["shot.list", "previs.layouts", "prop.image"]}
        status, plan = api.route("POST", "/v1/engine-plan", request)
        assert status == 200 and plan["awaitingStoryboard"] and plan["characters"] == ["林夏"]
        status, started = api.route("POST", "/v1/engine-workflow", {
            "plan": request, "confirmedHash": plan["hash"], "target": f"shot.list:{code}",
        })
        assert status == 202, started
        deadline = monotonic() + 4
        while True:
            _, run = api.route("GET", "/v1/runs/" + started["runId"], {})
            if run["state"] not in {"pending", "running"}:
                break
            assert monotonic() < deadline
            sleep(.02)
        assert run["state"] == "succeeded", run
        expanded = run["result"]["replan"]["plan"]
        assert expanded["episodeId"] == code
        shots = expanded["shotLayout"]
        assert all(shot["sceneId"] == f"SC-{code}-001" for shot in shots)
        assert any(node["artifact"] == "previs.layouts" for node in expanded["nodes"])
        props = [node["prop"]["prop"] for node in expanded["nodes"] if "prop" in node]
        assert props == (["怀表"] if index == 1 else [])


def test_director_divides_only_at_scene_boundaries(tmp_path, monkeypatch):
    api, _, _ = setup(tmp_path, monkeypatch)
    url = "/v1/director/episodes/preview"
    script = "[场1] 站台\n@林夏 看向远处。\n## 2 车厢\n车灯亮起。\n[场3] 隧道\n窗外变暗。"
    status, preview = api.route("POST", url, {"script": script, "episodeCount": 2})
    assert status == 200, preview
    episodes = preview["episodes"]
    assert [row["sceneCount"] for row in episodes] == [2, 1]
    assert "\n".join(row["script"] for row in episodes) == script
    for invalid in ({"script": script}, {"script": script, "episodeCount": 4},
                    {"script": "[第1集] 开场\n[第2集] 后续\n正文"}):
        assert api.route("POST", url, invalid)[0] == 400


def test_director_preview_has_no_side_effect_and_confirms_exact_changes(tmp_path, monkeypatch):
    api, context, target = setup(tmp_path, monkeypatch)
    code, view = propose(api, context, "帮我写分镜提示词：窗外的雨映在玻璃上")
    assert code == 200, view
    assert view["kind"] == "proposal" and view["diff"][0]["nodeId"] == target
    assert "窗外的雨" in view["diff"][0]["after"]
    assert not api.runs.all()
    assert confirm(api, context, view, allowed=False)[0] == 400
    changed = {**context, "edits": {target: {"sourceText": "不同内容"}}}
    assert confirm(api, changed, view)[0] == 400
    status, reply = confirm(api, context, view)
    assert status == 200 and reply["edits"][target]["sourceText"] == view["diff"][0]["after"]
    assert confirm(api, context, view)[0] == 400
    ledger = (tmp_path / "runs" / "director-confirmations.jsonl").read_text(encoding="utf-8")
    assert "窗外的雨" not in ledger
    assert json.loads(ledger)["manualConfirmation"] is True


def test_director_turns_a_spoken_production_goal_into_a_new_episode(tmp_path, monkeypatch):
    api, context, target = setup(tmp_path, monkeypatch)
    monkeypatch.setattr("little_crew.runtime.director_brief.model_choices",
                        lambda: [{"id": "deepseek-flash", "configured": True}])
    context["nextEpisodeId"] = "E02"
    status, first = propose(api, context, "帮我做一个60s公益广告")
    assert status == 200 and first["op"] == "production", first
    assert first["brief"]["seconds"] == 60 and "反食品浪费" in first["reply"]
    for command, target_key, diff_label in (("8镜", "shotTarget", "分镜镜头目标"), ("8场", "sceneTarget", "剧本场次目标")):
        status, targeted = api.route("POST", "/v1/director/propose", {
            "message": command, "context": context, "brief": first["brief"],
        })
        assert status == 200 and targeted["brief"][target_key] == 8
        assert any(row["label"] == diff_label and row["after"] == 8 for row in targeted["diff"])
    status, ambiguous = api.route("POST", "/v1/director/propose", {
        "message": "改成8", "context": context, "brief": first["brief"],
    })
    assert status == 200 and ambiguous["kind"] == "clarification", ambiguous
    status, revised = api.route("POST", "/v1/director/propose", {
        "message": "主题改成文明养宠，改为45秒，先不要生成视频",
        "context": context, "brief": first["brief"],
    })
    assert status == 200 and revised["brief"]["seconds"] == 45, revised
    assert "文明养宠" in revised["reply"]
    assert confirm(api, {**context, "nextEpisodeId": "E03"}, revised)[0] == 400
    status, change = confirm(api, context, revised)
    assert status == 200 and change["request"]["episodeId"] == "E02", change
    assert change["edits"]["script.draft:E02"]["model"] == "deepseek-flash"
    assert "shot.video" not in change["request"]["products"]
    plan = build_engine_plan(change["request"])
    assert {"script.draft", "script.planning", "script.final", "shot.list"} <= {node["artifact"] for node in plan["nodes"]}
    assert "45 秒" in next(node["params"]["prompt"] for node in plan["nodes"] if node["artifact"] == "shot.list")
    assert not api.runs.all()
    assert context["selected"] == target and context["request"]["manual"] is True


def test_director_follows_up_for_a_missing_short_film_topic(tmp_path, monkeypatch):
    api, context, _ = setup(tmp_path, monkeypatch)
    monkeypatch.setattr("little_crew.runtime.director_brief.model_choices", lambda: [])
    status, answer = propose(api, context, "我想拍一部两分钟的短片")
    assert status == 200 and answer["kind"] == "clarification" and answer["brief"]["seconds"] == 120, answer
    status, card = api.route("POST", "/v1/director/propose", {
        "message": "一封迟到的信", "context": context, "brief": answer["brief"],
    })
    assert status == 200 and card["op"] == "production" and "一封迟到的信" in card["reply"], card
    assert not api.runs.all()


def test_director_production_expands_from_the_generated_final_script(tmp_path, monkeypatch):
    api, context, _ = setup(tmp_path, monkeypatch)
    monkeypatch.setattr("little_crew.runtime.director_brief.model_choices", lambda: [])
    original = node_workflow_roles.ROLE_RUNNERS["screenwriter"]

    def write_script(run):
        if run.output != "script.final":
            return original(run)
        return ScriptDraft(frm="screenwriter", to="storyboard_artist", episode_id="E02", title="节约粮食",
                           scenes=({"index": 1, "id": "SC-E02-001", "heading": "食堂", "text": "@小禾 按需取餐。"},
                                   {"index": 2, "id": "SC-E02-002", "heading": "回收台", "text": "@小禾 放下空餐盘。"}))

    monkeypatch.setitem(node_workflow_roles.ROLE_RUNNERS, "screenwriter", write_script)
    context["nextEpisodeId"] = "E02"
    status, view = propose(api, context, "帮我做一个60秒公益广告，先不生成视频")
    assert status == 200, view
    status, change = confirm(api, context, view)
    assert status == 200, change
    request = change["request"]
    plan = build_engine_plan(request)
    status, started = api.route("POST", "/v1/engine-workflow", {
        "plan": request, "confirmedHash": plan["hash"], "target": "shot.list:E02",
    })
    assert status == 202, started
    deadline = monotonic() + 6
    while True:
        _, run = api.route("GET", "/v1/runs/" + started["runId"], {})
        if run["state"] not in {"pending", "running"}:
            break
        assert monotonic() < deadline
        sleep(.02)
    assert run["state"] == "succeeded", run
    expanded = run["result"]["replan"]
    assert expanded["request"]["script"] == request["script"]
    assert expanded["plan"]["sceneCount"] == 2 and expanded["plan"]["characters"] == ["小禾"]
    assert {shot["sceneId"] for shot in expanded["plan"]["shotLayout"]} == {"SC-E02-001", "SC-E02-002"}
    assert {node["title"] for node in expanded["plan"]["nodes"] if node["artifact"] == "scene.image"} == {
        "场景参考图 · 食堂", "场景参考图 · 回收台",
    }
    assert build_engine_plan(expanded["request"]) == expanded["plan"]


def test_director_plans_nodes_and_protects_gate(tmp_path, monkeypatch):
    api, context, _ = setup(tmp_path, monkeypatch)
    for text in ("删除合成前检查", "跳过合规直接发布", "批准交付", "提高预算", "删除项目"):
        assert propose(api, context, text)[0] == 400
    audit = {**context, "selected": "review.precompose:manual-audit"}
    assert propose(api, audit, '调整参数：{"inputMode":"manual"}')[0] == 400
    status, card = propose(api, context, "添加场景参考图")
    assert status == 200, card
    status, edit = confirm(api, context, card)
    assert status == 200, edit
    assert [entry["artifact"] for entry in build_engine_plan(edit["request"])["nodes"]].count("scene.image") == 1


def test_director_runs_using_the_shared_workflow(tmp_path, monkeypatch):
    api, context, target = setup(tmp_path, monkeypatch)
    status, card = propose(api, context, "运行选中节点")
    assert status == 200 and card["cost"]["estimatedCny"] == 0, card
    assert not api.runs.all()
    status, started = confirm(api, context, card)
    assert status == 202, started
    task_url = "/v1/director/tasks/" + started["runId"]
    deadline = monotonic() + 6
    while True:
        _, run = api.route("GET", "/v1/runs/" + started["runId"], {})
        if run["state"] not in {"pending", "running"}:
            break
        assert monotonic() < deadline
        sleep(.025)
    assert run["result"]["nodes"][target]["status"] == "ready", run
    status, verified = api.route("GET", task_url, {})
    assert status == 200 and verified["state"] == "verified", verified
    assert verified["steps"][0]["id"] == target and verified["steps"][0]["evidence"]["provider"] == "storyboard_artist"
    status, reloaded = ApiServer().route("GET", task_url, {})
    assert status == 200 and reloaded["state"] == "verified" and reloaded["trace"], reloaded


def test_task_does_not_treat_a_successful_submission_as_a_deliverable():
    task = {"planHash": "verified-hash", "proposalId": "p", "steps": [
        {"id": "draft", "title": "草稿", "artifact": "script.draft"},
        {"id": "review", "title": "审片", "artifact": "review.verdict"},
    ]}
    run = Run("task", "engine-workflow", director_task=task)
    assert task_snapshot(run, None)["state"] == "pending"
    run.state = "succeeded"
    run.result = {"planHash": task["planHash"], "nodes": {
        "draft": {"status": "ready", "type": "script.draft", "value": {"scenes": []}},
    }}
    checked = task_snapshot(run, None)
    assert checked["state"] == "unverified"
    assert [step["status"] for step in checked["steps"]] == ["verified", "unverified"]
    run.result["nodes"]["review"] = {"status": "ready", "type": "review.verdict", "value": {"verdict": "reject"}}
    assert task_snapshot(run, None)["steps"][1]["verdict"] == "reject"


def test_model_reads_and_previews_only_after_confirmation(tmp_path, monkeypatch):
    from little_crew.runtime import director_dialogue

    api, context, target = setup(tmp_path, monkeypatch)
    context["seriesKey"] = "34971751-e1d9-4dc3-ad7d-60e625c24f32"
    fake = SimpleNamespace(model_id="fixture-model", spec=SimpleNamespace(display_name="Fixture Model"))
    selected_models = []
    def select(model_id=None):
        selected_models.append(model_id)
        return fake

    monkeypatch.setattr(director_dialogue, "select_client", select)
    monkeypatch.setattr(director_dialogue, "available_models", lambda: [{"id": fake.model_id, "title": fake.spec.display_name}])
    monkeypatch.setattr(director_dialogue, "model_name", lambda client: client.model_id)
    monkeypatch.setattr(director_dialogue, "provider_hash", lambda _client: "fixture-provider")
    rounds = []

    def deltas(_client, messages, *, before_request, **_options):
        before_request()
        rounds.append(messages[-1])
        if len(rounds) == 1:
            name, args = "read_artifact", {"nodeId": target}
        else:
            assert messages[-1]["role"] == "tool" and "尚无可验证" in messages[-1]["content"]
            name, args = "replan", {"instruction": "添加场景参考图"}
        yield {"content": "我先检查。", "tool_calls": [{"index": 0, "id": str(len(rounds)),
               "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}]}

    monkeypatch.setattr(director_dialogue, "_stream", deltas)
    assert api.route("GET", "/v1/director/models", {}) == (200, {"models": [{"id": fake.model_id, "title": fake.spec.display_name}]})
    code, offer = api.route("POST", "/v1/director/model-offer", {
        "message": "想看看接下来怎么做", "context": context, "modelId": fake.model_id,
    })
    assert code == 200 and offer["maxCostCny"] is None and not rounds, offer
    events = []
    with pytest.raises(ValueError, match="确认"):
        api.director.model_reply({"id": offer["id"], "context": context}, events.append)
    assert not rounds
    http = serve(port=0, api=api)
    try:
        data = json.dumps({"id": offer["id"], "context": context, "confirmed": True}).encode()
        request = Request(f"http://127.0.0.1:{http.server_address[1]}/v1/director/model-stream",
                          data=data, headers={"Content-Type": "application/json", "X-Little-Crew-Director": "1"})
        with urlopen(request, timeout=4) as response:
            assert response.headers.get_content_type() == "application/x-ndjson"
            events.extend(json.loads(line) for line in response)
    finally:
        http.shutdown()
        http.server_close()
    assert [event["kind"] for event in events] == ["round", "cost", "token", "tool", "artifact", "round", "cost", "token", "tool", "result"]
    assert all(event["pricing"] == "provider" and event["costCny"] is None for event in events if event["kind"] == "cost")
    assert selected_models == [fake.model_id, fake.model_id]
    ledger = [json.loads(row) for row in (tmp_path / "runs" / "director-confirmations.jsonl").read_text().splitlines()]
    assert [row["event"] for row in ledger if "event" in row] == ["round", "tool", "artifact", "round", "tool", "result"]
    assert ledger[-1]["childProposalId"] == events[-1]["value"]["id"]
    assert events[-1]["value"]["op"] == "add"
    assert not api.runs.all()
    assert confirm(api, context, events[-1]["value"])[0] == 200


@pytest.mark.parametrize("destination", ["shot.list:manual-board", "review.precompose:manual-audit", "shot.list:foreign"])
def test_model_prompt_writer_is_bound_to_the_confirmed_canvas(tmp_path, monkeypatch, destination):
    from little_crew.runtime import director_dialogue

    api, context, target = setup(tmp_path, monkeypatch)
    context["seriesKey"] = "55bce48d-0aaf-4450-b301-42d78336d11c"
    fake = SimpleNamespace(model_id="fixture-model", spec=SimpleNamespace(display_name="Fixture Model"))
    monkeypatch.setattr(director_dialogue, "select_client", lambda model_id=None: fake)
    monkeypatch.setattr(director_dialogue, "model_name", lambda client: client.model_id)
    monkeypatch.setattr(director_dialogue, "provider_hash", lambda _client: "fixture-provider")
    prompt = "站台上从中景向前缓推。保留雨夜和两人的站位。"

    def deltas(*_, before_request, **_options):
        before_request()
        yield {"tool_calls": [{"id": "prompt-call", "function": {"name": "write_prompt",
                "arguments": json.dumps({"nodeId": destination, "prompt": prompt}, ensure_ascii=False)}}]}

    monkeypatch.setattr(director_dialogue, "_stream", deltas)
    code, offer = api.route("POST", "/v1/director/model-offer", {"message": "帮我写分镜提示词", "context": context})
    assert code == 200
    body = {"id": offer["id"], "context": context, "confirmed": True}
    events = []
    if destination != target:
        with pytest.raises(ValueError, match="独立审核|不存在"):
            api.director.model_reply(body, events.append)
        assert all(event["kind"] != "result" for event in events)
    else:
        api.director.model_reply(body, events.append)
        proposal = events[-1]["value"]
        assert proposal["op"] == "edit" and proposal["diff"][0]["after"] == prompt
        assert confirm(api, {**context, "edits": {}}, proposal)[0] == 400
        code, change = confirm(api, context, proposal)
        assert code == 200 and change["edits"][target]["sourceText"] == prompt
    assert not api.runs.all()


def test_director_rerun_resolves_the_exact_node_id(tmp_path, monkeypatch):
    api, _, _ = setup(tmp_path, monkeypatch)
    request = {"episodeId": "E01", "manual": True, "additions": [
        {"id": key, "artifact": "script.draft", "position": {"x": index * 310, "y": 0}}
        for index, key in enumerate(("one", "two"))
    ]}
    target = "script.draft:manual-two"
    context = {"request": request, "selected": "script.draft:manual-one",
               "edits": {target: {"sourceText": "[场1] 走廊\n@小禾 推开门。"}}}
    code, card = propose(api, context, f"重跑 {target}")
    assert code == 200, card
    assert [step["id"] for step in card["affected"]] == [target]
    code, clarification = propose(api, context, "改成8")
    assert code == 200 and clarification["kind"] == "clarification" and "场次" in clarification["reply"]


def test_director_keeps_unpriced_cloud_execution_with_user(tmp_path, monkeypatch):
    api, context, target = setup(tmp_path, monkeypatch)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture")
    context["edits"][target]["model"] = "deepseek-flash"
    status, card = propose(api, context, "运行选中节点")
    assert status == 200 and card["cost"]["estimatedCny"] is None and card["manualRun"], card
    status, change = confirm(api, context, card)
    assert status == 200 and change["handoff"]["target"] == target and not api.runs.all()


def test_director_blocks_master_without_independent_review(tmp_path, monkeypatch):
    api, context, _ = setup(tmp_path, monkeypatch)
    context["request"]["additions"] = [row for row in context["request"]["additions"] if row["id"] != "audit"]
    context["selected"] = "episode.master:manual-master"
    status, response = propose(api, context, "运行成片")
    assert status == 400 and "合成前检查" in response["error"]
    assert not api.runs.all()


@pytest.mark.parametrize(("review", "error"), [
    ({"effectiveVerdict": "PASS"}, None),
    ({"verdict": "pass"}, None),
    ({"effectiveVerdict": "REJECT", "verdict": "PASS"}, "上游审片已退回"),
    ({"effectiveVerdict": "REVISE"}, "需要独立合成前检查通过"),
    (None, "需要独立合成前检查通过"),
])
def test_director_master_uses_normalized_independent_review(tmp_path, monkeypatch, review, error):
    calls = []
    monkeypatch.setattr(node_workflow_roles, "assemble_clips", lambda *args, **kw: calls.append(args) or {"video": "fixture"})
    name = f"{'a' * 32}.mp4"
    (tmp_path / name).write_bytes(b"approved video")
    source = f"/v1/workflow-media/{name}"
    payload = {"shot.video": [{"video": source}], "review.verdict": {"effectiveVerdict": "pass"}}
    if review is not None:
        payload["review.precompose"] = {**review, "reviewedVideoDigests":
                                        node_workflow_roles._reviewed_video_digests(tmp_path, [source])}
    run = node_workflow_roles.RoleRun(
        engine=None, node={"output": "episode.master", "directorRequireReview": True},
        payload=payload, media_root=tmp_path, ffmpeg="fixture", render_image=None,
    )
    if error:
        with pytest.raises(ValueError, match=error):
            node_workflow_roles._post_production(run)
        assert not calls
    else:
        assert node_workflow_roles._post_production(run) == {"video": "fixture"}
        assert len(calls) == 1


def test_director_pauses_and_resumes_only_after_confirmation(tmp_path, monkeypatch):
    api, context, _ = setup(tmp_path, monkeypatch)
    key = digest([context.get("seriesKey"), build_engine_plan(context["request"])["hash"]])
    run = api.runs.create("engine-workflow", workflow_scope=key)
    context["runId"] = run.run_id
    control = {"state": "running"}
    api._engine_controls[context["runId"]] = Condition(), control
    for text, before, after in (("暂停", "running", "paused"), ("继续", "paused", "running")):
        status, card = propose(api, context, text)
        assert status == 200 and control["state"] == before
        status, response = confirm(api, context, card)
        assert status == 200 and response["state"] == control["state"] == after


def test_director_model_catalog_and_stream_use_shared_backend_policy(monkeypatch):
    from little_crew.runtime import director_dialogue

    def model(model_id, *, allowed=(), local=False):
        backend = SimpleNamespace(path="/v1/chat/completions", is_local=local, allowed_agents=allowed,
                                  endpoint="https://example.invalid", insecure_tls=False)
        return SimpleNamespace(backends=[backend], model_id=model_id)

    admitted = model("allowed", allowed=("showrunner",))
    private = model("private", allowed=("screenwriter",))
    local = model("local", local=True)
    monkeypatch.setattr(director_dialogue, "text_models", lambda: [admitted, private, local])
    monkeypatch.setattr(director_dialogue, "resolve_api_key", lambda _: "fixture")
    assert director_dialogue._configured_models() == [admitted]
    monkeypatch.setattr(director_dialogue, "_payload", lambda *_: {})
    trace = []

    @contextmanager
    def slot(backend, model_id):
        assert backend is admitted.backends[0] and model_id == admitted.model_id
        trace.append("lock")
        yield
        trace.append("release")

    @contextmanager
    def transport(*args, **kwargs):
        assert trace == ["lock"]
        yield iter([b'data: {"choices":[{"delta":{"content":"ok"}}]}', b"data: [DONE]"])
        trace.append("close")

    monkeypatch.setattr(director_dialogue, "backend_slot", slot)
    monkeypatch.setattr(director_dialogue.net, "urlopen", transport)
    client = SimpleNamespace(spec=admitted, model_id=admitted.model_id, timeout_s=2, api_key="fixture")
    assert list(director_dialogue._stream(client, [])) == [{"content": "ok"}]
    assert trace == ["lock", "close", "release"]


def test_director_cannot_control_another_plan(tmp_path, monkeypatch):
    api, context, _ = setup(tmp_path, monkeypatch)
    run = api.runs.create("engine-workflow", workflow_scope="another-plan")
    context["runId"] = run.run_id
    control = {"state": "running"}
    api._engine_controls[run.run_id] = Condition(), control
    status, card = propose(api, context, "暂停")
    assert status == 200
    assert confirm(api, context, card)[0] == 400 and control["state"] == "running"


def test_previous_plan_is_retained_and_running_task_can_be_controlled(tmp_path, monkeypatch):
    api, context, target = setup(tmp_path, monkeypatch)
    context["boardId"] = "episode-canvas"
    old = build_engine_plan(context["request"])
    scope = digest([None, old["hash"]])
    run = api.runs.create("engine-workflow", workflow_scope=scope,
                          workflow_board=workflow_board_identity(context, "E01"))
    run.result = {"planHash": old["hash"], "nodes": {
        target: {"type": "shot.list", "status": "ready", "value": {"shots": []}},
    }}
    run.state = "running"
    control = {"state": "running"}
    api._engine_controls[run.run_id] = Condition(), control
    additions = [*context["request"]["additions"],
                 {"id": "scene", "artifact": "scene.image", "position": {"x": 920, "y": 0}}]
    revised = {**context, "request": {**context["request"], "additions": additions}}
    snapshot = api.director.observe(revised, build_engine_plan(revised["request"]))
    assert snapshot["readyCount"] == 0 and snapshot["retainedCount"] == 1
    assert snapshot["nodes"][target]["previousPlan"] and snapshot["nodes"][target]["runId"] == run.run_id
    assert snapshot["runs"][0]["previousPlan"]
    status, proposal = propose(api, revised, "暂停")
    assert status == 200 and confirm(api, revised, proposal)[0] == 200
    assert control["state"] == "paused"
    other = {**revised, "boardId": "different-canvas"}
    assert not api.director.observe(other, build_engine_plan(other["request"]))["runs"]


def test_edited_node_and_dependents_keep_previous_results(tmp_path, monkeypatch):
    api, context, target = setup(tmp_path, monkeypatch)
    review = "review.precompose:manual-audit"
    independent = "character.sheet:manual-cast"
    request = {**context["request"], "links": [{"from": target, "to": review}],
               "additions": [*context["request"]["additions"],
                             {"id": "cast", "artifact": "character.sheet", "position": {"x": 0, "y": 300}}]}
    plan = build_engine_plan(request)
    context = {**context, "request": request, "boardId": "revision-test"}

    def versions(edits):
        status, result = api.route("POST", "/v1/engine-input-versions", {
            "plan": request, "edits": edits, "confirmedHash": plan["hash"],
        })
        assert status == 200, result
        return result

    initial = versions(context["edits"])
    updated = {target: {"sourceText": "[场1] 车站\n@林夏 离开站台。"}}
    current = versions(updated)
    assert initial[target] != current[target] and initial[review] != current[review]
    assert initial[independent] == current[independent]

    run = api.runs.create("engine-workflow", workflow_scope=digest([None, plan["hash"]]),
                          workflow_board=workflow_board_identity(context, "E01"))
    run.result = {"nodes": {node["id"]: {"status": "ready", "type": node["artifact"], "value": {},
                                         "inputVersion": initial[node["id"]]} for node in plan["nodes"]}}
    live = api.director.observe({**context, "edits": updated}, plan)
    assert live["readyCount"] == 1 and live["retainedCount"] == 3
    assert live["nodes"][target]["previousPlan"] is True and "previousPlan" not in live["nodes"][independent]
    assert api.director.retrieval_records({**context, "edits": updated}, plan, {"shot.list"})[0]["runId"] == run.run_id


def test_cancelled_model_waiter_does_not_submit_or_record_cost(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event, Lock

    from little_crew.runtime import director_dialogue

    started, cancelled = Event(), Event()
    slot = Lock()
    monkeypatch.setattr(director_dialogue, "backend_slot", lambda *_: slot)
    monkeypatch.setattr(director_dialogue, "_payload", lambda *_: {})
    monkeypatch.setattr(director_dialogue.net, "urlopen", lambda *_args, **_kw: pytest.fail("cancelled request reached transport"))
    backend = SimpleNamespace(path="/v1/chat/completions", endpoint="https://example.invalid")
    client = SimpleNamespace(spec=SimpleNamespace(backends=[backend]), model_id="fixture", api_key="fixture")

    def check():
        started.set()
        if cancelled.is_set():
            raise ValueError("cancelled")

    def run():
        return list(director_dialogue._stream(client, [], check=check,
                                             before_request=lambda: pytest.fail("cancelled request recorded cost")))

    with slot, ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(run)
        assert started.wait(2)
        cancelled.set()
        with pytest.raises(ValueError, match="cancelled"):
            future.result(timeout=2)


@pytest.mark.parametrize("timeline", [False, True])
def test_precompose_approval_is_bound_to_same_video_content(tmp_path, monkeypatch, timeline):
    video = tmp_path / (32 * "b" + ".mp4")
    video.write_bytes(b"reviewed fixture")
    source = f"/v1/workflow-media/{video.name}"
    digests = node_workflow_roles._reviewed_video_digests(tmp_path, [source])
    node = {"output": "episode.master", "directorRequireReview": True}
    if timeline:
        node["timelineEdit"] = {"clips": [{"source": source}]}
    payload = {"shot.video": [{"video": source}], "review.precompose": {
        "effectiveVerdict": "pass", "reviewedVideoDigests": digests,
    }}
    run = node_workflow_roles.RoleRun(engine=None, node=node, payload=payload, media_root=tmp_path,
                                      ffmpeg="fixture", render_image=None)
    monkeypatch.setattr(node_workflow_roles, "assemble_clips", lambda *_a, **_kw: {"video": "fixture"})
    monkeypatch.setattr("little_crew.runtime.edit_timeline.render_timeline", lambda *_: {"video": "fixture"})
    assert node_workflow_roles._post_production(run) == {"video": "fixture"}
    video.write_bytes(b"different content")
    with pytest.raises(ValueError, match="视频与审核版本不一致"):
        node_workflow_roles._post_production(run)


def test_role_override_enforces_registered_backend_allowlist(monkeypatch):
    from little_crew.runtime import role_overrides

    backend = SimpleNamespace(allowed_agents=("showrunner",), endpoint="https://example.invalid")
    model = SimpleNamespace(model_id="fixture", backends=[backend])
    monkeypatch.setattr(role_overrides, "text_models", lambda: [model])
    monkeypatch.setattr(role_overrides, "_RoleClient",
                        lambda model_id, _: SimpleNamespace(model_id=model_id, spec=model, configured=True))
    settings = {"model": "fixture"}
    with pytest.raises(ValueError, match="line_producer"):
        role_overrides.workflow_role_client("line_producer", settings)
    with pytest.raises(ValueError, match="line_producer"):
        role_overrides.bind_role_settings({}, {"line_producer": settings}, active={"line_producer"})
