"""Ephemeral, single-browser scroll commands. No playback state is persisted.

A heartbeat is an observation, not proof of execution. Only an on-time browser
acknowledgment completes issue(). Deadlines returned to browsers are epoch ms.
"""
from __future__ import annotations

import math
import threading
import time
import uuid
from collections import OrderedDict

from .domain import Conflict, Invalid

NOT_CONFIRMED = "Browser scrolling was not confirmed. No command was automatically replayed."


def browser_uuid(value, *, optional=False):
    if optional and value is None:
        return None
    if not isinstance(value, str) or len(value) != 36:
        raise Invalid("browser_id/client_id must be a canonical UUID.")
    try:
        if str(uuid.UUID(value)) != value:
            raise ValueError()
    except ValueError:
        raise Invalid("browser_id/client_id must be a canonical UUID.") from None
    return value


class Performance:
    def __init__(self, current_song, *, ttl=5.0, heartbeat_ttl=10.0, max_clients=256):
        if not 0 < ttl <= 6 or not 0 < heartbeat_ttl <= 10 or not 1 <= max_clients <= 256:
            raise ValueError("Invalid performance broker limits.")
        self.current_song = current_song
        self.ttl, self.heartbeat_ttl, self.max_clients = ttl, heartbeat_ttl, max_clients
        self.condition = threading.Condition()
        self.clients = {}
        self.stopped = False

    def _open(self):
        if self.stopped:
            raise Invalid("Browser controls are shutting down. " + NOT_CONFIRMED)

    def _finish(self, client, pending, outcome=None):
        pending["done"] = True
        pending["outcome"] = outcome
        if client.get("pending") is pending:
            client["pending"] = None
        self.condition.notify_all()

    def _reap(self, now):
        for client_id, client in list(self.clients.items()):
            pending = client.get("pending")
            if pending and now >= pending["deadline"]:
                self._finish(client, pending)
            if now - client["heartbeat"] >= self.heartbeat_ttl:
                if client.get("pending"):
                    self._finish(client, client["pending"])
                del self.clients[client_id]

    def poll(self, client_id, song_id, mode, visible):
        browser_uuid(client_id)
        if not isinstance(song_id, str) or not song_id or len(song_id) > 100:
            raise Invalid("A current song_id is required for browser controls.")
        if mode not in ("performance", "assignment") or type(visible) is not bool:
            raise Invalid("Browser mode and visibility are required.")
        with self.condition:
            self._open()
            now = time.monotonic()
            self._reap(now)
            client = self.clients.get(client_id)
            if client is None:
                if len(self.clients) >= self.max_clients:
                    raise Invalid("Too many active browser pages. Close unused pages and try again.")
                client = self.clients[client_id] = {"pending": None, "receipts": OrderedDict()}
            client.update(heartbeat=now, song_id=song_id, mode=mode, visible=visible)
            pending = client["pending"]
            current = self.current_song()
            # SQLite can wait behind another transaction. Do not deliver a
            # command that expired during the current-song check.
            if pending and time.monotonic() >= pending["deadline"]:
                self._finish(client, pending)
                pending = None
            if pending and (song_id != pending["song_id"] or current != pending["song_id"] or not visible
                            or (pending["command"] == "start" and mode != "performance")):
                self._finish(client, pending)
                pending = None
            if song_id != current:
                raise Invalid("The open song changed. Refresh the sheet before using browser controls.")
            return {"commands": [{k: pending[k] for k in ("id", "command", "song_id", "expires_at")}]
                    if pending else []}

    def issue(self, client_id, song_id, command):
        if command not in ("start", "pause", "top"):
            raise Invalid("Performance command must be start, pause or top.")
        if client_id is None:
            raise Invalid("This request has no initiating browser. Open the app and ask there. " + NOT_CONFIRMED)
        browser_uuid(client_id)
        with self.condition:
            self._open()
            now = time.monotonic()
            self._reap(now)
            client = self.clients.get(client_id)
            if not client or not client["visible"]:
                raise Invalid("The initiating browser is not active and visible. " + NOT_CONFIRMED)
            if not song_id or song_id != self.current_song() or song_id != client["song_id"]:
                raise Invalid("The open song changed. Ask again for the current song. " + NOT_CONFIRMED)
            if command == "start" and client["mode"] != "performance":
                raise Invalid("Open Performance mode before asking to start scrolling. No command was sent.")
            if client["pending"]:
                raise Invalid("A browser command is still awaiting confirmation. No additional command was sent.")
            # Pair both deadlines after the potentially blocking song check.
            now = time.monotonic()
            pending = {"id": str(uuid.uuid4()), "command": command, "song_id": song_id,
                       "expires_at": int((time.time() + self.ttl) * 1000),
                       "deadline": now + self.ttl, "done": False, "outcome": None}
            client["pending"] = pending
            self.condition.notify_all()
            while not pending["done"]:
                remaining = pending["deadline"] - time.monotonic()
                if remaining <= 0:
                    self._finish(client, pending)
                    break
                self.condition.wait(remaining)
            outcome = pending["outcome"]
            if not outcome:
                raise Invalid(NOT_CONFIRMED)
            if not outcome["ok"]:
                raise Invalid("The browser did not perform the scroll command. Check the current song, Performance mode and open dialogs. " + NOT_CONFIRMED)
            result = {"performed": True, "id": pending["id"], "command": command, "song_id": song_id,
                      "detail": "The initiating browser confirmed execution."}
            if "state" in outcome:
                result["state"] = dict(outcome["state"])
            return result

    def ack(self, client_id, command_id, ok, detail, state=None):
        browser_uuid(client_id)
        browser_uuid(command_id)
        if type(ok) is not bool or not isinstance(detail, str) or len(detail) > 200:
            raise Invalid("Acknowledgment requires ok:boolean and detail:string (at most 200 characters).")
        outcome = {"ok": ok, "detail": detail}
        if state is not None:
            if (not isinstance(state, dict) or set(state) != {"scrolling", "top"}
                    or type(state["scrolling"]) is not bool or type(state["top"]) not in (int, float)
                    or not math.isfinite(state["top"]) or state["top"] < 0):
                raise Invalid("Invalid browser scroll state.")
            outcome["state"] = dict(state)
        with self.condition:
            self._open()
            self._reap(time.monotonic())
            client = self.clients.get(client_id)
            if not client:
                raise Invalid("Unknown or disconnected browser. " + NOT_CONFIRMED)
            receipt = client["receipts"].get(command_id)
            if receipt is not None:
                if receipt != outcome:
                    raise Conflict("A different acknowledgment already exists for this command.")
                return {"acknowledged": True, "id": command_id, "ok": receipt["ok"]}
            pending = client["pending"]
            if not pending or pending["id"] != command_id:
                raise Invalid("Unknown or expired browser command. " + NOT_CONFIRMED)
            if (not client["visible"] or client["song_id"] != pending["song_id"]
                    or self.current_song() != pending["song_id"]
                    or (pending["command"] == "start" and client["mode"] != "performance")):
                self._finish(client, pending)
                raise Invalid("The browser context changed. " + NOT_CONFIRMED)
            client["receipts"][command_id] = outcome
            # Bounded deduplication history; an evicted ID is unknown, never replayed.
            if len(client["receipts"]) > 16:
                client["receipts"].popitem(last=False)
            self._finish(client, pending, outcome)
            return {"acknowledged": True, "id": command_id, "ok": ok}

    def shutdown(self):
        with self.condition:
            self.stopped = True
            for client in self.clients.values():
                if client.get("pending"):
                    self._finish(client, client["pending"])
            self.clients.clear()
            self.condition.notify_all()
