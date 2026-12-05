"""Real touch Chromium against explicit in-memory API and fake WebRTC fixtures.

No server, production data, network, microphone, or paid provider is used.
Run using the existing project venv: python tests/feedback_ui_smoke.py
This verifies the browser boundary, not server persistence or agent dispatch.
"""
import asyncio
import copy
import json
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.async_api import async_playwright, expect

from ipad_smoke import Fixture as LibraryFixture
from live_browser_smoke import FAKE_WEBRTC

ROOT = Path(__file__).resolve().parents[1]


class Fixture(LibraryFixture):
    def __init__(self):
        super().__init__()
        voices = self.songs["song1"]["vocalists"]
        voices.append({"id": "c", "name": "Voice C", "color": "#c6a4d0"})
        # Generic synthetic content only, no privately captured rehearsal text.
        self.songs["song1"]["sections"][0]["lines"] = [
            {"id": "left", "text": "First synthetic phrase", "vocalist_ids": ["a"]},
            {"id": "right", "text": "Answer from the second voice", "vocalist_ids": ["b"]},
            {"id": "third", "text": "Third voice takes a turn", "vocalist_ids": ["c"]},
            {"id": "shared", "text": "All voices join this synthetic line", "vocalist_ids": ["c", "b", "a"]},
            {"id": "none", "text": "Unassigned rehearsal note", "vocalist_ids": []},
        ] + [{"id": f"long{i}", "text": f"Synthetic rehearsal phrase {i} with enough text to wrap", "vocalist_ids": ["a"]} for i in range(30)]
        self.pending = []
        self.acks = []
        self.queries = []
        self.chat_requests = []
        self.live_requests = []
        self.live_closes = []
        self.drop_ack = False
        self.unsupported = False
        self.chat_gate = None
        self.chat_started = asyncio.Event()
        self.live = {"id": "fixture-call", "status": "connected", "backend_status": "idle", "finalized": False, "detail": "SIMULATED Live connected"}

    def apply(self, request):
        if request["action"] != "update_vocalist":
            return super().apply(request)
        assert request["expected_revision"] == self.revision
        self.calls.append(copy.deepcopy(request))
        args = request["args"]
        next(v for v in self.songs[self.current]["vocalists"] if v["id"] == args["id"]).update(args)
        self.revision += 1
        return self.doc()

    def queue(self, client, command, id, song="song1", **extra):
        self.pending.append({"_client": client, "id": id, "command": command, "song_id": song, "expires_at": int(time.time() * 1000) + 5000, **extra})

    async def route(self, route):
        path = urlsplit(route.request.url).path
        if path == "/api/performance":
            query = {key: value[0] for key, value in parse_qs(urlsplit(route.request.url).query).items()}
            self.queries.append(query)
            if self.unsupported:
                return await route.fulfill(status=404, json={"error": "SIMULATED older server"})
            commands = [{k: v for k, v in item.items() if k != "_client"} for item in self.pending if item["_client"] == query["client_id"]]
            self.pending = [item for item in self.pending if item["_client"] != query["client_id"]]
            return await route.fulfill(json={"commands": commands})
        if path == "/api/performance/ack":
            self.acks.append(route.request.post_data_json)
            if self.drop_ack:
                self.drop_ack = False
                return await route.abort()
            return await route.fulfill(json={"ok": True})
        if path == "/api/status":
            return await route.fulfill(json={"agent": {"available": True, "detail": "SIMULATED agent"}, "voice": {"live": {"available": True, "detail": "Live ready"}}})
        if path == "/api/chat":
            self.chat_requests.append(route.request.post_data_json)
            self.chat_started.set()
            if self.chat_gate:
                await self.chat_gate.wait()
            return await route.fulfill(json={"reply": "SIMULATED result", "state": self.doc()})
        if path == "/api/live/calls":
            self.live_requests.append(route.request.post_data_json)
            return await route.fulfill(json={"transport": {"sdp": "v=0\r\nSIMULATED answer\r\n"}})
        if path in ("/api/live/context", "/api/live/heartbeat"):
            return await route.fulfill(json=self.live)
        if path == "/api/live/close":
            self.live_closes.append(route.request.post_data_json)
            self.live.update(status="closed", finalized=True)
            return await route.fulfill(json=self.live)
        await super().route(route)


async def until(predicate, detail):
    for _ in range(120):
        if predicate():
            return
        await asyncio.sleep(.05)
    raise AssertionError(detail)


async def ack(fixture, id, count=1):
    await until(lambda: len([a for a in fixture.acks if a["id"] == id]) >= count, f"Missing ACK {id}")
    return [a for a in fixture.acks if a["id"] == id][count - 1]


async def tap(page, selector):
    await page.locator(selector).tap()


async def aligned(page, id, value):
    await expect(page.locator(f'[data-line-id="{id}"] .line-text')).to_have_css("text-align", value)


async def bounds(page, selectors):
    assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth"), "Horizontal overflow"
    for selector in selectors:
        for node in await page.locator(selector).all():
            box = await node.bounding_box()
            if box:
                assert box["width"] >= 44 and box["height"] >= 44, (selector, box)


async def drawer_layout(page, height):
    await tap(page, "#open-assistant")
    await page.evaluate("for(let i=0;i<40;i++) VocalSplit.chatBubble('assistant', 'Synthetic conversation '+i)")
    await bounds(page, ["#start-live", "#mute-live", "#end-live", "#send-chat", ".privacy-help summary"])
    assert await page.locator("#assistant-dialog").evaluate("n=>n.scrollHeight<=n.clientHeight+1"), "Whole conversation drawer scrolls"
    assert await page.locator("#chat-log").evaluate("n=>n.scrollHeight>n.clientHeight && n.clientHeight>50")
    for selector in ("#start-live", "#end-live", "#chat-message", ".privacy-help summary"):
        box = await page.locator(selector).bounding_box()
        assert box and box["y"] >= 0 and box["y"] + box["height"] <= height, (selector, box)
    assert not await page.locator(".privacy-help").evaluate("n=>n.open")
    assert await page.locator(".live-controls h3").count() == 0
    # Essential playback controls are outside collapsed privacy disclosure.
    assert await page.locator("#live-audio").evaluate("n=>!n.closest('details') && n.controls")
    await tap(page, '[data-close="assistant-dialog"]')


async def run():
    checks, errors = [], []
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context(viewport={"width": 768, "height": 1024}, has_touch=True)
        fixture = Fixture()
        page = await context.new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        await page.add_init_script(FAKE_WEBRTC)
        await page.route("**/*", fixture.route)
        await page.goto("https://fixture.local/")
        await expect(page.locator("#save-status")).to_have_text("All changes saved")
        browser_id = await page.evaluate("VocalSplit.browserId")
        assert len(browser_id) == 36
        assert await page.locator("#open-search").count() == 0
        await aligned(page, "left", "left")
        await aligned(page, "right", "right")
        await aligned(page, "third", "left")
        await aligned(page, "shared", "center")
        await aligned(page, "none", "left")
        await tap(page, "#open-setup")
        await tap(page, "#library-tab-settings")
        await expect(page.locator('[data-singer-alignment="b"]')).to_have_value("right")
        await page.locator('[data-singer-alignment="b"]').select_option("center")
        await expect(page.locator('[data-singer-alignment="b"]')).to_be_enabled()
        await page.locator("#shared-alignment").select_option("right")
        await expect(page.locator("#shared-alignment")).to_be_enabled()
        await tap(page, '[data-close="setup-dialog"]')
        await aligned(page, "right", "center")
        await aligned(page, "shared", "right")
        assert fixture.songs["song1"]["vocalists"][1]["alignment"] == "center"
        assert "alignment" not in fixture.songs["song1"]["vocalists"][0]
        assert fixture.settings["shared_alignment"] == "right"
        await page.reload()
        await aligned(page, "right", "center")
        await aligned(page, "shared", "right")
        assert browser_id != await page.evaluate("VocalSplit.browserId"), "Browser ID must be per page, not storage"
        browser_id = await page.evaluate("VocalSplit.browserId")
        checks.append("Alternating missing-field defaults, center singer override and right shared alignment persist through explicit contract fixture and reload")

        for width, height in ((768, 1024), (1024, 768), (1440, 900)):
            await page.set_viewport_size({"width": width, "height": height})
            await drawer_layout(page, height)
            await tap(page, "#mode-assignment")
            await expect(page.locator("#mode-assignment")).to_be_enabled()
            nav = await page.locator(".set-navigation").bounding_box()
            header = await page.locator(".app-header").bounding_box()
            chat = await page.locator("#open-assistant").bounding_box()
            library = await page.locator("#open-setup").bounding_box()
            assert header["x"] <= nav["x"] < nav["x"] + nav["width"] <= chat["x"], (header, nav, chat)
            assert chat["x"] + chat["width"] <= library["x"] <= header["x"] + header["width"], (chat, library, header)
            assert header["y"] <= nav["y"] and nav["y"] + nav["height"] <= header["y"] + header["height"], (nav, header)
            await bounds(page, ["#assignment-tray button", "#assignment-tray summary", "button.lyric-line"])
            assert not await page.locator(".optional-help").first.evaluate("n=>n.open")
            assert await page.locator("#assignment-heading").evaluate("n=>getComputedStyle(n).fontSize") == await page.locator(".phrase-tools h3").evaluate("n=>getComputedStyle(n).fontSize")
            # Alignment and voice badges cannot overlap or constrain text width.
            assert await page.locator('[data-line-id="shared"]').evaluate("n=>{const t=n.querySelector('.line-text').getBoundingClientRect(),v=n.querySelector('.line-voices').getBoundingClientRect();return t.bottom<=v.top+1 && t.right<=n.getBoundingClientRect().right}")
            await tap(page, "#mode-performance")
            await expect(page.locator("#mode-performance")).to_be_enabled()
            next_nav = await page.locator(".set-navigation").bounding_box()
            assert abs(nav["x"] + nav["width"] - next_nav["x"] - next_nav["width"]) < 2, (nav, next_nav)
        checks.append("768/1024/1440 widths: independent log scrolling, reachable 44px Live controls, compact closed help, anchored navigation, no overflow or tag overlap")

        # Keyboard-sized landscape fallback must still expose explicit Live end.
        await page.set_viewport_size({"width": 1024, "height": 430})
        await tap(page, "#open-assistant")
        await page.locator("#end-live").scroll_into_view_if_needed()
        box = await page.locator("#end-live").bounding_box()
        assert box and box["y"] >= 0 and box["y"] + box["height"] <= 430, box
        await tap(page, '[data-close="assistant-dialog"]')
        await page.set_viewport_size({"width": 1024, "height": 768})
        # A typed request remains pending while the browser fetches and ACKs it.
        await tap(page, "#open-assistant")
        fixture.chat_gate = asyncio.Event()
        await page.locator("#chat-message").fill("Start scrolling this synthetic rehearsal")
        await tap(page, "#send-chat")
        await fixture.chat_started.wait()
        assert fixture.chat_requests[-1]["browser_id"] == browser_id
        fixture.queue(browser_id, "start", "typed-start")
        result = await ack(fixture, "typed-start")
        assert result["ok"] and result["state"]["scrolling"], result
        await expect(page.locator("#assistant-dialog")).not_to_be_visible()
        await page.wait_for_function("scrollY>5")
        fixture.chat_gate.set()
        await expect(page.locator("#mode-performance")).to_be_enabled()
        fixture.queue(browser_id, "pause", "pause")
        result = await ack(fixture, "pause")
        assert result["ok"] and not result["state"]["scrolling"] and result["state"]["top"] > 0, result
        fixture.queue(browser_id, "top", "top")
        assert (await ack(fixture, "top"))["ok"]
        await page.evaluate("scrollTo(0, 330)")
        fixture.queue(browser_id, "top", "top")
        assert (await ack(fixture, "top", 2))["state"]["top"] == 0
        assert await page.evaluate("scrollY") == 330, "Duplicate top executed twice"
        # Lost ACK is not permission to replay the command.
        fixture.drop_ack = True
        fixture.queue(browser_id, "top", "lost")
        assert (await ack(fixture, "lost"))["ok"]
        await page.evaluate("scrollTo(0, 350)")
        fixture.queue(browser_id, "top", "lost")
        assert (await ack(fixture, "lost", 2))["ok"]
        assert await page.evaluate("scrollY") == 350
        fixture.queue("different-browser", "top", "foreign")
        fixture.queue(browser_id, "start", "stale", song="song2")
        assert not (await ack(fixture, "stale"))["ok"]
        assert not any(a["id"] == "foreign" for a in fixture.acks)
        fixture.queue(browser_id, "start", "expired", expires_at=1)
        assert not (await ack(fixture, "expired"))["ok"]
        await tap(page, "#mode-assignment")
        await expect(page.locator("#mode-assignment")).to_be_enabled()
        fixture.queue(browser_id, "start", "assignment")
        assert not (await ack(fixture, "assignment"))["ok"]
        await tap(page, "#mode-performance")
        await expect(page.locator("#mode-performance")).to_be_enabled()
        await tap(page, "#open-setup")
        fixture.queue(browser_id, "start", "setup")
        assert not (await ack(fixture, "setup"))["ok"]
        await expect(page.locator("#setup-dialog")).to_be_visible()
        await tap(page, '[data-close="setup-dialog"]')
        await page.evaluate("Object.defineProperty(document,'hidden',{configurable:true,value:true});document.dispatchEvent(new Event('visibilitychange'))")
        fixture.queue(browser_id, "start", "hidden")
        assert not (await ack(fixture, "hidden"))["ok"]
        assert fixture.queries[-1]["visible"] == "false"
        await page.evaluate("Object.defineProperty(document,'hidden',{configurable:true,value:false});document.dispatchEvent(new Event('visibilitychange'))")
        checks.append("Typed browser_id + independent chat-pending poll; actual next-frame start/pause/top ACK; duplicate/lost ACK no replay; client targeting; stale/expired/assignment/setup/hidden rejection")

        await page.evaluate("window.savedRAF=window.requestAnimationFrame;window.requestAnimationFrame=()=>0")
        fixture.queue(browser_id, "start", "no-frame")
        result = await ack(fixture, "no-frame")
        assert not result["ok"] and not result["state"]["scrolling"], result
        await page.evaluate("() => { window.requestAnimationFrame=window.savedRAF; }")
        fixture.queue(browser_id, "start", "no-frame")
        assert await ack(fixture, "no-frame", 2) == result
        await expect(page.locator("#scroll-toggle")).to_have_attribute("aria-pressed", "false")
        checks.append("Absent animation frame yields failed ACK and paused scroll; duplicate failure is cached, not executed again")

        await tap(page, "#open-assistant")
        assert await page.evaluate("testMedia.length") == 0, "Mic started without explicit Start"
        await tap(page, "#start-live")
        await expect(page.locator("#mute-live")).to_be_enabled()
        assert fixture.live_requests[-1]["browser_id"] == browser_id
        fixture.queue(browser_id, "start", "live-start")
        assert (await ack(fixture, "live-start"))["ok"]
        await expect(page.locator("#assistant-dialog")).not_to_be_visible()
        assert await page.evaluate("testMedia[0].getTracks()[0].enabled && !testMedia[0].getTracks()[0].stopped")
        assert not fixture.live_closes
        fixture.queue(browser_id, "pause", "live-pause")
        assert (await ack(fixture, "live-pause"))["ok"]
        await tap(page, "#open-assistant")
        await tap(page, "#end-live")
        await expect(page.locator("#start-live")).to_be_enabled()
        assert len(fixture.live_closes) == 1
        await tap(page, '[data-close="assistant-dialog"]')
        checks.append("Explicit-only fake Live startup carries browser_id; voice start closes conversation without ending call/mic; voice pause works and End remains accessible")

        # Search belongs to Songs, not the Settings panel; import closes the library.
        await tap(page, "#open-setup")
        await tap(page, "#library-tab-settings")
        await expect(page.locator("[data-open-search]")).not_to_be_visible()
        await tap(page, "#library-tab-songs")
        await tap(page, "[data-open-search]")
        await expect(page.locator("#search-dialog")).to_be_visible()
        await tap(page, "#open-import")
        await page.locator("#import-title").fill("Synthetic imported song")
        await page.locator("#import-text").fill("A synthetic lyric line")
        await tap(page, "#confirm-import")
        await expect(page.locator("#import-dialog")).not_to_be_visible()
        await expect(page.locator("#search-dialog")).not_to_be_visible()
        await expect(page.locator("#setup-dialog")).not_to_be_visible()
        checks.append("Header search removed; Songs-only library search and successful-import dismissal preserved without null binding errors")

        fixture.unsupported = True
        assert all(command["_client"] != browser_id for command in fixture.pending)
        baseline = len(fixture.queries)
        await until(lambda: len(fixture.queries) > baseline, "404 poll")
        after_404 = len(fixture.queries)
        # Wait against a browser event, not a sleep, to cover multiple old intervals.
        await page.evaluate("new Promise(r=>setTimeout(r,1700))")
        assert len(fixture.queries) == after_404
        checks.append("Older-server 404 disables performance polling without repeated notification spam")
        await browser.close()
    assert not errors, errors
    print(json.dumps({"result": "pass", "boundary": "real touch Chromium with explicit API/WebRTC fixtures", "checks": checks, "javascript_errors": errors, "paid_calls": 0}, indent=2))


if __name__ == "__main__":
    asyncio.run(run())
