"""Codex 0.174.0 app-server authentication; arrangement inference fails closed.

Stock rust-v0.174.0 adds dynamic tools alongside builtins. It exposes no complete
ToolPolicy allowlist through app-server, so it cannot meet this application's
arrangement-tools-only boundary. Prompts, read-only sandboxing (full-disk reads),
and denying approval RPCs are NOT equivalent enforcement. Do not start threads
until a reviewed runtime supplies that boundary. See pinned upstream sources:
  codex-rs/core/src/tools/spec_plan.rs (tool assembly and model-driven builtins)
  codex-rs/app-server/src/request_processors/thread_processor.rs
  codex-rs/ext/extension-api/src/tool_policy.rs
https://github.com/openai/codex/tree/rust-v0.174.0

Auth wire contract: https://learn.chatgpt.com/docs/app-server
Codex owns OAuth, refresh and OS-keyring storage. No account payload, login ID,
URL, device code, stderr or raw protocol envelope enters session capture.
"""
from __future__ import annotations

from concurrent.futures import Future, TimeoutError
from contextlib import contextmanager
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import threading
import time
from urllib.parse import urlsplit

from .domain import Invalid, text
from .performance import browser_uuid

VERSION = "0.174.0"
RPC_TIMEOUT = 30
TERM_TIMEOUT = 5
AUTH_OPENER_TIMEOUT = 2
# Covers cold initialization, serialized account RPCs, browser handoff wait and
# cleanup headroom. An HTTP timeout still means "unknown", never permission to
# replay an account change.
ACCOUNT_REQUEST_TIMEOUT_MS = 130_000
MAX_LINE = 2_000_000
SECURITY_BLOCK = ("ChatGPT sign-in is supported, but arrangement chat is disabled: the bundled Codex "
                  "0.174.0 app-server cannot enforce Vocal Split tools only. No model request was submitted.")
PLANS = frozenset(("free", "go", "plus", "pro", "team", "business", "enterprise",
                   "edu", "unknown", "pro_lite", "pro_standard", "pro_heavy"))


def safe_auth_url(value):
    """Official HTTPS hosts only; no credentials, fragments or nonstandard ports."""
    if not isinstance(value, str) or len(value) > 16000 or not value.isascii() or any(ord(c) <= 32 or ord(c) == 127 for c in value):
        raise Invalid("Codex returned an unsafe sign-in URL; no browser was opened.")
    try:
        url = urlsplit(value)
        valid = (url.scheme == "https" and url.hostname in ("auth.openai.com", "chatgpt.com")
                 and url.port in (None, 443) and url.username is None and url.password is None
                 and not url.fragment and "\\" not in value)
    except ValueError:
        valid = False
    if not valid:
        raise Invalid("Codex returned an unsafe sign-in URL; no browser was opened.")
    return value


class CodexAgent:
    def __init__(self, binary, home, workspace, execute_tool, *, capture=None, auth_opener=None):
        self.binary = Path(binary).resolve()
        self.home = Path(home).resolve()
        self.workspace = Path(workspace).resolve()
        shared = (Path.home() / ".codex").resolve()
        if self.home == shared or shared in self.home.parents or self.home == self.workspace:
            raise Invalid("Codex needs its own application state directory, not a shared ~/.codex.")
        # Compatibility with Agent/LiveCalls and a future reviewed tool adapter.
        self.execute_tool, self.capture = execute_tool, capture
        # Only the native launcher injects this capability, never an HTTP body.
        self._auth_opener = auth_opener
        self.review_session_id = self.request_song_id = self.request_browser_id = None
        self.lock = threading.Lock()
        self._state = threading.RLock()
        self._stop_lock = threading.Lock()
        self.process = self._reader = self._writer = self._outgoing = None
        self._pending = {}
        self._next_id = 0
        self._fault = None
        self._closed = self._cleanup_pending = False
        self._signed_in = False
        self._plan = None
        self._login = {"status": "idle", "method": None}
        self._login_id = None
        self._login_events = {}
        self._auth_unknown = False
        self._auth_phase = "idle"
        self._auth_error = None
        self.verified = False
        self.last_error = None

    @contextmanager
    def _operation(self):
        if not self.lock.acquire(blocking=False):
            raise Invalid("Your rehearsal partner is still working. Wait before sending another request.")
        try:
            if self._closed:
                raise Invalid("The Codex backend is shutting down; no request was submitted.")
            if self._cleanup_pending:
                self._stop()
            yield
        finally:
            self.lock.release()

    def status(self):
        """Passive: no child, credentials, auth URLs, account IDs or capture writes."""
        with self._state:
            return {"backend": "codex", "available": self.binary.is_file(), "chat_available": False,
                    "auth_available": self.binary.is_file(), "signed_in": self._signed_in,
                    "auth_phase": self._auth_phase, "auth_error": self._auth_error,
                    "account_request_timeout_ms": ACCOUNT_REQUEST_TIMEOUT_MS,
                    "verified": False, "detail": ((self.last_error + " ") if self.last_error else "") + SECURITY_BLOCK}

    def _snapshot(self):
        with self._state:
            return {**self.status(), "plan": self._plan, "login": dict(self._login)}

    def _environment(self):
        names = {"PATH", "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "SYSTEMROOT",
                 "SystemRoot", "WINDIR", "COMSPEC", "TEMP", "TMP", "TMPDIR",
                 "SSL_CERT_FILE", "SSL_CERT_DIR", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY",
                 "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR"}
        # Deliberately excludes API keys, CODEX_* overrides, issuer/provider
        # overrides, shell startup hooks and inherited auth files.
        return {**{k: v for k, v in os.environ.items() if k in names}, "CODEX_HOME": str(self.home)}

    @staticmethod
    def _config():
        # Startup overrides apply to account login as well as future threads.
        # These controls alone do not enforce a complete builtin-tool denylist.
        return {"cli_auth_credentials_store": "keyring", "forced_login_method": "chatgpt",
                "sandbox_mode": "read-only", "approval_policy": "never", "web_search": "disabled",
                "features.shell_tool": False, "features.view_image": False,
                "features.apps": False, "features.plugins": False,
                "features.tool_suggest": False, "features.recommended_plugins": False,
                "features.request_permissions_tool": False}

    def _start(self):
        if self._closed:
            raise Invalid("The Codex backend is shutting down; no request was submitted.")
        if self.process is not None and self.process.poll() is None and not self._fault:
            return
        self._stop()
        with self._state:
            self._auth_phase, self._auth_error = "runtime_start", None
        try:
            if not self.binary.is_file():
                raise Invalid("The bundled Codex 0.174.0 executable is missing. Reinstall the desktop app.")
            for folder in (self.home, self.workspace):
                folder.mkdir(parents=True, exist_ok=True)
                folder.chmod(0o700)
            command = [str(self.binary), "app-server", "--listen", "stdio://"]
            for key, value in self._config().items():
                command += ["-c", key + "=" + json.dumps(value)]
            self._fault = None
            self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                            stderr=subprocess.DEVNULL, cwd=self.workspace, env=self._environment())
            self._outgoing = queue.Queue(maxsize=32)
            self._writer = threading.Thread(target=self._write, args=(self.process, self._outgoing), daemon=True)
            self._reader = threading.Thread(target=self._read, args=(self.process,), daemon=True)
            self._writer.start()
            self._reader.start()
            with self._state:
                self._auth_phase = "initialize"
            # Initialization and its final notification share one RPC budget.
            deadline = time.monotonic() + RPC_TIMEOUT
            result = self._rpc("initialize", {"clientInfo": {"name": "vocal_split", "title": "Vocal Split", "version": "0.1.0"},
                             "capabilities": {"experimentalApi": True, "explicitGatewayOauth": True}})
            # userAgent's first version is the server version, not the later
            # client-supplied suffix. Never accept a substring version match.
            user_agent = result.get("userAgent", "")
            if (not isinstance(user_agent, str) or not user_agent.startswith("vocal_split/0.174.0 ")
                    or not isinstance(result.get("codexHome"), str)
                    or Path(result["codexHome"]).resolve() != self.home):
                raise Invalid("The bundled Codex version or private home did not match this app.")
            self._send({"method": "initialized", "params": {}},
                       timeout=max(0, deadline - time.monotonic()))
        except Exception:
            with self._state:
                self._auth_error = "runtime_start_failed" if self._auth_phase == "runtime_start" else "initialize_failed"
                self._auth_phase = "failed"
            self._stop()
            raise Invalid("Codex could not start. Check the desktop installation and OS keyring. No request was replayed.") from None

    def _send(self, message, *, timeout=None):
        timeout = RPC_TIMEOUT if timeout is None else timeout
        if timeout <= 0:
            raise Invalid("Codex transport budget expired. No request was replayed.")
        data = json.dumps(message, ensure_ascii=True, separators=(",", ":")).encode() + b"\n"
        if len(data) > MAX_LINE:
            raise Invalid("Codex message exceeded the transport limit.")
        if self.process is None or self.process.poll() is not None:
            raise Invalid("Codex disconnected. Check sign-in before continuing.")
        written = Future()
        try:
            self._outgoing.put_nowait((data, written))
            written.result(timeout=timeout)
        except (queue.Full, TimeoutError):
            raise Invalid("Codex transport did not confirm the write. No request was replayed.") from None

    def _write(self, process, outgoing):
        # The RPC caller keeps its timeout even if a child stops reading stdin.
        try:
            while True:
                entry = outgoing.get()
                if entry is None:
                    return
                data, written = entry
                try:
                    process.stdin.write(data)
                    process.stdin.flush()
                    written.set_result(None)
                except Exception:
                    written.set_exception(Invalid("Codex transport write failed."))
                    raise
        except Exception:
            self._fail("Codex transport failed. No request was replayed.")

    def _rpc(self, method, params):
        deadline = time.monotonic() + RPC_TIMEOUT
        with self._state:
            if self._closed:
                raise Invalid("The Codex backend is shutting down; no request was submitted.")
            if self._fault:
                raise Invalid(self._fault)
            self._next_id += 1
            rid, future = self._next_id, Future()
            self._pending[rid] = future
        try:
            self._send({"id": rid, "method": method, "params": params},
                       timeout=max(0, deadline - time.monotonic()))
            return future.result(timeout=max(0, deadline - time.monotonic()))
        except TimeoutError:
            raise Invalid("Codex did not confirm the request. Its outcome is unknown; no request was replayed.") from None
        finally:
            with self._state:
                self._pending.pop(rid, None)

    def _fail(self, detail):
        with self._state:
            self._fault = detail
            if self._login.get("status") in ("pending", "starting"):
                self._auth_unknown = True
                self._auth_phase, self._auth_error = "unknown", "transport_unknown"
                self._login = {"status": "unknown", "method": self._login.get("method"),
                               "error": "Sign-in connection ended. Use Check sign-in; no login was replayed."}
                self._login_id = None
            for future in self._pending.values():
                if not future.done():
                    future.set_exception(Invalid(detail))

    def _read(self, process):
        try:
            while True:
                line = process.stdout.readline(MAX_LINE + 1)
                if not line or len(line) > MAX_LINE or not line.endswith(b"\n"):
                    raise Invalid("Codex JSONL transport failed.")
                message = json.loads(line)
                if not isinstance(message, dict):
                    raise Invalid("Invalid Codex message.")
                if "method" in message:
                    if "id" in message:
                        self._deny_request(message)
                    else:
                        self._notification(message["method"], message.get("params") or {})
                elif "id" in message:
                    with self._state:
                        future = self._pending.get(message["id"])
                        if future and not future.done():
                            if "error" in message or not isinstance(message.get("result"), dict):
                                future.set_exception(Invalid("Codex rejected the request. Check sign-in and the OS keyring; no request was replayed."))
                            else:
                                future.set_result(message["result"])
        except Exception:
            # Never disclose the raw exception, line, auth or provider payload.
            self._fail("Codex disconnected or returned an invalid message. Check sign-in; no request was replayed.")

    def _deny_request(self, message):
        rid, method = message.get("id"), message.get("method")
        if method in ("item/commandExecution/requestApproval", "item/fileChange/requestApproval"):
            self._send({"id": rid, "result": {"decision": "decline"}})
        elif method == "item/tool/call":
            self._send({"id": rid, "result": {"success": False, "contentItems": [
                {"type": "inputText", "text": "Tools are disabled: there is no active authorized arrangement turn."}]}})
        else:
            self._send({"id": rid, "error": {"code": -32601, "message": "This client does not permit that request."}})

    def _account_value(self, account):
        with self._state:
            self._signed_in = isinstance(account, dict) and account.get("type") == "chatgpt"
            plan = account.get("planType") if self._signed_in else None
            self._plan = plan if isinstance(plan, str) and plan in PLANS else None

    def _read_account(self):
        with self._state:
            self._auth_phase = "account_check"
        result = self._rpc("account/read", {"refreshToken": False})
        if "account" not in result or (result["account"] is not None and not isinstance(result["account"], dict)):
            raise Invalid("Codex did not confirm account state.")
        self._account_value(result["account"])

    def account(self):
        with self._operation():
            try:
                self._start()
                self._read_account()
                with self._state:
                    if self._auth_unknown:
                        self._login = {"status": "completed" if self._signed_in else "idle", "method": None}
                        self._login_id = None
                    self._auth_unknown = False
                    self.last_error = None
                    self._auth_phase = {"pending": "awaiting_browser", "failed": "failed",
                                        "cancelled": "cancelled"}.get(self._login["status"], "complete")
                    self._auth_error = "login_failed" if self._login["status"] == "failed" else None
                return self._snapshot()
            except Exception:
                with self._state:
                    if self._auth_phase == "account_check":
                        self._auth_error = "account_check_failed"
                    self._auth_phase = "unknown" if self._auth_unknown else "failed"
                    self.last_error = "Unable to check ChatGPT sign-in. Check the desktop installation and OS keyring; no login was started."
                self._stop()
                raise Invalid(self.last_error) from None

    def _auth_mutation(self, operation):
        if self._auth_unknown:
            raise Invalid("The previous account change is unconfirmed. Use Check sign-in before another account change.")
        try:
            self._start()
            return operation()
        except Exception:
            with self._state:
                self._auth_unknown = True
                self._auth_phase = "unknown"
                self._auth_error = self._auth_error or "account_change_unknown"
                self._login = {"status": "unknown", "method": self._login.get("method"),
                               "error": "Account change not confirmed. Use Check sign-in; it was not replayed."}
                self._login_id = None
                self.last_error = "Account change not confirmed. Use Check sign-in before continuing."
            self._stop()
            raise Invalid(self.last_error) from None

    def login(self, method="browser"):
        if method not in ("browser", "device"):
            raise Invalid("Choose browser or device sign-in.")
        with self._operation():
            def begin():
                with self._state:
                    if self._login.get("status") == "pending":
                        return self._snapshot()
                    self._login = {"status": "starting", "method": method}
                    self._auth_phase, self._auth_error = "login_start", None
                    self.last_error = None
                    self._login_events.clear()
                kind = "chatgpt" if method == "browser" else "chatgptDeviceCode"
                result = self._rpc("account/login/start", {"type": kind})
                if result.get("type") != kind or not isinstance(result.get("loginId"), str) or not 1 <= len(result["loginId"]) <= 200:
                    raise Invalid("Codex returned an unexpected login type.")
                url = safe_auth_url(result.get("authUrl") if method == "browser" else result.get("verificationUrl"))
                login = {"status": "pending", "method": method, "auth_url": url}
                if method == "device":
                    code = result.get("userCode")
                    if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9-]{3,32}", code):
                        raise Invalid("Codex returned an invalid device code.")
                    login["user_code"] = code
                with self._state:
                    if self._closed or self._auth_unknown or self._login.get("status") != "starting":
                        raise Invalid("Sign-in connection ended before browser handoff. Use Check sign-in; no login was replayed.")
                    self._login_id, self._login = result["loginId"], login
                    self._auth_phase = "awaiting_browser"
                    event = self._login_events.pop(self._login_id, None)
                    self._login_events.clear()
                    if event is not None:
                        self._login_completed(event)
                self._open_auth_browser(result["loginId"], login)
                return self._snapshot()
            return self._auth_mutation(begin)

    def _open_auth_browser(self, login_id, login):
        # The operation lock serializes login/cancel/logout; a duplicate pending
        # POST never reaches this method. Notifications and shutdown can still
        # complete concurrently, so never replace their terminal state.
        with self._state:
            if (self._auth_opener is None or self._closed or self._login is not login
                    or self._login_id != login_id or login.get("status") != "pending"):
                return
            # This boolean means confirmed opened, not confirmed unopened.
            # An unresponsive OS call may still open the browser later.
            login["browser_opened"] = False
            login["browser_open_status"] = "opening"
        result = Future()

        def open_browser():
            opened = False
            try:
                with self._state:
                    active = (not self._closed and self._login is login
                              and self._login_id == login_id and login.get("status") == "pending")
                # Never hold _state across OS code. Check identity again before
                # dispatch, but a dispatched OS call cannot be revoked.
                if active:
                    opened = bool(self._auth_opener(login["auth_url"]))
            except Exception:
                # No raw OS exception or URL enters status, logs or capture.
                pass
            # Worker completion is local only: a late result must not mutate
            # this attempt, a later attempt, or terminal notification state.
            result.set_result(opened)

        # A stuck OS opener must not strand account controls, child cleanup or
        # Python exit. Do not use an executor: its shutdown joins worker threads.
        worker = threading.Thread(target=open_browser, name="VocalSplitAuthBrowser", daemon=True)
        try:
            worker.start()
            opened = result.result(timeout=AUTH_OPENER_TIMEOUT)
            status = "opened" if opened else "not_opened"
        except TimeoutError:
            opened, status = False, "unknown"
        except Exception:
            # A browser failure is not an auth failure. Keep the validated
            # manual handoff even if the worker could not start.
            opened, status = False, "not_opened"
        with self._state:
            if not self._closed and self._login is login and self._login_id == login_id:
                login["browser_opened"] = opened
                login["browser_open_status"] = status

    def _login_completed(self, success):
        self._login = {"status": "completed" if success else "failed", "method": self._login.get("method")}
        self._auth_phase = "complete" if success else "failed"
        self._auth_error = None if success else "login_failed"
        if not success:
            self._login["error"] = "ChatGPT sign-in did not complete. Check sign-in, then try again if needed."
        self._login_id = None

    def cancel_login(self):
        with self._operation():
            def cancel():
                with self._state:
                    login_id = self._login_id
                if login_id is not None:
                    self._rpc("account/login/cancel", {"loginId": login_id})
                self._read_account()
                with self._state:
                    self._login = {"status": "completed" if self._signed_in else "cancelled", "method": self._login.get("method")}
                    self._auth_phase = "complete" if self._signed_in else "cancelled"
                    self._auth_error = None
                    self._login_id = None
                return self._snapshot()
            return self._auth_mutation(cancel)

    def logout(self):
        with self._operation():
            def sign_out():
                with self._state:
                    login_id = self._login_id
                if login_id:
                    self._rpc("account/login/cancel", {"loginId": login_id})
                self._rpc("account/logout", {})
                self._account_value(None)
                with self._state:
                    self._login = {"status": "idle", "method": None}
                    self._auth_phase, self._auth_error = "complete", None
                    self._login_id = None
                return self._snapshot()
            return self._auth_mutation(sign_out)

    def _notification(self, method, params):
        if not isinstance(params, dict):
            raise Invalid("Invalid Codex notification.")
        if method == "account/updated":
            self._account_value({"type": params.get("authMode"), "planType": params.get("planType")})
        elif method == "account/login/completed":
            with self._state:
                login_id = params.get("loginId")
                if isinstance(login_id, str):
                    success = params.get("success") is True
                    if login_id == self._login_id:
                        self._login_completed(success)
                    elif self._login.get("status") == "starting" and len(self._login_events) < 4:
                        self._login_events[login_id] = success
        # All reasoning, assistant, item, tool, account and other opaque payloads
        # are ignored. Auth results never call capture.record/new_session.

    def chat(self, message, selected_line_ids, *, review_session_id=None, correlation_id=None,
             expected_song_id=None, browser_id=None):
        text(message, "Message", 10_000)
        browser_uuid(browser_id, optional=True)
        if not isinstance(selected_line_ids, list) or len(selected_line_ids) > 5000 or any(not isinstance(x, str) or len(x) > 100 for x in selected_line_ids):
            raise Invalid("Invalid selected lines.")
        with self._operation():
            # No override switch: enabling inference requires an actual reviewed
            # runtime-policy integration, not a fixture, prompt or feature flag.
            raise Invalid(SECURITY_BLOCK)

    def _stop(self):
        with self._stop_lock:
            process = self.process
            if process is None:
                return
            self._cleanup_pending = True
            if process.poll() is None:
                try:
                    process.terminate()
                except ProcessLookupError:
                    pass
                try:
                    process.wait(timeout=TERM_TIMEOUT)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=TERM_TIMEOUT)
            if self._reader and self._reader is not threading.current_thread():
                self._reader.join(timeout=TERM_TIMEOUT)
                if self._reader.is_alive():
                    raise Invalid("Codex reader cleanup is still running; no new operation is permitted.")
            if self._writer:
                try:
                    self._outgoing.put_nowait(None)
                except queue.Full:
                    pass
                self._writer.join(timeout=TERM_TIMEOUT)
                if self._writer.is_alive():
                    raise Invalid("Codex writer cleanup is still running; no new operation is permitted.")
            for pipe in (process.stdin, process.stdout):
                if pipe:
                    pipe.close()
            self.process = self._reader = self._writer = self._outgoing = None
            self._cleanup_pending = False

    def close(self):
        with self._state:
            self._closed = True
            self._fail("The Codex backend is shutting down; no request was replayed.")
        # Wake a pending RPC before joining the serialized owner. This also
        # covers shutdown racing between _operation() and process creation.
        with self.lock:
            self._stop()
