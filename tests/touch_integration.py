"""Touch-only line editing/visibility against real HTTP and SQLite.
Search/preview upstream responses are fixtures; import persistence is real.
"""
import asyncio
import json
import tempfile
import threading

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
        await page.locator("#mode-assignment").tap()
        await expect(page.locator("#mode-assignment")).to_be_enabled()
        assert "shift" not in (await page.locator("body").inner_text()).lower()
        doc = server.store.read()
        line = doc["sections"][0]["lines"][0]
        lid = line["id"]
        await page.locator(f'[data-line-edit="{lid}"]').tap()
        await expect(page.locator("#edit-dialog")).to_be_visible()
        await expect(page.locator("#edit-text")).to_be_focused()
        await page.locator("#edit-text").fill("Edited lyric using the iPad touch keyboard")
        await page.locator("#edit-line-form button.primary").tap()
        await expect(page.locator("#edit-dialog")).not_to_be_visible()
        await expect(page.locator(f'button.lyric-line[data-line-id="{lid}"] .line-text')).to_have_text("Edited lyric using the iPad touch keyboard")
        saved = server.store.read()["sections"][0]["lines"][0]
        assert saved["id"] == lid and saved["vocalist_ids"] == line["vocalist_ids"]
        await page.locator(f'[data-line-visibility="{lid}"]').tap()
        await expect(page.locator(f'.lyric-entry[data-entry-id="{lid}"]')).to_contain_text("Hidden")
        assert server.store.read()["sections"][0]["lines"][0]["hidden"]
        await page.reload()
        await expect(page.locator(f'.lyric-entry[data-entry-id="{lid}"]')).to_contain_text("Hidden")
        await page.locator("#mode-performance").tap()
        await expect(page.locator("#mode-performance")).to_be_enabled()
        await expect(page.locator(f'[data-line-id="{lid}"]')).to_have_count(0)
        await page.emulate_media(media="print")
        assert "Edited lyric using the iPad touch keyboard" not in await page.locator("body").inner_text()
        await page.emulate_media(media="screen")
        await page.locator("#mode-assignment").tap()
        await expect(page.locator("#mode-assignment")).to_be_enabled()
        await page.locator(f'[data-line-visibility="{lid}"]').tap()
        await expect(page.locator(f'.lyric-entry[data-entry-id="{lid}"]')).not_to_contain_text("Hidden")
        assert not server.store.read()["sections"][0]["lines"][0]["hidden"]
        checks.append("Tap Edit focuses native textarea; save text preserves IDs/voices; Hide persists across reload; hidden text omitted from Performance/print; Show restores without deletion")
        # Select multiple lines entirely by tap, without Shift or a keyboard.
        rows = page.locator("button.lyric-line")
        await rows.nth(0).tap();await rows.nth(1).tap()
        await expect(page.locator("#selected-count")).to_have_text("2 lines selected")
        await rows.nth(1).tap()
        await expect(page.locator("#selected-count")).to_have_text("1 line selected")
        checks.append("Multiple-line tap selection and tap-again deselection work without keyboard modifiers")
        # Editing conflicts retain a recoverable draft instead of overwriting.
        await page.locator(f'[data-line-edit="{lid}"]').tap()
        await page.locator("#edit-text").fill("Do not overwrite the other client's change")
        current = server.store.read()
        server.store.act("update_line", {"id": lid, "text": "Concurrent saved edit"}, current["revision"])
        await page.locator("#edit-line-form button.primary").tap()
        await expect(page.locator("#edit-dialog")).to_be_visible()
        await expect(page.locator("#edit-text")).to_have_value("Do not overwrite the other client's change")
        assert server.store.read()["sections"][0]["lines"][0]["text"] == "Concurrent saved edit"
        await page.locator('#edit-dialog button[data-close="edit-dialog"]').first.tap()
        checks.append("Stale edit is rejected and textarea draft retained; concurrent text is not overwritten")
        await page.route("**/api/lyrics/search?*", lambda route: route.fulfill(json={"query": "fixture", "results": [{"title": "Original touch test", "url": "https://www.azlyrics.com/lyrics/test/song.html"}], "notice": "Explicit upstream fixture"}))
        await page.route("**/api/lyrics/import", lambda route: route.fulfill(json={"title": "Imported touch test", "artist": "Original test", "text": "[Verse]\nOur first phrase\nOur second phrase", "source_url": "https://www.azlyrics.com/lyrics/test/song.html"}))
        await page.locator("#open-setup").tap()
        await page.locator("[data-open-search]").tap()
        await expect(page.locator("#search-dialog")).to_be_visible()
        await page.locator("#lyrics-search").fill("fixture")
        await page.locator("#search-submit").tap()
        await page.get_by_role("button", name="Preview lyrics", exact=True).tap()
        await expect(page.locator("#import-title")).to_have_value("Imported touch test")
        await page.locator("#confirm-import").tap()
        await expect(page.locator("#import-dialog")).not_to_be_visible()
        await expect(page.locator("#search-dialog")).not_to_be_visible()
        await expect(page.locator("#setup-dialog")).not_to_be_visible()
        assert server.store.read()["title"] == "Imported touch test"
        assert len(server.store.library()["songs"]) == 2
        checks.append("Dedicated search popup -> preview -> real saved import automatically closes search/import/setup; previous song retained")
        for width, height, name in [(768, 1024, "portrait"), (1024, 768, "landscape")]:
            await page.set_viewport_size({"width": width, "height": height})
            assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            for element in await page.locator("[data-line-edit],[data-line-visibility],#open-setup").all():
                if await element.is_visible():
                    box = await element.bounding_box()
                    assert box["width"] >= 44 and box["height"] >= 44, box
            await page.screenshot(path=f".tools/touch-integrated-{name}.png")
        checks.append("iPad portrait and landscape no horizontal overflow; visible direct line tools are at least44px")
        assert not errors, errors
        await browser.close()
    print(json.dumps({"result": "pass", "browser": "Chromium real touch events", "backend": "real HTTP/SQLite/undo/library", "upstream_fixtures": ["search and preview"], "checks": checks, "javascript_errors": errors}, indent=2))


def main():
    with tempfile.TemporaryDirectory() as data:
        server = AppServer(("127.0.0.1", 0), data, "/missing/runtime", "/missing/home")
        thread = threading.Thread(target=server.serve_forever, daemon=True);thread.start()
        try: asyncio.run(check(server))
        finally: server.shutdown();server.server_close();thread.join()


if __name__ == "__main__": main()
