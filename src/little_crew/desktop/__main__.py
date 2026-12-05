"""Open the Little Crew workbench in a native Windows window."""

from __future__ import annotations

import argparse
import ctypes
import json
import logging
import sys
import webbrowser
from pathlib import Path
from urllib.parse import urlsplit

from little_crew.desktop.session import configure, open_service, read_local, resolve_paths

TITLE = "小剧组 · Little Crew"
log = logging.getLogger(__name__)


def _alert(message: str) -> None:
    ctypes.windll.user32.MessageBoxW(None, message, TITLE, 0x30)


def _open_window(service, profile: Path, icon: Path) -> None:
    import webview

    webview.settings["ALLOW_DOWNLOADS"] = True
    window = webview.create_window(TITLE, service.origin, width=1440, height=900,
                                  min_size=(980, 640), background_color="#0c0c12",
                                  frameless=True, easy_drag=False)
    allowed = urlsplit(service.origin)

    def window_action(action: str) -> bool:
        if action == "state":
            return bool(window.native.is_fullscreen)
        if action == "minimize":
            window.minimize()
        elif action == "fullscreen":
            window.toggle_fullscreen()
        elif action == "close":
            window.destroy()
        else:
            raise ValueError("不支持的窗口操作")
        return bool(window.native.is_fullscreen) if action == "fullscreen" else False

    window.expose(window_action)

    def guard_navigation(_sender, args):
        target = str(args.Uri)
        if target == "about:blank":
            return
        comparable = urlsplit(target.removeprefix("blob:"))
        if (comparable.scheme, comparable.netloc) == (allowed.scheme, allowed.netloc):
            return
        args.Cancel = True
        if comparable.scheme in {"http", "https"}:
            webbrowser.open(target)

    def protect_window():
        for control in window.native.Controls:
            if hasattr(control, "CoreWebView2"):
                control.NavigationStarting += guard_navigation
                break

    def check_close():
        if service.is_busy():
            _alert("制作任务还在运行。请等待任务结束，或在工作台停止任务后再退出。")
            return False
        return True

    window.events.before_show += protect_window
    window.events.closing += check_close
    webview.start(gui="edgechromium", private_mode=False, storage_path=str(profile),
                  icon=str(icon) if icon.is_file() else None)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=TITLE)
    parser.add_argument("--workspace-root", type=Path, help="现有工作目录")
    parser.add_argument("--port", type=int, help="本机工作台端口")
    parser.add_argument("--web-root", type=Path, help="开发时指定已构建的工作台目录")
    parser.add_argument("--smoke-test", action="store_true", help="验证打包资源和本机服务后退出")
    parser.add_argument("--restore-archive", type=Path, help="恢复完整备份，需指定尚不存在的 --workspace-root")
    args = parser.parse_args(argv)
    if sys.platform != "win32":
        return 1
    paths = resolve_paths(args.workspace_root, args.port, args.web_root)
    try:
        if args.restore_archive:
            from little_crew.runtime.workspace_backup import restore_archive

            if args.workspace_root is None:
                raise ValueError("恢复备份需要指定尚不存在的新工作目录。")
            restore_archive(args.restore_archive, paths.data)
        if not (1 <= paths.port <= 65535 or paths.port == 0 and args.smoke_test):
            raise ValueError("本机端口必须在 1–65535 之间。")
        configure(paths)
        logs = paths.data / "logs"
        logs.mkdir(exist_ok=True)
        logging.basicConfig(filename=logs / "desktop.log", encoding="utf-8", level=logging.INFO)
        with open_service(paths) as service:
            if args.smoke_test:
                status, health = read_local(service.port, "/healthz")
                page_status, page = read_local(service.port, "/")
                if status != 200 or not json.loads(health)["ok"] or page_status != 200 or b'type="module"' not in page:
                    raise ValueError("桌面服务自检未通过。")
                log.info("Desktop smoke test passed on port %s", service.port)
            else:
                profile = paths.data / "outputs" / ".desktop-profile" / str(service.port)
                profile.mkdir(parents=True, exist_ok=True)
                _open_window(service, profile, paths.web / "little-crew.ico")
        return 0
    except Exception as exc:
        log.exception("桌面端启动失败")
        if not args.smoke_test:
            _alert(f"无法启动小剧组。\n{exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
