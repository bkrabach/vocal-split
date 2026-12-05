"""Responsive toolbar through installed Chromium, touch, HTTP and temporary SQLite.

Run with PYTHONPATH=. <existing-venv>/bin/python tests/toolbar_smoke.py.
No providers, sign-in, microphone, external requests or production data. Native
range taps test actual UI saves; labelled DOM event fixtures test gesture races.
"""
import asyncio
import json
from urllib.parse import urlsplit

from playwright.async_api import async_playwright, expect

from rehearsal_polish_smoke import (
    frames, http_action, original_document, ready, read_state, set_input,
    temporary_server, ui_action,
)


async def check(page, server):
    checks, geometry = [], []
    first = (await read_state(page))["song_id"]
    await http_action(page, "restore_document", {"document": original_document()})
    second = (await http_action(page, "new_song", {"title": "Original toolbar B"}))["song_id"]
    await http_action(page, "open_song", {"id": first})
    await page.reload()
    await ready(page)
    await page.locator("#scroll-speed").evaluate("n => { window.toolbarRange = n; }")
    for width, height in [(768, 1024), (1024, 768), (1440, 900), (390, 844),
                          (767, 900), (768, 1024), (701, 900), (700, 900), (320, 844)]:
        await page.set_viewport_size({"width": width, "height": height})
        await page.wait_for_function("""() => {
          const input = document.querySelector('#scroll-speed');
          return input.closest(innerWidth >= 768 ? '#speed-inline-host' : '#speed-dialog-host')
            && document.querySelector('#stage-more').open === (innerWidth > 700);
        }""")
        await frames(page)
        layout = await page.evaluate("""() => {
          const ids=['mode-performance','mode-assignment','scroll-toggle','open-setup'];
          if(innerWidth>700) ids.push('scroll-top','previous-song','next-song','open-assistant');
          if(innerWidth>=768) ids.push('speed-decrease','scroll-speed','speed-increase');
          else if(innerWidth>700) ids.push('speed-control');
          const boxes=ids.map(id=>{const r=document.getElementById(id).getBoundingClientRect();
            return {id,x:r.x,y:r.y,w:r.width,h:r.height,right:r.right};});
          return {width:innerWidth,boxes,height:document.querySelector('.app-header').getBoundingClientRect().height,
            overflow:document.documentElement.scrollWidth>innerWidth,
            identical:window.toolbarRange===document.querySelector('#scroll-speed'),
            single:document.querySelectorAll('#scroll-speed').length};
        }""")
        assert layout["single"] == 1 and layout["identical"], layout
        assert not layout["overflow"] and layout["height"] <= 65, layout
        for box in layout["boxes"]:
            assert box["w"] >= 44 and box["h"] >= 44 and box["x"] >= 0 and box["right"] <= width, layout
        assert len({round(box["y"]) for box in layout["boxes"]}) == 1, layout
        boxes = sorted(layout["boxes"], key=lambda box: box["x"])
        assert all(a["right"] <= b["x"] for a, b in zip(boxes, boxes[1:])), layout
        if width >= 768:
            slider = next(box for box in boxes if box["id"] == "scroll-speed")
            assert slider["w"] >= (110 if width == 768 else 200), layout
            await expect(page.locator("#speed-control")).not_to_be_visible()
        if width in (768, 1024, 1440, 390):
            await page.screenshot(path=f"/tmp/vocal-toolbar-{width}.png")
        geometry.append(layout)
    checks.append("320/390/700/701/767/768/1024/1440: one row, 44px targets, nonoverlap; same single input across threshold")

    await page.set_viewport_size({"width": 768, "height": 1024})
    await expect(page.locator("#scroll-speed")).to_be_visible()
    # A real touch tap on the native range performs input/change and persists.
    box = await page.locator("#scroll-speed").bounding_box()
    revision = (await read_state(page))["revision"]
    changed, sent = await ui_action(page, "update_settings", lambda: page.locator("#scroll-speed").tap(
        position={"x": box["width"] * .25, "y": box["height"] / 2}))
    assert 1 <= changed["scroll_speed"] < 30, changed["scroll_speed"]
    assert sent["args"] == {"scroll_speed": changed["scroll_speed"]}, sent
    assert server.store.read()["revision"] == revision + 1, "Range tap saved more than once"
    await ui_action(page, "update_settings", lambda: set_input(page, "#scroll-speed", 1))
    await ui_action(page, "update_settings", lambda: page.locator("#speed-increase").tap())
    assert server.store.read()["scroll_speed"] == 2
    await ui_action(page, "update_settings", lambda: page.locator("#speed-decrease").tap())
    assert server.store.read()["scroll_speed"] == 1
    await page.locator("#speed-full-range").check()
    await ui_action(page, "update_settings", lambda: set_input(page, "#scroll-speed", 120))
    # The saved-high-value guard intentionally restores checked state.
    await page.locator("#speed-full-range").tap()
    await expect(page.locator("#speed-full-range")).to_be_checked()
    await expect(page.locator("#scroll-speed")).to_have_value("120")
    await page.reload()
    await ready(page)
    await expect(page.locator("#scroll-speed")).to_have_attribute("max", "120")
    await expect(page.locator("#scroll-speed")).to_have_value("120")
    checks.append("Trusted range tap saves once via HTTP/SQLite; +/- fine control 1↔2 inline; full120 survives common-range guard and reload")

    await page.set_viewport_size({"width": 390, "height": 844})
    await page.locator("#stage-more summary").tap()
    await page.locator("#speed-control").tap()
    await expect(page.locator("#speed-dialog")).to_be_visible()
    await expect(page.locator("#speed-control")).to_have_attribute("aria-expanded", "true")
    await ui_action(page, "update_settings", lambda: set_input(page, "#scroll-speed", 35))
    await page.locator("#scroll-speed").focus()
    await page.set_viewport_size({"width": 768, "height": 1024})
    await expect(page.locator("#speed-dialog")).not_to_be_visible()
    await expect(page.locator("#scroll-speed")).to_be_focused()
    await expect(page.locator("#speed-control")).to_have_attribute("aria-expanded", "false")
    await page.set_viewport_size({"width": 767, "height": 1024})
    await expect(page.locator("#speed-control")).to_be_focused()
    await page.locator("#speed-control").tap()
    await page.keyboard.press("Escape")
    await expect(page.locator("#speed-control")).to_be_focused()
    await page.set_viewport_size({"width": 1024, "height": 768})
    await expect(page.locator("#scroll-speed")).to_be_focused()
    await page.set_viewport_size({"width": 390, "height": 844})
    await expect(page.locator("#stage-more summary")).to_be_focused()
    await expect(page.locator("#stage-more summary")).to_be_visible()
    checks.append("Phone More → speed dialog saves; resize closes modal and keeps usable focus, reverse crossover/Escape restore fallback focus")
    # Repeated native focus/blur events must not cache the hidden trigger during
    # restoration and override the actual slider focus on the following resize.
    focus_revision = (await read_state(page))["revision"]
    for cycle in range(20):
        await page.locator("#stage-more summary").tap()
        await page.locator("#speed-control").tap()
        await page.locator("#scroll-speed").focus()
        await page.set_viewport_size({"width": 768, "height": 1024})
        await expect(page.locator("#speed-dialog")).not_to_be_visible()
        await expect(page.locator("#scroll-speed")).to_be_focused()
        await page.set_viewport_size({"width": 767, "height": 1024})
        await expect(page.locator("#speed-control")).to_be_focused()
        await page.locator("#speed-control").tap()
        await page.keyboard.press("Escape")
        await expect(page.locator("#speed-control")).to_be_focused()
        await page.set_viewport_size({"width": 1024, "height": 768})
        await expect(page.locator("#scroll-speed")).to_be_focused()
        await page.set_viewport_size({"width": 390, "height": 844})
        await expect(page.locator("#stage-more summary")).to_be_focused()
        assert await page.evaluate("document.activeElement !== document.body"), cycle
    assert (await read_state(page))["revision"] == focus_revision
    checks.append("20 sequential native-focus cycles 390→768→767→Escape→1024→390: usable focus at every crossover, no body focus or writes")
    await page.set_viewport_size({"width": 768, "height": 1024})

    # Library still starts on Songs; font is directly in Settings, not the header.
    await page.locator("#open-setup").tap()
    await expect(page.locator("#library-panel-songs")).to_be_visible()
    await page.get_by_role("button", name="Open Original toolbar B", exact=True).tap()
    await expect(page.locator("#scroll-speed")).to_have_value("24")
    await ui_action(page, "update_settings", lambda: page.locator("#speed-increase").tap())
    assert server.store.read()["scroll_speed"] == 25
    await page.locator("#open-setup").tap()
    await page.get_by_role("button", name="Open Original rehearsal polish", exact=True).tap()
    await expect(page.locator("#scroll-speed")).to_have_value("35")
    # Start A gesture, move layout twice, then navigate to B before release.
    await page.locator("#scroll-speed").evaluate("""n => {
      n.value='39'; n.dispatchEvent(new Event('input',{bubbles:true}));
    }""")
    await page.set_viewport_size({"width": 767, "height": 1024})
    await page.set_viewport_size({"width": 768, "height": 1024})
    changed = await http_action(page, "open_song", {"id": second})
    await page.evaluate("doc => window.VocalSplit.acceptState(doc)", changed)
    await page.locator("#scroll-speed").evaluate("""n => {
      n.value='55'; n.dispatchEvent(new Event('input',{bubbles:true}));
      n.dispatchEvent(new Event('change',{bubbles:true}));
    }""")
    await expect(page.locator("#notice")).to_contain_text("song changed")
    await expect(page.locator("#scroll-speed")).to_have_value("25")
    assert server.store.read()["scroll_speed"] == 25
    changed = await http_action(page, "open_song", {"id": first})
    await page.evaluate("doc => window.VocalSplit.acceptState(doc)", changed)
    await expect(page.locator("#scroll-speed")).to_have_value("35")
    # Same-song stale revision is separately fenced by real HTTP 409.
    await page.locator("#scroll-speed").evaluate("n => { n.value='44'; n.dispatchEvent(new Event('input',{bubbles:true})); }")
    changed = await http_action(page, "update_song", {"artist": "Newer revision"})
    await page.evaluate("doc => window.VocalSplit.acceptState(doc)", changed)
    async with page.expect_response(lambda r: r.url.endswith('/api/actions') and r.status == 409):
        await page.locator("#scroll-speed").dispatch_event("change")
    await expect(page.locator("#scroll-speed")).to_have_value("35")
    assert server.store.read()["scroll_speed"] == 35
    checks.append("A35/B25 independently read back; crossover midgesture cannot rebind to B; same-song stale revision conflicts without saving")

    # A real marker after 25 lines makes font reflow move anchored scrollY.
    doc = await read_state(page)
    doc["sections"][0]["lines"].insert(25, {
        "id": "toolbar-break", "text": "Original instrumental", "vocalist_ids": [],
        "break_seconds": 1, "break_auto_resume": False,
    })
    await http_action(page, "restore_document", {"document": doc})
    await page.reload()
    await ready(page)
    await page.locator(".break-marker").evaluate("""n => {
      const header=document.querySelector('.app-header').getBoundingClientRect().bottom;
      scrollTo(0,scrollY+n.getBoundingClientRect().top-header-122);
    }""")
    await page.locator("#scroll-toggle").tap()
    await expect(page.locator("#break-hold")).to_be_visible()
    before = await page.evaluate("scrollY")
    await page.mouse.move(350, 700)
    await page.mouse.wheel(0, 1)
    await page.locator("#open-setup").tap()
    await page.locator("#library-tab-settings").tap()
    await expect(page.locator("#font-settings")).to_be_visible()
    assert await page.locator(".app-header #font-control, #font-dialog").count() == 0
    await ui_action(page, "update_settings", lambda: page.locator("#font-increase").tap())
    assert server.store.library()["settings"]["font_size"] == 36
    await page.locator('[data-close="setup-dialog"]').tap()
    await frames(page, 8)
    await expect(page.locator("#break-hold")).to_be_visible()
    # Opening Library intentionally pauses playback but must not release the hold.
    await expect(page.locator("#scroll-toggle")).to_have_attribute("aria-pressed", "false")
    after = await page.evaluate("scrollY")
    assert abs(after - before) > 24, (before, after)
    await page.locator("#scroll-toggle").tap()
    await frames(page, 80)
    await expect(page.locator("#break-hold")).to_be_visible()
    assert abs(await page.evaluate("scrollY") - after) <= 2
    await ui_action(page, "update_break", lambda: page.locator("#extend-break").tap())
    assert next(line for section in server.store.read()["sections"] for line in section["lines"]
                if line["id"] == "toolbar-break")["break_seconds"] == 11
    await page.locator("#continue-scroll").tap()
    await page.wait_for_function("y => scrollY > y+3", arg=after)
    await page.locator("#scroll-top").tap()
    await expect(page.locator("#scroll-toggle")).to_have_attribute("aria-pressed", "false")
    assert await page.evaluate("scrollY") == 0
    checks.append("Settings font+ saves global36 and real anchored reflow >24px preserves manual hold; Library pauses, restart still holds; +10 and Continue work; Top stops at0")

    icons = await page.locator("#scroll-top, #open-assistant, #open-setup").evaluate_all("""nodes => nodes.map(n=>({
      id:n.id,label:n.getAttribute('aria-label'),title:n.title,
      count:n.querySelectorAll('svg').length,width:n.querySelector('svg').getBoundingClientRect().width,
      stroke:getComputedStyle(n.querySelector('svg')).strokeWidth,text:n.textContent.trim()
    }))""")
    assert all(i["label"] and i["title"] and i["count"] == 1 and i["width"] == 24
               and i["stroke"] == "2px" and not i["text"] for i in icons), icons
    await page.evaluate("window.VocalSplit.setLiveActive(true)")
    await expect(page.locator("#open-assistant")).to_have_attribute("aria-label", "Live active / Chat")
    assert await page.locator("#open-assistant svg").count() == 1
    await page.evaluate("window.VocalSplit.setLiveActive(false)")
    await page.locator("#open-assistant").tap()
    await expect(page.locator("#assistant-dialog")).to_be_visible()
    await expect(page.locator("#start-live")).to_be_visible()
    await page.locator('[data-close="assistant-dialog"]').tap()
    await ui_action(page, "update_settings", lambda: page.locator("#mode-assignment").tap())
    await expect(page.locator("#speed-inline-host")).not_to_be_visible()
    await ui_action(page, "update_settings", lambda: page.locator("#mode-performance").tap())
    await page.evaluate("scrollTo(0,1400)")
    await frames(page)
    assert await page.locator(".app-header").evaluate("n => n.getBoundingClientRect().top") == 0
    measured = await page.locator(".app-header").evaluate("n => n.getBoundingClientRect().height")
    configured = await page.evaluate("parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--header-height'))")
    assert measured == configured
    await page.reload()
    await ready(page)
    assert await page.locator("#font-size").input_value() == "36"
    checks.append("24px stroke2 SVGs remain icon-only through Live bridge state; labelled/titled Chat and Settings work; assignment/return, pinned measured header and font reload")
    return {"checks": checks, "geometry": geometry, "icons": icons,
            "screenshots": [f"/tmp/vocal-toolbar-{w}.png" for w in (768, 1024, 1440, 390)]}


async def run():
    errors, forbidden = [], []
    with temporary_server() as server:
        base = f"http://127.0.0.1:{server.server_address[1]}"
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            context = await browser.new_context(base_url=base, viewport={"width": 768, "height": 1024},
                                                has_touch=True, service_workers="block")
            try:
                async def local_only(route):
                    url = urlsplit(route.request.url)
                    if f"{url.scheme}://{url.netloc}" != base or url.path.startswith(("/api/chat", "/api/live/", "/api/lyrics/")):
                        forbidden.append(route.request.url)
                        await route.abort()
                    else:
                        await route.continue_()
                await context.route("**/*", local_only)
                page = await context.new_page()
                page.set_default_timeout(8000)
                page.on("pageerror", lambda error: errors.append(str(error)))
                await page.goto(base + "/?access=" + server.access)
                await ready(page)
                result = await check(page, server)
                assert not errors and not forbidden, (errors, forbidden)
                print(json.dumps({"result": "pass", "boundary": "real Chromium touch + temporary HTTP/SQLite",
                                  "fixtures": "DOM input/change only for edge values and races; Live indicator boolean (no connection)",
                                  "javascript_errors": errors, "forbidden_requests": forbidden, **result}, indent=2))
            finally:
                await context.close()
                await browser.close()


if __name__ == "__main__":
    asyncio.run(run())
