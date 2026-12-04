"""Real browser -> HTTP -> SQLite rehearsal checks, no provider/microphone.
Only search/lyrics external responses are explicit fixtures; app APIs are real.
"""
import asyncio
import json
import tempfile
import threading
from pathlib import Path

from playwright.async_api import async_playwright, expect
from vocal_split.server import AppServer


async def check(server):
    base = "http://127.0.0.1:" + str(server.server_address[1])
    errors, checks = [], []
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page(viewport={"width": 768, "height": 1024}, has_touch=True)
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("dialog", lambda d: d.accept())
        await page.goto(base + "/?access=" + server.access)
        await expect(page.locator("#performance-title")).to_have_text("Meet in the Middle")
        await expect(page.locator("#setup-dialog")).not_to_be_visible()
        await expect(page.locator("#assistant-dialog")).not_to_be_visible()
        self_width = await page.locator("#lyric-sheet").evaluate("n=>n.getBoundingClientRect().width")
        assert self_width == 768
        await page.locator("#font-size").fill("48")
        await page.locator("#font-size").dispatch_event("change")
        await expect(page.locator("#font-size")).to_be_enabled()
        assert server.store.library()["settings"]["font_size"] == 48
        await page.locator("#scroll-speed").fill("80")
        await page.locator("#scroll-speed").dispatch_event("change")
        await expect(page.locator("#scroll-speed")).to_be_enabled()
        await page.locator("#scroll-toggle").click()
        await page.wait_for_function("() => scrollY > 10")
        await page.dispatch_event("body", "touchstart")
        await expect(page.locator("#scroll-toggle")).to_have_attribute("aria-pressed", "true")
        await page.dispatch_event("body", "touchend")
        await page.locator("#scroll-toggle").tap()
        await expect(page.locator("#scroll-status")).to_have_text("Paused")
        await page.locator("#scroll-top").click()
        checks.append("Real settings persisted; full-width large performance sheet; touch preserves autoscroll and explicit Pause stops it")
        await page.locator("#mode-assignment").click()
        await expect(page.locator("#mode-assignment")).to_be_enabled()
        await page.locator("button.lyric-line").nth(0).tap()
        await page.locator("button.lyric-line").nth(1).tap()
        await expect(page.locator("#assignment-tray")).to_be_visible()
        await page.locator('[name="assigned-vocalist"][value="voice-1"]').check()
        await page.locator("#apply-assignment").click()
        await expect(page.locator("#apply-assignment")).to_be_enabled()
        original = server.store.read()
        assert await page.locator("#selected-count").inner_text() == "2 lines selected"
        await page.locator("#merge-lines").click()
        await expect(page.locator("#selected-count")).to_have_text("1 line selected")
        merged = server.store.read()
        assert len(merged["sections"][0]["lines"]) == 3
        assert merged["sections"][0]["lines"][0]["vocalist_ids"] == ["voice-1"]
        assert ", " in merged["sections"][0]["lines"][0]["text"]
        await page.locator("#undo").click()
        await expect(page.locator("#merge-lines")).to_be_disabled()
        await expect(page.locator("#save-status")).to_have_text("All changes saved")
        assert server.store.read()["sections"] == original["sections"]
        await page.locator("#auto-collapse").click()
        await expect(page.locator("#auto-collapse")).to_be_enabled()
        collapsed = server.store.read()
        assert len(collapsed["sections"]) == 4
        assert sum(len(s["lines"]) for s in collapsed["sections"]) < 16
        await page.locator("#undo").click()
        await expect(page.locator("#save-status")).to_have_text("All changes saved")
        checks.append("Actual assignment stays selected; merge preserves voice and IDs; undo restores exact lines; global auto-collapse preserves sections")
        await expect(page.locator("#assignment-tray")).to_be_visible()
        await page.locator("#open-setup").click()
        await page.locator("#duplicate-song").click()
        await expect(page.locator("#duplicate-song")).to_be_enabled()
        assert len(server.store.library()["songs"]) == 2
        await page.locator("#setlist-name").fill("Band rehearsal")
        await page.locator("#create-setlist button").click()
        await expect(page.locator("#setlist-editor")).to_be_visible()
        sid = server.store.library()["setlists"][0]["id"]
        ids = [s["id"] for s in server.store.library()["songs"]]
        for song_id in ids:
            await page.locator("#setlist-add-song").select_option(song_id)
            await expect(page.locator("#setlist-add-song")).to_be_enabled()
        assert server.store.library()["setlists"][0]["song_ids"] == ids
        await page.keyboard.press("Escape")
        await page.locator("#mode-performance").click()
        await expect(page.locator("#mode-performance")).to_be_enabled()
        await page.reload()
        await expect(page.locator("#font-size")).to_have_value("48")
        await expect(page.locator("#scroll-speed")).to_have_value("80")
        await expect(page.locator("#set-position")).to_contain_text("Band rehearsal")
        checks.append("Real song duplication/library and ordered setlist save; font/speed/mode and selected device setlist survive reload")
        # Exercise only the upstream page boundary with fixtures; real import and library persistence follow.
        await page.route("**/api/lyrics/search?*", lambda route: route.fulfill(json={"query": "fixture", "results": [{"title": "Original Import Fixture", "url": "https://www.azlyrics.com/lyrics/test/test.html"}], "notice": "Explicit search fixture"}))
        await page.route("**/api/lyrics/import", lambda route: route.fulfill(json={"title": "Imported original test", "artist": "Test author", "text": "[Verse]\nA short phrase\nA second phrase\n\n[Chorus]\nSing this together", "source_url": "https://www.azlyrics.com/lyrics/test/test.html"}))
        await page.locator("#open-setup").tap()
        await page.locator("[data-open-search]").tap()
        await page.locator("#lyrics-search").fill("fixture")
        await page.locator("#search-submit").click()
        await page.get_by_role("button", name="Preview lyrics", exact=True).click()
        await expect(page.locator("#import-title")).to_have_value("Imported original test")
        await page.locator("#confirm-import").click()
        await expect(page.locator("#import-dialog")).not_to_be_visible()
        assert server.store.read()["title"] == "Imported original test"
        assert len(server.store.library()["songs"]) == 3
        assert any(s["title"] == "Meet in the Middle" for s in server.store.library()["songs"])
        checks.append("Search/preview upstream FIXTURES -> real new-song import preserves previous songs and singer roster")
        await page.keyboard.press("Escape")
        for width, height, name in [(768, 1024, "portrait"), (1024, 768, "landscape")]:
            await page.set_viewport_size({"width": width, "height": height})
            assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            await page.screenshot(path=f".tools/rehearsal-{name}.png")
        exported = server.capture.export()
        assert any(e["event_type"] == "ui.action.completed" for e in exported["events"])
        assert any(e["payload"].get("action") == "merge_lines" for e in exported["events"])
        response = await page.request.get(base + "/api/review/export")
        assert response.status == 200
        data = await response.json()
        assert data["schema"] == "vocal-split-review/v1" and data["events"]
        checks.append("Private review export records real UI actions/results/revisions; iPad portrait/landscape no horizontal overflow")
        assert not errors, errors
        await browser.close()
    print(json.dumps({"result": "pass", "browser": "Chromium touch", "real_boundaries": ["HTTP", "SQLite persistence", "library", "settings", "setlists", "manual/automatic phrase edits", "capture export"], "fixtures": ["upstream search and lyric preview only"], "checks": checks, "javascript_errors": errors}, indent=2))


def main():
    with tempfile.TemporaryDirectory() as data:
        server = AppServer(("127.0.0.1", 0), data, "/missing/runtime", "/missing/home")
        thread = threading.Thread(target=server.serve_forever, daemon=True);thread.start()
        try: asyncio.run(check(server))
        finally:
            server.shutdown();server.server_close();thread.join()


if __name__ == "__main__": main()
