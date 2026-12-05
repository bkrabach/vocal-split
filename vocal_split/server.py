"""Dependency-free local web server. Run from the project with python -m vocal_split.server."""
from __future__ import annotations

import argparse
import hmac
import ipaddress
import json
import os
import secrets
import signal
import threading
import uuid
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .agent import Agent
from .app_tools import EXTRA_TOOLS, execute_app_tool
from .capture import Capture
from .domain import Conflict, Invalid, Store
from .lyrics import fetch_lyrics, search_link, search_songs
from .live import LiveCalls
from .performance import Performance, browser_uuid
from .tools import TOOLS, execute

STATIC = Path(__file__).parent / "static"
MAX_BODY = 400_000


def secret_file(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_urlsafe(32))
    path.chmod(0o600)
    return path.read_text().strip()


class AppServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, data, runtime, agent_home, public_origin=None, *,
                 agent_backend="constellation", codex_binary=None, codex_home=None, auth_opener=None):
        if agent_backend not in ("constellation", "codex"):
            raise Invalid("Unknown agent backend.")
        self.data = Path(data).resolve()
        self.data.mkdir(parents=True, exist_ok=True)
        self.data.chmod(0o700)
        # Establish the private directory boundary before writing arrangements
        # or local capabilities (Windows uses a protected current-user DACL).
        self.capture = Capture(self.data / "review.sqlite3")
        self.store = Store(self.data / "arrangement.sqlite3")
        self.access = secret_file(self.data / "access-token")
        self.mcp_token = secret_file(self.data / "mcp-token")
        super().__init__(address, Handler)
        port = self.server_address[1]
        self.origin = public_origin or f"http://127.0.0.1:{port}"
        # A stripped-header reverse proxy cannot prove its original peer was
        # local. Account controls are disabled completely in public deployments.
        self.local_accounts = public_origin is None and address[0] in ("127.0.0.1", "localhost", "::1")
        self.allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}", urlsplit(self.origin).netloc}
        self.origins = {f"http://127.0.0.1:{port}", f"http://localhost:{port}", self.origin}
        self.secure_cookie = self.origin.startswith("https://")
        self.performance = Performance(lambda: self.store.read().get("song_id"))
        doc = self.store.read()
        self.review_session = self.capture.new_session("application", {"song_id": doc.get("song_id"), "revision": doc["revision"]})
        if agent_backend == "codex":
            from .codex_agent import CodexAgent
            self.agent = CodexAgent(codex_binary or Path(__file__).parent / "vendor" / ("codex.exe" if os.name == "nt" else "codex"),
                                    codex_home or self.data / "codex", self.data / "agent-workspace",
                                    self.execute_agent_tool, capture=self.capture, auth_opener=auth_opener)
        else:
            self.agent = Agent(runtime, agent_home, self.data / "agent-workspace", f"http://127.0.0.1:{port}/mcp", self.mcp_token,
                               capture=self.capture)
        self.live = LiveCalls(self.store, self.agent, capture=self.capture)

    def execute_agent_tool(self, name, arguments):
        """One dispatch boundary for ACP/MCP and Codex dynamic tools."""
        if name not in {t["name"] for t in TOOLS + EXTRA_TOOLS}:
            raise Invalid("Unknown Vocal Split tool.")
        if name in {t["name"] for t in EXTRA_TOOLS}:
            review_id = getattr(self.agent, "review_session_id", None) or self.review_session
            return execute_app_tool(self.store, self.capture, review_id, name, arguments,
                                    performance=self.performance,
                                    browser_id=getattr(self.agent, "request_browser_id", None),
                                    song_id=getattr(self.agent, "request_song_id", None))
        if name == "edit_arrangement":
            expected_song = getattr(self.agent, "request_song_id", None)
            if expected_song is not None and expected_song != self.store.read().get("song_id"):
                raise Conflict("The open song changed after this request began. No edit was applied. Ask again for the currently open song.")
        value = execute(self.store, name, arguments)
        if name == "edit_arrangement" and getattr(self.agent, "request_song_id", None) is not None:
            self.agent.request_song_id = value.get("song_id")
        return value

    def server_close(self):
        try:
            self.performance.shutdown()
            self.live.shutdown()
            self.agent.close()
        finally:
            if self.live.creating_count == 0:
                self.capture.close()
            super().server_close()


class Handler(BaseHTTPRequestHandler):
    server_version = "VocalSplit/0.1"

    def log_message(self, fmt, *args):
        # Bootstrap URLs contain a bearer capability; do not log request paths.
        pass

    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; media-src 'self' blob:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        self.send_header("Permissions-Policy", "microphone=(self), camera=(), geolocation=()")
        super().end_headers()

    def json(self, obj, status=200):
        data = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def authorized(self, mcp=False):
        expected = self.server.mcp_token if mcp else self.server.access
        header = self.headers.get("Authorization", "")
        if header.startswith("Bearer ") and hmac.compare_digest(header[7:], expected):
            return True
        if mcp:
            return False
        try:
            cookie = SimpleCookie(self.headers.get("Cookie", ""))
            token = cookie.get("vocal_split_access")
            return bool(token and hmac.compare_digest(token.value, expected))
        except Exception:
            return False

    def valid_host(self):
        if self.headers.get("Host", "") not in self.server.allowed_hosts:
            self.json({"error": "Unrecognized Host header."}, 403)
            return False
        return True

    def local_agent_auth(self, *, mutation=False):
        # A reverse proxy/public listener must never become a shared account UI.
        try:
            loopback = ipaddress.ip_address(self.client_address[0]).is_loopback
        except ValueError:
            loopback = False
        host = self.headers.get("Host", "")
        local_hosts = {f"127.0.0.1:{self.server.server_address[1]}", f"localhost:{self.server.server_address[1]}"}
        if (not self.server.local_accounts or not loopback or host not in local_hosts or any(
                self.headers.get(name) for name in ("Forwarded", "X-Forwarded-For", "X-Forwarded-Host", "X-Real-IP"))):
            self.json({"error": "ChatGPT account controls are available only on this desktop's loopback address."}, 403)
            return False
        origin = self.headers.get("Origin")
        if (mutation or origin is not None) and origin not in {
                f"http://127.0.0.1:{self.server.server_address[1]}", f"http://localhost:{self.server.server_address[1]}"}:
            self.json({"error": "An exact local Origin is required for account changes."}, 403)
            return False
        if not hasattr(self.server.agent, "account"):
            self.json({"error": "ChatGPT sign-in is available with the Codex desktop backend, not Constellation."}, 400)
            return False
        return True

    def do_GET(self):
        if not self.valid_host():
            return
        url = urlsplit(self.path)
        if url.path == "/health":
            return self.json({"status": "ok", "app": "vocal-split"})
        # Exchange capability for an HttpOnly cookie and remove it from the URL.
        query = parse_qs(url.query)
        if url.path == "/" and "access" in query:
            if not hmac.compare_digest(query["access"][0], self.server.access):
                return self.json({"error": "Invalid access link."}, 403)
            self.send_response(303)
            secure = "; Secure" if self.server.secure_cookie else ""
            # A cross-site top-level link keeps its initiating site across the
            # redirect. Strict withholds this freshly set cookie on that hop.
            # Lax admits safe top-level navigation, not cross-site POSTs; JSON
            # content-type and exact Origin checks still protect mutations.
            self.send_header("Set-Cookie", f"vocal_split_access={self.server.access}; HttpOnly; SameSite=Lax; Path=/{secure}")
            self.send_header("Location", "/")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if not self.authorized():
            return self.json({"error": "Open the private access link shown by the Vocal Split server."}, 401)
        if url.path == "/api/state":
            return self.json(self.server.store.read())
        if url.path == "/api/agent/account":
            if not self.local_agent_auth():
                return
            try:
                return self.json(self.server.agent.account())
            except Invalid as exc:
                return self.json({**self.server.agent.status(), "error": str(exc)}, 400)
        if url.path == "/api/performance":
            try:
                visible = query.get("visible", [None])[0]
                if visible not in ("true", "false"):
                    raise Invalid("visible must be true or false.")
                return self.json(self.server.performance.poll(
                    query.get("client_id", [None])[0], query.get("song_id", [None])[0],
                    query.get("mode", [None])[0], visible == "true"))
            except Invalid as exc:
                return self.json({"error": str(exc)}, 400)
        if url.path == "/api/library":
            return self.json(self.server.store.library())
        if url.path.startswith("/api/review/"):
            try:
                sid = query.get("session_id", [None])[0]
                if url.path == "/api/review/sessions":
                    return self.json(self.server.capture.sessions(limit=min(100, max(1, int(query.get("limit", [50])[0]))),
                                                                  offset=max(0, int(query.get("offset", [0])[0]))))
                if url.path == "/api/review/events":
                    if not sid:
                        raise Invalid("session_id is required.")
                    return self.json(self.server.capture.events(sid, limit=min(200, max(1, int(query.get("limit", [100])[0]))),
                                                               after=max(0, int(query.get("after", [0])[0]))))
                if url.path == "/api/review/export":
                    data = json.dumps(self.server.capture.export(sid), ensure_ascii=False).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Disposition", 'attachment; filename="vocal-split-session-review.json"')
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
            except (Invalid, ValueError) as exc:
                return self.json({"error": str(exc)}, 400)
        if url.path == "/api/status":
            agent_status = self.server.agent.status()
            live_status = self.server.live.status()
            if agent_status.get("backend") == "codex" and agent_status.get("chat_available") is not True:
                live_status = {**live_status, "available": False, "detail": agent_status["detail"]}
            return self.json({"agent": agent_status, "voice": {"mode": "browser", "live": live_status}})
        if url.path.startswith("/api/live/calls/"):
            try:
                return self.json(self.server.live.get(url.path.rsplit("/", 1)[-1]))
            except Invalid as exc:
                return self.json({"error": str(exc)}, 404)
        if url.path == "/api/lyrics/search":
            try:
                return self.json(search_songs(query.get("q", [""])[0]))
            except Invalid as exc:
                return self.json({"error": str(exc)}, 400)
        files = {"/": ("index.html", "text/html"), "/index.html": ("index.html", "text/html"),
                 "/static/app.js": ("app.js", "text/javascript"), "/static/style.css": ("style.css", "text/css"),
                 "/static/live.js": ("live.js", "text/javascript")}
        if url.path not in files:
            return self.json({"error": "Not found."}, 404)
        name, mime = files[url.path]
        try:
            data = (STATIC / name).read_bytes()
        except FileNotFoundError:
            return self.json({"error": "The frontend is not installed yet."}, 503)
        self.send_response(200)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        if not self.valid_host():
            return
        path = urlsplit(self.path).path
        origin = self.headers.get("Origin")
        if origin is not None and origin not in self.server.origins:
            return self.json({"error": "Cross-origin requests are not allowed."}, 403)
        if not self.authorized(mcp=(path == "/mcp")):
            return self.json({"error": "Unauthorized."}, 401)
        if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
            return self.json({"error": "Content-Type must be application/json."}, 415)
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if size <= 0 or size > MAX_BODY:
                return self.json({"error": "Request body is empty or too large."}, 413)
            body = json.loads(self.rfile.read(size))
            if not isinstance(body, dict):
                raise Invalid("Request must be a JSON object.")
            if path == "/mcp":
                return self.mcp(body)
            if path in ("/api/agent/login", "/api/agent/login/cancel", "/api/agent/logout"):
                if not self.local_agent_auth(mutation=True):
                    return
                if path == "/api/agent/login":
                    if set(body) != {"method"}:
                        raise Invalid("Specify only method: browser or device.")
                    return self.json(self.server.agent.login(body["method"]))
                if body:
                    raise Invalid("This account operation takes an empty object.")
                if path == "/api/agent/login/cancel":
                    return self.json(self.server.agent.cancel_login())
                return self.json(self.server.agent.logout())
            if path == "/api/performance/ack":
                return self.json(self.server.performance.ack(
                    body.get("client_id"), body.get("id"), body.get("ok"),
                    body.get("detail"), body.get("state")))
            if path == "/api/actions":
                correlation = uuid.uuid4().hex
                before = self.server.store.read()
                self.server.capture.record(self.server.review_session, "ui.action.requested",
                                           {"action": body.get("action"), "args": body.get("args", {}), "expected_revision": body.get("expected_revision"),
                                            "song_id": before.get("song_id")}, source="ui", correlation_id=correlation)
                try:
                    result = self.server.store.act(body.get("action"), body.get("args", {}), body.get("expected_revision"))
                except Exception as exc:
                    self.server.capture.record(self.server.review_session, "ui.action.failed",
                                               {"action": body.get("action"), "error": str(exc)}, source="app", correlation_id=correlation)
                    raise
                self.server.capture.record(self.server.review_session, "ui.action.completed",
                                           {"action": body.get("action"), "song_id": result.get("song_id"), "revision": result["revision"],
                                            "state": result}, source="app", correlation_id=correlation)
                return self.json(result)
            if path == "/api/lyrics/import":
                return self.json(fetch_lyrics(body.get("url")))
            if path == "/api/chat":
                browser_id = browser_uuid(body.get("browser_id"), optional=True)
                current = self.server.store.read()
                if body.get("song_id") != current.get("song_id") or body.get("expected_revision") != current["revision"]:
                    raise Conflict("The song or arrangement changed since this screen loaded. Refresh it before asking for changes.")
                reply = self.server.agent.chat(body.get("message"), body.get("selected_line_ids", []),
                                               expected_song_id=current.get("song_id"), browser_id=browser_id)
                return self.json({"reply": reply, "state": self.server.store.read()})
            if path == "/api/live/calls":
                agent_status = self.server.agent.status()
                if agent_status.get("backend") == "codex" and agent_status.get("chat_available") is not True:
                    raise Invalid(agent_status["detail"])
                browser_uuid(body.get("browser_id"), optional=True)
                return self.json(self.server.live.create(body), 201)
            if path == "/api/live/context":
                return self.json(self.server.live.context(body))
            if path == "/api/live/heartbeat":
                return self.json(self.server.live.heartbeat(body))
            if path == "/api/live/close":
                return self.json(self.server.live.close_call(body))
            if path == "/api/feedback":
                value = execute_app_tool(self.server.store, self.server.capture, self.server.review_session,
                                         "report_feedback", body)
                return self.json(value)
            return self.json({"error": "Not found."}, 404)
        except Conflict as exc:
            self.json({"error": str(exc)}, 409)
        except (Invalid, json.JSONDecodeError, ValueError) as exc:
            self.json({"error": str(exc)}, 400)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            self.json({"error": "The request failed. Check the saved sheet before retrying; no operation was automatically replayed."}, 500)

    def mcp(self, body):
        rid, method = body.get("id"), body.get("method")
        if rid is None:
            self.send_response(202)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        params = body.get("params", {})
        try:
            if method == "initialize":
                result = {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
                          "serverInfo": {"name": "vocal-split", "version": "0.1.0"}}
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": TOOLS + EXTRA_TOOLS}
            elif method == "tools/call":
                try:
                    value = self.server.execute_agent_tool(params.get("name"), params.get("arguments", {}))
                    result = {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}], "isError": False}
                except Invalid as exc:
                    result = {"content": [{"type": "text", "text": str(exc)}], "isError": True}
            else:
                return self.json({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "Method not found"}})
            return self.json({"jsonrpc": "2.0", "id": rid, "result": result})
        except (KeyError, TypeError, ValueError):
            return self.json({"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": "Invalid params"}})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1", help="Bind address. Loopback is the safe default.")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--data", default=".data")
    parser.add_argument("--runtime", default=".tools/runtime/agent-runtime")
    parser.add_argument("--agent-home", default=".agent")
    parser.add_argument("--agent-backend", choices=("constellation", "codex"), default="constellation")
    parser.add_argument("--codex-binary", help="Pinned Codex 0.174.0 executable (desktop bundles its own).")
    parser.add_argument("--codex-home", help="Application-owned Codex state directory; never use a shared ~/.codex.")
    parser.add_argument("--public-origin", help="Exact HTTPS reverse-proxy origin; does not create a proxy or TLS certificate")
    args = parser.parse_args()
    server = AppServer((args.host, args.port), args.data, args.runtime, args.agent_home, args.public_origin,
                       agent_backend=args.agent_backend, codex_binary=args.codex_binary, codex_home=args.codex_home)
    def stop(signum, frame):
        threading.Thread(target=server.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    print(f"Vocal Split: {server.origin}/?access={server.access}", flush=True)
    print(f"Data: {server.data}; loopback MCP tools are private; Ctrl+C stops the server.", flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
