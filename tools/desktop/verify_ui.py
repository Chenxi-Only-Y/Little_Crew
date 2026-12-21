"""Offline WebView2 smoke checks for a built workbench. No providers or generation routes."""
import argparse
import json
import os
from pathlib import Path
import shutil
import tempfile
import threading
from urllib.parse import urlsplit


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--web-root", type=Path, default=Path("frontend/dist"))
    parser.add_argument("--canvas",action="store_true",help="Run extended canvas interaction and wrong-file tests")
    parser.add_argument("--library-script", action="store_true")
    parser.add_argument("--width", default=1440, type=int)
    parser.add_argument("--height", default=900, type=int)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    web = args.web_root.resolve()
    args.report.parent.mkdir(parents=True, exist_ok=True)
    import webview
    from little_crew.api.server import ApiServer, serve

    report = {}
    denied = []
    with tempfile.TemporaryDirectory() as folder:
        tmp = Path(folder)
        os.environ.update(LITTLE_CREW_CONFIG_DIR=str(tmp/"config"), LC_SECRETS_FILE=str(tmp/"secrets.env"),
                          LITTLE_CREW_RUNS_DIR=str(tmp/"runs"), LITTLE_CREW_OUT_ROOT=str(tmp/"out"))
        root = tmp / "web"
        root.mkdir()
        shutil.copytree(web / "assets", root / "assets")
        script = Path(__file__).with_suffix(".js").read_text("utf8")
        if args.canvas:
            checks=Path(__file__).with_name("verify_canvas.js").read_text("utf8")
            script=script.replace("/* CANVAS_CHECKS */",checks)
        import base64
        import io
        import zipfile
        demo=io.BytesIO()
        with zipfile.ZipFile(demo,"w") as doc:
            lines=["01　白塔 ｜ 00–03 秒","阿青：我看见了。","02　渡口 ｜ 03–06 秒","阿照：出发。"]
            doc.writestr("word/document.xml",'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'+
                         "".join(f"<w:p><w:r><w:t>{line}</w:t></w:r></w:p>" for line in lines)+"</w:body></w:document>")
        script=script.replace("__IMPORT_SOURCE__", "library" if args.library_script else "attachment")
        script=script.replace("__LOCAL_WORD_SAMPLE__",base64.b64encode(demo.getvalue()).decode("ascii"))
        policy = """<meta http-equiv="Content-Security-Policy" content="default-src 'self'; connect-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; media-src 'none'">"""
        html = (web / "index.html").read_text("utf8").replace("<head>", "<head>" + policy)
        (root / "index.html").write_text(html.replace("</head>", "<script>" + script + "</script></head>"), "utf8")

        class OfflineApi(ApiServer):
            def route(self, method, path, *pos, **kw):
                endpoint = urlsplit(path).path
                if not endpoint.startswith("/v1/"):
                    return super().route(method, path, *pos, **kw)
                if method == "GET":
                    if endpoint in ("/v1/previs/plugin", "/v1/openfilm", "/v1/settings/comfy-plugin", "/v1/jianying"):
                        return 200, dict(available=True, programAvailable=True, installed=True, enabled=True,
                                         mode="desktop", node=True, version="test", configured=True)
                    if endpoint == "/v1/settings":
                        return 200, {"connections": [], "services": [], "imageServices": []}
                    if endpoint == "/v1/providers":
                        from little_crew.api.provider_settings import read_providers
                        catalog = read_providers()
                        for vendor in catalog["vendors"]:
                            vendor["keyConfigured"] = False
                        return 200, {**catalog, "models": [], "custom": []}
                    if endpoint.startswith(("/v1/series-assets/", "/v1/series-characters/")):
                        return 200, {"assets": [], "characters": [], "versions": []}
                    if endpoint == "/v1/director/models":
                        return 200, {"models": []}
                    if endpoint in ("/v1/tasks", "/v1/runs"):
                        return 200, {"tasks": [], "runs": [], "total": 0, "nextOffset": None}
                    if endpoint in ("/v1/crew", "/v1/params/schema") or (
                        endpoint.startswith("/v1/director/") and endpoint.endswith(("/state", "/audit"))
                    ):
                        return super().route(method, path, *pos, **kw)
                if (method == "POST" and endpoint == "/v1/settings/storage-cleanup"
                        and pos and pos[0] == {"action": "list"}):
                    return 200, {"batches": []}
                if method == "POST" and endpoint == "/v1/providers/models":
                    if (pos and pos[0].get("protocol") == "bailian.native" and not pos[0].get("apiKey")
                            and pos[0].get("baseUrl") == "https://ws-test.cn-beijing.maas.aliyuncs.com/api/v1"):
                        return 200, {"ok": True, "models": ["sample-writing", "sample-cinema"],
                                     "details": {"sample-writing": {"task": "text.complete"},
                                                 "sample-cinema": {"task": "video.t2v", "videoModes": [
                                                     "video.t2v", "video.i2v", "video.r2v"]}}}
                    denied.append([method, endpoint])
                    return 400, {"error": "Unexpected test connection"}
                if method=="POST" and endpoint=="/v1/director/session":
                    from uuid import uuid4
                    status,session=super().route(method,path,*pos,**kw)
                    if status in (200,201) and not session["goals"]:
                        uid=uuid4().hex
                        assignment={"count":1,"waves":1,"mode":"layout","steps":[
                            {"nodeId":"fixture","title":"站台剧本","level":1,"role":"screenwriter",
                             "artifact":"script.final","inputs":[],"inputCount":0}]}
                        info=json.dumps({"objective":"离线交接测试","assignment":assignment})
                        with self.director_sessions.journal.connect(write=True) as db:
                            db.execute("INSERT INTO goals(id,session,version,phase,action_id,detail) VALUES (?,?,?,?,?,?)",
                                       (uid,session["id"],session["planVersion"],"completed",uid,info))
                        session=self.director_sessions.state(session["id"])
                    return status,session
                if (method=="POST" and endpoint.startswith("/v1/director/") and endpoint.endswith("/notes")
                        and pos and pos[0].get("action")=="feedback"):
                    return super().route(method,path,*pos,**kw)
                if method=="POST" and endpoint=="/v1/script-file/parse":
                    return super().route(method,path,*pos,**kw)
                if (method=="POST" and endpoint=="/v1/engine-text-artifact" and pos and
                        (pos[0].get("directText","").startswith("### 01　白塔") or args.canvas and pos[0].get("directText"))):
                    return super().route(method,path,*pos,**kw)
                if method=="POST" and endpoint.startswith("/v1/director/") and endpoint.endswith("/confirm") and pos:
                    sid=endpoint.split("/")[-2]
                    with self.director_sessions.journal.connect() as db:
                        action=self.director_sessions._action(db,sid,pos[0].get("actionId"))
                    if json.loads(action["card"]).get("scriptImport") and pos[0].get("decision") in ("approve","applied","apply-failed"):
                        return super().route(method,path,*pos,**kw)
                if (method=="POST" and endpoint.startswith("/v1/director/") and endpoint.endswith("/message")
                        and pos and pos[0].get("message") in ("吸收", "确认吸收这批资料", "/检索 船票", "本集剧本", "从资料库采用本集剧本", "取消这张待确认卡")):
                    return super().route(method,path,{**pos[0], "preferModel":False, "useModel":False},**kw)
                if method == "POST" and endpoint == "/v1/story-bible" and pos and pos[0].get("action") in {"read","sync","preview","save","library","search","retrieval","study","study-source","study-resolve"}:
                    return super().route(method,path,*pos,**kw)
                if method == "POST" and endpoint == "/v1/workflow-frames":
                    from PIL import Image
                    status, reply = super().route(method, path, *pos, **kw)
                    if status == 201:
                        with Image.open(tmp / "out" / "_workflow_media" / reply["frame"]) as frame:
                            if frame.size != (3840, 2160) or "A" not in frame.getbands():
                                return 400, {"error": "上传后丢失分辨率或透明通道"}
                    return status, reply
                if method == "POST" and endpoint in ("/v1/workspaces/prepare", "/v1/workspaces/rename"):
                    if not pos or pos[0].get("root") != "test-work-root":
                        return 400, {"error": "测试必须使用隔离工作区"}
                    return super().route(method, path, {**pos[0], "root": str(tmp / "work")}, **kw)
                if (method == "POST" and endpoint.startswith("/v1/director/") and endpoint.endswith("/season")
                        and pos and pos[0].get("op") in {"inspect", "chain-status"}):
                    return super().route(method, path, *pos, **kw)
                if method == "POST" and endpoint in (
                    "/v1/engine-plan", "/v1/engine-input-versions"
                ):
                    return super().route(method, path, *pos, **kw)
                denied.append([method, endpoint])
                return 403, {"error": "Offline UI check: endpoint disabled"}

        class Reporter:
            def progress(self, data):
                report.update(json.loads(data))

            def finish(self, data):
                self.progress(data)
                report["finished"] = True
                window.destroy()

        server = serve(port=0, api=OfflineApi(web_root=root))
        # Let server_close join any final canvas/session writes before removing the test database.
        server.daemon_threads = False
        # A hidden WebView2 suspends ResizeObserver and animation frames. Render the
        # isolated test window off-screen so React Flow measures its actual handles.
        window = webview.create_window("Little Crew UI checks", f"http://127.0.0.1:{server.server_port}/settings",
                                       js_api=Reporter(), x=-30000, y=-30000, focus=False, frameless=True,
                                       width=args.width, height=args.height)
        timer = threading.Timer(60, window.destroy)
        timer.daemon = True
        timer.start()
        try:
            webview.start(gui="edgechromium", private_mode=True)
        finally:
            timer.cancel()
            server.shutdown()
            server.server_close()
        for folder_path in () if args.canvas else ("共享资产/角色", "共享资产/场景", "共享资产/道具",
                            "S01/E01/首帧", "S01/E02/成片", "S02/E01/视频"):
            if not (tmp / "work" / folder_path).is_dir():
                report.setdefault("errors", []).append(["工作区目录缺失", folder_path])
    report["blocked"] = denied
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8")
    print(json.dumps(report, ensure_ascii=False))
    if not report.get("finished") or not report.get("checks") or report.get("errors") or denied:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
