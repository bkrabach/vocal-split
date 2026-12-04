"""Delayed successful saves must not erase text typed while awaiting a reply.
Real local HTTP and SQLite; only delivery of an already completed response waits.
"""
import asyncio
import json
import tempfile
import threading
from playwright.async_api import async_playwright, expect
from vocal_split.server import AppServer


async def check(server):
    base = "http://127.0.0.1:" + str(server.server_address[1])
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page(viewport={"width": 768, "height": 1024}, has_touch=True)
        page.on("dialog", lambda d: d.accept())
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        await page.goto(base + "/?access=" + server.access)
        await expect(page.locator("#performance-title")).to_have_text("Meet in the Middle")
        await page.locator("#mode-assignment").tap()
        await expect(page.locator("#mode-assignment")).to_be_enabled()
        lid = server.store.read()["sections"][0]["lines"][0]["id"]
        state = {"action": "update_line", "started": asyncio.Event(), "release": asyncio.Event()}
        async def delay_response(route):
            payload = route.request.post_data_json
            if payload.get("action") != state["action"]:
                await route.continue_(); return
            state["action"] = None
            response = await route.fetch()
            state["started"].set()
            await state["release"].wait()
            await route.fulfill(response=response)
        await page.route("**/api/actions", delay_response)
        await page.locator(f'[data-line-edit="{lid}"]').tap()
        await page.locator("#edit-text").fill("Submitted line A")
        await page.locator("#save-line").tap()
        await asyncio.wait_for(state["started"].wait(), 5)
        await page.locator("#edit-text").fill("Newer unsaved line B")
        state["release"].set()
        await expect(page.locator("#save-line")).to_be_enabled()
        await expect(page.locator("#edit-dialog")).to_be_visible()
        await expect(page.locator("#edit-text")).to_have_value("Newer unsaved line B")
        assert server.store.read()["sections"][0]["lines"][0]["text"] == "Submitted line A"
        await page.locator('#edit-dialog button[data-close="edit-dialog"]').first.tap()
        await page.locator("#open-setup").tap()
        await page.locator("[data-open-search]").tap()
        await page.locator("#open-import").tap()
        await page.locator("#import-title").fill("Submitted import A")
        await page.locator("#import-text").fill("[Verse]\nSubmitted phrase A")
        await page.locator("#import-new").uncheck()
        state.update(action="import_lyrics", started=asyncio.Event(), release=asyncio.Event())
        await page.locator("#confirm-import").tap()
        await asyncio.wait_for(state["started"].wait(), 5)
        await page.locator("#import-text").fill("[Verse]\nNewer unsaved import B")
        state["release"].set()
        await expect(page.locator("#confirm-import")).to_be_enabled()
        await expect(page.locator("#import-dialog")).to_be_visible()
        await expect(page.locator("#import-text")).to_have_value("[Verse]\nNewer unsaved import B")
        assert server.store.read()["sections"][0]["lines"][0]["text"] == "Submitted phrase A"
        assert not errors, errors
        await browser.close()
    print(json.dumps({"result": "pass", "checks": ["Delayed successful line save preserves newer same-dialog typing", "Delayed successful import preserves newer same-dialog draft"], "boundaries": "real local HTTP and SQLite; response delivery delayed only", "javascript_errors": errors}, indent=2))


def main():
    with tempfile.TemporaryDirectory() as data:
        server = AppServer(("127.0.0.1", 0), data, "/missing/runtime", "/missing/home")
        thread = threading.Thread(target=server.serve_forever, daemon=True);thread.start()
        try: asyncio.run(check(server))
        finally: server.shutdown();server.server_close();thread.join()


if __name__ == "__main__": main()
