"""Private, bounded public-session evidence. No audio or opaque provider dumps.

Capture is deliberately independent of the arrangement database. Callers pass
public transcripts/events, not provider objects. Redaction is defense in depth,
not a substitute for that allow-list. Hashes identify bounded public content;
they are not a recovery mechanism for omitted content.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import stat
import threading
import uuid

SCHEMA = "vocal-split-review/v1"
MAX_TEXT_BYTES = 16_384
MAX_PAYLOAD_BYTES = 65_536
MAX_ITEMS = 200
MAX_EXPORT_EVENTS = 10_000
MAX_EXPORT_BYTES = 8_388_608
REDACTED = "[REDACTED]"
PRIVACY = {
    "storage": "local private SQLite; POSIX directory 0700/database 0600; Windows protected current-user DACL",
    "content": "Public transcripts, feedback and allow-listed public tool/events only.",
    "excluded": ["raw audio", "SDP", "credentials", "cookies", "environment",
                 "private thoughts/reasoning", "opaque provider payloads"],
    "redaction": "Heuristic nested-key and text redaction; callers must allow-list inputs.",
    "bounds": "Truncations are explicit with SHA-256 metadata; exports may be incomplete.",
}
_SENSITIVE = {
    "authorization", "proxyauthorization", "cookie", "cookies", "setcookie",
    "password", "passwd", "secret", "clientsecret", "credential", "credentials",
    "apikey", "accesstoken", "refreshtoken", "idtoken", "token", "mcptoken",
    "sessiontoken", "ephemeralkey", "clientsecretvalue", "sdp", "offer", "answer",
    "env", "environ", "environment", "reasoning", "reasoningcontent",
    "reasoningsummary", "thought", "thoughts", "agentthoughtchunk", "chainofthought",
    "privatethoughts", "audio", "rawaudio", "audiobytes", "audiodata",
    "inputaudio", "outputaudio", "audiodelta", "providerpayload", "apitoken",
    "secretkey", "awssecretaccesskey",
}
_KEY_VALUE = re.compile(
    r"""(?ix)
    (\b(?:[a-z0-9_]*api[_-]?key|authorization|password|passwd|client[_-]?secret|
       [a-z0-9_]*secret[a-z0-9_]*|(?:api|access|refresh|session)[_-]?token|token)\b
       ["']?\s*[:=]\s*)
    (?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s,;}\]]+)
    """
)
_BEARER = re.compile(r"(?i)\bBearer\s+[a-z0-9._~+/=-]+")
_KEY = re.compile(r"\b(?:sk-[a-zA-Z0-9_-]{8,}|sk_[a-zA-Z0-9_-]{8,}|eyJ[a-zA-Z0-9_-]+\.[a-zA-Z0-9_-]+\.[a-zA-Z0-9_-]+)\b")
_COOKIE = re.compile(r"(?im)\b(?:set-cookie|cookie)\s*:\s*[^\r\n]+")
_AUTH = re.compile(r"(?im)\b(?:proxy-)?authorization\s*:\s*[^\r\n]+")
_THOUGHT = re.compile(r"(?is)<(?:think|analysis|reasoning)>.*?(?:</(?:think|analysis|reasoning)>|$)")


def _json(value):
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"), allow_nan=False)


def _stamp():
    return datetime.now(timezone.utc).isoformat()


def _digest(value):
    data = _json(value).encode()
    return {"sha256": hashlib.sha256(data).hexdigest(), "original_bytes": len(data),
            "hash_scope": "redacted_json"}


def _public_text(value):
    if re.search(r"(?m)^v=0\r?$", value) and re.search(r"(?m)^m=(?:audio|video)\s", value):
        return "[REDACTED:SDP]"
    value = _THOUGHT.sub("[REDACTED:private reasoning]", value)
    value = _COOKIE.sub("Cookie: " + REDACTED, value)
    value = _AUTH.sub("Authorization: " + REDACTED, value)
    value = _BEARER.sub("Bearer " + REDACTED, value)
    value = _KEY_VALUE.sub(lambda m: m.group(1) + REDACTED, value)
    return _KEY.sub(REDACTED, value)


def _clean(value, depth=0):
    if depth > 24:
        return {"_excluded": "structure beyond privacy inspection depth"}
    if isinstance(value, str):
        # Some MCP results carry a JSON document inside a text block. Apply
        # nested-key privacy rules before it becomes stored public text.
        if value.lstrip().startswith(("{", "[")):
            try:
                decoded = json.loads(value)
            except (ValueError, RecursionError):
                pass
            else:
                return _json(_clean(decoded, depth + 1))
        return _public_text(value)
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else {"_excluded": "non-finite number"}
    if isinstance(value, dict):
        # Typed binary/private blocks and name/value headers need filtering as
        # whole blocks, not only inspection of sensitive property names.
        kind = value.get("type", "")
        if isinstance(kind, str) and re.sub("[^a-z0-9]", "", kind.lower()) in {
            "audio", "inputaudio", "outputaudio", "agentaudiochunk", "image",
            "resource", "resourcelink",
            "agentthoughtchunk", "reasoning", "thinking",
        }:
            return {"_excluded": "audio or private reasoning block"}
        header_name = value.get("name", "")
        if isinstance(header_name, str) and re.sub("[^a-z0-9]", "", header_name.lower()) in _SENSITIVE:
            return {"name": _public_text(header_name), "value": REDACTED}
        result = {}
        for key, item in value.items():
            if not isinstance(key, str):
                continue
            normalized = re.sub("[^a-z0-9]", "", key.lower())
            sensitive = (normalized in _SENSITIVE or
                         any(part in normalized for part in ("apikey", "password", "credential", "privatekey", "secretkey", "secretaccesskey")) or
                         normalized.endswith(("secret", "accesstoken", "refreshtoken")))
            result[_public_text(key)] = REDACTED if sensitive else _clean(item, depth + 1)
        return result
    if isinstance(value, (list, tuple)):
        return [_clean(item, depth + 1) for item in value]
    return {"_excluded": "binary or unsupported type"}


def _bound(value):
    if isinstance(value, str):
        data = value.encode("utf-8")
        if len(data) > MAX_TEXT_BYTES:
            return {"_truncated": True, "reason": "text_bytes",
                    "text": data[:MAX_TEXT_BYTES].decode("utf-8", errors="ignore"),
                    **_digest(value)}
    elif isinstance(value, dict):
        items = list(value.items())
        bounded = {k: _bound(v) for k, v in items[:MAX_ITEMS]}
        if len(items) > MAX_ITEMS:
            return {"_truncated": True, "reason": "object_items", "items": bounded,
                    "original_items": len(items), **_digest(value)}
        return bounded
    elif isinstance(value, list):
        bounded = [_bound(v) for v in value[:MAX_ITEMS]]
        if len(value) > MAX_ITEMS:
            return {"_truncated": True, "reason": "array_items", "items": bounded,
                    "original_items": len(value), **_digest(value)}
        return bounded
    return value


def sanitize(value):
    """Return JSON-safe, redacted, size-bounded evidence with explicit omissions."""
    cleaned = _clean(value)
    bounded = _bound(cleaned)
    encoded = _json(bounded).encode()
    if len(encoded) > MAX_PAYLOAD_BYTES:
        return {"_truncated": True, "reason": "payload_bytes",
                "preview_json": encoded[:MAX_TEXT_BYTES].decode("ascii"),
                **_digest(cleaned)}
    return bounded


def _label(value, name, maximum=200):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise ValueError(f"{name} must be a nonempty string up to {maximum} characters.")
    return _public_text(value)


def _page(value, maximum, name):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a nonnegative integer.")
    return min(value, maximum)


def _windows_private_file(path):
    """Protect the directory/file with a current-user-only, noninherited DACL.

    Windows chmod cannot establish this boundary. Every failed security API
    aborts before SQLite opens. The handle opens the reparse point itself, not
    its target, and denies delete-sharing while it is inspected/protected.
    """
    import ctypes
    from ctypes import wintypes as w
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    security = ctypes.WinDLL("advapi32", use_last_error=True)
    pointer = ctypes.c_void_p
    kernel.GetCurrentProcess.restype = w.HANDLE
    kernel.CloseHandle.argtypes = [w.HANDLE]
    kernel.LocalFree.argtypes = [pointer]
    kernel.LocalFree.restype = pointer
    security.OpenProcessToken.argtypes = [w.HANDLE, w.DWORD, ctypes.POINTER(w.HANDLE)]
    security.GetTokenInformation.argtypes = [w.HANDLE, ctypes.c_int, pointer, w.DWORD, ctypes.POINTER(w.DWORD)]
    security.ConvertSidToStringSidW.argtypes = [pointer, ctypes.POINTER(pointer)]
    security.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        w.LPCWSTR, w.DWORD, ctypes.POINTER(pointer), ctypes.POINTER(w.DWORD)]
    security.GetSecurityDescriptorDacl.argtypes = [
        pointer, ctypes.POINTER(w.BOOL), ctypes.POINTER(pointer), ctypes.POINTER(w.BOOL)]
    security.GetSecurityInfo.argtypes = [
        w.HANDLE, ctypes.c_int, w.DWORD, ctypes.POINTER(pointer), pointer,
        ctypes.POINTER(pointer), pointer, ctypes.POINTER(pointer)]
    security.GetSecurityInfo.restype = w.DWORD
    security.GetSecurityDescriptorControl.argtypes = [
        pointer, ctypes.POINTER(w.WORD), ctypes.POINTER(w.DWORD)]
    security.EqualSid.argtypes = [pointer, pointer]
    security.IsWellKnownSid.argtypes = [pointer, ctypes.c_int]
    security.GetAce.argtypes = [pointer, w.DWORD, ctypes.POINTER(pointer)]
    security.SetSecurityInfo.argtypes = [w.HANDLE, ctypes.c_int, w.DWORD, pointer, pointer, pointer, pointer]
    security.SetSecurityInfo.restype = w.DWORD
    kernel.CreateDirectoryW.argtypes = [w.LPCWSTR, pointer]
    kernel.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, pointer, w.DWORD, w.DWORD, w.HANDLE]
    kernel.CreateFileW.restype = w.HANDLE
    kernel.GetFileInformationByHandleEx.argtypes = [w.HANDLE, ctypes.c_int, pointer, w.DWORD]
    kernel.GetVolumeInformationByHandleW.argtypes = [
        w.HANDLE, w.LPWSTR, w.DWORD, pointer, pointer, ctypes.POINTER(w.DWORD), w.LPWSTR, w.DWORD]
    token, sid_text, descriptor = w.HANDLE(), pointer(), pointer()
    handles = []

    class SecurityAttributes(ctypes.Structure):
        _fields_ = [("length", w.DWORD), ("descriptor", pointer), ("inherit", w.BOOL)]

    class AclHeader(ctypes.Structure):
        _fields_ = [("revision", w.BYTE), ("reserved", w.BYTE), ("size", w.WORD),
                    ("count", w.WORD), ("reserved2", w.WORD)]

    class AceHeader(ctypes.Structure):
        _fields_ = [("kind", w.BYTE), ("flags", w.BYTE), ("size", w.WORD), ("mask", w.DWORD)]

    def check(ok):
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())

    def result(code):
        if code:
            raise ctypes.WinError(code)

    try:
        check(security.OpenProcessToken(kernel.GetCurrentProcess(), 8, ctypes.byref(token)))
        size = w.DWORD()
        security.GetTokenInformation(token, 1, None, 0, ctypes.byref(size))
        if not size.value:
            raise ctypes.WinError(ctypes.get_last_error())
        user = ctypes.create_string_buffer(size.value)
        check(security.GetTokenInformation(token, 1, user, size, ctypes.byref(size)))
        sid = ctypes.cast(user, ctypes.POINTER(pointer))[0]  # TOKEN_USER.User.Sid
        check(security.ConvertSidToStringSidW(sid, ctypes.byref(sid_text)))
        sddl = "O:" + ctypes.wstring_at(sid_text) + "D:P(A;OICI;FA;;;" + ctypes.wstring_at(sid_text) + ")"
        check(security.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            sddl, 1, ctypes.byref(descriptor), None))
        present, defaulted, acl = w.BOOL(), w.BOOL(), pointer()
        check(security.GetSecurityDescriptorDacl(
            descriptor, ctypes.byref(present), ctypes.byref(acl), ctypes.byref(defaulted)))
        if not present.value or not acl.value:
            raise ValueError("Review storage requires a nonempty Windows DACL.")
        protected_dacl = 4 | 0x80000000
        creation = SecurityAttributes(ctypes.sizeof(SecurityAttributes), descriptor, False)
        path.parent.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not kernel.CreateDirectoryW(str(path.parent), ctypes.byref(creation)):
            if ctypes.get_last_error() != 183:  # ERROR_ALREADY_EXISTS
                raise ctypes.WinError(ctypes.get_last_error())

        def protect(target, directory=False, create=False):
            # READ_CONTROL|WRITE_DAC (+GENERIC_READ|WRITE for the DB), sharing
            # read/write but not deletion. OPEN_REPARSE_POINT never follows it.
            access = 0x60000 if directory else 0xC0060000
            flags = 0x02200000 if directory else 0x00200080
            handle = kernel.CreateFileW(str(target), access, 3, ctypes.byref(creation),
                                        4 if create else 3, flags, None)
            if handle == w.HANDLE(-1).value:
                raise ctypes.WinError(ctypes.get_last_error())
            handles.append(handle)
            attributes = (w.DWORD * 2)()
            check(kernel.GetFileInformationByHandleEx(handle, 9, attributes, ctypes.sizeof(attributes)))
            if attributes[0] & 0x400 or bool(attributes[0] & 0x10) != directory:
                raise ValueError("Review storage must not be a reparse point or wrong object type.")
            if not directory and target.stat().st_nlink != 1:
                raise ValueError("Review storage must not have multiple hard links.")
            if directory:
                volume_flags = w.DWORD()
                check(kernel.GetVolumeInformationByHandleW(
                    handle, None, 0, None, None, ctypes.byref(volume_flags), None, 0))
                if not volume_flags.value & 8:  # FS_PERSISTENT_ACLS
                    raise ValueError("Review storage requires an ACL-capable Windows volume.")
            owner, current_acl, current_sd = pointer(), pointer(), pointer()
            try:
                result(security.GetSecurityInfo(
                    handle, 1, 5, ctypes.byref(owner), None, ctypes.byref(current_acl),
                    None, ctypes.byref(current_sd)))
                # Elevated Windows accounts can create per-user folders with
                # Administrators as the default owner. That group is already
                # privileged to override DACLs; no ordinary foreign owner is
                # accepted and ownership is never taken from another user.
                privileged_directory_owner = directory and security.IsWellKnownSid(owner, 26)
                if not security.EqualSid(owner, sid) and not privileged_directory_owner:
                    raise ValueError("Review storage must be owned by the current user.")
            finally:
                if current_sd.value:
                    kernel.LocalFree(current_sd)
            result(security.SetSecurityInfo(handle, 1, protected_dacl, None, None, acl, None))
            current_sd = pointer()
            try:
                result(security.GetSecurityInfo(
                    handle, 1, 5, ctypes.byref(owner), None, ctypes.byref(current_acl),
                    None, ctypes.byref(current_sd)))
                control, revision, ace = w.WORD(), w.DWORD(), pointer()
                check(security.GetSecurityDescriptorControl(current_sd, ctypes.byref(control), ctypes.byref(revision)))
                if not control.value & 0x1000 or not current_acl.value:
                    raise ValueError("Windows review DACL protection was not confirmed.")
                if ctypes.cast(current_acl, ctypes.POINTER(AclHeader)).contents.count != 1:
                    raise ValueError("Windows review DACL must grant only the current user.")
                check(security.GetAce(current_acl, 0, ctypes.byref(ace)))
                header = ctypes.cast(ace, ctypes.POINTER(AceHeader)).contents
                if header.kind != 0 or header.mask != 0x1F01FF or not security.EqualSid(ace.value + 8, sid):
                    raise ValueError("Windows review DACL readback did not match.")
            finally:
                if current_sd.value:
                    kernel.LocalFree(current_sd)

        protect(path.parent, directory=True)
        protect(path, create=True)
        for suffix in ("-journal", "-wal", "-shm"):
            sidecar = path.with_name(path.name + suffix)
            if sidecar.exists() or sidecar.is_symlink():
                protect(sidecar)
    finally:
        for handle in reversed(handles):
            kernel.CloseHandle(handle)
        if descriptor.value:
            kernel.LocalFree(descriptor)
        if sid_text.value:
            kernel.LocalFree(sid_text)
        if token.value:
            kernel.CloseHandle(token)


class Capture:
    def __init__(self, path):
        self.path = Path(path).absolute()
        if os.name != "nt":
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        def linked(path):
            return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())
        if linked(self.path.parent) or linked(self.path):
            raise ValueError("Review storage must not be a symbolic link.")
        if os.name == "nt":
            _windows_private_file(self.path)
        else:
            self.path.parent.chmod(0o700)
            fd = os.open(self.path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise ValueError("Review storage must be a regular file.")
                os.fchmod(fd, 0o600)
            finally:
                os.close(fd)
        self._lock = threading.RLock()
        self._closed = False
        self._db = sqlite3.connect(self.path, timeout=10, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._db:
            self._db.execute("PRAGMA foreign_keys=ON")
            self._db.executescript("""
                CREATE TABLE IF NOT EXISTS review_sessions (
                    id TEXT PRIMARY KEY, kind TEXT NOT NULL, created_at TEXT NOT NULL,
                    metadata TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS review_events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL,
                    session_id TEXT NOT NULL REFERENCES review_sessions(id),
                    timestamp TEXT NOT NULL, event_type TEXT NOT NULL, source TEXT NOT NULL,
                    correlation_id TEXT, payload TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS review_events_session_seq
                    ON review_events(session_id, seq);
            """)

    def _check(self):
        if self._closed:
            raise RuntimeError("Review capture is closed.")

    def new_session(self, kind, metadata=None):
        kind = _label(kind, "kind")
        session_id = str(uuid.uuid4())
        with self._lock:
            self._check()
            with self._db:
                self._db.execute("INSERT INTO review_sessions VALUES (?,?,?,?)",
                                 (session_id, kind, _stamp(), _json(sanitize(metadata or {}))))
        return session_id

    def record(self, session_id, event_type, payload, *, source="app", correlation_id=None):
        session_id = _label(session_id, "session_id")
        event_type, source = _label(event_type, "event_type"), _label(source, "source")
        if correlation_id is not None:
            correlation_id = _label(correlation_id, "correlation_id")
        encoded = _json(sanitize(payload))
        event_id = str(uuid.uuid4())
        with self._lock:
            self._check()
            with self._db:
                self._db.execute(
                    "INSERT INTO review_events (id,session_id,timestamp,event_type,source,correlation_id,payload) VALUES (?,?,?,?,?,?,?)",
                    (event_id, session_id, _stamp(), event_type, source, correlation_id, encoded))
        return event_id

    def feedback(self, session_id, text, metadata=None):
        if not isinstance(text, str) or not text.strip():
            raise ValueError("Feedback text must not be empty.")
        return self.record(session_id, "feedback", {"feedback": True, "role": "user",
                           "text": text, "metadata": metadata or {}}, source="human")

    def sessions(self, limit=50, offset=0):
        limit, offset = _page(limit, 200, "limit"), _page(offset, 2**63 - 1, "offset")
        with self._lock:
            self._check()
            rows = self._db.execute("""
                SELECT s.*, COUNT(e.seq) AS event_count,
                    COALESCE(SUM(e.event_type='feedback'),0) AS feedback_count,
                    MAX(e.timestamp) AS last_event_at, MAX(e.seq) AS last_seq
                FROM review_sessions s LEFT JOIN review_events e ON e.session_id=s.id
                GROUP BY s.id ORDER BY s.created_at DESC, s.id DESC LIMIT ? OFFSET ?
            """, (limit, offset)).fetchall()
        return [{**dict(row), "metadata": json.loads(row["metadata"])} for row in rows]

    @staticmethod
    def _event(row):
        return {**dict(row), "payload": json.loads(row["payload"])}

    def events(self, session_id, limit=100, after=0):
        session_id = _label(session_id, "session_id")
        limit, after = _page(limit, 500, "limit"), _page(after, 2**63 - 1, "after")
        with self._lock:
            self._check()
            if not self._db.execute("SELECT 1 FROM review_sessions WHERE id=?", (session_id,)).fetchone():
                raise ValueError("Unknown review session.")
            rows = self._db.execute(
                "SELECT * FROM review_events WHERE session_id=? AND seq>? ORDER BY seq LIMIT ?",
                (session_id, after, limit + 1)).fetchall()
        events = [self._event(row) for row in rows[:limit]]
        return {"schema": SCHEMA, "session_id": session_id, "events": events,
                "next_after": events[-1]["seq"] if events else after,
                "has_more": len(rows) > limit, "truncated": len(rows) > limit}

    def export(self, session_id=None):
        if session_id is not None:
            session_id = _label(session_id, "session_id")
        with self._lock:
            self._check()
            # One read transaction also yields a consistent snapshot against other
            # Capture instances in this process or another server thread.
            self._db.execute("BEGIN")
            try:
                where, args = (" WHERE session_id=?", (session_id,)) if session_id else ("", ())
                sessions = self._db.execute(
                    "SELECT * FROM review_sessions" + (" WHERE id=?" if session_id else "") +
                    " ORDER BY created_at,id LIMIT 1001", args).fetchall()
                if session_id and not sessions:
                    raise ValueError("Unknown review session.")
                total = self._db.execute("SELECT COUNT(*) FROM review_events" + where, args).fetchone()[0]
                rows = self._db.execute("SELECT * FROM review_events" + where + " ORDER BY seq LIMIT ?",
                                        (*args, MAX_EXPORT_EVENTS + 1))
                selected_sessions = {row["id"] for row in sessions[:1000]}
                events, size = [], 0
                for row in rows:
                    event = self._event(row)
                    size += len(_json(event).encode())
                    if len(events) >= MAX_EXPORT_EVENTS or size > MAX_EXPORT_BYTES or event["session_id"] not in selected_sessions:
                        break
                    events.append(event)
            finally:
                self._db.rollback()
        incomplete = len(events) < total or len(sessions) > 1000
        return {"schema": SCHEMA, "privacy": dict(PRIVACY), "exported_at": _stamp(),
                "sessions": [{**dict(row), "metadata": json.loads(row["metadata"])} for row in sessions[:1000]],
                "events": events, "total_events": total, "incomplete": incomplete,
                "truncated": incomplete, "next_after": events[-1]["seq"] if events else 0,
                "bounds": {"events": MAX_EXPORT_EVENTS, "event_bytes": MAX_EXPORT_BYTES,
                           "sessions": 1000, "payload_bytes": MAX_PAYLOAD_BYTES}}

    def close(self):
        with self._lock:
            if not self._closed:
                self._db.close()
                self._closed = True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()