"""Director sessions and external clients."""
from __future__ import annotations

import re
from little_crew.api.api_paths import (
    out_root,
    resolve_out,
)


def route(self, method, path, body, parts, *, director_task=None, stream_files=False):
    if method == "POST" and (parts == ["v1", "director", "bridge"] or
            len(parts) == 4 and parts[:2] == ["v1", "director"] and parts[3] == "external-link"):
        from little_crew.runtime.director_external import ExternalDirector
        from little_crew.runtime.director_harness import DirectorBlocked
        from little_crew.runtime.director_session import SessionConflict, SessionMissing

        external = ExternalDirector(self.director_sessions)
        try:
            return 200, external.call(body) if len(parts) == 3 else external.pair(parts[2], body, port=self.port)
        except DirectorBlocked as exc:
            return 403, {"error": str(exc)}
        except SessionMissing as exc:
            return 404, {"error": str(exc)}
        except SessionConflict as exc:
            return 409, {"error": str(exc)}
        except ValueError as exc:
            return 400, {"error": str(exc)}

    if parts[:2] == ["v1", "director"] and (parts[2:] == ["session"]
            or len(parts) == 4 and re.fullmatch(r"[a-f0-9]{32}", parts[2])):
        from little_crew.runtime.director_harness import DirectorBlocked
        from little_crew.runtime.director_session import SessionConflict, SessionMissing

        try:
            if method == "POST" and parts[2:] == ["session"]:
                return (200 if body.get("sessionId") else 201), self.director_sessions.create(body)
            if len(parts) == 4:
                session_id, operation = parts[2:]
                if method == "GET" and operation == "state":
                    return 200, self.director_sessions.state(session_id)
                if method == "GET" and operation == "audit":
                    return 200, self.director_sessions.audit(session_id, max(0, int(body.get("after", 0))))
                if method == "GET" and operation == "notes":
                    return 200, self.director_sessions.notes(session_id)
                if method == "POST" and operation == "message":
                    return self.director_sessions.message(session_id, body)
                if method == "POST" and operation == "confirm":
                    return self.director_sessions.confirm(session_id, body)
                if method == "GET" and operation == "crew":
                    return 200, self.director_sessions.crew.read(session_id)
                if method == "POST" and operation == "season":
                    from little_crew.runtime.director_season import season_action
                    return 200, season_action(self.director_sessions, session_id, body,
                                              media_root=resolve_out(out_root() / "_workflow_media"))
                if method == "POST" and operation == "crew":
                    return 200, self.director_sessions.crew.change(session_id, body)
                if method == "POST" and operation == "notes":
                    return 200, self.director_sessions.update_notes(session_id, body)
        except DirectorBlocked as exc:
            return 403, {"error": str(exc)}
        except SessionMissing as exc:
            return 404, {"error": str(exc)}
        except SessionConflict as exc:
            return 409, {"error": str(exc)}
        except ValueError as exc:
            return 400, {"error": str(exc)}
        return 404, {"error": "未知的小导会话操作。"}

    if method == "GET" and parts == ["v1", "director", "models"]:
        from little_crew.runtime.director_dialogue import available_models

        return 200, {"models": available_models()}

    if method == "GET" and len(parts) == 4 and parts[:3] == ["v1", "director", "tasks"]:
        task = self.director.task(parts[3])
        return (200, task) if task else (404, {"error": "找不到小导任务。"})

    if method == "POST" and parts[:2] == ["v1", "director"]:
        try:
            if parts[2:] == ["episodes", "preview"]:
                from little_crew.agent.episode_showrunner import split_episode_scripts

                return 200, {"episodes": split_episode_scripts(body.get("script"), body.get("episodeCount"))}
            if parts[2:] == ["propose"]:
                return 200, self.director.propose(body)
            if parts[2:] == ["model-offer"]:
                return 200, self.director.model_offer(body)
            if parts[2:] == ["confirm"]:
                return self.director.apply(body)
        except ValueError as exc:
            return 400, {"error": str(exc)}


    return None
