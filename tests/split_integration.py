"""Docked touch splitting, gradient bands and colors against real HTTP/SQLite."""
import asyncio
import json
import re
import tempfile
import threading

from playwright.async_api import async_playwright, expect
from vocal_split.server import AppServer


async def check(server):
    base = f"http://127.0.0.1:{server.server_address[1]}"
    checks, errors = [], []
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page(viewport={"width": 768, "height": 1024}, has_touch=True)
        page.on("pageerror", lambda error: errors.append(str(error)))
        await page.goto(base + "/?access=" + server.access)
        await expect(page.locator("#performance-title")).to_have_text("Original split rehearsal")
        await page.locator("#mode-assignment").tap()
        await expect(page.locator("#mode-assignment")).to_be_enabled()
        await expect(page.locator("#assignment-tray")).to_be_visible()
        assert await page.locator("#assignment-tray summary,#close-assignment").count() == 0
        original = server.store.read()
        section_id = original["sections"][0]["id"]
        source = original["sections"][0]["lines"][0]
        lid = source["id"]
        at = len("Sing 😀 together,")
        await page.locator(f'[data-line-split="{lid}"]').tap()
        await expect(page.locator("#split-dialog")).to_be_visible()
        await page.locator(f'#split-words [data-split-at="{at}"]').tap()
        await expect(page.locator("#split-before")).to_have_text("Sing 😀 together,")
        await expect(page.locator("#split-after")).to_have_text("answer softly")
        await page.locator("#confirm-split").tap()
        await expect(page.locator("#split-dialog")).not_to_be_visible()
        after = server.store.read()
        left, right = after["sections"][0]["lines"][:2]
        assert [left["text"], right["text"]] == ["Sing 😀 together,", "answer softly"]
        assert left["id"] == lid and right["id"] != lid
        assert left["vocalist_ids"] == right["vocalist_ids"] == ["voice-1", "voice-2"]
        if await page.locator("#clear-selection").is_enabled():
            await page.locator("#clear-selection").tap()
        await page.locator(f'button.lyric-line[data-line-id="{right["id"]}"]').tap()
        await page.locator("#no-singers").tap()
        await page.locator('[name=assigned-vocalist][value="voice-2"]').tap()
        await page.locator("#apply-assignment").tap()
        await expect(page.locator("#apply-assignment")).to_be_enabled()
        current = server.store.read()
        assert current["sections"][0]["lines"][0]["vocalist_ids"] == ["voice-1", "voice-2"]
        assert current["sections"][0]["lines"][1]["vocalist_ids"] == ["voice-2"]
        await page.locator("#undo").tap()
        await expect(page.locator("#undo")).to_be_enabled()
        await page.locator("#undo").tap()
        await expect(page.locator("#undo")).to_be_enabled()
        assert server.store.read()["sections"] == original["sections"]
        checks.append("Touch split after non-BMP emoji sends codepoint offset; both halves retain original voices; independently assign second half; undo twice restores exact original")
        await page.locator(f'[data-line-split="{lid}"]').tap()
        await page.locator(f'#split-words [data-split-at="{at}"]').tap()
        current = server.store.read()
        server.store.act("update_line", {"id": lid, "text": "Concurrent newer phrase"}, current["revision"])
        await page.locator("#confirm-split").tap()
        await expect(page.locator("#split-dialog")).to_be_visible()
        await expect(page.locator("#split-status")).to_contain_text(re.compile("changed|not confirmed"))
        assert server.store.read()["sections"][0]["lines"][0]["text"] == "Concurrent newer phrase"
        await page.locator('#split-dialog [data-close="split-dialog"]').first.tap()
        checks.append("Split captures song/revision at open and preserves dialog on conflict without overwriting concurrent text")
        # Reset only the isolated test arrangement and show new API state.
        current = server.store.act("restore_document", {"document": original}, server.store.read()["revision"])
        await page.evaluate("state=>window.VocalSplit.acceptState(state)", current)
        section = page.locator(f'.lyric-section[data-section-id="{section_id}"]')
        fill = await section.evaluate("node=>getComputedStyle(node).backgroundImage")
        assert "repeating-linear-gradient" in fill and "135deg" in fill
        assert "32px" in fill and "64px" in fill, fill
        assert await section.evaluate("node=>getComputedStyle(node).getPropertyValue('--assignment-fill')")
        await page.emulate_media(media="print")
        assert "repeating-linear-gradient" in await section.evaluate("node=>getComputedStyle(node).backgroundImage")
        assert not await page.locator("#assignment-tray").is_visible()
        await page.emulate_media(media="screen")
        checks.append("Uniform shared sections use repeating diagonal smooth gradient with pixel-sized cycles; print keeps assignment background and omits tools")
        await page.locator("#open-setup").tap()
        before_colors = {v["color"] for v in current["vocalists"]}
        await page.locator("#singer-name").fill("New unused voice")
        await page.locator("#add-singer button").tap()
        await expect(page.locator("#singer-name")).to_have_value("")
        added = server.store.read()["vocalists"][-1]
        assert added["color"] not in before_colors
        await page.locator('#setup-dialog [data-close="setup-dialog"]').tap()
        checks.append("Manual Add singer omits color; shared backend persists an unused roster color")
        for width, height, name in [(768, 1024, "portrait"), (1024, 768, "landscape"), (390, 844, "phone")]:
            await page.set_viewport_size({"width": width, "height": height})
            await page.evaluate("scrollTo(0,0)")
            await expect(page.locator("#assignment-tray")).to_be_visible()
            assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            if width > 600:
                boxes = await page.locator("#lyric-sheet,#assignment-tray").evaluate_all("nodes=>nodes.map(node=>{const r=node.getBoundingClientRect();return{x:r.x,right:r.right,width:r.width};})")
                assert boxes[0]["right"] <= boxes[1]["x"] + 1, boxes
                assert boxes[0]["width"] >= 400, boxes
                await page.screenshot(path=f".tools/docked-integrated-{name}.png")
            for element in await page.locator("[data-line-split]").all():
                box = await element.bounding_box()
                assert box["width"] >= 44 and box["height"] >= 44
        checks.append("Docked tools never overlap sheet in both iPad orientations, leave>=400px lyrics; phone stacks without overflow; split targets>=44px")
        await page.set_viewport_size({"width": 768, "height": 1024})
        await page.locator("#mode-performance").tap()
        await expect(page.locator("#mode-performance")).to_be_enabled()
        await expect(page.locator("#assignment-tray")).not_to_be_visible()
        assert await page.locator("#lyric-sheet").evaluate("node=>node.getBoundingClientRect().width") >= 767
        assert not errors, errors
        await browser.close()
    print(json.dumps({"result": "pass", "coverage": "Chromium touch realHTTP/SQLite/undo/library; no provider calls or production writes", "checks": checks, "javascript_errors": errors}, indent=2))


def main():
    with tempfile.TemporaryDirectory() as data:
        server = AppServer(("127.0.0.1", 0), data, "/missing/runtime", "/missing/home")
        doc = server.store.act("import_lyrics", {"title": "Original split rehearsal", "text": "[Verse]\nSing 😀 together, answer softly\nHold this note for a moment\n\n[Chorus]\nReturn to the first phrase"}, 0)
        server.store.act("assign_lines", {"line_ids": [l["id"] for l in doc["sections"][0]["lines"]], "vocalist_ids": ["voice-1", "voice-2"]}, doc["revision"])
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            asyncio.run(check(server))
        finally:
            server.shutdown(); server.server_close(); thread.join()


if __name__ == "__main__":
    main()
