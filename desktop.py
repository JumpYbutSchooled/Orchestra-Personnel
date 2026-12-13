"""Orchestra Personnel desktop app: runs the app locally and shows it in its own window.

The web server listens on 127.0.0.1 only, on a random free port. The window
opens it with a one-time secret key, so other programs on the PC can't use it.
"""
from __future__ import annotations

import base64
import logging
import logging.handlers
import os
import secrets
import socket
import sys
import threading
import time
import traceback
import urllib.request

APP_TITLE = "Orchestra Personnel"
MUTEX_NAME = "Local\\OrchestraPersonnel.SingleInstance"
APP_ID = "OrchestraPersonnel.Desktop"       # the installer's shortcuts use the same ID
HERE = os.path.dirname(os.path.abspath(__file__))


MAC = sys.platform == "darwin"


def _bundled_runtime() -> bool:
    """True for the installed program: the private Python the Windows installer ships
    (packaging/build_bundle.py), or the Mac app (PyInstaller, packaging/mac)."""
    return bool(getattr(sys, "frozen", False)) or os.path.isfile(
        os.path.join(os.path.dirname(sys.executable), "orchestra-runtime.txt"))


def _icon_path() -> str | None:
    for p in (os.path.join(HERE, "app.ico"), os.path.join(HERE, "packaging", "app.ico")):
        if os.path.isfile(p):
            return p
    return None


def _message_box(text: str, title: str = APP_TITLE, error: bool = False) -> None:
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, title, 0x10 if error else 0x40)
        return
    print(f"{title}: {text}", file=sys.stderr)
    if MAC:
        import subprocess
        try:            # the text goes in as an argument, never into the script itself
            subprocess.run(["osascript", "-e", "on run argv",
                            "-e", f"display alert (item 1 of argv) message (item 2 of argv) as "
                                  f"{'critical' if error else 'informational'}",
                            "-e", "end run", title, text], timeout=600, check=False)
        except (OSError, subprocess.SubprocessError):
            pass


def _single_instance() -> object | None:
    """Returns a handle to keep, or None if the app is already running."""
    if MAC or sys.platform.startswith("linux"):
        import fcntl
        import tempfile
        f = open(os.path.join(tempfile.gettempdir(), "OrchestraPersonnel.lock"), "w")   # noqa: SIM115 - kept open
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            f.close()
            return None
        return f
    if sys.platform != "win32":
        return object()
    import ctypes
    handle = ctypes.windll.kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if ctypes.windll.kernel32.GetLastError() == 183:      # ERROR_ALREADY_EXISTS
        return None
    return handle


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _setup_logging(data_dir) -> str:
    logs = data_dir / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    path = logs / "orchestra.log"
    handler = logging.handlers.RotatingFileHandler(path, maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(handler)
    if sys.stderr and not getattr(sys, "frozen", False) and os.environ.get("ORCHESTRA_INSTALLED") != "1":
        root.addHandler(logging.StreamHandler())
    logging.getLogger("apscheduler").setLevel(logging.WARNING)
    logging.getLogger("waitress").setLevel(logging.WARNING)
    return str(path)


class DesktopApi:
    """What the app's pages can ask the window for (window.pywebview.api.*): Windows file
    dialogs, so the live players file is a real file on disk the app can keep in step."""

    XLSX_TYPES = ("Excel workbook (*.xlsx;*.xlsm)",)

    def __init__(self, app):
        self._app = app

    @staticmethod
    def _start_dir() -> str:
        for d in (os.path.join(os.path.expanduser("~"), "Documents"), os.path.expanduser("~")):
            if os.path.isdir(d):
                return d
        return ""

    def choose_players_file(self):
        import webview
        res = webview.windows[0].create_file_dialog(webview.FileDialog.OPEN, directory=self._start_dir(),
                                                    file_types=self.XLSX_TYPES)
        if not res:
            return None
        return res[0] if isinstance(res, (list, tuple)) else str(res)

    def save_players_template(self):
        """Save dialog, then write the players template there. Returns the path (None if cancelled)."""
        import webview
        res = webview.windows[0].create_file_dialog(webview.FileDialog.SAVE, directory=self._start_dir(),
                                                    save_filename="Players.xlsx", file_types=self.XLSX_TYPES)
        if not res:
            return None
        path = res[0] if isinstance(res, (list, tuple)) else str(res)
        if not path.lower().endswith((".xlsx", ".xlsm")):
            path += ".xlsx"
        from orchestra import player_file
        from orchestra.extensions import db
        with self._app.app_context():
            try:
                data = player_file.template_bytes()
            finally:
                db.session.remove()
        try:
            with open(path, "wb") as f:
                f.write(data)
        except OSError as e:
            return {"error": f"Couldn't save it there: {e.strerror or e}"}
        return path

    SAVE_TYPES = {".xlsx": "Excel workbook (*.xlsx)", ".db": "Backup (*.db)"}

    def save_download(self, filename: str, data_b64: str):
        """Mac: the page fetched an export itself (the Mac web view can't download files from
        this app) and hands it over; ask where to save it. Returns the path, None if cancelled."""
        import webview
        name = os.path.basename(str(filename or "")) or "Export.xlsx"
        ext = os.path.splitext(name)[1].lower()
        types = (self.SAVE_TYPES[ext],) if ext in self.SAVE_TYPES else ()
        downloads = os.path.join(os.path.expanduser("~"), "Downloads")
        res = webview.windows[0].create_file_dialog(
            webview.FileDialog.SAVE, directory=downloads if os.path.isdir(downloads) else self._start_dir(),
            save_filename=name, file_types=types)
        if not res:
            return None
        path = res[0] if isinstance(res, (list, tuple)) else str(res)
        if ext and not path.lower().endswith(ext):
            path += ext
        try:
            with open(path, "wb") as f:
                f.write(base64.b64decode(data_b64))
        except (OSError, ValueError) as e:
            return {"error": f"Couldn't save it there: {getattr(e, 'strerror', None) or e}"}
        return path


def _wait_until_up(url: str, timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    while True:
        try:
            urllib.request.urlopen(url, timeout=2).close()
            return
        except urllib.error.HTTPError:
            return          # it answered (403 without the key is fine)
        except OSError:
            if time.monotonic() > deadline:
                raise RuntimeError("the app's internal server didn't start")
            time.sleep(0.15)


def main(argv=None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    smoke = "--smoke-test" in argv          # start, check, quit (used to test a build)

    if _bundled_runtime():
        os.environ["ORCHESTRA_INSTALLED"] = "1"
    if sys.platform == "win32":
        import ctypes      # own taskbar button and icon instead of Python's
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)

    if not smoke:
        lock = _single_instance()
        if lock is None:
            _message_box("Orchestra Personnel is already open. Look for its window "
                         + ("in the Dock." if MAC else "on the taskbar."))
            return 0

    # Same data folder whether run from source (Start.bat) or installed.
    from orchestra.config import data_dir, user_data_dir
    os.environ.setdefault("ORCHESTRA_DATA_DIR", str(user_data_dir()))
    if MAC and _bundled_runtime() and not os.environ.get("SSL_CERT_FILE"):
        try:        # Python on a Mac doesn't use the system's certificates: Gmail, GitHub and the maps need these
            import certifi
            os.environ["SSL_CERT_FILE"] = certifi.where()
        except ImportError:
            pass
    ddir = data_dir()
    ddir.mkdir(parents=True, exist_ok=True)
    log_path = _setup_logging(ddir)
    log = logging.getLogger("desktop")

    try:
        port = _free_port()
        key = secrets.token_urlsafe(32)
        os.environ["ORCHESTRA_DESKTOP_KEY"] = key
        os.environ.setdefault("PUBLIC_BASE_URL", f"http://127.0.0.1:{port}")
        os.environ.setdefault("SECRET_KEY", secrets.token_urlsafe(32))

        from orchestra import __version__, create_app
        from orchestra.scheduler import start_scheduler
        app = create_app()
        log.info("starting %s %s, data in %s", APP_TITLE, __version__, ddir)

        from waitress import create_server
        server = create_server(app, host="127.0.0.1", port=port, threads=6)
        def serve():
            try:
                server.run()
            except OSError:         # closing the server while it waits (on a Mac: "Bad file descriptor")
                log.debug("web server stopped")
        threading.Thread(target=serve, name="web", daemon=True).start()
        base = f"http://127.0.0.1:{port}"
        _wait_until_up(base + "/static/style.css")

        sched = start_scheduler(app) if app.config["SCHEDULER_ENABLED"] and not smoke else None

        if smoke:
            import http.cookiejar
            jar = http.cookiejar.CookieJar()
            opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
            html = opener.open(f"{base}/?key={key}", timeout=10).read().decode()
            ok = "Concerts" in html and "Orchestra" in html
            for path in ("/players", "/settings", "/inbox", "/concerts/new", "/players/template.xlsx"):
                opener.open(base + path, timeout=10).read()
            print("SMOKE OK" if ok else "SMOKE FAIL", flush=True)
            log.info("smoke test %s", "ok" if ok else "FAILED")
            server.close()
            return 0 if ok else 1

        import webview
        webview.settings["ALLOW_DOWNLOADS"] = True              # Excel exports save to Downloads
        webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
        window = webview.create_window(APP_TITLE, f"{base}/?key={key}", width=1280, height=880,
                                       min_size=(820, 600), text_select=True, js_api=DesktopApi(app))

        # Auto-update (installed copies only; ORCHESTRA_UPDATES=1/0 forces it on/off).
        updater = None
        if os.environ.get("ORCHESTRA_UPDATES", "1" if _bundled_runtime() else "0") == "1":
            from orchestra.updater import Updater
            updater = Updater(__version__, ddir / "updates")
            updater.clean_old()
            updater.start()
            services = app.extensions["orchestra"]
            services.updater = updater
            services.quit_app = window.destroy
            if MAC:     # Cmd-Q ends the process without returning from webview.start()
                def on_closing():
                    if not updater.launched and updater.state == "ready":
                        updater.install(relaunch=False)
                window.events.closing += on_closing

        webview.start(private_mode=True, storage_path=str(ddir / "webview"), icon=_icon_path())

        log.info("window closed, shutting down")
        if sched:
            sched.shutdown(wait=False)
        server.close()
        if updater and not updater.launched and updater.state == "ready":
            updater.install(relaunch=False)     # downloaded while open: install now, quietly
        return 0
    except Exception:
        log.error("startup failed:\n%s", traceback.format_exc())
        _message_box(f"Orchestra Personnel couldn't start.\n\nDetails are in:\n{log_path}", error=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
