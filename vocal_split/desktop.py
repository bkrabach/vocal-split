"""Native launcher for the private, local Vocal Split browser workspace.

No account login is embedded in this window. ChatGPT sign-in happens only after
an explicit action in the browser workspace, using the bundled Codex backend.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener
import webbrowser


class AlreadyRunning(RuntimeError):
    pass


def data_directory(platform=None, environ=None, home=None):
    """Return a per-user path, independent of the executable and working folder."""
    platform = sys.platform if platform is None else platform
    environ = os.environ if environ is None else environ
    home = Path.home() if home is None else Path(home)
    if platform == "win32":
        base = Path(environ.get("LOCALAPPDATA") or home / "AppData" / "Local")
        return base / "VocalSplit"
    if platform == "darwin":
        return home / "Library" / "Application Support" / "Vocal Split"
    base = Path(environ.get("XDG_DATA_HOME") or home / ".local" / "share")
    if not base.is_absolute():
        base = home / ".local" / "share"
    return base / "vocal-split"


def codex_binary():
    return Path(__file__).resolve().parent / "vendor" / (
        "codex.exe" if sys.platform == "win32" else "codex")


class InstanceLock:
    """OS-owned lock: crashes release it; never unlink the shared lock inode."""

    def __init__(self, data):
        self.path = Path(data) / "desktop.lock"
        self.file = None

    def acquire(self):
        if self.file is not None:
            raise RuntimeError("Lock already held by this launcher.")
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        file = os.fdopen(fd, "r+b")
        try:
            # Windows byte-range locks need a byte even in a newly created file.
            if os.fstat(file.fileno()).st_size == 0:
                file.write(b"\0")
                file.flush()
            file.seek(0)
            if sys.platform == "win32":
                import msvcrt
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            file.close()
            raise AlreadyRunning(
                "Vocal Split is already open for this data folder. "
                "Use Open Workspace in its launcher, or quit that instance first."
            ) from exc
        self.file = file

    def release(self):
        if self.file is None:
            return
        try:
            self.file.seek(0)
            if sys.platform == "win32":
                import msvcrt
                msvcrt.locking(self.file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file.fileno(), fcntl.LOCK_UN)
        finally:
            self.file.close()
            self.file = None


def _server_factory(*args, **kwargs):
    # Lazy import keeps launcher diagnostics and the Tk smoke test offline.
    from .server import AppServer
    return AppServer(*args, **kwargs)


class DesktopSession:
    def __init__(self, data, server_factory=None):
        self.data = Path(data).expanduser().resolve()
        self.lock = InstanceLock(self.data)
        self.server_factory = server_factory or _server_factory
        self.server = None
        self.thread = None
        # A user/system proxy must never receive the private loopback capability.
        self.http = build_opener(ProxyHandler({}))

    @property
    def workspace_url(self):
        if self.server is None:
            raise RuntimeError("Workspace has not started.")
        return f"{self.server.origin}/?{urlencode({'access': self.server.access})}"

    def start(self):
        self.lock.acquire()
        try:
            self.server = self.server_factory(
                ("127.0.0.1", 0), self.data,
                self.data / "unused-constellation-runtime",
                self.data / "unused-constellation-home",
                agent_backend="codex", codex_binary=codex_binary(),
                codex_home=self.data / "codex", auth_opener=self.open_auth)
            self.thread = threading.Thread(
                target=self.server.serve_forever, name="VocalSplitHTTP", daemon=True)
            self.thread.start()
            with self.http.open(self.server.origin + "/health", timeout=10) as response:
                health = json.load(response)
            if health.get("app") != "vocal-split" or health.get("status") != "ok":
                raise RuntimeError("The local workspace did not become ready.")
        except BaseException:
            self.close()
            raise
        return self

    def open_workspace(self):
        return webbrowser.open(self.workspace_url, new=2)

    @staticmethod
    def open_auth(url):
        # Defense in depth at the native boundary. Account/status reads never
        # call this; only a fresh explicit login can request an official URL.
        from .codex_agent import safe_auth_url
        return webbrowser.open(safe_auth_url(url), new=2)

    def close(self):
        try:
            if self.server is not None:
                try:
                    if self.thread is not None and self.thread.is_alive():
                        self.server.shutdown()
                        self.thread.join(timeout=15)
                finally:
                    self.server.server_close()
        finally:
            self.server = None
            self.thread = None
            self.lock.release()


def _window(root, session, *, smoke=False):
    from tkinter import messagebox, ttk
    root.title("Vocal Split")
    root.minsize(440, 250)
    frame = ttk.Frame(root, padding=24)
    frame.pack(fill="both", expand=True)
    ttk.Label(frame, text="Vocal Split", font=("", 22, "bold")).pack(anchor="w")
    ttk.Label(frame, text="Your private vocal arrangement workspace",
              wraplength=420).pack(anchor="w", pady=(6, 16))
    ttk.Label(frame, text="Manual arrangement workspace in your default browser.\n"
              "Experimental ChatGPT sign-in is optional. Agent arrangement\n"
              "editing is disabled in this build for filesystem safety.\n\n"
              "Keep this window open while using the workspace or signing in.",
              wraplength=420).pack(anchor="w")
    status = ttk.Label(frame, text="")
    status.pack(anchor="w", pady=8)

    def open_workspace():
        try:
            if not session.open_workspace():
                status.configure(text="No default browser opened. Set a default browser and try again.")
            else:
                status.configure(text="Workspace opened in your browser.")
        except Exception:
            messagebox.showerror("Could not open workspace",
                                 "Set a default browser, then select Open Workspace again.", parent=root)

    controls = ttk.Frame(frame)
    controls.pack(fill="x", pady=(6, 0))
    ttk.Button(controls, text="Open Workspace", command=open_workspace).pack(side="left")
    ttk.Button(controls, text="Quit", command=root.destroy).pack(side="right")
    root.protocol("WM_DELETE_WINDOW", root.destroy)
    if smoke:
        # Really construct/map the Tk window; no server, browser, or provider.
        root.update_idletasks()
        root.update()
        if not root.winfo_viewable():
            raise RuntimeError("Tk launcher did not become visible.")
        root.after(200, root.destroy)
    else:
        root.after(100, open_workspace)


def ui_smoke_test():
    import tkinter as tk
    from unittest.mock import Mock
    with tempfile.TemporaryDirectory(prefix="vocal-split-ui-test-") as folder:
        session = DesktopSession(folder)
        session.open_workspace = Mock(side_effect=AssertionError("No browser in smoke test"))
        root = tk.Tk()
        try:
            _window(root, session, smoke=True)
            root.mainloop()
            session.open_workspace.assert_not_called()
        finally:
            try:
                root.destroy()
            except tk.TclError:
                pass
    return {"ok": True, "mode": "ui-smoke-test", "tk_window": "created-mapped-destroyed",
            "browser_opened": False, "provider_called": False}


def self_test(server_factory=None):
    """Exercise the bundled server/static/manual APIs using disposable data.

    Codex status is passive. Assert the real shipped chat implementation
    rejects an offline request before creating any process or inference.
    This is not a ChatGPT account test and never starts login.
    """
    from .domain import Invalid
    from urllib.error import HTTPError
    from http.cookiejar import CookieJar
    from urllib.request import HTTPCookieProcessor
    with tempfile.TemporaryDirectory(prefix="vocal-split-self-test-") as folder:
        session = DesktopSession(folder, server_factory)
        try:
            session.start()
            http = build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar()))
            try:
                http.open(session.server.origin + "/api/state", timeout=10)
            except HTTPError as exc:
                if exc.code != 401:
                    raise
                exc.close()
            else:
                raise RuntimeError("Unauthenticated state was not rejected.")
            with http.open(session.workspace_url, timeout=10) as response:
                html = response.read()
                if b"Vocal Split" not in html:
                    raise RuntimeError("Bundled workspace HTML is missing.")
            for name in ("app.js", "live.js", "style.css"):
                with http.open(session.server.origin + "/static/" + name, timeout=10) as response:
                    if len(response.read()) < 100:
                        raise RuntimeError("Bundled static resource is empty.")
            with http.open(session.server.origin + "/api/state", timeout=10) as response:
                state = json.load(response)
            request = Request(session.server.origin + "/api/actions", data=json.dumps({
                "action": "add_vocalist", "args": {"name": "Offline Test Singer"},
                "expected_revision": state["revision"]}).encode(),
                headers={"Content-Type": "application/json", "Origin": session.server.origin})
            with http.open(request, timeout=10) as response:
                edited = json.load(response)
            if not any(v["name"] == "Offline Test Singer" for v in edited["vocalists"]):
                raise RuntimeError("Manual arrangement edit failed.")
            agent = session.server.agent
            if agent.process is not None:
                raise RuntimeError("Agent unexpectedly spawned during startup.")
            with http.open(session.server.origin + "/api/status", timeout=10) as response:
                status = json.load(response)
            if status["agent"].get("chat_available") is not False or agent.process is not None:
                raise RuntimeError("Agent chat is not safely disabled.")
            try:
                agent.chat("Offline security self-test", [])
            except Invalid:
                pass
            else:
                raise RuntimeError("Agent did not reject the offline chat request.")
            if agent.process is not None or session.server.store.read()["revision"] != edited["revision"]:
                raise RuntimeError("Blocked chat unexpectedly started a process or changed the sheet.")
        finally:
            session.close()
    return {"ok": True, "mode": "self-test", "health": True, "auth_boundary": True,
            "static": True, "manual_edit": True, "status": "passive-offline",
            "chat_available": False, "chat_blocked_before_process": True,
            "data": "disposable", "provider_called": False, "chatgpt_login_tested": False}


def _report(result, destination):
    text = json.dumps(result, indent=2) + "\n"
    if destination:
        # Explicit command-line destination; never defaults to the working folder.
        Path(destination).expanduser().resolve().write_text(text, encoding="utf-8")
    if sys.stdout is not None:
        print(text, end="")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    tests = parser.add_mutually_exclusive_group()
    tests.add_argument("--self-test", action="store_true")
    tests.add_argument("--ui-smoke-test", action="store_true")
    parser.add_argument("--result", type=Path, help="Write test JSON (also works in windowed builds)")
    parser.add_argument("--data", type=Path, help="Use a separate data folder (default: per-user app data)")
    args = parser.parse_args(argv)
    if args.result and not (args.self_test or args.ui_smoke_test):
        parser.error("--result requires a test mode")
    if args.self_test or args.ui_smoke_test:
        try:
            result = self_test() if args.self_test else ui_smoke_test()
        except Exception as exc:
            # Never serialize exceptions: they may contain private bearer URLs.
            result = {"ok": False, "mode": "self-test" if args.self_test else "ui-smoke-test",
                      "error_type": type(exc).__name__, "provider_called": False}
        _report(result, args.result)
        return 0 if result["ok"] else 1

    session = DesktopSession(args.data or data_directory())
    root = None
    try:
        import tkinter as tk
        from tkinter import messagebox
        root = tk.Tk()
        root.withdraw()
        session.start()
        _window(root, session)
        root.deiconify()
        root.mainloop()
        return 0
    except Exception as exc:
        detail = str(exc) if isinstance(exc, AlreadyRunning) else (
            "Vocal Split could not start its local workspace. "
            "Check that your user data folder is writable and reinstall if needed.\n"
            f"Error type: {type(exc).__name__}. The launcher does not start account login.")
        if root is not None:
            messagebox.showerror("Vocal Split could not start", detail, parent=root)
        elif sys.stderr is not None:
            print(detail, file=sys.stderr)
        return 1
    finally:
        session.close()
        if root is not None:
            try:
                root.destroy()
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(main())