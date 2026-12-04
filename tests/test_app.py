"""Outcome-focused local tests. No network/provider calls required."""
import asyncio
import copy
import json
import tempfile
import threading
import unittest
from pathlib import Path
from http.client import HTTPConnection
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from acp.schema import PermissionOption, ToolCallUpdate, ToolCallStart

from vocal_split.agent import AppClient
from vocal_split.domain import Conflict, Invalid, Store, demo, parse_lyrics
from vocal_split.lyrics import parse_page, search_link, song_url
from vocal_split.server import AppServer
from vocal_split.tools import execute


class DomainTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "song.db"
        self.store = Store(self.path)

    def tearDown(self):
        self.temp.cleanup()

    def act(self, action, args):
        return self.store.act(action, args, self.store.read()["revision"])

    def test_manual_and_agent_share_assignments_and_undo(self):
        d = self.act("add_vocalist", {"name": "Alex"})
        line = d["sections"][0]["lines"][0]["id"]
        singer = d["vocalists"][-1]["id"]
        self.act("assign_lines", {"line_ids": [line], "vocalist_ids": [singer]})
        observed = execute(self.store, "get_arrangement", {})
        self.assertEqual(observed["sections"][0]["lines"][0]["vocalist_ids"], [singer])
        execute(self.store, "edit_arrangement", {"action": "assign_lines", "args": {"line_ids": [line], "vocalist_ids": ["voice-1", singer]}, "expected_revision": observed["revision"]})
        self.assertEqual(Store(self.path).read()["sections"][0]["lines"][0]["vocalist_ids"], ["voice-1", singer])
        self.act("undo", {})
        self.assertEqual(self.store.read()["sections"][0]["lines"][0]["vocalist_ids"], [singer])
        self.act("remove_vocalist", {"id": singer})
        self.assertEqual(self.store.read()["sections"][0]["lines"][0]["vocalist_ids"], [])

    def test_conflicts_never_overwrite(self):
        revision = self.store.read()["revision"]
        self.act("update_song", {"title": "Kept"})
        with self.assertRaises(Conflict):
            self.store.act("update_song", {"title": "Lost"}, revision)
        self.assertEqual(self.store.read()["title"], "Kept")

    def test_parallel_edit_only_one_wins(self):
        barrier, results = threading.Barrier(2), []
        def edit(name):
            barrier.wait()
            try:
                self.store.act("add_vocalist", {"name": name}, 0)
                results.append("saved")
            except Conflict:
                results.append("conflict")
        threads = [threading.Thread(target=edit, args=(n,)) for n in ("Alice", "Bob")]
        for t in threads: t.start()
        for t in threads: t.join()
        self.assertCountEqual(results, ["saved", "conflict"])
        self.assertEqual(len(self.store.read()["vocalists"]), 3)

    def test_import_sections_keeps_singers_and_undo(self):
        original = self.store.read()
        d = self.act("import_lyrics", {"title": "Test", "artist": "Us", "text": "[Verse 1]\nFirst line\nSecond line\n\n[Chorus]\nTogether"})
        self.assertEqual([s["label"] for s in d["sections"]], ["Verse 1", "Chorus"])
        self.assertEqual(d["vocalists"], original["vocalists"])
        restored = self.act("undo", {})
        self.assertEqual(restored["sections"], original["sections"])
        self.assertGreater(restored["revision"], d["revision"])

    def test_export_restore_round_trip(self):
        d = self.store.read()
        self.act("new_song", {})
        restored = self.act("restore_document", {"document": json.loads(json.dumps(d))})
        self.assertEqual(restored["sections"], d["sections"])

    def test_invalid_inputs_do_not_change_state(self):
        bad = copy.deepcopy(self.store.read())
        bad["sections"][0]["lines"][0]["vocalist_ids"] = ["missing"]
        actions = [("restore_document", {"document": bad}), ("assign_lines", {"line_ids": ["missing"], "vocalist_ids": []}),
                   ("add_vocalist", {"name": "You"}), ("add_vocalist", {"name": "Bad", "color": "red"}),
                   ("import_lyrics", {"title": "Empty", "text": "[Only heading]"})]
        for action, args in actions:
            with self.subTest(action=action), self.assertRaises(Invalid):
                self.act(action, args)
        self.assertEqual(self.store.read()["revision"], 0)

    def test_new_song_and_rename(self):
        d = self.act("rename_section", {"id": self.store.read()["sections"][0]["id"], "label": "Opening"})
        self.assertEqual(d["sections"][0]["label"], "Opening")
        self.assertFalse(self.act("new_song", {})["sections"])

    def test_unicode_and_duplicate_names_rejected_before_commit(self):
        for key in ("title", "artist"):
            with self.assertRaises(Invalid):
                self.act("update_song", {key: "\ud800"})
        doc = self.store.read()
        doc["vocalists"][1]["name"] = "YOU"
        with self.assertRaises(Invalid):
            self.act("restore_document", {"document": doc})
        self.assertEqual(self.store.read()["revision"], 0)

    def test_heading_survives_blank_line(self):
        result = parse_lyrics("[Chorus]\n\nSing together")
        self.assertEqual(result[0]["label"], "Chorus")
        self.assertEqual(len(result), 1)


class SetupTests(unittest.TestCase):
    def test_existing_provider_change_is_refused_not_ignored(self):
        from unittest.mock import patch
        from vocal_split.setup_agent import configure
        with tempfile.TemporaryDirectory() as temp:
            home, workspace = Path(temp) / "home", Path(temp) / "workspace"
            home.mkdir()
            (home / "runtime.json").write_text("{}")
            inspected = {"config": {"provider": {"kind": "openai", "model": "existing"}, "workspace": str(workspace)}, "revision": "hash"}
            with patch("vocal_split.setup_agent.subprocess.check_output", return_value=json.dumps(inspected)), patch("vocal_split.setup_agent.subprocess.run") as run:
                with self.assertRaisesRegex(SystemExit, "different provider/model"):
                    configure("/unused/runtime", home, workspace, "openai", "different")
                run.assert_not_called()


class LyricsTests(unittest.TestCase):
    def test_no_ssrf_or_redirect_targets(self):
        for url in ("http://www.azlyrics.com/lyrics/a/b.html", "https://localhost/lyrics/a/b.html", "https://www.azlyrics.com.evil.test/lyrics/a/b.html", "https://www.azlyrics.com@evil.test/lyrics/a/b.html", "https://www.azlyrics.com:443/lyrics/a/b.html", "https://www.azlyrics.com/lyrics/a/b.html?redirect=http://127.0.0.1", "https://www.azlyrics.com/lyrics/a/../../secret.html"):
            with self.subTest(url=url), self.assertRaises(Invalid):
                song_url(url)
        self.assertEqual(song_url("https://azlyrics.com/lyrics/a/b.html"), "https://www.azlyrics.com/lyrics/a/b.html")

    def test_page_extract_is_narrow_and_does_not_save(self):
        html = '<title>Example Artist - "Example Song" Lyrics | AZLyrics.com</title><div>Ad</div><div><!-- Usage of azlyrics.com content -->[Verse]<br>First line<br>Second &amp; third</div><div>Other songs</div>'
        d = parse_page(html, "https://www.azlyrics.com/lyrics/a/b.html")
        self.assertEqual(d["title"], "Example Song")
        self.assertEqual(d["artist"], "Example Artist")
        self.assertIn("Second & third", d["text"])
        self.assertNotIn("Other songs", d["text"])
        with self.assertRaises(Invalid):
            parse_page("<html>Access denied</html>", "https://www.azlyrics.com/lyrics/a/b.html")

    def test_search_returns_link_not_results(self):
        d = search_link("Artist & song")
        self.assertIn("Artist+%26+song", d["url"])
        self.assertNotIn("results", d)

    def test_import_keeps_stanza_breaks_without_source_newlines(self):
        page = '<title>Artist - Song Lyrics | AZLyrics.com</title><div><!-- Usage of azlyrics.com content -->\nFirst<br>\nSecond<br>\n<br>\nThird<br>\nFourth</div>'
        preview = parse_page(page, "https://www.azlyrics.com/lyrics/a/b.html")
        sections = parse_lyrics(preview["text"])
        self.assertEqual(len(sections), 2)
        self.assertEqual([len(s["lines"]) for s in sections], [2, 2])


class HttpTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.server = AppServer(("127.0.0.1", 0), self.temp.name, "/missing/runtime", "/missing/home")
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = "http://127.0.0.1:" + str(self.server.server_address[1])

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.temp.cleanup()

    def request(self, path, body=None, headers=None, token=None):
        h = {"Authorization": "Bearer " + (token or self.server.access)}
        if body is not None: h["Content-Type"] = "application/json"
        h.update(headers or {})
        req = Request(self.base + path, data=json.dumps(body).encode() if body is not None else None, headers=h)
        try:
            with urlopen(req) as r: return r.status, json.load(r), dict(r.headers)
        except HTTPError as e:
            with e:
                return e.code, json.load(e), dict(e.headers)

    def test_api_auth_host_csrf_and_headers(self):
        self.assertEqual(self.request("/api/state", token="wrong")[0], 401)
        self.assertEqual(self.request("/api/state", headers={"Host": "evil.test"})[0], 403)
        self.assertEqual(self.request("/api/actions", {"action": "undo", "expected_revision": 0}, {"Origin": "https://evil.test"})[0], 403)
        code, state, headers = self.request("/api/state")
        self.assertEqual(code, 200)
        self.assertEqual(headers["Referrer-Policy"], "no-referrer")
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        code, d, _ = self.request("/api/actions", {"action": "update_song", "args": {"title": "Saved through HTTP"}, "expected_revision": state["revision"]})
        self.assertEqual(code, 200)
        self.assertEqual(self.server.store.read()["title"], "Saved through HTTP")
        self.assertEqual(self.request("/api/actions", {"action": "update_song", "args": {"title": "No"}, "expected_revision": 0})[0], 409)

    def test_access_handoff_keeps_cookie_protection_and_private_api(self):
        conn = HTTPConnection("127.0.0.1", self.server.server_address[1])
        try:
            conn.request("GET", "/?access=invalid")
            response = conn.getresponse()
            self.assertEqual(response.status, 403)
            self.assertIsNone(response.getheader("Set-Cookie"))
            response.read()
            # Production HTTPS origins must retain Secure as well as HttpOnly.
            self.server.secure_cookie = True
            conn.request("GET", "/?access=" + self.server.access)
            response = conn.getresponse()
            self.assertEqual(response.status, 303)
            self.assertEqual(response.getheader("Location"), "/")
            cookie = response.getheader("Set-Cookie")
            self.assertIn("HttpOnly", cookie)
            self.assertIn("SameSite=Lax", cookie)
            self.assertIn("; Secure", cookie)
            response.read()
            cookie_header = {"Cookie": cookie.split(";")[0]}
            conn.request("GET", "/api/state", headers=cookie_header)
            response = conn.getresponse()
            self.assertEqual(response.status, 200)
            response.read()
            conn.request("POST", "/api/actions", body=json.dumps({
                "action": "update_song", "args": {"title": "Must not save"}, "expected_revision": 0
            }), headers={**cookie_header, "Content-Type": "application/json", "Origin": "https://evil.test"})
            response = conn.getresponse()
            self.assertEqual(response.status, 403)
            response.read()
            self.assertEqual(self.server.store.read()["revision"], 0)
        finally:
            conn.close()

    def test_mcp_is_separate_credential_and_real_state(self):
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "get_arrangement", "arguments": {}}}
        self.assertEqual(self.request("/mcp", body)[0], 401)
        code, result, _ = self.request("/mcp", body, token=self.server.mcp_token)
        self.assertEqual(code, 200)
        state = json.loads(result["result"]["content"][0]["text"])
        self.assertEqual(state, self.server.store.read())

    def test_agent_unavailable_is_not_a_fake_reply(self):
        code, result, _ = self.request("/api/chat", {"message": "Assign chorus to You", "song_id": self.server.store.read()["song_id"], "expected_revision": 0})
        self.assertEqual(code, 400)
        self.assertIn("not configured", result["error"])
        self.assertEqual(self.server.store.read()["revision"], 0)

    def test_official_mcp_client_handshake(self):
        from mcp import ClientSession
        from mcp.client.streamable_http import streamablehttp_client
        async def check():
            async with streamablehttp_client(self.base + "/mcp", headers={"Authorization": "Bearer " + self.server.mcp_token}) as (read, write, _):
                async with ClientSession(read, write) as session:
                    init = await session.initialize()
                    self.assertEqual(init.serverInfo.name, "vocal-split")
                    listed = await session.list_tools()
                    self.assertIn("edit_arrangement", [t.name for t in listed.tools])
                    result = await session.call_tool("get_arrangement", {})
                    self.assertEqual(json.loads(result.content[0].text)["revision"], 0)
        asyncio.run(check())


class AgentPermissionTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_exact_announced_app_tools_are_allowed(self):
        class Owner: session = "session-1"
        client = AppClient(Owner())
        identity = {"version": 1, "kind": "mcp", "server": "vocal_split", "name": "edit_arrangement"}
        call = {"toolCallId": "tool-1", "title": "Edit", "_meta": {"com.microsoft.amplifier.tool": identity}}
        options = [PermissionOption(option_id="allow_once", name="Allow", kind="allow_once")]
        async def permission(sid="session-1"):
            return await client.request_permission(sid, ToolCallUpdate.model_validate(call), options)
        self.assertEqual((await permission()).outcome.outcome, "cancelled")
        client.announced["tool-1"] = identity.copy()
        self.assertEqual((await permission()).outcome.outcome, "selected")
        self.assertEqual((await permission("other-session")).outcome.outcome, "cancelled")
        call["_meta"]["com.microsoft.amplifier.tool"] = {"version": 1, "kind": "builtin", "name": "workspace_write"}
        self.assertEqual((await permission()).outcome.outcome, "cancelled")


if __name__ == "__main__":
    unittest.main()
