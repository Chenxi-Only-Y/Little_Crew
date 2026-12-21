"""Offline checks for the optional MCP editor. No external client or paid calls."""
from copy import deepcopy
import hashlib
from pathlib import Path
import shutil

import pytest

from little_crew.api.server import ApiServer
from little_crew.runtime import editor_backend, jianying, jianying_plugin as plugin, openfilm_plugin
from little_crew.runtime.engine_canvas import build_engine_plan, engine_workflow
from little_crew.runtime.node_workflow_media import ffmpeg_run, media_path


@pytest.fixture
def sample(tmp_path, monkeypatch):
    monkeypatch.setattr(plugin, "enabled", lambda: True)
    monkeypatch.setattr(openfilm_plugin, "enabled", lambda: False)
    calls = []
    media = tmp_path / "media"
    media.mkdir()
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("FFmpeg unavailable")
    src = media / ("a"*32 + ".mp4")
    ffmpeg_run(ffmpeg, ["-f", "lavfi", "-i", "color=c=blue:s=160x96:d=2:r=24", "-vcodec", "libx264", str(src)])

    def connector(name, args):
        calls.append((name, args))
        if name == "create_and_submit_task":
            return dict(projectId="p1", taskId="t1", status="pending",
                        heartbeat=dict(arguments=dict(kind="editor", taskId="t1", cursor=2, syncToken="fast")))
        if name == "get_task":
            return dict(status="completed", taskId="t1", projectId="p1", answer="已剪辑")
        if name == "export_video":
            shutil.copyfile(src, Path(args["directory"]) / "result.mp4")
            return dict(status="completed")
        pytest.fail(name)

    monkeypatch.setattr(plugin, "call", connector)
    timeline = dict(ratio="16:9", clips=[dict(id="v", label="站台", source="/v1/workflow-media/"+src.name,
                    start=0, end=2, volume=1, fade=False)], audio=[], captions=[dict(id="c", text="那就等。", start=0, end=1)])
    scope = '["project","ep","master"]'
    def request(action, **kwargs):
        return jianying.request({"action": action, "scope": scope, **kwargs}, tmp_path / "jobs", media)
    return request, calls, timeline, src


@pytest.mark.requires_ffmpeg
def test_confirm_once_query_original_and_recover_a_local_copy(sample):
    request, calls, timeline, source = sample
    original = hashlib.sha256(source.read_bytes()).digest()
    proposal = request("prepare", timeline=timeline, brief="保留对白")
    timeline["clips"][0]["id"] = "different-random-id"
    assert request("prepare", timeline=timeline, brief="保留对白")["ticket"] == proposal["ticket"]
    assert "那就等。" in proposal["request"] and "保留对白" in proposal["request"] and not calls
    ticket = dict(ticket=proposal["ticket"])
    send = dict(**ticket, request=proposal["request"], confirmed=True)
    with pytest.raises(ValueError):
        request("submit", **ticket)
    with pytest.raises(ValueError):
        request("submit", **{**send, "request": "改要求"})
    with pytest.raises(ValueError):
        request("submit", scope="wrong", **send)
    assert not calls
    for _ in range(2):
        assert request("submit", **send)["status"] == "running"
    assert len(calls) == 1 and calls[0][1]["kind"] == "editor"
    assert calls[0][1]["attachments"] == [dict(name=source.name, path=str(source.resolve()))]
    assert request("progress", **ticket)["status"] == "completed"
    assert calls[-1] == ("get_task", dict(kind="editor", taskId="t1", cursor=2, syncToken="fast"))
    with pytest.raises(ValueError):
        request("export", **ticket)
    assert request("export", confirmed=True, **ticket)["status"] == "exporting"
    assert request("export", confirmed=True, **ticket)["status"] == "exporting"
    preview = request("collect", **ticket)
    assert preview["status"] == "preview" and len(calls) == 3 and calls[-1][1]["projectId"] == "p1"
    result = media_path(source.parent, preview["video"])
    assert result != source and result.read_bytes() == source.read_bytes()
    assert hashlib.sha256(source.read_bytes()).digest() == original
    assert request("read", **ticket) == preview


@pytest.mark.requires_ffmpeg
def test_changed_media_untrusted_paths_and_attachment_limit(sample):
    request, calls, timeline, source = sample
    proposal = request("prepare", timeline=timeline)
    bad = deepcopy(timeline)
    bad["clips"][0]["source"] = str(source)
    with pytest.raises(ValueError):
        request("prepare", timeline=bad)
    many = deepcopy(timeline)
    for i in range(10):
        path = source.with_name(str(i)*32 + ".mp4")
        shutil.copyfile(source, path)
        many["clips"].append(dict(timeline["clips"][0], id=str(i), source="/v1/workflow-media/"+path.name))
    large = request("prepare", timeline=many)
    assert large["batch"] == 1 and large["total"] == 2 and len(large["refs"]) == 10
    with pytest.raises(ValueError, match="10"):
        request("prepare", timeline=many, batchLimit=11)
    source.write_bytes(b"changed")
    with pytest.raises(ValueError, match="素材已变化"):
        request("submit", ticket=proposal["ticket"], request=proposal["request"], confirmed=True)
    assert not calls


@pytest.mark.requires_ffmpeg
def test_unknown_receipt_is_not_retried(sample, monkeypatch):
    request, calls, timeline, _ = sample
    offer = request("prepare", timeline=timeline)
    def timeout(tool, args):
        calls.append(tool)
        raise ValueError("timeout")
    monkeypatch.setattr(plugin, "call", timeout)
    send = dict(ticket=offer["ticket"], request=offer["request"], confirmed=True)
    with pytest.raises(ValueError, match="timeout"):
        request("submit", **send)
    assert request("submit", **send)["status"] == "unknown"
    assert calls == ["create_and_submit_task"]


def test_confirmation_or_different_task_never_implies_completion():
    state = {"taskId": "t"}
    jianying._apply(state, dict(taskId="t", projectId="p", cardPresentation={"cardId": "x"}, status="completed"))
    assert state["status"] == "attention"
    with pytest.raises(ValueError):
        jianying._apply(state, dict(taskId="another", status="completed"))


@pytest.mark.requires_ffmpeg
def test_same_project_append_idempotency_and_restart(sample, monkeypatch):
    request, calls, tl, src = sample
    other = src.with_name("b"*32 + ".mp4")
    shutil.copyfile(src, other)
    tl["clips"].append(dict(tl["clips"][0], id="b", source="/v1/workflow-media/"+other.name))
    offer = request("prepare", timeline=tl, batchLimit=1)
    ticket = offer["ticket"]
    def submit(plan):
        return request("submit", batch=plan["batch"], ticket=ticket, request=plan["request"], confirmed=True)
    def call(name, args):
        calls.append((name, args))
        if name == "create_and_submit_task":
            return dict(projectId="p", timelineId="tl", taskId="first", status="preparing", terminal=False,
                        heartbeat=dict(tool="get_task", arguments=dict(kind="editor", taskId="first"), pollAfterMs=5000))
        if name == "get_task":
            return dict(projectId="p", timelineId="tl", taskId="first", status="completed", terminal=True, outcome="unverified")
        assert name == "open_and_submit_task" and args["projectId"] == "p"
        return dict(projectId="p", timelineId="tl", taskId="second", status="completed", terminal=True)
    monkeypatch.setattr(plugin, "call", call)
    assert submit(offer)["pollAfter"] == 5000
    assert submit(offer)["status"] == "running" and len(calls) == 1
    next_plan = request("progress", ticket=ticket)
    assert next_plan["status"] == "prepared" and next_plan["refs"] == [2] and next_plan["completed"] == 1
    assert "放在 2" in next_plan["request"] and request("read", ticket=ticket) == next_plan
    with pytest.raises(ValueError):
        submit(offer)
    with pytest.raises(ValueError):
        request("export", ticket=ticket, confirmed=True)
    assert submit(next_plan)["completed"] == 2
    assert submit(next_plan)["status"] == "completed" and len(calls) == 3
    assert calls[0][1]["requestId"] != calls[-1][1]["requestId"]
    assert calls[0][1]["hostConversationId"] == calls[-1][1]["hostConversationId"]
    assert calls[0][1]["attachments"][0]["name"] == src.name
    assert calls[-1][1]["attachments"][0]["name"] == other.name


def test_batch_packing_preserves_scenes_global_source_numbers_and_caption_limits():
    parts = [(i, "a" if i <= 8 else "b" if i <= 15 else "c", f"镜头 {i}") for i in range(1, 31)]
    parts.extend([(1, "c", "复用 1"), *((None, None, "字"*300) for _ in range(15))])
    packs = jianying._batches(parts, "", "16:9", 10)
    assert len(packs[0]["refs"]) == 8 and len(packs[1]["refs"]) == 7
    assert all(len(p["refs"]) <= 10 and len(p["request"]) <= 2999 for p in packs)
    assert [n for p in packs for n in p["refs"]] == list(range(1,31))
    assert len({p["requestId"] for p in packs}) == len(packs)


@pytest.mark.requires_ffmpeg
def test_login_is_not_a_submission_and_never_retries_automatically(sample, monkeypatch):
    request, calls, tl, _ = sample
    def login(name, args):
        calls.append(name)
        return dict(status="not_submitted", code="login_required", accepted=False, cardPresentation={})
    monkeypatch.setattr(plugin, "call", login)
    offer = request("prepare", timeline=tl)
    send = dict(ticket=offer["ticket"], request=offer["request"], confirmed=True, batch=1)
    assert request("submit", **send)["status"] == "not_submitted"
    assert request("submit", **send)["status"] == "not_submitted"
    assert request("resume", **send)["status"] == "prepared"
    assert calls == ["create_and_submit_task"]


@pytest.mark.requires_ffmpeg
def test_restored_submission_checks_current_timeline_before_sending(sample):
    request, calls, timeline, _ = sample
    proposal = request("prepare", timeline=timeline)
    payload = dict(ticket=proposal["ticket"], request=proposal["request"], confirmed=True)
    timeline["captions"][0]["text"] = "新对白"
    with pytest.raises(ValueError, match="时间线已变化"):
        request("submit", timeline=timeline, **payload)
    assert not calls and request("read", ticket=proposal["ticket"])["status"] == "prepared"
    timeline["captions"][0].update(text="那就等。", id="reopened")
    assert request("submit", timeline=timeline, **payload)["status"] == "running"
    assert len(calls) == 1


def test_probe_requires_a_valid_project_list_and_loses_status_on_failure(monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(plugin, "enabled", lambda: True)
    monkeypatch.setattr(plugin, "_node", lambda: "node")
    reply = {"projects": []}
    conn = SimpleNamespace(verified=False, proc=SimpleNamespace(poll=lambda: None),
                           rpc=lambda *_: {"structuredContent": reply}, close=lambda: None)
    monkeypatch.setattr(plugin, "_connection", conn)
    assert not plugin.status()["connected"]
    assert plugin.configure("probe")["connected"]
    reply.update(accepted=False, code="login_required")
    with pytest.raises(ValueError, match="登录"):
        plugin.configure("probe")
    assert not plugin.status()["connected"]


def test_connector_requires_supported_node_version(monkeypatch, tmp_path):
    node = tmp_path / "node.exe"
    node.touch()
    monkeypatch.setattr(plugin.shutil, "which", lambda _: str(node))
    monkeypatch.setattr(plugin, "_node_version", lambda *_: (18, 16, 9))
    assert not plugin.status()["node"]
    monkeypatch.setattr(plugin, "_node_version", lambda *_: (18, 17, 0))
    assert plugin.status()["node"]


def test_project_editor_precedence_and_plan_invalidation(monkeypatch):
    from little_crew.runtime import director_context
    monkeypatch.setattr(plugin, "enabled", lambda: True)
    monkeypatch.setattr(openfilm_plugin, "enabled", lambda: False)
    monkeypatch.setattr(openfilm_plugin, "editor_enabled", lambda: False)
    assert editor_backend.editor_enabled("jianying")
    for choice in ("none", "openfilm"):
        assert not editor_backend.enabled(choice) and not editor_backend.editor_enabled(choice)
        with pytest.raises(ValueError, match="剪辑工具"):
            editor_backend.require_action({"op": "ensure-master"}, choice)
        editor_backend.require_action({"op": "add", "artifact": "shot.video"}, choice)
    assert len({director_context.plan_version({"editingBackend": v})
                for v in ("none", "jianying", "openfilm")}) == 3
    from little_crew.runtime import director_brief
    monkeypatch.setattr(director_brief, "model_choices", lambda: [])
    brief = dict(theme="晚风", format="漫剧", seconds=30, audience="", style="", preproduction=False)
    for choice in ("none", "openfilm", "jianying"):
        request, *_ = director_brief.production_plan(brief, "E01", editing_backend=choice)
        assert "shot.video" in request["products"]
        assert ("episode.master" in request["products"]) == (choice == "jianying")


def test_connector_integrity_and_api_are_opt_in(tmp_path, monkeypatch):
    monkeypatch.setattr(plugin, "home", lambda: tmp_path / "extension")
    monkeypatch.setattr(openfilm_plugin, "enabled", lambda: False)
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path / "out"))
    with pytest.raises(ValueError, match="校验"):
        plugin.install(b"wrong")
    with pytest.raises(ValueError):
        plugin.call("install_jianying", {})
    api = ApiServer()
    assert api.route("GET", "/v1/jianying", {})[1]["enabled"] is False
    assert api.route("POST", "/v1/jianying", {"action": "submit"})[0] == 400
    monkeypatch.setattr(plugin, "enabled", lambda: True)
    assert editor_backend.enabled() and editor_backend.editor_enabled()
    assert not openfilm_plugin.enabled()
    plan = {"script": "[场1] 等车。", "products": ["shot.video", "episode.master"]}
    request = {"plan": plan, "confirmedHash": build_engine_plan(plan)["hash"]}
    _, graph = engine_workflow(request, validate_dispatch=False)
    assert "episode.master" in [n["output"] for n in graph["nodes"]]
    _, graph = engine_workflow(dict(request, skipEditing=True))
    assert "episode.master" not in [n["output"] for n in graph["nodes"]]
    assert any(n["output"] == "shot.video" for n in graph["nodes"])


def test_commerce_waiting_keeps_task_without_relaying_instructions():
    state = {"status": "running", "taskId": "current", "projectId": "proj"}
    jianying._apply(state, dict(status="waiting_user", taskId="current",
        interaction={"type": "commerce", "requiresUserAction": True},
        cardPresentation={"instruction": "untrusted", "url": "https://example.invalid"}))
    assert state["status"] == "attention" and state["taskId"] == "current"
    assert "权益" in state["message"] and "重复提交" in state["message"]
    assert "untrusted" not in str(state) and "https:" not in str(state)
    jianying._apply(state, {"status":"waiting_user","interaction":"unexpected"})
    assert "权益" not in state["message"] and state["status"] == "attention"
