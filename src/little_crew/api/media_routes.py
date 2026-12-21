"""Workflow execution and media import."""
from __future__ import annotations


from little_crew.api.api_paths import (
    episode_series_dir,
    out_root,
    resolve_out,
)


def route(self, method, path, body, parts, *, director_task=None, stream_files=False):
    if method == "POST" and parts[:2] == ["v1", "engine-workflow"]:
        if len(parts) == 2:
            return self.engine_workflows.submit(body, director_task=director_task)
        if len(parts) == 4:
            return self.engine_workflows.control(parts[2], parts[3])

    if method == "POST" and parts == ["v1", "workflow"]:
        from little_crew.runtime import series_assets, workflow_text_artifacts as text_artifacts
        from little_crew.runtime.node_workflow import execute_node_workflow

        try:
            series_dir = episode_series_dir(body) if body.get("seriesKey") else None
            media_root = resolve_out(out_root() / "_workflow_media")
            revisions = {}
            if isinstance(body.get("nodes"), list):
                root = resolve_out(out_root() / "_engine_cache" / "text_revisions")
                for node in body["nodes"]:
                    if isinstance(node, dict) and node.get("textRevision"):
                        scope = text_artifacts.workflow_scope(body.get("boardId"), body.get("seriesKey"), body.get("episode"), node)
                        revision = text_artifacts.read_revision(root, scope, node["textRevision"])
                        revisions[node["id"]] = text_artifacts.restore(node["output"], revision["value"])
            if revisions and isinstance(body.get("edges"), list):
                body = {**body, "edges": [edge for edge in body["edges"] if not isinstance(edge, dict)
                                          or not isinstance(edge.get("to"), str) or edge["to"] not in revisions]}
            result = execute_node_workflow(body, media_root=media_root, render_image=self._workflow_image, text_revisions=revisions)
            if series_dir:
                entries = [{**row, "title": row["type"]} for row in result["nodes"].values() if row["status"] == "ready"]
                series_assets.archive(series_dir, media_root, body.get("episode"), entries, auto=True)
            return 200, result
        except ValueError as exc:
            return 400, {"error": str(exc)}

    if method == "POST" and parts in (["v1", "reference-search"], ["v1", "reference-search", "image"]):
        from little_crew.runtime import reference_search

        try:
            if len(parts) == 2:
                return 200, reference_search.search(body.get("query"), body.get("kind", "image"))
            root = resolve_out(out_root() / "_workflow_media")
            return 201, {"frame": reference_search.import_image(root, body.get("image"))}
        except ValueError as exc:
            return 400, {"error": str(exc)}
        except reference_search.ReferenceSearchUnavailable as exc:
            return 502, {"error": str(exc)}

    if method == "POST" and parts == ["v1", "workflow-frames"]:
        from little_crew.runtime.node_workflow_media import save_frame

        try:
            return 201, {"frame": save_frame(resolve_out(out_root() / "_workflow_media"), body.get("image"))}
        except ValueError as exc:
            return 400, {"error": str(exc)}

    if method == "POST" and parts in (["v1", "workflow-videos"], ["v1", "workflow-audio"]) and body.get("timeline") is True:
        from little_crew.runtime.edit_timeline import save_timeline_media
        from little_crew.runtime.video import find_ffmpeg

        kind = "video" if parts[1] == "workflow-videos" else "audio"
        try:
            return 201, save_timeline_media(resolve_out(out_root() / "_workflow_media"), body.get(kind), find_ffmpeg(), kind=kind)
        except ValueError as exc:
            return 400, {"error": str(exc)}

    if method == "POST" and parts == ["v1", "workflow-videos"]:
        from little_crew.runtime.node_workflow_media import save_reference_video
        from little_crew.runtime.video import find_ffmpeg

        try:
            return 201, {"video": save_reference_video(resolve_out(out_root() / "_workflow_media"),
                                                       body.get("video"), find_ffmpeg(),
                                                       motion=body.get("motionReference"))}
        except ValueError as exc:
            return 400, {"error": str(exc)}

    if method == "POST" and parts == ["v1", "workflow-audio"]:
        from little_crew.runtime.node_workflow_media import save_reference_audio

        try:
            return 201, {"audio": save_reference_audio(resolve_out(out_root() / "_workflow_media"), body.get("audio"))}
        except ValueError as exc:
            return 400, {"error": str(exc)}

    if method == "GET" and len(parts) == 3 and parts[:2] == ["v1", "workflow-media"]:
        from little_crew.runtime.storage_cleanup import read_media

        path = read_media(out_root() / "_workflow_media", parts[2])
        if path is None:
            return 404, {"error": "没有这个工作流产物"}
        if stream_files:
            return self.handlers.artifact_path(str(path.parent), path.name)
        return self.handlers.artifact_file(str(path.parent), path.name)

    if method == "POST" and parts == ["v1", "compile"]:
        out = self.handlers.compile(body,
                                    compile_impl=self._compile_impl)
        # 编译失败 -> 400（**客户端给了编不过的 IR**，不是服务器故障）
        return (200 if out.get("ok") else 400), out

    if method == "POST" and parts == ["v1", "shot"]:
        from little_crew.models.http_image import route_local_image, select_image_backend
        from little_crew.runtime import series_assets

        try:
            be = select_image_backend(body.get("model"))
            if body.get("render"):
                be = route_local_image(be)
        except ValueError as exc:
            return 400, {"error": str(exc)}
        try:
            series_dir = episode_series_dir(body) if body.get("seriesKey") else None
            result = self.handlers.shot(body, backend=be, render=bool(body.get("render")))
            if series_dir and result.get("image"):
                series_assets.archive(series_dir, resolve_out(out_root() / "_workflow_media"), body.get("episode"),
                                      [{"title": body.get("assetTitle", "画布出图"), "type": "canvas.image", "value": result}], auto=True)
            return 200, result
        except ValueError as e:
            return 400, {"error": str(e)}


    return None
