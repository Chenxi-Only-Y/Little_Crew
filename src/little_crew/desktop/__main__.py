"""Open the Little Crew workbench in a native Windows window."""

from __future__ import annotations

import argparse
import ctypes
import logging
import sys
import webbrowser
from pathlib import Path
from urllib.parse import urlsplit

from little_crew.desktop.session import configure, open_service, resolve_paths, verify_desktop
from little_crew.version import VERSION, desktop_build_id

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

    def window_action(action: str) -> bool | str:
        if action == "state":
            return str(window.native.WindowState) == "Maximized"
        if action == "choose-folder":
            import webview
            result = window.create_file_dialog(webview.FOLDER_DIALOG)
            return result[0] if result else ""
        if action == "choose-script-file":
            import webview
            from little_crew.runtime.document_import import EXTENSIONS
            pattern=";".join("*"+suffix for suffix in EXTENSIONS)
            result = window.create_file_dialog(webview.OPEN_DIALOG,
                                               file_types=(f"Documents ({pattern})", "All files (*.*)"))
            return result[0] if result else ""
        if action == "minimize":
            window.minimize()
        elif action == "maximize":
            if str(window.native.WindowState) == "Maximized":
                window.restore()
            else:
                window.maximize()
            return str(window.native.WindowState) == "Maximized"
        elif action == "close":
            window.destroy()
        else:
            raise ValueError("不支持的窗口操作")
        return False

    def drag_window(x: float, y: float, anchor: float, offset: float) -> None:
        if (not all(type(v) in (float, int) and -100000 <= v <= 100000
                    for v in (x, y, anchor, offset)) or not 0 <= anchor <= 1 or not 0 <= offset <= 160):
            raise ValueError("窗口拖动位置无效")
        if str(window.native.WindowState) == "Minimized":
            return
        if str(window.native.WindowState) == "Maximized":
            window.restore()
        # Keep the same horizontal grab fraction when dragging out of maximized mode.
        # pywebview converts from logical coordinates to the current monitor's DPI.
        window.move(round(x - anchor * window.width), round(y - offset))

    window.expose(window_action, drag_window)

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

    def configure_frame():
        from System.Drawing import Rectangle
        from System.Windows.Forms import Screen

        form = window.native

        def update_bounds(*_args):
            # WinForms expects offsets relative to the current monitor, including
            # a left/top taskbar. Preserve the normal bounds for Restore.
            screen = Screen.FromControl(form)
            area, bounds = screen.WorkingArea, screen.Bounds
            form.MaximizedBounds = Rectangle(area.X - bounds.X, area.Y - bounds.Y, area.Width, area.Height)

        update_bounds()
        form.LocationChanged += update_bounds

        # Use a private DLL handle. Mutating ctypes.windll.user32.SetWindowPos
        # signatures globally breaks pywebview's own DPI-aware drag handler.
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32")
        hwnd = wintypes.HWND(form.Handle.ToInt64())
        style = user32.GetWindowLongW(hwnd, -16)
        user32.SetWindowLongW(hwnd, -16, style | 0x00020000 | 0x00010000)  # MINIMIZEBOX | MAXIMIZEBOX
        user32.SetWindowPos(hwnd, None, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0004 | 0x0020)

    def check_close():
        if service.is_busy():
            _alert("制作任务还在运行。请等待任务结束，或在工作台停止任务后再退出。")
            return False
        return True

    window.events.before_show += protect_window
    window.events.before_show += configure_frame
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
        log.info("Little Crew %s build %s", VERSION, desktop_build_id() or "source")
        with open_service(paths) as service:
            if args.smoke_test:
                verify_desktop(service.port, paths.web)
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
