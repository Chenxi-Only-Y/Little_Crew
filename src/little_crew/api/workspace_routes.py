"""Workspace folders, series assets and plugin services."""
from __future__ import annotations

from pathlib import Path
from little_crew.api.api_paths import (
    _is_sensitive_script_path,
    episode_series_dir,
    out_root,
    resolve_out,
)


def route(self, method, path, body, parts, *, director_task=None, stream_files=False):
    if method == "POST" and parts == ["v1", "story-bible"]:
        from little_crew.runtime import story_bible
        from little_crew.agent.llm import LLMError
        try:
            return 200, story_bible.request(body)
        except LLMError:
            return 502, {"error": "作品分析未完成，请核对模型和上下文容量。原资料未更改。"}
        except (TypeError, KeyError, AttributeError):
            return 400, {"error": "请核对作品资料与分集格式"}
        except ValueError as exc:
            return 400, {"error": str(exc)}

    if method == "POST" and parts in (["v1", "script-file", "read"], ["v1", "script-file", "parse"]):
        from little_crew.runtime import document_import
        try:
            if parts[-1]=="parse":
                return 200, document_import.upload(body)
            raw = body.get("path")
            if not isinstance(raw, str) or not raw.strip() or "\x00" in raw:
                raise ValueError("请填写剧本文件路径")
            if raw.startswith(("\\\\", "//")) or ".." in Path(raw).parts:
                raise ValueError("请选择本机剧本文件")
            raw_path = Path(raw).expanduser()
            if not raw_path.is_absolute():
                raise ValueError("剧本文件必须是绝对路径")
            path = raw_path.resolve()
            if _is_sensitive_script_path(raw_path, path):
                return 403, {"error": "拒绝读取敏感路径或配置文件"}
            if path.suffix.lower() not in document_import.EXTENSIONS or not path.is_file():
                raise ValueError("请选择支持的本机文档")
            if path.stat().st_size > document_import.MAX_BYTES:
                raise ValueError("文档不能超过 24 MB")
            with path.open("rb") as handle:
                result=document_import.parse(path.name,handle.read(document_import.MAX_BYTES+1))
            return 200, {"path":str(path), **result}
        except (OSError, ValueError) as exc:
            return 400, {"error": str(exc)}

    if parts == ["v1", "workspaces", "prepare"] or parts == ["v1", "workspaces", "collect"] or parts == ["v1", "workspaces", "rename"]:
        from little_crew.runtime import workspace_folders

        try:
            if method != "POST":
                return 405, {"error": "只支持 POST"}
            if parts[-1] == "prepare":
                if "workId" in body:
                    return 200, workspace_folders.prepare_work(body.get("root"), body["workId"], body.get("episodes"))
                return 200, workspace_folders.prepare(body.get("root"), body.get("season"), body.get("episode", ""))
            if parts[-1] == "rename":
                if "workId" in body:
                    return 200, workspace_folders.rename_episode(body)
                return 200, workspace_folders.rename(body.get("root"), body.get("oldSeason"), body.get("newSeason"),
                                                     body.get("oldEpisode", ""), body.get("newEpisode", ""))
            return 200, workspace_folders.collect(body.get("root"), body.get("season"), body.get("episode"),
                                                  body.get("entries"), resolve_out(out_root() / "_workflow_media"),
                                                  work=body if "workId" in body else None)
        except (OSError, ValueError) as exc:
            return 400, {"error": str(exc)}

    if parts[:2] == ["v1", "series-assets"]:
        from little_crew.runtime import series_assets

        try:
            if method == "GET" and (len(parts) in (3, 4) or len(parts) == 5 and parts[4] == "project.blend"):
                series_dir = episode_series_dir({"seriesKey": parts[2]})
                if len(parts) == 3:
                    return 200, series_assets.list_assets(series_dir, resolve_out(out_root() / "_workflow_media"))
                if parts[3:] == ["shared"]:
                    root = resolve_out(out_root() / "_workflow_media")
                    return 200, {"assets": series_assets.list_assets(root.parent / "_local_library", root)["assets"]}
                if len(parts) == 5:
                    project = series_assets.project_file(series_dir, parts[3], resolve_out(out_root() / "_previs_projects"))
                    return (200, project if stream_files else project.read_bytes()) if project else (404, {"error": "白模工程已移除或文件不可用"})
                value = series_assets.document(series_dir, parts[3])
                return (200, {"value": value}) if value is not None else (404, {"error": "文档已移除"})
            if method == "POST" and len(parts) == 2:
                if not body.get("seriesKey"):
                    raise ValueError("请先打开小说项目")
                series_dir = episode_series_dir(body)
                if "clipId" in body:
                    from little_crew.runtime.video import find_ffmpeg
                    return 200, series_assets.cut_video(series_dir, resolve_out(out_root() / "_workflow_media"),
                                                        body, find_ffmpeg())
                if "saveProfile" in body:
                    from little_crew.runtime import series_profiles
                    return 200, {"profile": series_profiles.save(series_dir, body["saveProfile"])}
                if "shareId" in body or "takeId" in body:
                    return 200, {"ok": True, **series_assets.transfer_media(
                        series_dir, resolve_out(out_root() / "_workflow_media"), body)}
                if "removeSharedId" in body:
                    series_assets.remove(resolve_out(out_root() / "_local_library"), body["removeSharedId"])
                elif "favoriteId" in body:
                    series_assets.set_favorite(series_dir, resolve_out(out_root() / "_workflow_media"),
                                               body["favoriteId"], body.get("favorite"))
                elif "media" in body:
                    return 200, series_assets.import_media(series_dir, resolve_out(out_root() / "_workflow_media"), body)
                elif "removeId" in body:
                    series_assets.remove(series_dir, body["removeId"])
                elif "renameId" in body:
                    series_assets.rename(series_dir, body["renameId"], body.get("title"))
                else:
                    series_assets.archive(series_dir, resolve_out(out_root() / "_workflow_media"),
                                          body.get("episode"), body.get("entries"))
                return 200, {"ok": True}
        except ValueError as exc:
            return 400, {"error": str(exc)}

    if (method == "GET" and len(parts) in (3, 4) and parts[:2] == ["v1", "series-characters"]
            and (len(parts) == 3 or parts[3] == "references")
            or method == "POST" and parts == ["v1", "series-characters"]):
        from little_crew.runtime import series_characters

        series_key = parts[2] if method == "GET" else body.get("seriesKey")
        if not series_key:
            raise ValueError("请先打开小说项目")
        series_dir = episode_series_dir({"seriesKey": series_key})
        media_root = resolve_out(out_root() / "_workflow_media")
        if method == "GET":
            return 200, {"assets": series_characters.list_assets(series_dir, media_root, include_removed=len(parts) == 4)}
        if "preferredId" in body:
            series_characters.set_preferred(series_dir, media_root, body["preferredId"])
            return 200, {"ok": True}
        return 201, {"asset": series_characters.save_asset(series_dir, media_root, body)}

    if parts == ["v1", "editor-polish"] and method == "POST":
        from little_crew.runtime.editor_polish import polish
        try:
            return 200, polish(body, resolve_out(out_root() / "_workflow_media"), resolve_out(out_root() / "_engine_cache"))
        except ValueError as exc:
            return 400, {"error": str(exc)}
        except (KeyError, TypeError, AttributeError, IndexError, OverflowError):
            return 400, {"error": "无法对齐时间线与分镜标记，请刷新当前版本。"}
        except OSError:
            return 409, {"error": "本机媒体已移动或暂时无法读取。"}

    if parts == ["v1", "jianying"]:
        from little_crew.runtime import jianying_plugin
        if method == "GET":
            return 200, jianying_plugin.status()
        if method == "POST":
            try:
                if body.get("action") in ("install", "enable", "disable", "probe"):
                    return 200, jianying_plugin.configure(body["action"])
                from little_crew.runtime import jianying
                from little_crew.runtime.director_film import dispatch_jianying
                return 200, dispatch_jianying(self.director_sessions, body, lambda: jianying.request(
                    body, resolve_out(out_root() / "_jianying"), resolve_out(out_root() / "_workflow_media")))
            except ValueError as exc:
                return 400, {"error": str(exc)}
            except OSError:
                return 409, {"error": "剪映连接器或本机文件不可用，请检查安装与目录权限。"}

    if parts == ["v1", "openfilm"]:
        from little_crew.api.plugin_packages import plugin_request, plugin_status
        from little_crew.runtime import openfilm_plugin
        if method == "GET":
            return 200, plugin_status("openfilm", openfilm_plugin.status())
        if method == "POST":
            if body.get("action") in ("plugin_enable", "plugin_disable"):
                return 200, openfilm_plugin.configure(plugin_request("openfilm", body, openfilm_plugin.status))
            with openfilm_plugin.integration() as openfilm:
                from little_crew.runtime.director_film import dispatch
                return 200, dispatch(self.director_sessions, body, lambda: openfilm.request(
                    body, resolve_out(out_root() / "_openfilm"), resolve_out(out_root() / "_workflow_media")))

    if parts[:2] == ["v1", "previs"]:
        from little_crew.agent import blender_plugin
        if parts[2:] == ["plugin"]:
            from little_crew.api.plugin_packages import plugin_request, plugin_status
            if method == "GET":
                return 200, plugin_status("blender", blender_plugin.status())
            if method == "POST":
                if body.get("action") == "disable" and blender_plugin.enabled():
                    blender_plugin.implementation("live", source="little_crew.runtime.blender_live").stop()
                state = blender_plugin.configure(plugin_request("blender", body, blender_plugin.status))
                return 200, state
        if method == "POST":
            blender_plugin.require_enabled()
            if parts[2:] == ["live"]:
                bridge = blender_plugin.implementation("live", source="little_crew.runtime.blender_live")
                return 200, bridge.request(body, resolve_out(out_root() / "_workflow_media"))

    if parts == ["v1", "previs", "scene-geometry"] and method == "POST":
        from little_crew.runtime.workflow_previs import scene_geometry

        if not body.get("seriesKey"):
            raise ValueError("请选择系列项目")
        geometry = scene_geometry(episode_series_dir(body), body.get("binding"), body.get("layout"))
        return 200, {"geometry": geometry}

    if method == "POST" and parts == ["v1", "previs", "preview"]:
        from little_crew.runtime import series_assets
        from little_crew.runtime.workflow_previs import render_preview

        series_dir = episode_series_dir(body) if body.get("seriesKey") else None
        media_root = resolve_out(out_root() / "_workflow_media")
        result = render_preview(body, media_root)
        if series_dir:
            series_assets.archive(series_dir, media_root, body.get("episode"),
                                  [{"title": f"白模预演 · {result['shotId']}", "type": "previs.preview", "value": result}], auto=True)
        return 200, result

    if method == "POST" and parts == ["v1", "previs", "project"]:
        from little_crew.runtime import series_assets
        from little_crew.runtime.workflow_previs import create_and_open_project

        series_dir = episode_series_dir(body) if body.get("seriesKey") else None
        project_root = resolve_out(out_root() / "_previs_projects")
        result = create_and_open_project(body, project_root)
        if series_dir:
            series_assets.archive(series_dir, resolve_out(out_root() / "_workflow_media"), body.get("episode"),
                                  [{"title": "白模 Blender 工程", "type": "previs.project", "value": result}],
                                  project_root=project_root, auto=True)
        return 200, result

    if parts in (["v1", "previs", "health"], ["v1", "previs", "render"]):
        from little_crew.runtime.previs_http import blender_ready, render_request

        executable = blender_plugin.executable()
        ready = blender_plugin.enabled() and blender_ready(executable)
        if method == "GET" and parts[-1] == "health":
            return (200 if ready else 503), {"ready": ready}
        if method == "POST" and parts[-1] == "render":
            if not ready:
                return 503, {"ok": False, "reason": "白模服务端尚未配置 Blender 程序。"}
            return 200, render_request(body, executable=executable)

    if method == "GET" and parts == ["v1", "crew"]:
        from little_crew.agent.roster import positions
        from little_crew.models.http_image import image_service_choices
        from little_crew.runtime import comfy_plugin
        from little_crew.runtime.canvas_models import canvas_media_choices, canvas_vision_choices, image_model_choices
        from little_crew.runtime.role_overrides import configurable_roles, model_choices

        from little_crew.agent import blender_plugin
        configurable = configurable_roles()
        departments = dict(director="导演组", screenplay="编剧组", art="美术组",
                           camera="摄影组", sound="录音组", editorial="剪辑组",
                           production="制片组", review="审片组")
        from little_crew.runtime import editor_backend
        return 200, {"roles": [
            {"id": spec.agent_id, "title": spec.crew_title,
             "department": departments[spec.department.value],
             "summary": spec.real_world_duty or spec.notes or spec.crew_title,
             "requires": spec.requires, "produces": spec.produces,
             "llmConfigurable": spec.agent_id in configurable}
            for spec in positions() if (spec.agent_id != "previs" or blender_plugin.enabled())
            and (spec.agent_id != "film_editor" or editor_backend.enabled())], "textModels": model_choices(), "imageServices": image_service_choices() + comfy_plugin.choices(),
            "canvasImageModels": image_model_choices(), "canvasMediaModels": canvas_media_choices(),
            "canvasVisionModels": canvas_vision_choices()}
    if method == "GET" and len(parts) == 3 and parts[:2] == ["v1", "canvas-images"]:
        from little_crew.runtime.storage_cleanup import read_media

        path = read_media(out_root() / "_canvas_images", parts[2])
        if path is None:
            return 404, {"error": "没有这个画布产物"}
        return self.handlers.artifact_file(str(path.parent), path.name)


    return None
