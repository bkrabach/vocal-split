"""Real Chromium assignment-color/Live bridge checks; no provider or audio calls.

Run from the checkout with PYTHONPATH=. and the existing Playwright Python.
The server and SQLite arrangement are temporary and always closed by this test.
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
    checks, errors = [], []
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page(viewport={"width": 1440, "height": 1000})
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("dialog", lambda dialog: dialog.accept())
        await page.route("**/api/status", lambda route: route.fulfill(
            json={"agent": {"available": False, "detail": "Offline test; manual editing available."}}))
        await page.add_init_script("""window.contextEvents = 0; window.earlyContext = false;
          window.addEventListener('vocal-split-context', () => {
            window.contextEvents++; if (!window.VocalSplit?.getState()) window.earlyContext = true;
          });""")
        await page.goto(base + "/?access=" + token)
        await expect(page.locator(".lyric-line")).to_have_count(16)
        rows = page.locator(".lyric-line")
        sections = page.locator(".lyric-section")
        first = rows.first

        async def fill(locator):
            return await locator.evaluate("e => getComputedStyle(e).backgroundImage")

        async def saved():
            await expect(page.locator("#save-status")).to_have_text("All changes saved")
            await expect(page.locator("#apply-assignment")).to_be_enabled()

        assert await fill(first) == "none"
        await page.locator(".section-select").first.click()
        await page.locator('[name="assigned-vocalist"][value="voice-1"]').check()
        await page.locator("#apply-assignment").click()
        await saved()
        await expect(page.locator("#selected-count")).to_have_text("4 lines selected")
        solo = await fill(first)
        assert "linear-gradient" in solo and await fill(sections.first) == solo
        assert await fill(rows.nth(4)) == "none"
        assert await first.evaluate("e => getComputedStyle(e).boxShadow") != "none"
        assert await page.locator("#send-chat").is_disabled()
        await page.locator("#clear-selection").click()
        assert await fill(first) == solo
        await first.hover()
        assert await fill(first) == solo
        checks.append("Offline manual assignment fills full row/section; apply keeps selection; selection and hover preserve assignment colors")

        await first.click()
        await page.locator("#clear-assignment").click()
        await saved()
        assert await fill(first) == "none" and await fill(sections.first) == "none"
        assert await fill(rows.nth(1)) == solo
        await page.locator("#undo").click()
        await saved()
        assert await fill(sections.first) == solo
        swatch = page.locator('input[aria-label="Color for You"]')
        await swatch.fill("#000000")
        await swatch.dispatch_event("change")
        await saved()
        dark_tint = await fill(first)
        assert dark_tint != solo and "rgb(180, 179, 175)" in dark_tint
        assert await fill(sections.first) == dark_tint
        # Worst-case custom black is mixed into paper, not rendered under dark text.
        contrast = await first.evaluate(r"""e => {
          const rgb = getComputedStyle(e).backgroundImage.match(/rgb\((\d+), (\d+), (\d+)\)/).slice(1).map(Number);
          const ink = getComputedStyle(e).color.match(/\d+/g).map(Number);
          const lum = c => c.map(v=>v/255).map(v=>v<=.04045?v/12.92:((v+.055)/1.055)**2.4)
            .reduce((s,v,i)=>s+v*[.2126,.7152,.0722][i],0);
          return (lum(rgb)+.05)/(lum(ink)+.05);
        }""")
        assert contrast >= 4.5, contrast
        await page.get_by_role("button", name="Remove You", exact=True).click()
        await saved()
        assert await fill(first) == "none" and await fill(sections.first) == "none"
        await page.locator("#undo").click()
        await saved()
        checks.append("Partial sections remain paper; clear, undo, color change and singer removal recompute; black custom color retains AA lyric contrast")

        await page.locator("#clear-selection").click()
        await page.locator(".section-select").first.click()
        await page.locator("#all-singers").click()
        await page.locator("#apply-assignment").click()
        await saved()
        shared = await fill(first)
        assert shared.count("rgb(") == 4 and shared == await fill(sections.first)
        exported = store.read()
        # JSON restore with reversed singer order still means the same vocalist set.
        exported["sections"][0]["lines"][1]["vocalist_ids"].reverse()
        await page.locator("#json-file").set_input_files({
            "name": "colors.json", "mimeType": "application/json",
            "buffer": json.dumps(exported).encode(),
        })
        await saved()
        assert await fill(sections.first) == shared and await fill(rows.nth(1)) == shared
        await page.locator("#clear-selection").click()
        await first.click()
        await page.locator("#no-singers").click()
        await page.locator('[name="assigned-vocalist"][value="voice-2"]').check()
        await page.locator("#apply-assignment").click()
        await saved()
        assert await fill(first) != shared and await fill(rows.nth(1)) == shared
        assert await fill(sections.first) == "none"
        checks.append("Shared voices show every color; JSON restore is order-insensitive; mixed sections retain distinct row fills without a whole-section tint")

        # Simulate an external agent's committed state, then let real UI polling load it.
        await page.locator("#clear-selection").click()
        external = store.read()
        ids = [line["id"] for line in external["sections"][1]["lines"]]
        store.act("assign_lines", {"line_ids": ids, "vocalist_ids": ["voice-2"]}, external["revision"])
        await expect(sections.nth(1)).to_have_class("lyric-section is-assigned", timeout=10000)
        await page.locator("#undo").click()
        await expect(sections.nth(1)).to_have_class("lyric-section")
        checks.append("External/agent SQLite revision polling and undo refresh assignment fills")

        await page.locator("#rehearsal").click()
        assert await fill(rows.nth(1)) == shared
        await page.screenshot(path=str(evidence / "colors-rehearsal.png"), full_page=True)
        await page.locator("#rehearsal").click()
        await page.screenshot(path=str(evidence / "colors-desktop.png"), full_page=True)
        for width in (390, 640, 768, 1024, 1440):
            await page.set_viewport_size({"width": width, "height": 1000})
            assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
        await page.set_viewport_size({"width": 390, "height": 1000})
        await page.screenshot(path=str(evidence / "colors-mobile.png"), full_page=True)
        await page.emulate_media(media="print")
        assert await fill(rows.nth(1)) == shared
        assert await rows.nth(1).evaluate("e => getComputedStyle(e).printColorAdjust") == "exact"
        assert await rows.nth(1).locator(".voice-tag").count() == 2
        await page.pdf(path=str(evidence / "colors-print.pdf"), print_background=True)
        assert await page.evaluate("contextEvents > 0 && !earlyContext")
        checks.append("Rehearsal retains fills; no overflow at 390/640/768/1024/1440px; print retains gentle fills and singer names")
        await page.close()

        live = await browser.new_page()
        live.on("pageerror", lambda e: errors.append(str(e)))
        await live.route("**/api/status", lambda route: route.fulfill(
            json={"agent": {"available": True, "detail": "Simulated ready; no agent requests."}}))
        calls = []
        async def no_chat(route):
            calls.append(route.request.post_data_json)
            await route.fulfill(status=500, json={"error": "No requests expected"})
        await live.route("**/api/chat", no_chat)
        await live.add_init_script("""window.abortCalls = 0; window.cancelCalls = 0;
          window.SpeechRecognition = class {
            start() { this.onstart(); } stop() { this.onend(); }
            abort() { window.abortCalls++; this.onerror?.({error:'aborted'}); this.onend?.(); }
          };
          speechSynthesis.cancel = () => window.cancelCalls++;
        """)
        await live.goto(base + "/?access=" + token)
        await expect(live.locator("#send-chat")).to_be_enabled()
        await live.locator("#speak-replies").check()
        await live.locator("#chat-message").fill("Preserved draft")
        await live.locator("#microphone").click()
        await live.evaluate("VocalSplit.setLiveActive(true)")
        for selector in ("#microphone", "#speak-replies", "#chat-message", "#send-chat"):
            await expect(live.locator(selector)).to_be_disabled()
        await expect(live.locator("#speak-replies")).to_be_checked()
        await live.locator(".lyric-line").first.click()
        assert len(await live.evaluate("VocalSplit.getSelection()")) == 1
        await expect(live.locator("#microphone")).to_be_disabled()
        await expect(live.locator("#clear-assignment")).to_be_enabled()
        await live.evaluate("document.getElementById('chat-form').requestSubmit()")
        assert not calls
        await expect(live.locator("#chat-message")).to_have_value("Preserved draft")
        assert await live.evaluate("abortCalls > 0 && cancelCalls > 0")
        await live.evaluate("VocalSplit.setLiveActive(false)")
        await expect(live.locator("#send-chat")).to_be_enabled()
        await expect(live.locator("#speak-replies")).to_be_checked()
        await expect(live.locator("#microphone")).to_be_enabled()
        checks.append("Live bridge getters/context events work; active Live disables legacy voice/chat, aborts speech and cancels TTS, preserves preference/draft/selection/manual edits, restores controls; speech API simulated only")
        await browser.close()
    assert not errors, errors
    report = {"result": "pass", "browser": "Real Chromium headless", "checks": checks,
              "javascript_errors": errors, "provider_calls": 0, "live_audio": "not tested; parent integration owns WebRTC",
              "server": "isolated ephemeral loopback with temporary SQLite; closed in finally"}
    (evidence / "colors-results.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


def main():
    with tempfile.TemporaryDirectory(prefix="vocal-split-colors-") as data:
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
