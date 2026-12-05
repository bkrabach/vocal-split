"""Bounded stage regressions: installed Chromium -> real HTTP -> temporary SQLite.

Run from the repository root:
  PYTHONPATH=. /path/to/python tests/stage_http_smoke.py
  ... tests/stage_http_smoke.py --static-from /other/checkout/vocal_split/static

The optional source is snapshotted, never copied over the checkout. Its three UI
hashes are recorded before/after; a moving source makes results provisional.
No installs, provider calls, microphone, private captures or production data.
All interactions are taps/selects/input fills. JavaScript is limited to native
range events and explicitly labelled viewport, visibility and real-RAF observers.
No application functions/state are replaced, and time is never accelerated.
Delayed/lost-response fixtures forward the real request to SQLite exactly once.
"""

import argparse
import asyncio
import hashlib
import json
import tempfile
import threading
import time
import traceback
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from playwright.async_api import async_playwright, expect

from vocal_split import server as server_module
from vocal_split.domain import Store
from vocal_split.server import AppServer


UI_FILES = ("app.js", "index.html", "style.css")
TITLE = "Synthetic stage lanterns"
SECOND = "Synthetic stage rivers"
SECTION = "stage-section-a"
VOICE = "stage-amber"


def document(title=TITLE):
    """120 original short lines: two sections, two voices, shared/hidden rows."""
    lines = [
        {"id": f"stage-line-{i:03}", "text": f"Lantern phrase {i:03}",
         "vocalist_ids": [VOICE, "stage-teal"] if i % 7 == 0 else [VOICE],
         **({"hidden": True} if i == 4 else {})}
        for i in range(120)
    ]
    return {
        "title": title, "artist": "Original synthetic smoke author", "source_url": None,
        "vocalists": [
            {"id": VOICE, "name": "Stage amber", "color": "#995533"},
            {"id": "stage-teal", "name": "Stage teal", "color": "#337777"},
        ],
        "sections": [
            {"id": SECTION, "label": "First lantern passage", "lines": lines[:60]},
            {"id": "stage-section-b", "label": "Second lantern passage", "lines": lines[60:]},
        ],
    }


def lines(state):
    return [line for section in state["sections"] for line in section["lines"]]


def markers(state):
    return [line for line in lines(state) if "break_seconds" in line]


def marker(state, identity):
    return next(line for line in lines(state) if line["id"] == identity)


def hashes(path):
    return {name: hashlib.sha256((path / name).read_bytes()).hexdigest()
            for name in UI_FILES}


@contextmanager
def static_snapshot(source):
    """Snapshot only the selected frontend; retain base auxiliary resources."""
    original = server_module.STATIC
    if source is None:
        before = hashes(original)
        evidence = {"source": str(original.resolve()), "before": before,
                    "snapshot": before, "serving": "default STATIC (not overridden)"}
        try:
            yield evidence
        finally:
            evidence["after"] = hashes(original)
            evidence["stable"] = before == evidence["after"]
        return
    source = Path(source).resolve()
    before = hashes(source)
    with tempfile.TemporaryDirectory(prefix="vocal-stage-static-") as directory:
        target = Path(directory)
        for name in (*UI_FILES, "auth.js", "live.js"):
            selected = source if name in UI_FILES else original
            if (selected / name).exists():
                (target / name).write_bytes((selected / name).read_bytes())
        evidence = {"source": str(source), "before": before,
                    "snapshot": hashes(target)}
        server_module.STATIC = target
        try:
            yield evidence
        finally:
            server_module.STATIC = original
            evidence["after"] = hashes(source)
            evidence["stable"] = before == evidence["snapshot"] == evidence["after"]


@contextmanager
def temporary_server():
    with tempfile.TemporaryDirectory(prefix="vocal-stage-http-") as directory:
        root = Path(directory)
        app = AppServer(("127.0.0.1", 0), root / "data",
                        root / "missing-runtime", root / "missing-agent-home")
        thread = threading.Thread(target=app.serve_forever, daemon=True)
        thread.start()
        try:
            yield app
        finally:
            app.shutdown()
            app.server_close()
            thread.join(timeout=10)
            assert not thread.is_alive(), "Temporary server failed to stop"


async def read_state(page):
    response = await page.request.get("/api/state")
    assert response.status == 200, await response.text()
    return await response.json()


async def library(page):
    response = await page.request.get("/api/library")
    assert response.status == 200, await response.text()
    return await response.json()


async def http_action(page, name, args=None, status=200, revision=None):
    if revision is None:
        revision = (await read_state(page))["revision"]
    response = await page.request.post("/api/actions", data={
        "action": name, "args": args or {}, "expected_revision": revision,
    })
    assert response.status == status, (name, response.status, await response.text())
    return await response.json()


async def ready(page):
    await expect(page.locator("#save-status")).to_have_text("All changes saved")
    await expect(page.locator("#mode-performance")).to_be_enabled()


async def reload_ready(page):
    await page.reload()
    await ready(page)


def action_response(name):
    return lambda response: (
        urlsplit(response.url).path == "/api/actions"
        and response.request.method == "POST"
        and response.request.post_data_json.get("action") == name
    )


async def ui_action(page, name, perform):
    async with page.expect_response(action_response(name)) as pending:
        await perform()
    response = await pending.value
    assert response.status == 200, (name, response.status, await response.text())
    state = await response.json()
    await ready(page)
    return state, response.request.post_data_json


async def mode(page, value):
    await ui_action(page, "update_settings", lambda: page.locator(f"#mode-{value}").tap())
    await expect(page.locator(f"#mode-{value}")).to_have_attribute("aria-pressed", "true")


async def range_value(page, selector, value):
    # Native range fixture only: real registered input/change listeners save.
    await page.locator(selector).evaluate("""(node, value) => {
      node.value = value;
      node.dispatchEvent(new Event('input', {bubbles:true}));
      node.dispatchEvent(new Event('change', {bubbles:true}));
    }""", str(value))


async def open_range(page, kind):
    if kind == "font":
        await touch_size(page, "#open-setup")
        await page.locator("#open-setup").tap()
        await page.locator("#library-tab-settings").tap()
        await expect(page.locator("#library-panel-settings > #font-settings")).to_be_visible()
    elif page.viewport_size["width"] < 768:
        if not await page.locator("#speed-control").is_visible():
            await page.locator("#stage-more > summary").tap()
        await touch_size(page, "#speed-control")
        await page.locator("#speed-control").tap()
        await expect(page.locator("#speed-dialog")).to_be_visible()
    else:
        await expect(page.locator("#speed-inline-host #scroll-speed")).to_be_visible()


async def close_range(page, kind):
    if kind == "font":
        await page.locator('[data-close="setup-dialog"]').tap()
    elif await page.locator("#speed-dialog").is_visible():
        await page.locator('[data-close="speed-dialog"]').tap()


async def set_range(page, kind, value):
    selector = "#font-size" if kind == "font" else "#scroll-speed"
    await open_range(page, kind)
    if value > (48 if kind == "font" else 60):
        if not await page.locator(f"#{kind}-full-range").is_checked():
            await page.locator(f"#{kind}-full-range").tap()
    state, _ = await ui_action(
        page, "update_settings", lambda: range_value(page, selector, value))
    await expect(page.locator(selector)).to_have_value(str(value))
    await close_range(page, kind)
    return state


async def raf_observe(page, milliseconds):
    """Real-time observer fixture, not a fake timer or app-state injection."""
    return await page.evaluate("""ms => new Promise(resolve => {
      const start = performance.now(), samples = [];
      function tick(now) {
        samples.push({elapsed:now-start, y:scrollY,
          hold:!document.querySelector('#break-hold').hidden,
          pressed:document.querySelector('#scroll-toggle').getAttribute('aria-pressed')});
        if(now-start >= ms) resolve(samples); else requestAnimationFrame(tick);
      } requestAnimationFrame(tick);
    })""", milliseconds)


def held(trace, label, pressed="true"):
    assert trace and all(sample["hold"] for sample in trace), (label, trace)
    assert {sample["pressed"] for sample in trace} == {pressed}, (label, trace)
    positions = [sample["y"] for sample in trace]
    assert max(positions) - min(positions) <= 1, (label, min(positions), max(positions))


async def touch_size(page, selector):
    box = await page.locator(selector).bounding_box()
    assert box and box["width"] >= 44 and box["height"] >= 44, (selector, box)


async def visible_tap(page, selector):
    # Explicit viewport fixture puts a selector-resolved row below pinned chrome.
    await page.locator(selector).evaluate("""node => {
      const top = document.querySelector('.app-header').getBoundingClientRect().bottom;
      scrollBy(0,node.getBoundingClientRect().top-top-55);
    }""")
    await page.locator(selector).tap()


async def open_song_ui(page, title):
    await page.locator("#open-setup").tap()
    await page.locator("#library-tab-songs").tap()
    await page.locator("#setlist-filter").select_option("")
    result, _ = await ui_action(
        page, "open_song",
        lambda: page.get_by_role("button", name=f"Open {title}", exact=True).tap())
    await expect(page.locator("#setup-dialog")).not_to_be_visible()
    await expect(page.locator("#performance-title")).to_have_text(title)
    return result


async def insert_fixture(page, seconds=2, auto=False):
    state = await http_action(page, "insert_break", {
        "section_id": SECTION, "seconds": seconds, "auto_resume": auto,
        "after_line_id": "stage-line-012", "text": "Synthetic instrumental",
    })
    identity = markers(state)[0]["id"]
    await reload_ready(page)
    return identity


async def enter_hold(page, identity):
    # Explicit viewport fixture only. Place the actual DOM marker just BELOW the
    # real encounter guide, then real RAF autoscroll must cross it and hold.
    await page.locator(f'.break-marker[data-break-id="{identity}"]').evaluate("""node => {
      const top=document.querySelector('.app-header').getBoundingClientRect().bottom;
      const guide=top+Math.min(120,(innerHeight-top)*0.22);
      scrollBy(0,node.getBoundingClientRect().top-guide-5);
    }""")
    await page.locator("#scroll-toggle").tap()
    await expect(page.locator("#break-hold")).to_be_visible(timeout=6000)
    await expect(page.locator("#scroll-toggle")).to_have_attribute("aria-pressed", "true")
    return time.monotonic()


async def upcoming_visible(page, identity):
    geometry = await page.locator(
        f'.break-marker[data-break-id="{identity}"]').evaluate("""node => {
      const top=document.querySelector('.app-header').getBoundingClientRect().bottom;
      const rect=n=>{const r=n.getBoundingClientRect();return {top:r.top,bottom:r.bottom};};
      const upcoming=[]; let next=node.nextElementSibling;
      while(next && upcoming.length<2) {
        if(!next.classList.contains('break-marker')) upcoming.push(rect(next));
        next=next.nextElementSibling;
      }
      return {top, height:innerHeight, marker:rect(node), upcoming};
    }""")
    assert len(geometry["upcoming"]) == 2, geometry
    assert all(row["top"] >= geometry["top"] and row["bottom"] <= geometry["height"]
               for row in geometry["upcoming"]), geometry
    return geometry


@asynccontextmanager
async def delayed_action(page, name, lose=False):
    """Gate one response AFTER the real HTTP request has committed (or rejected).

    Subsequent matching browser requests are forwarded but counted, so an unsafe
    automatic retry cannot hide behind the fixture. No synthetic success body.
    """
    gate = {"committed": asyncio.Event(), "release": asyncio.Event(),
            "settled": asyncio.Event(), "requests": []}

    async def handle(route):
        request = route.request
        if request.method != "POST" or request.post_data_json.get("action") != name:
            await route.fallback()
            return
        gate["requests"].append(request.post_data_json)
        response = await route.fetch(max_retries=0)
        if len(gate["requests"]) == 1:
            gate["status"] = response.status
            gate["body"] = await response.json()
            gate["committed"].set()
            await gate["release"].wait()
            if lose:
                await route.abort("failed")
            else:
                await route.fulfill(response=response)
            gate["settled"].set()
        else:
            await route.fulfill(response=response)

    await page.route("**/api/actions", handle)
    try:
        yield gate
    finally:
        gate["release"].set()
        if gate["committed"].is_set():
            await asyncio.wait_for(gate["settled"].wait(), timeout=8)
        await page.unroute("**/api/actions", handle)


async def backend_contracts(page, server):
    initial = await read_state(page)
    unauthorized = await page.context.browser.new_context(
        base_url=f"http://127.0.0.1:{server.server_address[1]}")
    try:
        response = await unauthorized.request.get("/api/state")
        assert response.status == 401
    finally:
        await unauthorized.close()
    for seconds in (0, 1801, -1, True, False, 1.5, "2", None):
        await http_action(page, "insert_break", {
            "section_id": SECTION, "seconds": seconds}, status=400)
        assert await read_state(page) == initial, ("Non-atomic invalid seconds", seconds)
    for bad in ({"auto_resume": "false"}, {"before_line_id": None},
                {"before_line_id": "stage-line-099"},
                {"before_line_id": "stage-line-001", "after_line_id": "stage-line-002"}):
        await http_action(page, "insert_break", {
            "section_id": SECTION, "seconds": 1, **bad}, status=400)
        assert await read_state(page) == initial, ("Non-atomic invalid marker", bad)
    state = await http_action(page, "insert_break", {
        "section_id": SECTION, "seconds": 1, "before_line_id": "stage-line-001"})
    first = markers(state)[0]
    assert first["break_auto_resume"] is False and first["vocalist_ids"] == []
    assert state["sections"][0]["lines"][1] == first
    state = await http_action(page, "insert_break", {
        "section_id": SECTION, "seconds": 1800, "auto_resume": True})
    assert state["sections"][0]["lines"][-1]["break_seconds"] == 1800
    before = state
    for name, args in (
        ("update_break", {"id": first["id"], "seconds": 2.2}),
        ("update_break", {"id": first["id"], "seconds": 2, "auto_resume": 1}),
        ("remove_break", {"id": "stage-line-000"}),
        ("assign_lines", {"line_ids": [first["id"]], "vocalist_ids": [VOICE]}),
        ("merge_lines", {"line_ids": ["stage-line-000", first["id"]]}),
    ):
        await http_action(page, name, args, status=400)
        assert await read_state(page) == before, (name, "Rejection changed data")
    await http_action(page, "update_break", {"id": first["id"], "seconds": 2},
                      status=409, revision=initial["revision"])
    assert await read_state(page) == before
    state = await http_action(page, "update_break", {"id": first["id"], "seconds": 7})
    assert marker(state, first["id"])["break_auto_resume"] is False
    removed = await http_action(page, "remove_break", {"id": first["id"]})
    assert len(markers(removed)) == 1
    restored = await http_action(page, "undo")
    assert restored["sections"] == state["sections"]
    assert Store(server.store.path).read() == restored
    return "401 auth; integer/boolean/placement guards atomic; bounds 1/1800; revision 409; CRUD + undo and independent SQLite reopen"


async def touch_controls_and_library(page, server):
    first = await read_state(page)
    await http_action(page, "new_song")
    second = await http_action(page, "restore_document", {"document": document(SECOND)})
    await http_action(page, "update_settings", {"scroll_speed": 71})
    await http_action(page, "create_setlist", {
        "name": "Synthetic stage order", "song_ids": [first["song_id"], second["song_id"]]})
    await http_action(page, "open_song", {"id": first["song_id"]})
    await reload_ready(page)

    for kind, field, low, common, high, step in (
        ("font", "font-size", 20, 48, 80, 2),
        ("speed", "scroll-speed", 1, 60, 120, 1),
    ):
        await open_range(page, kind)
        await expect(page.locator(f"#{field}")).to_have_attribute("min", str(low))
        await expect(page.locator(f"#{field}")).to_have_attribute("max", str(common))
        for direction, delta in (("increase", step), ("decrease", -step)):
            selector = f"#{kind}-{direction}"
            await touch_size(page, selector)
            old = int(await page.locator(f"#{field}").input_value())
            _, sent = await ui_action(page, "update_settings", lambda: page.locator(selector).tap())
            key = field.replace("-", "_")
            assert sent["args"] == {key: old + delta}, sent
            await expect(page.locator(f"#{field}")).to_have_value(str(old + delta))
        await page.locator(f"#{kind}-full-range").tap()
        await expect(page.locator(f"#{field}")).to_have_attribute("max", str(high))
        await ui_action(page, "update_settings", lambda: range_value(page, f"#{field}", high))
        await page.locator(f"#{kind}-full-range").tap()
        await expect(page.locator(f"#{kind}-full-range")).to_be_checked()
        await expect(page.locator(f"#{field}")).to_have_value(str(high))
        await close_range(page, kind)
    await set_range(page, "font", 36)
    await set_range(page, "speed", 27)

    geometry = []
    for width, height in ((768, 1024), (1024, 768)):
        await page.set_viewport_size({"width": width, "height": height})
        # Labelled viewport baseline; no application state is injected.
        await page.evaluate("scrollTo(0,1200)")
        await raf_observe(page, 80)
        boxes = []
        for selector in ("#mode-performance", "#mode-assignment", "#scroll-toggle",
                         "#scroll-top", "#speed-decrease", "#scroll-speed", "#speed-increase",
                         "#previous-song", "#next-song", "#open-assistant", "#open-setup"):
            await touch_size(page, selector)
            await expect(page.locator(selector)).to_be_in_viewport()
            boxes.append(await page.locator(selector).bounding_box())
        measured = await page.locator(".app-header").evaluate("""node => {
          const r=node.getBoundingClientRect(); return {top:r.top,bottom:r.bottom,
            height:r.height,position:getComputedStyle(node).position,
            overflow:document.documentElement.scrollWidth>innerWidth};
        }""")
        assert abs(measured["top"]) <= 1 and measured["position"] == "sticky", measured
        assert measured["height"] <= 90 and not measured["overflow"], measured
        centers = [box["y"] + box["height"] / 2 for box in boxes]
        assert max(centers) - min(centers) <= 2, ("Header wrapped", boxes)
        for index, box in enumerate(boxes):
            for other in boxes[index + 1:]:
                assert min(box["x"] + box["width"], other["x"] + other["width"]) \
                    - max(box["x"], other["x"]) <= 1, ("Overlapping controls", box, other)
        geometry.append({"viewport": f"{width}x{height}", **measured})
    assert await page.locator(".sheet-guidance:visible").count() == 0
    assert await page.get_by_text("Tap adjacent lines", exact=False).count() == 0
    await expect(page.locator("#selection-hint")).not_to_be_visible()

    await open_song_ui(page, SECOND)
    await expect(page.locator("#font-readout")).to_have_text("36")
    await expect(page.locator("#scroll-speed-value")).to_have_text("71")
    await open_song_ui(page, TITLE)
    await expect(page.locator("#font-readout")).to_have_text("36")
    await expect(page.locator("#scroll-speed-value")).to_have_text("27")
    await page.locator("#open-setup").tap()
    for tab in ("settings", "setlists", "songs"):
        await page.locator(f"#library-tab-{tab}").tap()
        await expect(page.locator(f"#library-panel-{tab}")).to_be_visible()
        for other in {"songs", "setlists", "settings"} - {tab}:
            await expect(page.locator(f"#library-panel-{other}")).not_to_be_visible()
    await page.locator("#library-tab-setlists").tap()
    await page.get_by_role("button", name="Edit setlist Synthetic stage order", exact=True).tap()
    await expect(page.locator("#setlist-editor")).to_be_visible()
    await expect(page.locator("#setup-dialog")).to_be_visible()
    await page.locator("#setlist-rename").fill("Synthetic finished order")
    await ui_action(page, "update_setlist", lambda: page.locator("#finish-setlist").tap())
    await expect(page.locator("#setup-dialog")).not_to_be_visible()
    await expect(page.locator("#set-position")).to_contain_text("Synthetic finished order")
    await page.locator("#open-setup").tap()
    await page.locator("#library-tab-setlists").tap()
    await page.get_by_role("button", name="Use setlist Synthetic finished order", exact=True).tap()
    await expect(page.locator("#setup-dialog")).not_to_be_visible()
    await ui_action(page, "open_song", lambda: page.locator("#next-song").tap())
    await expect(page.locator("#performance-title")).to_have_text(SECOND)
    await expect(page.locator("#scroll-speed-value")).to_have_text("71")
    await reload_ready(page)
    assert Store(server.store.path).read() == await read_state(page)
    with server.store.connect() as db:
        speeds = dict(db.execute("SELECT song_id,scroll_speed FROM song_settings"))
    assert speeds[first["song_id"]] == 27 and speeds[second["song_id"]] == 71
    assert (await library(page))["settings"]["font_size"] == 36
    return {"detail": "44px touch controls; focused/full ranges + retained high values; global font/per-song speed; tabs/Open/Use/Edit/Done", "geometry": geometry}


async def break_crud(page, server):
    await mode(page, "assignment")
    before = await read_state(page)
    await visible_tap(page, '[data-add-break-after="stage-line-012"]')
    await expect(page.locator("#break-dialog")).to_be_visible()
    await expect(page.locator("#break-auto-resume")).not_to_be_checked()
    await expect(page.locator("#break-section")).to_have_value(SECTION)
    await page.locator("#break-placement").select_option("before")
    await page.locator("#break-label").fill("Original bridge rest")
    await page.locator("#break-seconds").fill("2")
    inserted, sent = await ui_action(page, "insert_break", lambda: page.locator("#save-break").tap())
    assert sent["args"] == {"section_id": SECTION, "before_line_id": "stage-line-012",
                            "seconds": 2, "text": "Original bridge rest", "auto_resume": False}, sent
    identity = markers(inserted)[0]["id"]
    await expect(page.locator("#break-dialog")).not_to_be_visible()
    section = inserted["sections"][0]["lines"]
    assert section[12]["id"] == identity and section[13]["id"] == "stage-line-012"
    assert [line for line in section if line["id"] != identity] == before["sections"][0]["lines"]
    await visible_tap(page, f'[data-break-edit="{identity}"]')
    await page.locator("#break-label").fill("Edited bridge rest")
    await page.locator("#break-seconds").fill("3")
    await page.locator("#break-auto-resume").tap()
    edited, sent = await ui_action(page, "update_break", lambda: page.locator("#save-break").tap())
    assert sent["args"] == {"id": identity, "seconds": 3, "text": "Edited bridge rest", "auto_resume": True}
    assert marker(edited, identity)["break_seconds"] == 3
    assert marker(edited, identity)["break_auto_resume"] is True
    await reload_ready(page)
    await expect(page.locator(f'.break-marker[data-break-id="{identity}"]')).to_contain_text("Edited bridge rest")
    await visible_tap(page, f'[data-break-remove="{identity}"]')
    await ready(page)
    assert not markers(await read_state(page))
    undone, _ = await ui_action(page, "undo", lambda: page.locator("#undo").tap())
    assert undone["sections"] == edited["sections"], "Undo did not restore exact marker/IDs"
    await reload_ready(page)
    assert Store(server.store.path).read()["sections"] == edited["sections"]
    # Independent song with the same line IDs must not inherit this break.
    await http_action(page, "new_song")
    clean = await http_action(page, "restore_document", {"document": document(SECOND)})
    assert not markers(clean)
    # Finish out-of-band fixture setup before beginning the next UI interaction.
    await reload_ready(page)
    await open_song_ui(page, TITLE)
    assert (await read_state(page))["sections"] == edited["sections"]
    return "Real touch insert-before/edit/remove/Undo; manual default + explicit auto; reload/SQLite and per-song preservation"


async def draft_response_fences(page, server):
    await mode(page, "assignment")
    await visible_tap(page, '[data-add-break-after="stage-line-012"]')
    await page.locator("#break-label").fill("Submitted synthetic rest")
    await page.locator("#break-seconds").fill("2")
    async with delayed_action(page, "insert_break") as gate:
        await page.locator("#save-break").tap()
        await asyncio.wait_for(gate["committed"].wait(), 8)
        assert gate["status"] == 200
        await page.locator("#break-label").fill("Newer unsaved rest")
        await page.locator("#break-seconds").fill("7")
        gate["release"].set()
        await ready(page)
        await expect(page.locator("#break-dialog")).to_be_visible()
        await expect(page.locator("#break-label")).to_have_value("Newer unsaved rest")
        await expect(page.locator("#break-seconds")).to_have_value("7")
        await expect(page.locator("#notice")).to_contain_text("newer draft")
        assert len(gate["requests"]) == 1
    state = await read_state(page)
    assert [(line["text"], line["break_seconds"]) for line in markers(state)] == [("Submitted synthetic rest", 2)]
    # The retained newer draft is stale. Saving it must not replay the insert.
    await page.locator("#save-break").tap()
    await expect(page.locator("#break-status")).to_contain_text("sheet changed")
    assert await read_state(page) == state
    await page.get_by_role("button", name="Cancel vocal break", exact=True).tap()

    await visible_tap(page, '[data-add-break-after="stage-line-013"]')
    await page.locator("#break-label").fill("Lost response rest")
    await page.locator("#break-seconds").fill("1")
    async with delayed_action(page, "insert_break", lose=True) as gate:
        await page.locator("#save-break").tap()
        await asyncio.wait_for(gate["committed"].wait(), 8)
        assert gate["status"] == 200
        gate["release"].set()
        await expect(page.locator("#break-status")).to_contain_text("not confirmed")
        await expect(page.locator("#break-dialog")).to_be_visible()
        await expect(page.locator("#break-label")).to_have_value("Lost response rest")
        # Observe beyond a real poll, not a sleep or a replacement API response.
        await raf_observe(page, 3300)
        assert len(gate["requests"]) == 1, "Lost response was automatically retried"
    assert len(markers(await read_state(page))) == 2
    await page.get_by_role("button", name="Cancel vocal break", exact=True).tap()

    # Consumer setlist Done shares the same lost-response/newer-draft boundary.
    await http_action(page, "create_setlist", {"name": "Draft stage list", "song_ids": [state["song_id"]]})
    await reload_ready(page)
    await page.locator("#open-setup").tap()
    await page.locator("#library-tab-setlists").tap()
    await page.get_by_role("button", name="Edit setlist Draft stage list", exact=True).tap()
    await page.locator("#setlist-rename").fill("Submitted stage list")
    async with delayed_action(page, "update_setlist") as gate:
        await page.locator("#finish-setlist").tap()
        await asyncio.wait_for(gate["committed"].wait(), 8)
        await page.locator("#setlist-rename").fill("Newer stage list draft")
        gate["release"].set()
        await ready(page)
        await expect(page.locator("#setup-dialog")).to_be_visible()
        await expect(page.locator("#setlist-rename")).to_have_value("Newer stage list draft")
        assert len(gate["requests"]) == 1
    assert (await library(page))["setlists"][0]["name"] == "Submitted stage list"
    async with delayed_action(page, "update_setlist", lose=True) as gate:
        await page.locator("#finish-setlist").tap()
        await asyncio.wait_for(gate["committed"].wait(), 8)
        gate["release"].set()
        await expect(page.locator("#library-status")).to_contain_text("not confirmed")
        await raf_observe(page, 3300)
        await expect(page.locator("#setup-dialog")).to_be_visible()
        await expect(page.locator("#setlist-rename")).to_have_value("Newer stage list draft")
        assert len(gate["requests"]) == 1
    assert (await library(page))["setlists"][0]["name"] == "Newer stage list draft"
    assert Store(server.store.path).read() == await read_state(page)
    return "Delayed committed break/setlist ACK preserves newer typing; lost committed response retains draft and never retries across polling"


async def manual_hold(page, server):
    identity = await insert_fixture(page, seconds=1)
    await set_range(page, "speed", 60)
    await enter_hold(page, identity)
    geometry = await upcoming_visible(page, identity)
    held(await raf_observe(page, 1450), "Manual hold outlives configured second")
    label = await page.locator("#break-hold").inner_text()
    assert not any(word in label.lower() for word in ("countdown", "sing now", "remaining")), label
    changed, sent = await ui_action(page, "update_break", lambda: page.locator("#extend-break").tap())
    assert sent["args"] == {"id": identity, "seconds": 11}, sent
    assert marker(changed, identity)["break_auto_resume"] is False
    assert marker(Store(server.store.path).read(), identity)["break_seconds"] == 11
    held(await raf_observe(page, 3450), "Manual extension/poll does not release hold")
    await upcoming_visible(page, identity)
    y = await page.evaluate("scrollY")
    await page.locator("#continue-scroll").tap()
    await expect(page.locator("#break-hold")).not_to_be_visible()
    await page.wait_for_function("y => scrollY > y+18", arg=y, timeout=4000)
    # Top clears encountered IDs. The same marker must hold on the next run.
    await page.locator("#scroll-top").tap()
    await enter_hold(page, identity)
    # A real manual wheel seek past a held marker dismisses it, without retrigger.
    y = await page.evaluate("scrollY")
    await page.mouse.move(450, 600)
    await page.mouse.wheel(0, 550)
    await page.wait_for_function("y => scrollY > y+300", arg=y)
    await expect(page.locator("#break-hold")).not_to_be_visible()
    trace = await raf_observe(page, 500)
    assert not any(item["hold"] for item in trace), trace
    assert trace[-1]["y"] > trace[0]["y"] + 8, trace
    await page.locator("#scroll-top").tap()
    await reload_ready(page)
    assert marker(await read_state(page), identity)["break_seconds"] == 11
    return {"detail": "Manual hold keeps next two lyrics visible; survives duration, +10 ACK and poll; Continue moves; Top rearms; wheel seek past does not retrotrigger", "geometry": geometry}


async def manual_seek_and_reflow(page, server):
    identity = await insert_fixture(page, seconds=1)
    await set_range(page, "speed", 60)
    target = page.locator(f'.break-marker[data-break-id="{identity}"]')
    # Viewport fixture starts BEFORE an unencountered marker. A real wheel then
    # crosses the guide but leaves the marker on screen: it is not sufficient to
    # test only seeking a previously encountered marker entirely off screen.
    await target.evaluate("""node => {
      const top=document.querySelector('.app-header').getBoundingClientRect().bottom;
      const guide=top+Math.min(120,(innerHeight-top)*0.22);
      scrollBy(0,node.getBoundingClientRect().top-guide-90);
    }""")
    await target.hover()
    y = await page.evaluate("scrollY")
    await page.locator("#scroll-toggle").tap()
    await page.mouse.wheel(0, 150)
    await page.wait_for_function("y => scrollY > y+135", arg=y)
    crossed = await target.evaluate("""node => {
      const r=node.getBoundingClientRect();
      const top=document.querySelector('.app-header').getBoundingClientRect().bottom;
      return {top:r.top,bottom:r.bottom,header:top,
        guide:top+Math.min(120,(innerHeight-top)*0.22)};
    }""")
    assert crossed["top"] < crossed["guide"] and crossed["bottom"] > crossed["header"], (
        "Wheel fixture failed to cross the guide while leaving marker visible", crossed)
    trace = await raf_observe(page, 750)
    assert not any(item["hold"] for item in trace), (
        "Manual seek retroactively triggered an unencountered visible marker", crossed, trace)
    assert trace[-1]["y"] > trace[0]["y"] + 12, "Autoscroll did not continue after manual seek"
    await page.locator("#scroll-top").tap()
    await enter_hold(page, identity)
    # Font changes are not a manual seek. Browser layout anchoring may move Y,
    # but must not dismiss a manual hold or consume its encountered/run state.
    await set_range(page, "font", 48)
    await expect(page.locator("#break-hold")).to_be_visible()
    held(await raf_observe(page, 350), "Settings closes with hold paused", pressed="false")
    await page.locator("#scroll-toggle").tap()
    held(await raf_observe(page, 1350), "Changing font size cannot release a manual hold")
    await upcoming_visible(page, identity)
    await page.locator("#continue-scroll").tap()
    y = await page.evaluate("scrollY")
    await page.wait_for_function("y => scrollY > y+12", arg=y, timeout=2500)
    return {"detail": "Trusted wheel crosses an unseen marker while still visible without retroactive hold; Top rearms; Settings pauses and font reflow preserves manual hold through explicit Start until Continue",
            "manual_crossing": crossed}


async def automatic_hold_freeze(page, server):
    identity = await insert_fixture(page, seconds=2, auto=True)
    await set_range(page, "speed", 60)
    await enter_hold(page, identity)
    held(await raf_observe(page, 450), "Initial automatic hold")
    await page.locator("#scroll-toggle").tap()
    held(await raf_observe(page, 2300), "Pause freezes automatic duration", pressed="false")
    # Explicit visibility fixture: headless tabs are not reliably hidden.
    await page.evaluate("""() => {
      Object.defineProperty(document,'hidden',{configurable:true,value:true});
      document.dispatchEvent(new Event('visibilitychange'));
    }""")
    try:
        held(await raf_observe(page, 500), "Hidden paused hold", pressed="false")
    finally:
        await page.evaluate("""() => {
          delete document.hidden; document.dispatchEvent(new Event('visibilitychange'));
        }""")
    held(await raf_observe(page, 400), "Becoming visible cannot resume", pressed="false")
    start = time.monotonic()
    await page.locator("#scroll-toggle").tap()
    held(await raf_observe(page, 650), "Remaining automatic time was not consumed while paused")
    await expect(page.locator("#break-hold")).not_to_be_visible(timeout=3500)
    elapsed = time.monotonic() - start
    assert 0.8 <= elapsed <= 3.5, ("Unexpected approximate resume interval", elapsed)
    y = await page.evaluate("scrollY")
    await page.wait_for_function("y => scrollY > y+15", arg=y, timeout=2500)
    # Hide during an active hold too: no resume on visibility restoration.
    await page.locator("#scroll-top").tap()
    await enter_hold(page, identity)
    await page.evaluate("""() => {
      Object.defineProperty(document,'hidden',{configurable:true,value:true});
      document.dispatchEvent(new Event('visibilitychange'));
    }""")
    try:
        held(await raf_observe(page, 2250), "Hiding active hold pauses it", pressed="false")
    finally:
        await page.evaluate("""() => {
          delete document.hidden; document.dispatchEvent(new Event('visibilitychange'));
        }""")
    held(await raf_observe(page, 350), "Restoring active tab cannot restart", pressed="false")
    return {"detail": "Real RAF approximate automatic hold; explicit Pause freezes remaining duration; active/paused hidden fixtures cannot auto-resume", "resume_seconds": elapsed}


async def automatic_extension(page, server):
    identity = await insert_fixture(page, seconds=3, auto=True)
    await set_range(page, "speed", 60)
    await enter_hold(page, identity)
    held(await raf_observe(page, 1650), "Consume part of automatic hold")
    # ACK must add ten seconds to remaining time, NOT reset elapsed to 13 sec.
    async with delayed_action(page, "update_break") as gate:
        await page.locator("#extend-break").tap()
        await asyncio.wait_for(gate["committed"].wait(), 8)
        assert gate["status"] == 200
        held(await raf_observe(page, 250), "Extension awaiting actual ACK")
        acknowledged = time.monotonic()
        gate["release"].set()
        await ready(page)
        assert marker(await read_state(page), identity)["break_seconds"] == 13
        assert marker(Store(server.store.path).read(), identity)["break_seconds"] == 13
        held(await raf_observe(page, 9700), "Extension preserved across several real polls")
        await upcoming_visible(page, identity)
        await expect(page.locator("#break-hold")).not_to_be_visible(timeout=2800)
        elapsed = time.monotonic() - acknowledged
        assert 9.8 < elapsed < 12.5, ("Elapsed reset, early release or stalled hold", elapsed)
        assert len(gate["requests"]) == 1
    y = await page.evaluate("scrollY")
    await page.wait_for_function("y => scrollY > y+15", arg=y, timeout=2500)
    return {"detail": "3-second real-RAF hold +10 after committed ACK; continues after remaining+10, not a fresh 13; polling does not reset", "seconds_after_ack": elapsed}


async def extension_response_fences(page, server):
    identity = await insert_fixture(page, seconds=1)
    original = await read_state(page)
    duplicate = await http_action(page, "duplicate_song")
    await http_action(page, "update_song", {"title": SECOND})
    assert marker(duplicate, identity)["break_seconds"] == 1, "Fixture needs duplicate marker IDs"
    await http_action(page, "open_song", {"id": original["song_id"]})
    await reload_ready(page)
    await set_range(page, "speed", 60)
    await enter_hold(page, identity)
    # Another authenticated HTTP client switches songs while the original
    # committed extension response is in flight. No fake acceptState/API body.
    async with delayed_action(page, "update_break") as gate:
        await page.locator("#extend-break").tap()
        await asyncio.wait_for(gate["committed"].wait(), 8)
        assert gate["status"] == 200
        await http_action(page, "open_song", {"id": duplicate["song_id"]})
        gate["release"].set()
        await expect(page.locator("#performance-title")).to_have_text(SECOND, timeout=6500)
        await expect(page.locator("#break-hold")).not_to_be_visible()
        await expect(page.locator("#scroll-toggle")).to_have_attribute("aria-pressed", "false")
        assert marker(await read_state(page), identity)["break_seconds"] == 1
        assert len(gate["requests"]) == 1, "Stale extension was retried in another song"
    await open_song_ui(page, TITLE)
    assert marker(await read_state(page), identity)["break_seconds"] == 11
    await page.locator("#scroll-top").tap()
    await enter_hold(page, identity)
    async with delayed_action(page, "update_break", lose=True) as gate:
        await page.locator("#extend-break").tap()
        await asyncio.wait_for(gate["committed"].wait(), 8)
        gate["release"].set()
        await expect(page.locator("#save-status")).to_have_text("Change not confirmed")
        await raf_observe(page, 3400)
        await expect(page.locator("#break-hold")).to_be_visible()
        assert len(gate["requests"]) == 1, "Uncertain extension was automatically repeated"
    assert marker(Store(server.store.path).read(), identity)["break_seconds"] == 21
    await page.locator("#continue-scroll").tap()
    y = await page.evaluate("scrollY")
    await page.wait_for_function("y => scrollY > y+12", arg=y, timeout=2500)
    return "Committed delayed extension cannot affect duplicate marker in another song; song change clears hold; committed lost ACK is never retried; manual Continue recovers"


CHECKS = (
    backend_contracts, touch_controls_and_library, break_crud, draft_response_fences,
    manual_hold, manual_seek_and_reflow, automatic_hold_freeze, automatic_extension,
    extension_response_fences,
)


async def run(selected):
    results = []
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            for check in CHECKS:
                if selected and check.__name__ not in selected:
                    continue
                errors, forbidden, dialogs, requests = [], [], [], []
                started = time.monotonic()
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
                                        or url.path.startswith(("/api/chat", "/api/live/", "/api/lyrics/"))
                                        or url.path.startswith(("/api/agent/login", "/api/agent/logout"))):
                                    forbidden.append(url.path)
                                    await route.abort()
                                else:
                                    await route.continue_()
                            await context.route("**/*", local_only)
                            page = await context.new_page()
                            page.set_default_timeout(8000)
                            page.on("pageerror", lambda error: errors.append(str(error)))
                            page.on("request", lambda request: requests.append(request.post_data_json)
                                    if urlsplit(request.url).path == "/api/actions"
                                    and request.method == "POST" else None)

                            async def dismiss(dialog):
                                dialogs.append(dialog.type)
                                await dialog.dismiss()
                            page.on("dialog", dismiss)
                            await page.goto(base + "/?access=" + server.access)
                            await ready(page)
                            await http_action(page, "restore_document", {"document": document()})
                            await reload_ready(page)
                            assert len(lines(await read_state(page))) == 120
                            detail = await asyncio.wait_for(check(page, server), timeout=100)
                            assert not errors, errors
                            assert not forbidden, ("Unexpected external/provider request", forbidden)
                            assert not dialogs, ("Unexpected native dialog", dialogs)
                            results.append({"check": check.__name__, "result": "pass",
                                            "detail": detail, "seconds": round(time.monotonic() - started, 2)})
                        finally:
                            await context.close()
                except Exception as error:
                    results.append({
                        "check": check.__name__, "result": "fail",
                        "error": f"{type(error).__name__}: {error}",
                        "traceback": traceback.format_exc(), "javascript_errors": errors,
                        "forbidden_requests": forbidden, "dialogs": dialogs,
                        "browser_action_requests": requests,
                        "seconds": round(time.monotonic() - started, 2),
                    })
        finally:
            await browser.close()
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--static-from", type=Path)
    parser.add_argument("--checks", help="Comma-separated check names (default: all)")
    args = parser.parse_args()
    selected = set(args.checks.split(",")) if args.checks else set()
    unknown = selected - {check.__name__ for check in CHECKS}
    if unknown:
        parser.error(f"Unknown checks: {sorted(unknown)}")
    with static_snapshot(args.static_from) as evidence:
        results = asyncio.run(run(selected))
    passed = bool(results) and all(item["result"] == "pass" for item in results)
    print(json.dumps({
        "result": "pass" if passed else "fail",
        "qualification": "stable UI snapshot" if evidence["stable"] else "PROVISIONAL: source UI changed",
        "boundary": "Installed Chromium + authenticated loopback AppServer + temporary SQLite; 120 original synthetic lines",
        "static": evidence, "checks": results,
        "fixtures": ["native range input/change", "DOM-measured viewport baselines",
                     "real RAF observers (no accelerated clock)",
                     "explicit document.hidden + visibilitychange",
                     "delayed/lost response AFTER one actual HTTP commit"],
        "provider_calls": 0,
        "limits": "Headless Chromium touch, not physical iPad/WebKit or musical timing. No screenshots/pixel-inspection claim.",
    }, indent=2))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())