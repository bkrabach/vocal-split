"""Touch-only browser checks against explicit in-memory API CONTRACT FIXTURES.

No production server/data, search service, microphone, or paid model calls.
Run with the installed project venv: python tests/touch_lines_smoke.py
"""
import asyncio
import copy
import json
from pathlib import Path

from playwright.async_api import async_playwright, expect

from ipad_smoke import Fixture as LibraryFixture

ROOT = Path(__file__).resolve().parents[1]


class Fixture(LibraryFixture):
    def __init__(self):
        super().__init__()
        self.songs["song1"]["sections"] = [
            {"id": "verse", "label": "Verse", "lines": [
                {"id": "v0", "text": "First sung phrase", "vocalist_ids": ["a"]},
                {"id": "v1", "text": "Second sung phrase", "vocalist_ids": ["a"]},
                {"id": "v2", "text": "Stage direction", "vocalist_ids": ["b"], "hidden": True},
                {"id": "v3", "text": "Unassigned hidden note", "vocalist_ids": [], "hidden": True},
            ]},
            {"id": "aside", "label": "Aside", "lines": [
                {"id": "h0", "text": "Private cue", "vocalist_ids": [], "hidden": True},
            ]},
        ]
        self.pending_search = None
        self.search_started = asyncio.Event()
        self.search_done = asyncio.Event()
        self.fail_import = False
        self.fail_preview = False
        self.pending_preview = None
        self.preview_started = asyncio.Event()
        self.preview_done = asyncio.Event()
        self.pending_import = None
        self.import_started = asyncio.Event()
        self.import_done = asyncio.Event()

    def apply(self, request):
        if request["action"] == "set_line_hidden":
            assert request["expected_revision"] == self.revision
            self.calls.append(copy.deepcopy(request))
            self.undo.append(copy.deepcopy(self.songs[self.current]))
            for section in self.songs[self.current]["sections"]:
                for line in section["lines"]:
                    if line["id"] in request["args"]["line_ids"]:
                        line["hidden"] = request["args"]["hidden"]
            self.revision += 1
            return self.doc()
        return super().apply(request)

    async def route(self, route):
        path = route.request.url.split("fixture.local", 1)[1]
        if path.startswith("/api/lyrics/search") and self.pending_search:
            gate = self.pending_search
            self.pending_search = None
            self.search_started.set()
            await gate.wait()
            await route.fulfill(json={"results": [{"title": "STALE result", "url": "https://www.azlyrics.com/lyrics/test/stale.html"}]})
            self.search_done.set()
        elif path == "/api/lyrics/import" and self.pending_preview:
            gate = self.pending_preview
            self.pending_preview = None
            self.preview_started.set()
            await gate.wait()
            await super().route(route)
            self.preview_done.set()
        elif path == "/api/actions" and self.pending_import and route.request.post_data_json["action"] == "import_lyrics":
            gate = self.pending_import
            self.pending_import = None
            self.import_started.set()
            await gate.wait()
            await super().route(route)
            self.import_done.set()
        elif path == "/api/lyrics/import" and self.fail_preview:
            self.fail_preview = False
            await route.fulfill(status=503, json={"error": "SIMULATED preview outage"})
        elif path == "/api/actions" and self.fail_import and route.request.post_data_json["action"] == "import_lyrics":
            self.fail_import = False
            await route.fulfill(status=503, json={"error": "SIMULATED import failure"})
        else:
            await super().route(route)


async def tap(page, selector):
    await page.locator(selector).tap()


async def enter(page, selector, text):
    # Text goes into the real, on-screen input/textarea (ordinary touch keyboard).
    await tap(page, selector)
    await page.locator(selector).fill(text)


async def check_layout(page):
    assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth"), "Horizontal overflow"
    for selector in (".line-tools button", "button.lyric-line", "#open-setup"):
        for node in await page.locator(selector).all():
            box = await node.bounding_box()
            if box:
                assert box["height"] >= 44 and box["width"] >= 44, (selector, box)
    assert await page.locator("button button").count() == 0
    assert not await page.get_by_text("Shift + click for a range", exact=True).count()


async def scenario(browser, width, height):
    fixture = Fixture()
    context = await browser.new_context(viewport={"width": width, "height": height}, has_touch=True, device_scale_factor=1)
    page = await context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("dialog", lambda dialog: dialog.accept())
    await page.route("**/*", fixture.route)
    await page.goto("https://fixture.local/")
    await expect(page.locator("#performance-title")).to_have_text("Fixture rehearsal")
    await expect(page.locator("#mode-assignment")).to_be_enabled()
    await expect(page.locator(".lyric-line")).to_have_count(2)
    await expect(page.locator("[data-section-id=aside]")).to_have_count(0)
    await expect(page.locator("[data-section-id=verse] .section-voices")).to_have_text("Alex")
    await expect(page.locator(".line-voices")).to_have_count(0)
    await tap(page, "#mode-assignment")
    await expect(page.locator("#mode-assignment")).to_be_enabled()
    await expect(page.locator(".lyric-line")).to_have_count(5)
    await expect(page.locator("[data-entry-id=v2] .line-voices")).to_have_text("Blair")
    await expect(page.locator("[data-entry-id=v2] .hidden-label")).to_have_text("Hidden")
    assert await page.locator("[data-line-id=v3]").evaluate("node => getComputedStyle(node).backgroundImage") == "none"
    await check_layout(page)
    evidence = ROOT / ".tools"
    evidence.mkdir(exist_ok=True)
    await page.screenshot(path=str(evidence / f"touch-assignment-{width}x{height}.png"), full_page=True)

    # No mouse, range modifiers, hardware keyboard, or app-internal selection calls.
    await tap(page, "[data-line-id=v0]")
    await tap(page, "[data-line-id=v1]")
    await expect(page.locator("#selected-count")).to_have_text("2 lines selected")
    await tap(page, "[data-line-id=v1]")
    await expect(page.locator("#selected-count")).to_have_text("1 line selected")
    await tap(page, "[data-line-edit=v0]")
    await expect(page.locator("#edit-text")).to_be_focused()
    await enter(page, "#edit-text", "Edited from touch keyboard")
    await tap(page, "#save-line")
    await expect(page.locator("#edit-dialog")).not_to_be_visible()
    await expect(page.locator("[data-line-id=v0] .line-text")).to_have_text("Edited from touch keyboard")
    await expect(page.locator("[data-line-id=v0]")).to_have_attribute("aria-pressed", "true")
    assert fixture.songs["song1"]["sections"][0]["lines"][0]["vocalist_ids"] == ["a"]
    await expect(page.locator("[data-line-edit=v0]")).to_be_focused()
    await tap(page, "[data-line-edit=v0]")
    await enter(page, "#edit-text", "Cancelled draft")
    before = len(fixture.calls)
    await page.get_by_role("button", name="Cancel", exact=True).tap()
    assert len(fixture.calls) == before
    await expect(page.locator("[data-line-id=v0] .line-text")).to_have_text("Edited from touch keyboard")

    await tap(page, "[data-line-visibility=v0]")
    await expect(page.locator("[data-entry-id=v0]")).to_have_class("lyric-entry is-hidden")
    await expect(page.locator("[data-line-visibility=v0]")).to_have_text("Show")
    await tap(page, "[data-line-edit=v0]")
    await enter(page, "#edit-text", "Edited while hidden")
    await tap(page, "#save-line")
    await expect(page.locator("#edit-dialog")).not_to_be_visible()
    assert fixture.songs["song1"]["sections"][0]["lines"][0]["hidden"] is True
    await page.emulate_media(media="print")
    await expect(page.locator("[data-entry-id=v0]")).not_to_be_visible()
    await expect(page.locator("section[data-section-id=aside]")).not_to_be_visible()
    await expect(page.locator(".line-tools").first).not_to_be_visible()
    await page.emulate_media(media="screen")
    await tap(page, "#mode-performance")
    await expect(page.locator("#mode-performance")).to_be_enabled()
    await expect(page.locator("[data-line-id=v0]")).to_have_count(0)
    await page.reload()
    await expect(page.locator("#mode-assignment")).to_be_enabled()
    await expect(page.locator("[data-line-id=v0]")).to_have_count(0)
    await tap(page, "#mode-assignment")
    await expect(page.locator("#mode-assignment")).to_be_enabled()
    await expect(page.locator("[data-line-id=v0] .line-text")).to_have_text("Edited while hidden")
    await tap(page, "[data-line-visibility=v0]")
    await expect(page.locator("[data-line-visibility=v0]")).to_have_text("Hide")

    # A server-side revision change is rejected by the existing action boundary.
    await tap(page, "[data-line-edit=v0]")
    await enter(page, "#edit-text", "Keep this conflicted draft")
    fixture.revision += 1
    fixture.fail_next = True
    await tap(page, "#save-line")
    await expect(page.locator("#edit-status")).to_contain_text("Save was not confirmed")
    await expect(page.locator("#edit-text")).to_have_value("Keep this conflicted draft")
    before = len(fixture.calls)
    await tap(page, "#save-line")
    await expect(page.locator("#edit-status")).to_contain_text("sheet changed")
    assert len(fixture.calls) == before, "No blind revision retry"
    await page.get_by_role("button", name="Cancel", exact=True).tap()

    # Duplicate songs can inherit line IDs; a changed song must never receive it.
    await tap(page, "[data-line-edit=v0]")
    await enter(page, "#edit-text", "Must not cross songs")
    fixture.current = "song2"
    fixture.songs["song2"]["sections"] = copy.deepcopy(fixture.songs["song1"]["sections"])
    fixture.revision += 1
    await page.evaluate("data => window.VocalSplit.acceptState(data)", fixture.doc())
    before = len(fixture.calls)
    await tap(page, "#save-line")
    await expect(page.locator("#edit-status")).to_contain_text("sheet changed")
    assert len(fixture.calls) == before
    await page.get_by_role("button", name="Cancel", exact=True).tap()

    # Section selection and bulk hide/show remain touch-only and keep selection.
    await page.locator(".section-select").first.tap()
    await expect(page.locator("#selected-count")).to_have_text("4 lines selected")
    await expect(page.locator("#assignment-tray")).to_be_visible()
    await tap(page, "#hide-selected")
    await expect(page.locator("#hide-selected")).to_be_enabled()
    await expect(page.locator("#selected-count")).to_have_text("4 lines selected")
    await tap(page, "#show-selected")
    await expect(page.locator("#show-selected")).to_be_enabled()
    assert not any(line.get("hidden") for line in fixture.songs["song2"]["sections"][0]["lines"])
    await expect(page.locator("#assignment-tray")).to_be_visible()

    await tap(page, "#open-setup")
    await tap(page, "[data-open-search]")
    await expect(page.locator("#lyrics-search")).to_be_focused()
    assert await page.locator("#setup-dialog #search-form").count() == 0
    await enter(page, "#lyrics-search", "Fixture song")
    await tap(page, "#search-submit")
    await expect(page.locator(".search-result")).to_have_count(1)
    await page.get_by_role("button", name="Close song search").tap()
    await expect(page.locator("[data-open-search]")).to_be_focused()
    await tap(page, "[data-open-search]")
    await expect(page.locator("#lyrics-search")).to_have_value("Fixture song")
    await expect(page.locator(".search-result")).to_have_count(1)

    # A search completed after closing cannot overwrite the retained UI.
    gate = asyncio.Event()
    fixture.pending_search = gate
    await tap(page, "#search-submit")
    await fixture.search_started.wait()
    await page.get_by_role("button", name="Close song search").tap()
    gate.set()
    await fixture.search_done.wait()
    await tap(page, "[data-open-search]")
    await expect(page.locator(".search-result")).to_have_count(0)
    await expect(page.locator("#search-status")).to_contain_text("paused")
    await tap(page, "#search-submit")
    await expect(page.locator(".search-result")).to_have_count(1)
    assert "STALE" not in await page.locator("#search-results").inner_text()

    await page.get_by_role("button", name="Preview lyrics").tap()
    await expect(page.locator("#import-text")).to_have_value("Words from the fixture")
    await enter(page, "#import-text", "My recoverable lyric draft")
    await tap(page, "#cancel-import")
    await expect(page.locator("#search-dialog")).to_be_visible()
    await expect(page.get_by_role("button", name="Preview lyrics")).to_be_focused()
    await tap(page, "#open-import")
    await expect(page.locator("#import-text")).to_have_value("My recoverable lyric draft")
    fixture.fail_preview = True
    await tap(page, "#preview-url")
    await expect(page.locator("#import-status")).to_contain_text("Preview unavailable")
    await expect(page.locator("#import-text")).to_have_value("My recoverable lyric draft")
    await expect(page.locator("#confirm-import")).to_be_disabled()
    await tap(page, "#use-import-draft")
    await expect(page.locator("#confirm-import")).to_be_enabled()
    # Editing the URL during an outstanding preview must not replace this draft.
    gate = asyncio.Event()
    fixture.pending_preview = gate
    await tap(page, "#preview-url")
    await fixture.preview_started.wait()
    await expect(page.locator("#confirm-import")).to_be_disabled()
    await enter(page, "#import-url", "https://www.azlyrics.com/lyrics/test/other.html")
    gate.set()
    await fixture.preview_done.wait()
    await expect(page.locator("#import-text")).to_have_value("My recoverable lyric draft")
    await expect(page.locator("#confirm-import")).to_be_disabled()
    await expect(page.locator("#import-status")).to_contain_text("URL changed")
    await tap(page, "#preview-url")
    await expect(page.locator("#import-text")).to_have_value("Words from the fixture")
    fixture.fail_import = True
    await tap(page, "#confirm-import")
    await expect(page.locator("#import-status")).to_contain_text("Import was not confirmed")
    await expect(page.locator("#import-dialog")).to_be_visible()
    await expect(page.locator("#search-dialog")).to_be_visible()
    await expect(page.locator("#import-text")).to_have_value("Words from the fixture")
    assert len([call for call in fixture.calls if call["action"] == "new_song"]) == 1
    await tap(page, "#confirm-import")
    await expect(page.locator("#import-dialog")).not_to_be_visible()
    await expect(page.locator("#search-dialog")).not_to_be_visible()
    await expect(page.locator("#setup-dialog")).not_to_be_visible()
    await expect(page.locator("#lyric-sheet")).to_be_focused()
    await expect(page.locator("#performance-title")).to_have_text("Imported fixture")
    assert len([call for call in fixture.calls if call["action"] == "new_song"]) == 1
    await check_layout(page)

    # Setup entry also opens the dedicated popup and all layers close on import.
    await tap(page, "#open-setup")
    await tap(page, "[data-open-search]")
    await page.get_by_role("button", name="Preview lyrics").tap()
    await expect(page.locator("#import-text")).to_have_value("Words from the fixture")
    await tap(page, "#confirm-import")
    await expect(page.locator("dialog[open]")).to_have_count(0)
    await expect(page.locator("#lyric-sheet")).to_be_focused()
    evidence = ROOT / ".tools"
    evidence.mkdir(exist_ok=True)
    await page.screenshot(path=str(evidence / f"touch-lines-{width}x{height}.png"), full_page=True)
    await tap(page, "[data-line-edit=imported1]")
    await page.screenshot(path=str(evidence / f"touch-edit-{width}x{height}.png"))
    await page.get_by_role("button", name="Cancel", exact=True).tap()

    # A delayed successful mutation must not clear a subsequently opened draft.
    await tap(page, "#open-setup")
    await tap(page, "[data-open-search]")
    await tap(page, "#open-import")
    await enter(page, "#import-title", "Submitted draft A")
    await enter(page, "#import-text", "Submitted lyrics A")
    await tap(page, "#import-new")
    gate = asyncio.Event()
    fixture.pending_import = gate
    await tap(page, "#confirm-import")
    await fixture.import_started.wait()
    await tap(page, "#cancel-import")
    await page.get_by_role("button", name="Preview lyrics").tap()
    await expect(page.locator("#import-text")).to_have_value("Words from the fixture")
    await enter(page, "#import-title", "Newer draft B")
    await enter(page, "#import-text", "Keep newer draft B")
    gate.set()
    await fixture.import_done.wait()
    await expect(page.locator("#notice")).to_contain_text("newer draft is kept")
    await expect(page.locator("#import-dialog")).to_be_visible()
    await expect(page.locator("#search-dialog")).to_be_visible()
    await expect(page.locator("#import-title")).to_have_value("Newer draft B")
    await expect(page.locator("#import-text")).to_have_value("Keep newer draft B")
    assert not errors, errors
    await context.close()
    return {"viewport": f"{width}x{height}", "checks": "touch selection, edit save/cancel/focus, hide/show, hidden edit, fixture reload, print/performance suppression, revision/song conflicts, bulk visibility, popup/search cancel/stale reply, draft recovery, preview/import failure+retry, URL-change race, delayed import cannot erase newer draft, successful import closes all layers", "page_errors": errors}


async def run():
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        results = []
        for width, height in ((768, 1024), (1024, 768)):
            results.append(await scenario(browser, width, height))
        await browser.close()
    print(json.dumps({"status": "PASS", "evidence_kind": "real Chromium touch UI with simulated in-memory API contract, not backend/physical iPad verification", "results": results}, indent=2))


if __name__ == "__main__":
    asyncio.run(run())
