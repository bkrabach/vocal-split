"""Four rehearsal regressions through installed Chromium -> HTTP -> temporary SQLite.

Run: .venv/bin/python tests/rehearsal_polish_smoke.py
No production files, provider, microphone, package installation, or API mocks.
Lyrics/roster are original synthetic input. Color/range values use DOM input/change
events (not native OS pickers). Wheel and CDP touch gestures perform real scrolling.
Only tab visibility uses a labelled document.hidden/event fixture: headless
Chromium does not reliably hide background tabs.
"""
import asyncio
import json
import tempfile
import threading
import traceback
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from playwright.async_api import TimeoutError as PlaywrightTimeoutError, async_playwright, expect

from vocal_split.domain import Store
from vocal_split.server import AppServer


VOICE = "polish-voice-a"
OTHER = "polish-voice-b"
TITLE = "Original rehearsal polish"


def original_document():
    """100 original lines, including voice, visibility and section boundaries."""
    lines = [
        {"id": f"polish-line-{i:03}", "text": f"Original lantern phrase {i:03}",
         "vocalist_ids": [OTHER if i == 2 else VOICE],
         **({"hidden": True} if i == 3 else {})}
        for i in range(100)
    ]
    return {
        "title": TITLE, "artist": "Synthetic smoke author", "source_url": None,
        "vocalists": [
            {"id": VOICE, "name": "Synthetic amber", "color": "#995533"},
            {"id": OTHER, "name": "Synthetic teal", "color": "#337777"},
        ],
        "sections": [
            {"id": "polish-section-a", "label": "Original first passage", "lines": lines[:50]},
            {"id": "polish-section-b", "label": "Original second passage", "lines": lines[50:]},
        ],
    }


@contextmanager
def temporary_server():
    with tempfile.TemporaryDirectory(prefix="vocal-polish-") as directory:
        # Neither path exists; status cannot initialize a real agent.
        root = Path(directory)
        server = AppServer(("127.0.0.1", 0), root / "data",
                           root / "missing-runtime", root / "missing-agent-home")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=10)
            assert not thread.is_alive(), "Temporary HTTP server did not stop"


async def read_state(page):
    response = await page.request.get("/api/state")
    assert response.status == 200, await response.text()
    return await response.json()


async def http_action(page, name, args=None, status=200):
    current = await read_state(page)
    response = await page.request.post("/api/actions", data={
        "action": name, "args": args or {}, "expected_revision": current["revision"],
    })
    assert response.status == status, (name, response.status, await response.text())
    return await response.json()


async def ready(page):
    await expect(page.locator("#save-status")).to_have_text("All changes saved")
    await expect(page.locator("#mode-performance")).to_be_enabled()


async def ui_action(page, name, perform):
    def matches(response):
        return (urlsplit(response.url).path == "/api/actions"
                and response.request.method == "POST"
                and response.request.post_data_json.get("action") == name)

    async with page.expect_response(matches) as pending:
        await perform()
    response = await pending.value
    assert response.status == 200, (name, response.status, await response.text())
    document = await response.json()
    await page.wait_for_function(
        "r => window.VocalSplit.state.revision >= r", arg=document["revision"])
    await ready(page)
    return document, response.request.post_data_json


async def set_input(page, selector, value):
    # Exercise the existing input's listener, not a replacement API handler.
    await page.locator(selector).evaluate(
        """(node, value) => {
          node.value = value;
          node.dispatchEvent(new Event('input', {bubbles:true}));
          node.dispatchEvent(new Event('change', {bubbles:true}));
        }""", str(value))


async def speed(page, value):
    if await page.locator("#mode-performance").get_attribute("aria-pressed") != "true":
        await mode(page, "performance")
    narrow = page.viewport_size["width"] < 768
    if narrow:
        if not await page.locator("#speed-control").is_visible():
            await page.locator("#stage-more > summary").tap()
        await page.locator("#speed-control").tap()
        await expect(page.locator("#speed-dialog")).to_be_visible()
    else:
        await expect(page.locator("#speed-inline-host #scroll-speed")).to_be_visible()
    if value > 60:
        await page.locator("#speed-full-range").check()
    document, request = await ui_action(
        page, "update_settings", lambda: set_input(page, "#scroll-speed", value))
    assert request["args"] == {"scroll_speed": value}, request
    assert document["scroll_speed"] == value, document["scroll_speed"]
    if narrow:
        await page.locator('[data-close="speed-dialog"]').tap()


async def current_song_options(page):
    await page.locator("#library-tab-songs").tap()
    summary = page.get_by_text("Current song options", exact=True)
    if not await summary.evaluate("n => n.parentElement.open"):
        await summary.tap()


async def mode(page, value):
    await ui_action(page, "update_settings", lambda: page.locator(f"#mode-{value}").tap())
    await expect(page.locator(f"#mode-{value}")).to_have_attribute("aria-pressed", "true")


async def open_song(page, song_id):
    await http_action(page, "open_song", {"id": song_id})
    await page.reload()
    await ready(page)


def singer(document):
    return next(voice for voice in document["vocalists"] if voice["id"] == VOICE)


def persisted_style(server):
    with server.store.connect() as db:
        return db.execute(
            "SELECT color,alignment FROM vocalist_styles WHERE id=?", (VOICE,)).fetchone()


async def global_styles(page, server):
    first = await read_state(page)
    await speed(page, 21)
    await page.locator("#open-setup").tap()
    await current_song_options(page)
    duplicate, _ = await ui_action(
        page, "duplicate_song", lambda: page.locator("#duplicate-song").tap())
    assert duplicate["sections"] == first["sections"]
    assert duplicate["scroll_speed"] == 21, "Duplicate must inherit its source speed"
    await page.get_by_role("button", name="Close library", exact=True).tap()
    await speed(page, 61)
    await page.locator("#open-setup").tap()
    await page.locator("#library-tab-settings").tap()
    changed, request = await ui_action(
        page, "update_vocalist",
        lambda: set_input(page, 'input[aria-label="Color for Synthetic amber"]', "#123456"))
    assert request["args"] == {"id": VOICE, "color": "#123456"}, request
    assert singer(changed)["color"] == "#123456"
    changed, request = await ui_action(
        page, "update_vocalist",
        lambda: page.get_by_label("Lyric alignment for Synthetic amber", exact=True).select_option("center"))
    assert request["args"] == {"id": VOICE, "alignment": "center"}, request
    assert singer(changed)["alignment"] == "center"
    assert persisted_style(server) == ("#123456", "center")
    await page.locator("#library-tab-songs").tap()
    new, _ = await ui_action(page, "new_song", lambda: page.locator("#new-song").tap())
    assert new["sections"] == [] and new["scroll_speed"] == 24
    assert [v["id"] for v in new["vocalists"]] == [VOICE, OTHER]
    assert (singer(new)["color"], singer(new)["alignment"]) == ("#123456", "center")
    await expect(page.locator("#setup-dialog")).not_to_be_visible()
    new_song_assignment = await page.locator("#mode-assignment").get_attribute("aria-pressed")
    # Preserve the rest of the global-style regression even if the product
    # still follows the old New-song -> Import path. Assert the requested mode
    # transition after all persistence checks, not by bypassing the real action.
    new_song_import = await page.locator("#import-dialog").is_visible()
    if new_song_import:
        await page.locator("#close-import").tap()
    await speed(page, 37)
    await page.locator("#open-setup").tap()
    await current_song_options(page)
    styled_copy, _ = await ui_action(
        page, "duplicate_song", lambda: page.locator("#duplicate-song").tap())
    assert styled_copy["scroll_speed"] == 37
    assert (singer(styled_copy)["color"], singer(styled_copy)["alignment"]) == ("#123456", "center")
    await page.get_by_role("button", name="Close library", exact=True).tap()
    await speed(page, 49)

    songs = [(first["song_id"], 21, first["sections"]),
             (duplicate["song_id"], 61, first["sections"]),
             (new["song_id"], 37, []), (styled_copy["song_id"], 49, [])]
    for song_id, expected_speed, sections in songs:
        await open_song(page, song_id)
        current = await read_state(page)
        assert singer(current)["color"] == "#123456"
        assert singer(current)["alignment"] == "center"
        assert current["sections"] == sections, "Global style changed lyric assignments/IDs"
        await expect(page.locator("#scroll-speed")).to_have_value(str(expected_speed))
        if sections:
            await expect(page.locator('[data-line-id="polish-line-000"] .line-text')).to_have_css(
                "text-align", "center")
            assert await page.locator('[data-line-id="polish-line-000"] .voice-dot').evaluate(
                "n => n.style.getPropertyValue('--voice-color')") == "#123456"

    # Same real action used by tools: no UI-only/localStorage implementation can pass.
    changed = await http_action(page, "update_vocalist", {
        "id": VOICE, "color": "#654321", "alignment": "right",
    })
    assert singer(changed)["alignment"] == "right"
    assert persisted_style(server) == ("#654321", "right")
    for song_id, expected_speed, sections in songs:
        await open_song(page, song_id)
        current = await read_state(page)
        assert singer(current)["color"] == "#654321"
        assert singer(current)["alignment"] == "right"
        assert current["sections"] == sections and current["scroll_speed"] == expected_speed
        await page.locator("#open-setup").tap()
        await page.locator("#library-tab-settings").tap()
        await expect(page.get_by_label("Color for Synthetic amber", exact=True)).to_have_value("#654321")
        await expect(page.get_by_label("Lyric alignment for Synthetic amber", exact=True)).to_have_value("right")
        await page.get_by_role("button", name="Close library", exact=True).tap()
    # Reopen an independent SQLite Store, rather than asserting browser state alone.
    assert Store(server.store.path).read() == await read_state(page)
    with server.store.connect() as db:
        speeds = dict(db.execute("SELECT song_id,scroll_speed FROM song_settings"))
    assert all(speeds[song_id] == value for song_id, value, _ in songs)
    assert new_song_assignment == "true", (
        "New song must enter Assignment after closing Library",
        {"assignment_pressed": new_song_assignment, "opened_import": new_song_import})
    return "Global color/alignment: UI + HTTP action, same IDs in existing songs and newly created/duplicated songs, reload and SQLite reopen; per-song speeds 21/61/37/49 and exact assignments preserved"


async def frames(page, count=3):
    await page.evaluate(
        "n => new Promise(resolve => { function tick(){ if (--n <= 0) resolve(); else requestAnimationFrame(tick); } requestAnimationFrame(tick); })",
        count)


async def stable_pause(page, label):
    await expect(page.locator("#scroll-toggle")).to_have_attribute("aria-pressed", "false")
    samples = await page.evaluate("""() => new Promise(resolve => {
      const values = [], start = performance.now();
      function tick(t) { values.push(scrollY);
        if (t-start >= 450) resolve(values); else requestAnimationFrame(tick);
      } requestAnimationFrame(tick);
    })""")
    assert max(samples) - min(samples) <= 1, (label, samples)


async def gesture_target(page):
    # Resolve a currently visible, accessibility-labelled lyric row, then use
    # its measured center. No fixed/guessed page tap coordinates.
    label = await page.locator(".lyric-line[aria-label]").evaluate_all("""nodes => {
      const bottom = document.querySelector('.app-header').getBoundingClientRect().bottom;
      const candidates = nodes.filter(n => {
        const r=n.getBoundingClientRect();
        return r.top > bottom+30 && r.bottom < innerHeight-30;
      });
      candidates.sort((a,b) => Math.abs(a.getBoundingClientRect().y-innerHeight/2)
        - Math.abs(b.getBoundingClientRect().y-innerHeight/2));
      return candidates[0]?.getAttribute('aria-label');
    }""")
    assert label, "No visible lyric row for a selector-resolved gesture"
    target = page.get_by_label(label, exact=True)
    box = await target.bounding_box()
    assert box
    return target, box


async def manual_gesture(page, cdp, kind, direction):
    target, box = await gesture_target(page)
    # The selected row is visibly moving because playback is running. Do not
    # wait for Playwright's "stable element" condition on an autoscrolling row.
    await target.hover(force=True)
    before = await page.evaluate("scrollY")
    await page.evaluate("""() => {
      window.polishGesture = {pressed:[], positions:[], active:true, touch:0};
      document.addEventListener('touchstart', function saw(e) {
        if (e.isTrusted) window.polishGesture.touch++;
      }, {once:true, passive:true});
      function sample() {
        const s=window.polishGesture;
        if (!s.active) return;
        s.pressed.push(document.querySelector('#scroll-toggle').getAttribute('aria-pressed'));
        s.positions.push(scrollY); requestAnimationFrame(sample);
      } requestAnimationFrame(sample);
    }""")
    if kind == "wheel":
        await page.mouse.wheel(0, direction * 420)
    else:
        # synthesizeScrollGesture produces touch events but no native movement
        # in some headless builds. Dispatch an actual CDP finger drag instead.
        # Separate starts to avoid double-tap-drag text selection.
        x = box["x"] + box["width"] * (0.25 if direction > 0 else 0.75)
        y = box["y"] + box["height"] / 2
        point = {"x": x, "y": y, "id": 0}
        await cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [point]})
        try:
            for step in range(1, 15):
                point = {"x": x, "y": y - direction * 210 * step / 14, "id": 0}
                await cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [point]})
                await frames(page, 1)
            # End at rest, not a fling whose inertia would obscure resume.
            await frames(page, 8)
            await cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [point]})
        finally:
            await cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
        native_end = await page.evaluate("scrollY")
        assert (native_end - before) * direction > 110, (
            kind, direction, "CDP touch did not natively scroll", before, native_end)
    try:
        await page.wait_for_function(
            "([old,direction,distance]) => (scrollY-old)*direction > distance",
            arg=[before, direction, 300 if kind == "wheel" else 90],
            timeout=2000 if kind == "wheel" else 5000)
    except PlaywrightTimeoutError as error:
        observed = await page.evaluate("""() => ({
          top:scrollY,touch:window.polishGesture.touch,
          min:Math.min(...window.polishGesture.positions),
          max:Math.max(...window.polishGesture.positions),
          pressed:[...new Set(window.polishGesture.pressed)]
        })""")
        raise AssertionError((kind, direction, "Native gesture did not reposition",
                              before, observed)) from error
    moved = await page.evaluate("scrollY")
    await expect(page.locator("#scroll-toggle")).to_have_attribute("aria-pressed", "true")
    # Collect all subsequent frames: catch a snap back even if it later recovers.
    await page.evaluate("window.polishGesture.positions=[]")
    await page.wait_for_function("y => scrollY > y+24", arg=moved, timeout=5000)
    trace = await page.evaluate("""() => {
      window.polishGesture.active=false; return window.polishGesture;
    }""")
    assert trace["pressed"] and set(trace["pressed"]) == {"true"}, (kind, direction, trace)
    assert min(trace["positions"]) >= moved - 8, (kind, "snapped backward", moved, trace)
    assert max(trace["positions"]) <= moved + 180, (kind, "snapped forward", moved, trace)
    if direction == -1:
        assert max(trace["positions"]) < before - 40, (kind, "returned to old position", trace)
    if kind == "touch":
        assert trace["touch"] > 0, "CDP gesture scrolled without a trusted touchstart"


async def manual_scroll(page, server):
    await speed(page, 80)
    # Programmatic baseline only; actual tested repositioning is wheel and touch.
    await page.evaluate("scrollTo(0, 1600)")
    await frames(page)
    await page.locator("#scroll-toggle").tap()
    await page.wait_for_function("() => scrollY > 1610")
    cdp = await page.context.new_cdp_session(page)
    try:
        for kind in ("wheel", "touch"):
            for direction in (1, -1):
                await manual_gesture(page, cdp, kind, direction)
    finally:
        await cdp.detach()
    await page.get_by_role("button", name="Pause scrolling", exact=True).tap()
    await stable_pause(page, "Explicit Pause")
    await page.locator("#scroll-toggle").tap()
    await page.locator("#scroll-top").tap()
    await stable_pause(page, "Top")
    assert await page.evaluate("scrollY") == 0
    await page.locator("#scroll-toggle").tap()
    await page.wait_for_function("() => scrollY > 8")
    await mode(page, "assignment")
    await stable_pause(page, "Assignment mode")
    await mode(page, "performance")
    await stable_pause(page, "Returning to Performance must not restart")
    await page.locator("#scroll-toggle").tap()
    await page.wait_for_function("() => scrollY > 18")
    # Explicit visibility fixture only; no scrolling/state/API function is mocked.
    await page.evaluate("""() => {
      Object.defineProperty(document,'hidden',{configurable:true,value:true});
      document.dispatchEvent(new Event('visibilitychange'));
    }""")
    try:
        await stable_pause(page, "Hidden-tab event fixture")
    finally:
        await page.evaluate("""() => {
          delete document.hidden; document.dispatchEvent(new Event('visibilitychange'));
        }""")
    await stable_pause(page, "Visible again must not restart")
    return "Real wheel and trusted CDP touch forward/back keep aria-pressed=true and resume without snapping; explicit Pause/Top/mode stop; labelled hidden-tab event fixture stops"


async def select_lines(page, *indices):
    if await page.locator("#clear-selection").is_enabled():
        await page.locator("#clear-selection").tap()
    for index in indices:
        row = page.locator(f'button[data-line-id="polish-line-{index:03}"]')
        # Keep the row below the sticky chrome before a real touch selection.
        await row.evaluate("""n => {
          const chrome=document.querySelector('.app-header').getBoundingClientRect().bottom;
          scrollBy(0,n.getBoundingClientRect().top-chrome-35);
        }""")
        await row.tap()
        await expect(row).to_have_attribute("aria-pressed", "true")


async def combine_lines(page, server):
    await mode(page, "assignment")
    prominent = await page.locator("#merge-lines").evaluate("""n => {
      const choices=document.querySelector('#assignment-options');
      return !n.closest('details,.phrase-tools')
        && !!(n.compareDocumentPosition(choices) & Node.DOCUMENT_POSITION_FOLLOWING);
    }""")
    assert prominent, "Combine must precede voice choices in the main sidebar, not collapsed help"
    await expect(page.locator("#merge-lines")).to_have_text("Combine selected lines")
    await select_lines(page, 0, 1)
    before = await read_state(page)
    expected = "Original lantern phrase 000, Original lantern phrase 001"
    await expect(page.locator("#combine-preview")).to_be_visible()
    await expect(page.locator("#combine-preview")).to_have_text("Combined preview: " + expected)
    assert await read_state(page) == before, "Selection/preview must not save an edit"
    merged, request = await ui_action(
        page, "merge_lines", lambda: page.locator("#merge-lines").tap())
    assert request["args"] == {"line_ids": ["polish-line-000", "polish-line-001"]}
    first = merged["sections"][0]["lines"][0]
    assert first == {**before["sections"][0]["lines"][0], "text": expected}
    assert len(merged["sections"][0]["lines"]) == 49
    assert merged["sections"][0]["lines"][1:] == before["sections"][0]["lines"][2:]
    assert merged["sections"][1] == before["sections"][1]
    undone, _ = await ui_action(page, "undo", lambda: page.locator("#undo").tap())
    assert undone["sections"] == before["sections"], "Undo must restore exact IDs/text/voices/visibility"
    for indices, boundary in [((1, 2), "different voices"), ((3, 4), "different visibility"),
                              ((49, 50), "different sections"), ((0, 4), "nonadjacent")]:
        await select_lines(page, *indices)
        unchanged = await read_state(page)
        await page.locator("#merge-lines").tap()
        await expect(page.locator("#notice")).to_contain_text("Choose adjacent lines")
        assert await read_state(page) == unchanged, (boundary, "Guard changed saved data/revision")
        # The server must enforce the boundary too, not only the UI.
        response = await http_action(page, "merge_lines", {
            "line_ids": [f"polish-line-{i:03}" for i in indices],
        }, status=400)
        assert response.get("error"), boundary
        assert await read_state(page) == unchanged, (boundary, "HTTP guard was not atomic")
    await page.reload()
    await ready(page)
    assert (await read_state(page))["sections"] == before["sections"]
    return "Prominent Combine + live preview; real taps save comma join retaining first ID; exact undo; UI/HTTP voice, visibility, section and adjacency guards persist unchanged data"


async def chrome_geometry(page):
    return await page.evaluate("""() => {
      const rect=n=>{const r=n.getBoundingClientRect();
        return {top:r.top,bottom:r.bottom,left:r.left,right:r.right,height:r.height};};
      const header=document.querySelector('.app-header'), toolbar=document.querySelector('.performance-toolbar');
      const tray=document.querySelector('#assignment-tray');
      return {header:rect(header),toolbar:rect(toolbar),tray:rect(tray),
        headerPosition:getComputedStyle(header).position,headerTop:getComputedStyle(header).top,
        toolbarPosition:getComputedStyle(toolbar).position,trayPosition:getComputedStyle(tray).position,
        overflow:document.documentElement.scrollWidth>innerWidth,
        headerHit:!!document.elementFromPoint(20,header.getBoundingClientRect().height/2)?.closest('.app-header')};
    }""")


async def sticky_chrome(page, server):
    evidence = []
    for width, height in ((768, 1024), (1024, 768), (390, 844)):
        await page.set_viewport_size({"width": width, "height": height})
        for value in ("performance", "assignment"):
            await mode(page, value)
            await page.evaluate("scrollTo(0,0)")
            await frames(page)
            initial = await chrome_geometry(page)
            if value == "assignment":
                assert initial["tray"]["top"] >= initial["toolbar"]["bottom"], (width, initial)
            await page.evaluate("scrollTo(0,1350)")
            await frames(page)
            geometry = await chrome_geometry(page)
            assert await page.evaluate("scrollY") > 1000, (width, value, "Fixture did not scroll")
            assert geometry["headerPosition"] == "sticky" and geometry["headerTop"] == "0px", geometry
            assert abs(geometry["header"]["top"]) <= 1, (width, value, geometry)
            assert geometry["toolbarPosition"] == "static", geometry
            assert geometry["header"]["top"] <= geometry["toolbar"]["top"], (width, value, geometry)
            assert geometry["toolbar"]["bottom"] <= geometry["header"]["bottom"] < height, geometry
            assert geometry["header"]["height"] <= 80, (width, value, "Header must remain one row", geometry)
            assert geometry["headerHit"] and not geometry["overflow"], (width, value, geometry)
            for selector in ("#mode-performance", "#mode-assignment", "#open-setup"):
                await expect(page.locator(selector)).to_be_in_viewport()
            if value == "performance":
                await expect(page.locator("#scroll-toggle")).to_be_in_viewport()
                if width <= 700 and not await page.locator("#scroll-top").is_visible():
                    await page.locator("#stage-more > summary").tap()
                await expect(page.locator("#scroll-top")).to_be_in_viewport()
                await expect(page.locator("#open-assistant")).to_be_in_viewport()
                if width <= 700:
                    await page.locator("#stage-more > summary").tap()
            elif width > 600:
                assert geometry["trayPosition"] == "sticky", geometry
                assert geometry["tray"]["top"] >= geometry["header"]["bottom"] + 10, geometry
                assert geometry["tray"]["bottom"] <= height, geometry
                await expect(page.locator("#merge-lines")).to_be_in_viewport()
            else:
                # Phone tools are normal document flow above lyrics, not an
                # overlay; they may scroll behind the opaque pinned chrome.
                assert geometry["trayPosition"] == "static", geometry
            evidence.append(f"{width}x{height} {value}")
    return "Measured one-row sticky header top=0 containing toolbar, reachable controls (phone More menu)/no overflow; sidebar below chrome (phone document flow): " + ", ".join(evidence)


async def run():
    results = []
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            for check in (global_styles, manual_scroll, combine_lines, sticky_chrome):
                errors, forbidden, dialogs = [], [], []
                try:
                    with temporary_server() as server:
                        base = f"http://127.0.0.1:{server.server_address[1]}"
                        context = await browser.new_context(
                            base_url=base, viewport={"width": 768, "height": 1024},
                            has_touch=True, service_workers="block")
                        try:
                            async def local_only(route):
                                url = urlsplit(route.request.url)
                                if (f"{url.scheme}://{url.netloc}" != base
                                        or url.path.startswith(("/api/chat", "/api/live/", "/api/lyrics/"))):
                                    forbidden.append(url.path)
                                    await route.abort()
                                else:
                                    await route.continue_()
                            await context.route("**/*", local_only)
                            page = await context.new_page()
                            page.set_default_timeout(8000)
                            page.on("pageerror", lambda error: errors.append(str(error)))

                            async def reject_dialog(dialog):
                                dialogs.append(dialog.type)
                                await dialog.dismiss()
                            page.on("dialog", reject_dialog)
                            await page.goto(base + "/?access=" + server.access)
                            await ready(page)
                            await http_action(page, "restore_document", {"document": original_document()})
                            await page.reload()
                            await ready(page)
                            assert sum(len(s["lines"]) for s in (await read_state(page))["sections"]) == 100
                            detail = await check(page, server)
                            assert not errors, errors
                            assert not forbidden, ("Unexpected external/provider request", forbidden)
                            assert not dialogs, ("Unexpected confirm/alert; combine must be one save", dialogs)
                            results.append({"check": check.__name__, "result": "pass", "detail": detail})
                        finally:
                            await context.close()
                except Exception as error:
                    results.append({
                        "check": check.__name__, "result": "fail",
                        "error": f"{type(error).__name__}: {error}",
                        "traceback": traceback.format_exc(),
                        "javascript_errors": errors, "forbidden_requests": forbidden, "dialogs": dialogs,
                    })
        finally:
            await browser.close()
    passed = all(item["result"] == "pass" for item in results)
    print(json.dumps({
        "result": "pass" if passed else "fail",
        "boundary": "Installed Chromium, loopback HTTP, isolated temporary SQLite; original 100-line input",
        "fixtures": ["DOM change/input for color/range controls", "document.hidden + visibilitychange only"],
        "provider_calls": 0, "screenshots": "not taken; geometry assertions, no pixel-inspection claim",
        "checks": results,
    }, indent=2))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run()))