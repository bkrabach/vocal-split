"""Real Chromium manual-UI checks on an isolated temporary arrangement.

Speech service is explicitly simulated; no microphone or provider is contacted.
"""
import asyncio
import json
import tempfile
import threading
from pathlib import Path

from playwright.async_api import async_playwright, expect
from vocal_split.server import AppServer


async def check(base, token, store):
    evidence = Path(".tools")
    evidence.mkdir(exist_ok=True)
    errors, checks = [], []
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page(viewport={"width": 1440, "height": 1000}, accept_downloads=True)
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("dialog", lambda dialog: dialog.accept())
        # Enter by clicking from another site, just as the user does from chat.
        # Direct page.goto of the access URL misses SameSite redirect failures.
        entry = "https://entry.example/"
        await page.route(entry, lambda route: route.fulfill(
            content_type="text/html",
            body=f'<a id="open-studio" href="{base}/?access={token}">Open Vocal Split</a>'))
        await page.goto(entry)
        await page.locator("#open-studio").click()
        await expect(page.locator("#song-title")).to_have_value("Meet in the Middle")
        assert page.url == base + "/", "The capability must be removed from the address"
        cookies = await page.context.cookies(base)
        access = next(c for c in cookies if c["name"] == "vocal_split_access")
        assert access["httpOnly"] and access["sameSite"] == "Lax"
        await expect(page.locator(".lyric-line")).to_have_count(16)
        checks.append("Fresh cross-site link click follows access redirect, removes URL key, sets HttpOnly cookie and loads authenticated studio")
        await page.locator("#singer-name").fill("Alex")
        await page.locator("#add-singer button").click()
        await expect(page.locator(".singer-name")).to_have_count(3)
        singer_id = store.read()["vocalists"][-1]["id"]
        await page.locator(".lyric-line").nth(0).click()
        await page.locator(".lyric-line").nth(2).click(modifiers=["Shift"])
        await expect(page.locator("#selected-count")).to_have_text("3 lines selected")
        await page.locator(f'[name="assigned-vocalist"][value="{singer_id}"]').check()
        await page.locator("#apply-assignment").click()
        await expect(page.locator("#save-status")).to_have_text("All changes saved")
        assert all(l["vocalist_ids"] == [singer_id] for l in store.read()["sections"][0]["lines"][:3])
        checks.append("Add singer, Shift-click range, assign and read back SQLite")
        await page.reload()
        await expect(page.locator(".lyric-line").first.locator(".line-voices")).to_contain_text("Alex")
        await page.locator(".section-select").first.click()
        await page.locator("#all-singers").click()
        await page.locator("#apply-assignment").click()
        await expect(page.locator("#save-status")).to_have_text("All changes saved")
        assert all(len(l["vocalist_ids"]) == 3 for l in store.read()["sections"][0]["lines"])
        await page.locator("#undo").click()
        await expect(page.locator("#save-status")).to_have_text("All changes saved")
        assert store.read()["sections"][0]["lines"][3]["vocalist_ids"] == []
        checks.append("Reload persistence, whole-section shared vocals and undo")
        await page.locator("#clear-selection").click()
        await page.locator(".lyric-line").first.focus()
        await page.keyboard.press("Shift+ArrowDown")
        await expect(page.locator("#selected-count")).to_have_text("2 lines selected")
        await page.locator("#clear-assignment").click()
        await expect(page.locator("#save-status")).to_have_text("All changes saved")
        checks.append("Keyboard range selection and clear assignments")
        async with page.expect_download() as info:
            await page.locator("#export-json").click()
        download = await info.value
        exported = json.loads(Path(await download.path()).read_text())
        assert exported["sections"] == store.read()["sections"]
        checks.append("JSON download contains exact saved assignments")
        await page.locator("#open-import").click()
        await page.locator("#import-title").fill("Browser test song")
        await page.locator("#import-artist").fill("Original test")
        await page.locator("#import-text").fill("[Verse 1]\n\nHello from our test\nAnother line\n\n[Chorus]\nTogether here")
        await page.locator("#confirm-import").click()
        await expect(page.locator("#song-title")).to_have_value("Browser test song")
        await expect(page.locator(".lyric-line")).to_have_count(3)
        assert len(store.read()["vocalists"]) == 3
        assert store.read()["sections"][0]["label"] == "Verse 1"
        await page.locator("#json-file").set_input_files({"name": "restored.json", "mimeType": "application/json", "buffer": json.dumps(exported).encode()})
        await expect(page.locator("#song-title")).to_have_value("Meet in the Middle")
        await expect(page.locator(".lyric-line")).to_have_count(16)
        checks.append("Paste import, blank-after-heading parsing, preservation of singers, JSON restore")
        await page.locator("#rehearsal").click()
        await expect(page.locator(".cast-panel")).to_be_hidden()
        await page.locator("#rehearsal").click()
        await page.screenshot(path=str(evidence / "desktop-verified.png"), full_page=True)
        for width in (390, 768, 1024, 1440):
            await page.set_viewport_size({"width": width, "height": 844})
            assert await page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), f"Overflow at {width}"
        await page.set_viewport_size({"width": 390, "height": 844})
        await page.screenshot(path=str(evidence / "mobile-verified.png"), full_page=True)
        checks.append("Rehearsal toggle and no horizontal overflow at 390/768/1024/1440px")
        await page.close()
        # A simulated speech API verifies UI dispatch, NOT live recognition/audio.
        speech = await browser.new_page(viewport={"width": 1440, "height": 1000})
        speech.on("pageerror", lambda e: errors.append(str(e)))
        await speech.add_init_script("""window.SpeechRecognition = class {
          start() { this.onstart(); setTimeout(() => { this.onresult({resultIndex:0,results:[Object.assign([{transcript:'Assign these lines to Alex'}],{isFinal:true})]}); this.onend(); },50); }
          stop() { this.onend(); } abort() { if(this.onerror)this.onerror({error:'aborted'}); }
        };""")
        calls = []
        await speech.route("**/api/status", lambda route: route.fulfill(json={"agent": {"available": True, "detail": "SIMULATED speech dispatch test"}, "voice": {"mode": "browser"}}))
        async def chat(route):
            calls.append(route.request.post_data_json)
            await route.fulfill(json={"reply": "Simulated reply. No agent called.", "state": store.read()})
        await speech.route("**/api/chat", chat)
        await speech.goto(base + "/?access=" + token)
        await expect(speech.locator(".lyric-line")).to_have_count(16)
        await speech.locator(".lyric-line").first.click()
        await speech.locator("#microphone").click()
        await expect(speech.locator("#chat-log")).to_contain_text("Simulated reply. No agent called.")
        assert len(calls) == 1 and calls[0]["message"] == "Assign these lines to Alex"
        assert calls[0]["selected_line_ids"] == [store.read()["sections"][0]["lines"][0]["id"]]
        checks.append("SIMULATED finalized speech sends exactly one scoped chat request; no physical audio tested")
        await browser.close()
    assert not errors, errors
    print(json.dumps({"browser": "Chromium headless", "result": "pass", "checks": checks, "javascript_errors": errors, "physical_microphone": "not tested"}, indent=2))


def main():
    with tempfile.TemporaryDirectory() as data:
        server = AppServer(("127.0.0.1", 0), data, "/missing/runtime", "/missing/home")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            asyncio.run(check("http://127.0.0.1:" + str(server.server_address[1]), server.access, server.store))
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == "__main__":
    main()
