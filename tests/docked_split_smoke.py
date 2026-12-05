"""Real Chromium touch checks using explicit in-memory API CONTRACT FIXTURES.

No backend, production data, server, provider, microphone, or network is used.
Run with the already-installed project venv: python tests/docked_split_smoke.py
Backend HTTP/persistence verification is owned by the integration suite.
"""
import asyncio
import copy
import json
import re
from pathlib import Path

from playwright.async_api import async_playwright, expect

from ipad_smoke import Fixture as LibraryFixture

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / ".tools"
EMOJI = "Sing 😀 together, answer softly"
ASCII = "First phrase, second phrase."
CLUSTERS = "Flags 🇺🇸 👍🏽 é family 👩‍👩‍👧‍👦 क्ष 가 end"


class Fixture(LibraryFixture):
    def __init__(self):
        super().__init__()
        self.songs["song1"]["vocalists"].append({"id": "c", "name": "Casey", "color": "#dda889"})
        self.songs["song1"]["sections"] = [
            {"id": "verse", "label": "Verse", "lines": [
                {"id": "emoji", "text": EMOJI, "vocalist_ids": ["a", "b", "c"], "hidden": True},
                {"id": "ascii", "text": ASCII, "vocalist_ids": ["a", "b", "c"]},
                {"id": "clusters", "text": CLUSTERS, "vocalist_ids": ["c", "b", "a"]},
            ]},
            {"id": "long", "label": "Rehearsal", "lines": [
                {"id": f"long{i}", "text": f"Long rehearsal line {i} with readable lyrics", "vocalist_ids": ["a"]}
                for i in range(12)
            ]},
            {"id": "short", "label": "Short", "lines": [{"id": "one", "text": "😀", "vocalist_ids": []}]},
        ]
        self.pending_split = None
        self.split_started = asyncio.Event()
        self.split_done = asyncio.Event()
        self.serial = 0

    def apply(self, request):
        name, args = request["action"], request["args"]
        if name not in ("split_line", "add_vocalist"):
            return super().apply(request)
        assert request["expected_revision"] == self.revision
        self.calls.append(copy.deepcopy(request))
        doc = self.songs[self.current]
        self.undo.append(copy.deepcopy(doc))
        if name == "add_vocalist":
            assert set(args) == {"name"}, "UI must let backend choose an unused color"
            doc["vocalists"].append({"id": "newvoice", "name": args["name"], "color": "#c2a4d0"})
        else:
            for section in doc["sections"]:
                for index, line in enumerate(section["lines"]):
                    if line["id"] != args["id"]:
                        continue
                    at = args["at"]  # Python slicing counts Unicode codepoints.
                    left, right = line["text"][:at].strip(), line["text"][at:].strip()
                    assert left and right
                    self.serial += 1
                    section["lines"].insert(index + 1, {**copy.deepcopy(line), "id": f"split{self.serial}", "text": right})
                    line["text"] = left
                    break
        self.revision += 1
        return self.doc()

    async def route(self, route):
        path = route.request.url.split("fixture.local", 1)[1]
        if path == "/api/actions" and self.pending_split and route.request.post_data_json["action"] == "split_line":
            gate = self.pending_split
            self.pending_split = None
            self.split_started.set()
            await gate.wait()
            await super().route(route)
            self.split_done.set()
        else:
            await super().route(route)

    def line(self, id):
        return next(line for section in self.songs[self.current]["sections"] for line in section["lines"] if line["id"] == id)


async def tap(page, selector):
    await page.locator(selector).tap()


async def layout(page, width):
    assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth"), "Horizontal overflow"
    sheet = await page.locator("#lyric-sheet").bounding_box()
    panel = await page.locator("#assignment-tray").bounding_box()
    assert sheet and panel
    if width > 600:
        assert sheet["x"] + sheet["width"] <= panel["x"], (sheet, panel)
        assert await page.locator("#assignment-tray").evaluate("n => getComputedStyle(n).position") == "sticky"
    else:
        assert panel["y"] + panel["height"] <= sheet["y"], (sheet, panel)
    for selector in (".line-tools button", "button.lyric-line", "#assignment-tray button", "#split-words button"):
        for node in await page.locator(selector).all():
            box = await node.bounding_box()
            if box:
                assert box["height"] >= 44 and box["width"] >= 44, (selector, box)
    assert await page.locator("#assignment-tray > summary, #close-assignment, button button").count() == 0


async def choose(page, id, at):
    await tap(page, f'[data-line-split="{id}"]')
    await expect(page.locator("#split-dialog")).to_be_visible()
    await expect(page.locator("#split-source")).to_have_attribute("readonly", "")
    await tap(page, f'#split-words [data-split-at="{at}"]')


async def cancel(page):
    await tap(page, '#split-dialog .dialog-actions [data-close="split-dialog"]')


async def scenario(browser, width, height, fallback=False):
    fixture = Fixture()
    context = await browser.new_context(viewport={"width": width, "height": height}, has_touch=True, device_scale_factor=1)
    if fallback:
        await context.add_init_script("Intl.Segmenter = undefined")
    page = await context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    await page.route("**/*", fixture.route)
    await page.goto("https://fixture.local/")
    await expect(page.locator("#mode-assignment")).to_be_enabled()
    await expect(page.locator("#assignment-tray")).not_to_be_visible()
    assert await page.locator("#lyric-sheet").evaluate("n => n.getBoundingClientRect().width === innerWidth")
    await tap(page, "#mode-assignment")
    await expect(page.locator("#mode-assignment")).to_be_enabled()
    await expect(page.locator("#assignment-tray")).to_be_visible()
    await layout(page, width)
    gradient = await page.locator('section[data-section-id="verse"]').evaluate("n => getComputedStyle(n).backgroundImage")
    assert "repeating-linear-gradient(135deg" in gradient, gradient
    assert "32px" in gradient and "64px" in gradient and "96px" in gradient
    assert gradient.count("rgb(") == 4  # all three colors and a smooth return to first
    solo = await page.locator('section[data-section-id="long"]').evaluate("n => getComputedStyle(n).backgroundImage")
    assert "linear-gradient" in solo and "repeating" not in solo
    await tap(page, '[data-line-id="emoji"]')
    await expect(page.locator("#split-line")).to_be_enabled()
    assert gradient == await page.locator('section[data-section-id="verse"]').evaluate("n => getComputedStyle(n).backgroundImage")
    await page.screenshot(path=str(EVIDENCE / f"docked-assignment-{width}x{height}.png"))
    if width > 600:
        # Sidebar and sheet have separate scrolling; controls never cover lyrics.
        await page.locator("#assignment-tray").evaluate("n => n.scrollTop = n.scrollHeight")
        assert await page.evaluate("scrollY") == 0
        await tap(page, '[data-line-id="long11"]')
        await layout(page, width)
        assert await page.locator("#assignment-tray").evaluate("n => n.getBoundingClientRect().top >= 0")
        await tap(page, '[data-line-id="long11"]')
    await tap(page, "#split-line")
    await expect(page.locator("#split-source")).to_have_value(EMOJI)
    before = len(fixture.calls)
    await tap(page, '#split-words [data-split-at="16"]')
    await expect(page.locator("#split-before")).to_have_text("Sing 😀 together,")
    await expect(page.locator("#split-after")).to_have_text("answer softly")
    await page.screenshot(path=str(EVIDENCE / f"split-preview-{width}x{height}.png"))
    await cancel(page)
    assert len(fixture.calls) == before
    await expect(page.locator("#split-line")).to_be_focused()
    await expect(page.locator('[data-line-id="emoji"]')).to_have_attribute("aria-pressed", "true")
    await tap(page, '[data-line-split="emoji"]')
    # Tap actual backdrop pixels derived from live dialog bounds, not a guessed
    # content coordinate. Native modal handling dispatches this to the dialog.
    box = await page.locator("#split-dialog").bounding_box()
    await page.touchscreen.tap(box["x"] / 2, box["y"] + 2)
    await expect(page.locator("#split-dialog")).not_to_be_visible()
    await expect(page.locator('[data-line-split="emoji"]')).to_be_focused()

    original = copy.deepcopy(fixture.songs[fixture.current])
    await choose(page, "emoji", 16)
    await tap(page, "#confirm-split")
    await expect(page.locator("#split-dialog")).not_to_be_visible()
    call = fixture.calls[-1]
    assert call["action"] == "split_line" and call["args"] == {"id": "emoji", "at": 16}
    assert fixture.line("emoji")["text"] == "Sing 😀 together,"
    assert fixture.line("split1")["text"] == "answer softly"
    assert fixture.line("emoji")["hidden"] and fixture.line("split1")["hidden"]
    assert fixture.line("split1")["vocalist_ids"] == ["a", "b", "c"]
    await expect(page.locator('[data-line-id="emoji"]')).to_have_attribute("aria-pressed", "true")
    await expect(page.locator('[data-line-split="emoji"]')).to_be_focused()
    await tap(page, "#undo")
    await expect(page.locator('[data-line-id="emoji"] .line-text')).to_have_text(EMOJI)
    assert fixture.songs[fixture.current] == original

    # Native DOM caret indices are UTF-16; the request must still be codepoint16.
    await tap(page, "#split-line")
    await tap(page, '#split-words [data-split-at="4"]')
    await page.locator("#split-source").evaluate("n => { n.setSelectionRange(17,17); n.dispatchEvent(new Event('select')); }")
    await expect(page.locator("#split-before")).to_have_text("Sing 😀 together,")
    await tap(page, "#confirm-split")
    await expect(page.locator("#split-dialog")).not_to_be_visible()
    assert fixture.calls[-1]["args"]["at"] == 16
    await expect(page.locator("#split-line")).to_be_focused()
    await tap(page, "#undo")
    await expect(page.locator('[data-line-id="emoji"] .line-text')).to_have_text(EMOJI)

    # ASCII split, punctuation retention, separate assignments and undo.
    await choose(page, "ascii", 13)
    await expect(page.locator("#split-before")).to_have_text("First phrase,")
    await expect(page.locator("#split-after")).to_have_text("second phrase.")
    await tap(page, "#confirm-split")
    await expect(page.locator("#split-dialog")).not_to_be_visible()
    assert fixture.calls[-1]["args"] == {"id": "ascii", "at": 13}
    await tap(page, "#undo")
    await expect(page.locator('[data-line-id="ascii"] .line-text')).to_have_text(ASCII)

    # Enumerate slider positions: no split inside flag/modifier/combining/ZWJ.
    await tap(page, '[data-line-split="clusters"]')
    max_index = int(await page.locator("#split-position").get_attribute("max"))
    observed = []
    for index in range(max_index + 1):
        await page.locator("#split-position").fill(str(index))
        observed.append(int((await page.locator("#split-position-value").text_content()).split(" / ")[0]))
    unsafe = set()
    for cluster in ("🇺🇸", "👍🏽", "é", "👩‍👩‍👧‍👦", "क्ष", "가"):
        start = CLUSTERS.index(cluster)
        unsafe.update(range(start + 1, start + len(cluster)))
    assert not set(observed) & unsafe, (observed, unsafe)
    assert len(observed) == len(set(observed))
    await cancel(page)
    await tap(page, '[data-line-split="one"]')
    await expect(page.locator("#confirm-split")).to_be_disabled()
    await expect(page.locator("#split-status")).to_contain_text("no safe split point")
    await cancel(page)

    # 409 reload retains dialog, source, preview and selection; no blind replay.
    await choose(page, "emoji", 16)
    fixture.revision += 1
    fixture.fail_next = True
    await tap(page, "#confirm-split")
    # A polling tick may observe the conflict before submission; both guarded
    # paths preserve the draft and refuse replay.
    await expect(page.locator("#split-status")).to_contain_text(re.compile("not confirmed|sheet changed"))
    fixture.fail_next = False
    await expect(page.locator("#split-source")).to_have_value(EMOJI)
    await expect(page.locator("#split-before")).to_have_text("Sing 😀 together,")
    before = len(fixture.calls)
    await tap(page, "#confirm-split")
    await expect(page.locator("#split-status")).to_contain_text("sheet changed")
    assert len(fixture.calls) == before
    await expect(page.locator('[data-line-id="emoji"]')).to_have_attribute("aria-pressed", "true")
    await cancel(page)

    # Same IDs in a different song still cannot receive the old split.
    await choose(page, "emoji", 16)
    fixture.songs["song2"] = copy.deepcopy(fixture.songs["song1"])
    fixture.current = "song2"
    fixture.revision += 1
    await page.evaluate("data => VocalSplit.acceptState(data)", fixture.doc())
    before = len(fixture.calls)
    await tap(page, "#confirm-split")
    await expect(page.locator("#split-status")).to_contain_text("sheet changed")
    assert len(fixture.calls) == before
    await cancel(page)

    # Closing/reopening while a mutation is pending cannot close a newer dialog.
    await choose(page, "emoji", 16)
    gate = asyncio.Event()
    fixture.pending_split = gate
    await tap(page, "#confirm-split")
    await fixture.split_started.wait()
    await cancel(page)
    gate.set()
    await fixture.split_done.wait()
    await expect(page.locator('[data-line-id="emoji"] .line-text')).to_have_text("Sing 😀 together,")
    await tap(page, "#undo")
    await expect(page.locator('[data-line-id="emoji"] .line-text')).to_have_text(EMOJI)

    # Preserve text Edit and search/import popup, and omit new vocalist color.
    await tap(page, '[data-line-edit="ascii"]')
    await expect(page.locator("#edit-text")).to_have_value(ASCII)
    await tap(page, '#edit-dialog .dialog-actions [data-close="edit-dialog"]')
    await tap(page, "#open-setup")
    await tap(page, "#library-tab-settings")
    await page.locator("#singer-name").fill("Drew")
    await tap(page, '#add-singer button')
    await expect(page.locator("#singer-name")).to_have_value("")
    assert fixture.calls[-1]["args"] == {"name": "Drew"}
    await tap(page, '[data-close="setup-dialog"]')
    await tap(page, "#open-setup")
    await tap(page, "#library-tab-songs")
    await tap(page, "[data-open-search]")
    await page.locator("#lyrics-search").fill("Fixture song")
    await tap(page, "#search-submit")
    await page.get_by_role("button", name="Preview lyrics").tap()
    await expect(page.locator("#import-text")).to_have_value("Words from the fixture")
    await tap(page, "#confirm-import")
    await expect(page.locator("dialog[open]")).to_have_count(0)
    await expect(page.locator("#lyric-sheet")).to_be_focused()
    await expect(page.locator("#assignment-tray")).to_be_visible()
    await layout(page, width)

    await tap(page, "#mode-performance")
    await expect(page.locator("#assignment-tray")).not_to_be_visible()
    await expect(page.locator(".line-tools")).to_have_count(0)
    assert await page.locator("#lyric-sheet").evaluate("n => n.getBoundingClientRect().width === innerWidth")
    await page.emulate_media(media="print")
    await expect(page.locator("#assignment-tray")).not_to_be_visible()
    assert not errors, errors
    await context.close()
    return {"viewport": f"{width}x{height}", "unicode_path": "fallback" if fallback else "Intl.Segmenter", "checks": "non-overlap + scrolling, 44px targets, multi/solo fill + selection, touch split/cancel + focus, hidden + voices + undo, UTF16 caret conversion, ASCII punctuation, grapheme boundaries, empty halves blocked, 409 + song stale safety, pending cancel, edit and search/import retained, backend color omission, performance/print", "page_errors": errors}


async def run():
    EVIDENCE.mkdir(exist_ok=True)
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        try:
            results = []
            for width, height, fallback in ((768, 1024, False), (1024, 768, False), (390, 844, True)):
                results.append(await scenario(browser, width, height, fallback))
        finally:
            await browser.close()
    report = {"status": "PASS", "evidence_kind": "real Chromium touch with in-memory API contract fixtures; not backend persistence or physical iPad verification", "provider_calls": 0, "results": results}
    (EVIDENCE / "docked-split-results.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    asyncio.run(run())
