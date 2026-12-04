"""Real browser interaction tests with explicit in-memory API CONTRACT FIXTURES.

No production server, database, microphone, search provider, or model is used.
Run: /path/to/installed/.venv/bin/python tests/ipad_smoke.py
"""
import asyncio
import copy
import json
from pathlib import Path

from playwright.async_api import async_playwright, expect

ROOT = Path(__file__).resolve().parents[1]


class Fixture:
    def __init__(self):
        self.revision = 1
        self.settings = {"mode": "performance", "font_size": 34, "scroll_speed": 24}
        self.current = "song1"
        voices = [{"id": "a", "name": "Alex", "color": "#b8cd91"}, {"id": "b", "name": "Blair", "color": "#9ebdd1"}]
        sections = [{"id": "verse", "label": "Verse", "lines": [{"id": f"v{i}", "text": f"Verse phrase number {i}", "vocalist_ids": ["a"]} for i in range(16)]}, {"id": "chorus", "label": "Chorus", "lines": [{"id": f"c{i}", "text": f"Together in the chorus {i}", "vocalist_ids": ["a", "b"] if i != 1 else ["b"]} for i in range(8)]}]
        self.songs = {"song1": {"title": "Fixture rehearsal", "artist": "Test ensemble", "vocalists": voices, "sections": sections}, "song2": {"title": "Second fixture", "artist": "Test ensemble", "vocalists": voices, "sections": [{"id": "second", "label": "Verse", "lines": [{"id": "second1", "text": "Second song text", "vocalist_ids": []}]}]}}
        self.setlists = [{"id": "set1", "name": "Friday", "song_ids": ["song1", "song2"]}]
        self.calls = []
        self.undo = []
        self.fail_next = False

    def doc(self):
        return {**copy.deepcopy(self.songs[self.current]), "song_id": self.current, "revision": self.revision, "can_undo": bool(self.undo)}

    def library(self):
        return {"revision": self.revision, "current_song_id": self.current, "songs": [{"id": key, "title": value["title"], "artist": value["artist"], "updated_at": "fixture"} for key, value in self.songs.items()], "setlists": self.setlists, "settings": self.settings}

    def apply(self, request):
        assert request["expected_revision"] == self.revision, request
        self.calls.append(copy.deepcopy(request))
        action, args = request["action"], request["args"]
        doc = self.songs[self.current]
        if action == "update_settings":
            self.settings.update(args)
        elif action == "open_song":
            self.current = args["id"]
        elif action in ("new_song", "duplicate_song"):
            key = f"song{len(self.songs) + 1}"
            self.songs[key] = copy.deepcopy(doc) if action == "duplicate_song" else {"title": "Untitled song", "artist": "", "vocalists": copy.deepcopy(doc["vocalists"]), "sections": []}
            self.current = key
        elif action == "delete_song":
            del self.songs[args["id"]]
            for item in self.setlists:
                item["song_ids"] = [key for key in item["song_ids"] if key != args["id"]]
            self.current = next(iter(self.songs))
        elif action == "create_setlist":
            self.setlists.append({"id": f"set{len(self.setlists) + 1}", **args})
        elif action == "update_setlist":
            next(item for item in self.setlists if item["id"] == args["id"]).update(args)
        elif action == "delete_setlist":
            self.setlists = [item for item in self.setlists if item["id"] != args["id"]]
        elif action == "assign_lines":
            for section in doc["sections"]:
                for line in section["lines"]:
                    if line["id"] in args["line_ids"]:
                        line["vocalist_ids"] = args["vocalist_ids"]
        elif action in ("merge_lines", "auto_collapse", "update_line", "import_lyrics"):
            self.undo.append(copy.deepcopy(doc))
            if action == "merge_lines":
                for section in doc["sections"]:
                    chosen = [line for line in section["lines"] if line["id"] in args["line_ids"]]
                    if chosen:
                        chosen[0]["text"] = ", ".join(line["text"] for line in chosen)
                        section["lines"] = [line for line in section["lines"] if line["id"] not in args["line_ids"][1:]]
            elif action == "update_line":
                next(line for section in doc["sections"] for line in section["lines"] if line["id"] == args["id"])["text"] = args["text"]
            elif action == "import_lyrics":
                doc.update(title=args["title"], artist=args["artist"], source_url=args["source_url"], sections=[{"id": "imported", "label": "Verse", "lines": [{"id": "imported1", "text": args["text"], "vocalist_ids": []}]}])
        elif action == "undo":
            self.songs[self.current] = self.undo.pop()
        elif action == "update_song":
            doc.update(args)
        elif action != "save_song":
            raise AssertionError(f"Unimplemented fixture action: {action}")
        self.revision += 1
        return self.doc()

    async def route(self, route):
        path = route.request.url.split("fixture.local", 1)[1]
        if path == "/":
            await route.fulfill(content_type="text/html", body=(ROOT / "vocal_split/static/index.html").read_text())
        elif path.startswith("/static/"):
            file = ROOT / "vocal_split" / path.lstrip("/")
            await route.fulfill(content_type="text/css" if file.suffix == ".css" else "application/javascript", body=file.read_text())
        elif path == "/api/state":
            await route.fulfill(json=self.doc())
        elif path == "/api/library":
            await route.fulfill(json=self.library())
        elif path == "/api/status":
            await route.fulfill(json={"agent": {"available": True, "detail": "SIMULATED agent"}, "voice": {"live": {"available": False}}})
        elif path.startswith("/api/performance"):
            await route.fulfill(status=404, json={"error": "Legacy fixture has no browser command broker"})
        elif path == "/api/actions":
            if self.fail_next:
                self.fail_next = False
                await route.fulfill(status=409, json={"error": "SIMULATED stale revision"})
            else:
                await route.fulfill(json=self.apply(route.request.post_data_json))
        elif path.startswith("/api/lyrics/search"):
            await route.fulfill(json={"query": "fixture", "results": [{"title": "<img src=x onerror=alert(1)> Fixture result", "url": "https://www.azlyrics.com/lyrics/test/song.html"}], "notice": "SIMULATED search result"})
        elif path == "/api/lyrics/import":
            await route.fulfill(json={"title": "Imported fixture", "artist": "Fixture artist", "text": "Words from the fixture", "source_url": "https://www.azlyrics.com/lyrics/test/song.html"})
        elif path == "/api/chat":
            await route.fulfill(json={"reply": "SIMULATED response", "state": self.doc()})
        else:
            raise AssertionError(f"Unexpected network request: {path}")


async def run():
    checks, errors = [], []
    fixture = Fixture()
    evidence = ROOT / ".tools"
    evidence.mkdir(exist_ok=True)
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context(viewport={"width": 768, "height": 1024}, has_touch=True, device_scale_factor=1)
        page = await context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("dialog", lambda dialog: dialog.accept())
        await page.route("**/*", fixture.route)
        await page.goto("https://fixture.local/")
        await expect(page.locator("#performance-title")).to_have_text("Fixture rehearsal")
        await expect(page.locator("#save-status")).to_have_text("All changes saved")
        await expect(page.locator("#setup-dialog")).not_to_be_visible()
        await expect(page.locator("#assistant-dialog")).not_to_be_visible()
        await expect(page.locator("button.lyric-line")).to_have_count(0)
        await expect(page.locator("input.section-label")).to_have_count(0)
        await expect(page.locator("[data-section-id=verse] .section-voices")).to_have_text("Alex")
        await expect(page.locator("[data-section-id=verse] .line-voices")).to_have_count(0)
        await expect(page.locator("[data-section-id=chorus] .line-voices")).to_have_count(8)
        assert await page.locator("[data-section-id=verse]").first.evaluate("node => getComputedStyle(node).backgroundImage.includes('linear-gradient')")
        checks.append("Performance uses non-editable full-width lyrics, uniform header-only voice badges, mixed per-line voice details and color fills")
        original = copy.deepcopy(fixture.songs["song1"])
        await page.locator("#font-size").fill("48")
        await page.locator("#font-size").dispatch_event("change")
        await expect(page.locator("#font-size")).to_be_enabled()
        assert fixture.settings["font_size"] == 48
        assert await page.locator(".line-text").first.evaluate("node => getComputedStyle(node).fontSize") == "48px"
        assert fixture.songs["song1"] == original
        await page.locator("#scroll-speed").fill("120")
        await page.locator("#scroll-speed").dispatch_event("change")
        await expect(page.locator("#scroll-speed")).to_be_enabled()
        await page.locator("#scroll-toggle").click()
        await page.wait_for_function("window.scrollY > 35")
        await page.locator("#scroll-toggle").tap()
        await expect(page.locator("#scroll-toggle")).to_have_attribute("aria-pressed", "false")
        await page.locator("#scroll-toggle").tap()
        await expect(page.locator("#scroll-toggle")).to_have_attribute("aria-pressed", "true")
        await page.mouse.wheel(0, 5)
        await expect(page.locator("#scroll-toggle")).to_have_attribute("aria-pressed", "false")
        await page.locator("#scroll-toggle").click()
        await page.dispatch_event("body", "touchstart")
        await expect(page.locator("#scroll-toggle")).to_have_attribute("aria-pressed", "false")
        await page.locator("#scroll-toggle").click()
        await page.evaluate("Object.defineProperty(document, 'hidden', {configurable:true,value:true}); document.dispatchEvent(new Event('visibilitychange'))")
        await expect(page.locator("#scroll-toggle")).to_have_attribute("aria-pressed", "false")
        await page.evaluate("Object.defineProperty(document, 'hidden', {configurable:true,value:false}); document.dispatchEvent(new Event('visibilitychange'))")
        await page.locator("#scroll-top").click()
        assert await page.evaluate("window.scrollY") == 0
        await page.locator("#scroll-toggle").click()
        await page.locator("#mode-assignment").click()
        await expect(page.locator("#scroll-toggle")).to_have_attribute("aria-pressed", "false")
        await expect(page.locator("#mode-assignment")).to_be_enabled()
        assert fixture.songs["song1"] == original
        checks.append("Font/speed settings persist via contract without lyric edits; time-based scroll moves, pauses for wheel/touch/hidden/mode switch, Top resets")
        await page.locator("button.lyric-line").nth(0).tap()
        await page.locator("button.lyric-line").nth(1).tap()
        await expect(page.locator("#selected-count")).to_have_text("2 lines selected")
        await expect(page.locator("#assignment-tray")).to_be_visible()
        await page.locator('[name=assigned-vocalist][value=b]').check()
        await page.locator("#apply-assignment").click()
        await expect(page.locator("#apply-assignment")).to_be_enabled()
        await expect(page.locator("#selected-count")).to_have_text("2 lines selected")
        assert fixture.songs["song1"]["sections"][0]["lines"][0]["vocalist_ids"] == ["a", "b"]
        await page.locator("#merge-lines").click()
        await expect(page.locator("#selected-count")).to_have_text("1 line selected")
        assert fixture.songs["song1"]["sections"][0]["lines"][0]["id"] == "v0"
        assert ", " in fixture.songs["song1"]["sections"][0]["lines"][0]["text"]
        await page.locator("#edit-line").click()
        await page.locator("#edit-text").fill("Edited fixture phrase")
        await page.locator("#edit-line-form button.primary").click()
        await expect(page.locator("#edit-dialog")).not_to_be_visible()
        await expect(page.locator("[data-line-id=v0] .line-text")).to_have_text("Edited fixture phrase")
        await page.locator("#undo").click()
        await expect(page.locator("#undo")).to_be_enabled()
        await expect(page.locator("[data-line-id=v0] .line-text")).to_contain_text(", ")
        await page.locator("#clear-selection").click()
        await expect(page.locator("#assignment-tray")).to_be_visible()
        await page.locator("[data-line-id=c0]").click()
        await page.locator("[data-line-id=c1]").click()
        await expect(page.locator("#assignment-tray")).to_be_visible()
        count = len(fixture.calls)
        await page.locator("#merge-lines").click()
        await expect(page.locator("#notice")).to_contain_text("same voices and hidden setting")
        assert len(fixture.calls) == count
        await page.locator("#collapse-scope").select_option("chorus")
        await page.locator("#auto-collapse").click()
        await expect(page.locator("#auto-collapse")).to_be_enabled()
        assert fixture.calls[-1]["args"] == {"section_id": "chorus", "max_chars": 72}
        await page.locator("#collapse-scope").select_option("")
        await page.locator("#auto-collapse").click()
        await expect(page.locator("#auto-collapse")).to_be_enabled()
        assert fixture.calls[-1]["args"] == {"max_chars": 72}
        checks.append("Tap selection and assignment retain selection with tools docked open; same-voice merge keeps first ID; edit/undo works; mixed-voice merge rejected without API call; selected-section/global auto-collapse send exact args")
        await expect(page.locator("#assignment-tray")).to_be_visible()
        await page.locator("#open-setup").click()
        await page.locator("#save-song").focus()
        await page.keyboard.press("Escape")
        await expect(page.locator("#setup-dialog")).not_to_be_visible()
        await expect(page.locator("#selected-count")).to_have_text("2 lines selected")
        await page.locator("#open-setup").click()
        await page.locator("#library-filter").fill("Second")
        await page.locator("#singer-name").fill("unsaved draft")
        await page.locator("#save-song").click()
        await expect(page.locator("#save-song")).to_be_enabled()
        await expect(page.locator("#library-filter")).to_have_value("Second")
        await expect(page.locator("#singer-name")).to_have_value("unsaved draft")
        await expect(page.locator(".library-song")).to_have_count(1)
        await page.locator("#setlist-filter").select_option("set1")
        await page.locator("#setlist-rename").fill("Unsaved rename draft")
        await page.locator("#save-song").click()
        await expect(page.locator("#save-song")).to_be_enabled()
        await expect(page.locator("#setlist-rename")).to_have_value("Unsaved rename draft")
        await page.get_by_role("button", name="Move Second fixture up", exact=True).click()
        await expect(page.get_by_role("button", name="Move Second fixture down", exact=True)).to_be_enabled()
        assert fixture.setlists[0]["song_ids"] == ["song2", "song1"]
        await page.locator("#setlist-rename").fill("Saturday")
        await page.locator("#rename-setlist").click()
        await expect(page.locator("#set-position")).to_contain_text("Saturday")
        await page.keyboard.press("Escape")
        await expect(page.locator("#setup-dialog")).not_to_be_visible()
        await expect(page.locator("#open-setup")).to_be_focused()
        await page.locator("#mode-performance").click()
        await expect(page.locator("#mode-performance")).to_be_enabled()
        await page.locator("#previous-song").click()
        await expect(page.locator("#performance-title")).to_have_text("Second fixture")
        await page.locator("#next-song").click()
        await expect(page.locator("#performance-title")).to_have_text("Fixture rehearsal")
        await page.locator("#open-setup").click()
        await page.locator("#setlist-name").fill("Encore")
        await page.locator("#create-setlist button").click()
        await expect(page.locator("#setlist-filter")).to_have_value("set2")
        await page.locator("#setlist-add-song").select_option("song1")
        await expect(page.locator("#setlist-add-song")).to_be_enabled()
        assert fixture.setlists[-1]["song_ids"] == ["song1"]
        await page.get_by_role("button", name="Remove Fixture rehearsal from setlist", exact=True).click()
        await expect(page.locator("#setlist-add-song")).to_be_enabled()
        assert fixture.setlists[-1]["song_ids"] == []
        await page.locator("#delete-setlist").click()
        await expect(page.locator("#setlist-filter")).to_have_value("")
        checks.append("Library filter and unsaved drafts survive refresh; setlist creation/rename/add/remove/reorder/delete and performance previous/next use correct persisted contracts; Escape restores opener")
        await page.locator("[data-open-search]").tap()
        await page.locator("#lyrics-search").fill("fixture")
        await page.locator("#search-form button").click()
        await expect(page.locator(".search-result")).to_have_count(1)
        await expect(page.locator("#search-results img")).to_have_count(0)
        await page.get_by_role("button", name="Preview lyrics", exact=True).click()
        await expect(page.locator("#import-text")).to_have_value("Words from the fixture")
        assert fixture.current == "song1"
        await page.locator("#confirm-import").click()
        await expect(page.locator("#import-dialog")).not_to_be_visible()
        assert fixture.current == "song3" and fixture.songs["song1"]["title"] == "Fixture rehearsal"
        assert [call["action"] for call in fixture.calls[-2:]] == ["new_song", "import_lyrics"]
        await page.locator("#open-setup").tap()
        await page.locator("#duplicate-song").click()
        await expect(page.locator("#duplicate-song")).to_be_enabled()
        assert fixture.current == "song4"
        await page.locator("#delete-song").click()
        await expect(page.locator("#delete-song")).to_be_enabled()
        assert "song4" not in fixture.songs
        fixture.fail_next = True
        await page.locator("#save-song").click()
        await expect(page.locator("#notice")).to_contain_text("changed elsewhere")
        await expect(page.locator("#save-song")).to_be_enabled()
        await page.mouse.click(10, 300)
        await expect(page.locator("#setup-dialog")).not_to_be_visible()
        checks.append("In-app safe text search → preview leaves current song unchanged → import creates separate song; duplicate/delete and 409 recover without automatic retry; backdrop closes drawer")
        await page.locator("#open-assistant").click()
        for control in ("start-live", "end-live", "mute-live", "microphone", "speak-replies"):
            await expect(page.locator(f"#{control}")).to_be_visible()
        assert await page.evaluate("['getState','getSelection','acceptState','chatBubble','setLiveActive'].every(k => typeof window.VocalSplit[k] === 'function')")
        await page.evaluate("window.VocalSplit.setLiveActive(true)")
        await expect(page.locator("#send-chat")).to_be_disabled()
        await expect(page.locator("#open-assistant")).to_have_text("Live active / Chat")
        await page.evaluate("window.VocalSplit.setLiveActive(false)")
        await page.locator("#chat-message").fill("fixture request")
        await page.locator("#send-chat").click()
        await expect(page.locator("#chat-log")).to_contain_text("SIMULATED response")
        await page.keyboard.press("Escape")
        checks.append("Live IDs/bridge, explicit active-state locking and legacy typed chat preserved; no real microphone or provider calls")
        await page.reload()
        await expect(page.locator("#font-size")).to_have_value("48")
        await expect(page.locator("#scroll-speed")).to_have_value("120")
        await page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
        await page.locator("#scroll-toggle").click()
        # Click scrolls toolbar into view, which remains sticky; explicitly put the sheet at its end.
        await page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
        await page.dispatch_event("body", "wheel")
        await page.locator("#scroll-toggle").click()
        await expect(page.locator("#scroll-status")).to_have_text("End of song")
        for width, height, name in ((768, 1024, "portrait"), (1024, 768, "landscape"), (390, 844, "phone")):
            await page.set_viewport_size({"width": width, "height": height})
            await page.locator("#scroll-top").click()
            assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth"), name
            width_used = await page.locator("#lyric-sheet").evaluate("node => node.getBoundingClientRect().width")
            assert width_used >= width - 1
            await page.screenshot(path=str(evidence / f"ipad-{name}.png"))
            for selector in ("#scroll-toggle", "#scroll-top", "#mode-performance", "#mode-assignment", "#open-setup", "#open-assistant"):
                box = await page.locator(selector).bounding_box()
                assert box["height"] >= 44 and box["width"] >= 44, (name, selector, box)
            await page.locator("#open-setup").click()
            assert await page.locator("#setup-dialog").evaluate("node => node.scrollWidth <= node.clientWidth"), name
            await page.screenshot(path=str(evidence / f"ipad-{name}-setup.png"))
            await page.keyboard.press("Escape")
        await page.locator("#mode-assignment").click()
        await expect(page.locator("#mode-assignment")).to_be_enabled()
        await expect(page.locator("#assignment-tray")).to_be_visible()
        await page.screenshot(path=str(evidence / "ipad-assignment.png"))
        checks.append("Reload restores font/speed; autoscroll stops at end; 768×1024, 1024×768 and 390×844 show full-width sheet/no horizontal overflow and closed controls hidden")
        assert not errors, errors
        await browser.close()
    result = {"result": "pass", "coverage": "Chromium with touch; API CONTRACT FIXTURES, not backend integration or physical iPad", "checks": checks, "javascript_errors": errors}
    (evidence / "ipad-results.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    asyncio.run(run())
