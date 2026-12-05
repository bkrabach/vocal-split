"""Touch stage/library/scroll-hold checks in real Chromium and temporary SQLite.

All lyrics are synthetic originals. No production data, providers or microphone.
Run with PYTHONPATH=. <existing-venv>/bin/python tests/performance_stage_smoke.py.
"""
import asyncio
import json
import tempfile
import threading

from playwright.async_api import async_playwright, expect
from vocal_split.server import AppServer


async def check(server, first, second):
    base = f"http://127.0.0.1:{server.server_address[1]}"
    checks, errors = [], []

    def act(name, args):
        return server.store.act(name, args, server.store.read()["revision"])

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page(viewport={"width": 768, "height": 1024}, has_touch=True)
        page.on("pageerror", lambda error: errors.append(str(error)))

        async def accept(doc):
            await page.evaluate("doc => window.VocalSplit.acceptState(doc)", doc)

        async def settled():
            await expect(page.locator("#mode-performance")).to_be_enabled()
            await expect(page.locator("#save-status")).to_have_text("All changes saved")

        async def wait_frames(ms):
            await page.evaluate("""ms => new Promise(resolve => {
              const start = performance.now();
              function frame(now) { if(now-start>=ms) resolve(); else requestAnimationFrame(frame); }
              requestAnimationFrame(frame);
            })""", ms)

        async def near_break():
            await page.locator("#scroll-top").tap()
            await page.locator(".break-marker").evaluate("""node => {
              const header = document.querySelector('.app-header').getBoundingClientRect().bottom;
              window.scrollTo(0, window.scrollY + node.getBoundingClientRect().top - header - 122);
            }""")

        async def set_hold(seconds, auto):
            doc = server.store.read()
            line = next(line for section in doc["sections"] for line in section["lines"] if "break_seconds" in line)
            await accept(act("update_break", {"id": line["id"], "seconds": seconds, "auto_resume": auto}))
            return line["id"]

        await page.goto(base + "/?access=" + server.access)
        await settled()
        for width, height in [(768, 1024), (1024, 768), (390, 844)]:
            await page.set_viewport_size({"width": width, "height": height})
            await page.wait_for_function("() => document.getElementById('stage-more').open === (innerWidth > 700)")
            geometry = await page.evaluate("""() => {
              const ids = innerWidth>=768
                ? ['mode-performance','mode-assignment','scroll-toggle','scroll-top','speed-decrease','scroll-speed','speed-increase','previous-song','next-song','open-assistant','open-setup']
                : ['mode-performance','mode-assignment','scroll-toggle','open-setup'];
              return {overflow:document.documentElement.scrollWidth>innerWidth,
                header:document.querySelector('.app-header').getBoundingClientRect().height,
                controls:ids.map(id=>{const r=document.getElementById(id).getBoundingClientRect();
                  return {id,x:r.x,y:r.y,w:r.width,h:r.height,right:r.right}})};
            }""")
            assert not geometry["overflow"], geometry
            assert geometry["header"] <= 65, geometry
            for box in geometry["controls"]:
                assert box["w"] >= 44 and box["h"] >= 44 and box["x"] >= 0 and box["right"] <= width, geometry
            assert len({round(box["y"]) for box in geometry["controls"]}) == 1, geometry
            if width == 390:
                assert not await page.locator("#scroll-top").is_visible()
                await page.locator("#stage-more summary").tap()
                await expect(page.locator("#scroll-top")).to_be_visible()
                await page.locator("#stage-more summary").tap()
        checks.append("768/1024 iPad chrome stays one row; 390 phone overflow menu; all stage targets >=44px and no horizontal overflow")
        await page.set_viewport_size({"width": 768, "height": 1024})
        await page.locator("#open-setup").tap()
        await page.locator("#library-tab-settings").tap()
        await expect(page.locator("#library-panel-settings > #font-settings")).to_be_visible()
        await expect(page.locator("#font-full-range")).to_be_checked()
        await expect(page.locator("#font-size")).to_have_value("70")
        await page.locator("#font-size").fill("34")
        await page.locator("#font-size").dispatch_event("change")
        await settled()
        await page.locator("#font-full-range").uncheck()
        await expect(page.locator("#font-size")).to_have_attribute("max", "48")
        await page.locator("#font-increase").tap()
        await settled()
        assert server.store.library()["settings"]["font_size"] == 36
        await page.locator('[data-close="setup-dialog"]').tap()
        await expect(page.locator("#speed-inline-host #scroll-speed")).to_be_visible()
        await expect(page.locator("#speed-full-range")).to_be_checked()
        await expect(page.locator("#scroll-speed")).to_have_value("90")
        await page.locator("#scroll-speed").fill("24")
        await page.locator("#scroll-speed").dispatch_event("change")
        await settled()
        await page.locator("#speed-full-range").uncheck()
        await page.locator("#speed-decrease").tap()
        await settled()
        assert server.store.read()["scroll_speed"] == 23
        checks.append("High saved values restored without clamping; common-range sliders and one-handed +/- save global size/per-song speed")

        await page.locator("#open-setup").tap()
        await page.locator("#library-tab-songs").tap()
        await expect(page.locator("#library-panel-songs")).to_be_visible()
        await page.locator("#library-filter").fill("synthetic b")
        await expect(page.locator("#song-library .library-song")).to_have_count(1)
        await page.get_by_role("button", name="Open Synthetic B", exact=True).tap()
        await expect(page.locator("#setup-dialog")).not_to_be_visible()
        await expect(page.locator("#performance-title")).to_have_text("Synthetic B")
        await expect(page.locator("#mode-performance")).to_have_attribute("aria-pressed", "true")
        await expect(page.locator("#font-size")).to_have_value("36")
        await expect(page.locator("#scroll-speed")).to_have_value("24")
        await page.locator("#open-setup").tap()
        await page.locator("#library-filter").fill("")
        await page.get_by_role("button", name="Open Synthetic A", exact=True).tap()
        await expect(page.locator("#setup-dialog")).not_to_be_visible()
        await expect(page.locator("#scroll-speed")).to_have_value("23")
        await page.locator("#open-setup").tap()
        await page.locator("#library-tab-setlists").tap()
        await page.locator("#setlist-name").fill("Original stage set")
        await page.locator("#create-setlist button").tap()
        await expect(page.locator("#setlist-editor")).to_be_visible()
        await page.locator("#setlist-add-song").select_option(first)
        await settled()
        await page.locator("#setlist-add-song").select_option(second)
        await settled()
        await page.get_by_role("button", name="Move Synthetic B up", exact=True).tap()
        await settled()
        await expect(page.locator("#setup-dialog")).to_be_visible()
        await page.locator("#setlist-rename").fill("Edited stage set")
        await page.locator("#finish-setlist").tap()
        await expect(page.locator("#setup-dialog")).not_to_be_visible()
        assert server.store.library()["setlists"][0]["song_ids"] == [second, first]
        await page.locator("#open-setup").tap()
        await page.locator("#setlist-rename").fill("Keep failed draft")

        async def fail(route):
            await route.fulfill(status=503, json={"error": "Synthetic save failure"})

        await page.route("**/api/actions", fail)
        await page.locator("#finish-setlist").tap()
        await expect(page.locator("#finish-setlist")).to_be_enabled()
        await expect(page.locator("#setlist-rename")).to_have_value("Keep failed draft")
        await expect(page.locator("#library-status")).to_contain_text("draft is kept")
        await page.unroute("**/api/actions", fail)
        # A response arriving after new typing may save A, but must retain draft B.
        started, gate = asyncio.Event(), asyncio.Event()

        async def delay(route):
            response = await route.fetch()
            started.set()
            await gate.wait()
            await route.fulfill(response=response)

        await page.route("**/api/actions", delay)
        await page.locator("#setlist-rename").fill("Submitted A")
        await page.locator("#finish-setlist").tap()
        await asyncio.wait_for(started.wait(), 5)
        await page.locator("#setlist-rename").fill("Newer B")
        gate.set()
        await expect(page.locator("#finish-setlist")).to_be_enabled()
        await expect(page.locator("#setlist-rename")).to_have_value("Newer B")
        await expect(page.locator("#setup-dialog")).to_be_visible()
        await page.unroute("**/api/actions", delay)
        await page.locator("#finish-setlist").tap()
        await expect(page.locator("#setup-dialog")).not_to_be_visible()
        await page.locator("#open-setup").tap()
        await page.locator("#setlist-overview [data-use-setlist]").tap()
        await expect(page.locator("#setup-dialog")).not_to_be_visible()
        checks.append("Song title/artist filter and Open return to sheet without mode switch; setlist edit/reorder/Done/Use, failed save and newer typing protected")

        await page.locator("#mode-assignment").tap()
        await settled()
        assert await page.locator(".sheet-guidance").count() == 0
        assert "Tap adjacent lines" not in await page.locator("body").inner_text()
        # Put the marker well down the song: font-size changes then cause real
        # Chromium scroll anchoring, unlike a marker near the document top.
        line_id = server.store.read()["sections"][0]["lines"][24]["id"]
        await page.locator(f'[data-add-break-after="{line_id}"]').tap()
        await expect(page.locator("#break-auto-resume")).not_to_be_checked()
        await page.locator("#break-seconds").fill("1")
        await page.locator("#save-break").tap()
        await expect(page.locator("#break-dialog")).not_to_be_visible()
        marker_id = next(line["id"] for line in server.store.read()["sections"][0]["lines"] if "break_seconds" in line)
        await page.locator(f'[data-line-id="{marker_id}"]').tap()
        await expect(page.locator("#apply-assignment")).to_be_disabled()
        await expect(page.locator("#split-line")).to_be_disabled()
        await expect(page.locator(f'[data-line-split="{marker_id}"]')).to_have_count(0)
        await page.locator(f'[data-break-edit="{marker_id}"]').tap()
        await page.locator("#break-label").fill("Original instrumental")
        await page.locator("#save-break").tap()
        await expect(page.locator("#break-dialog")).not_to_be_visible()
        await page.locator(f'[data-break-remove="{marker_id}"]').tap()
        await settled()
        await expect(page.locator(".break-marker")).to_have_count(0)
        await page.locator("#undo").tap()
        await settled()
        await expect(page.locator(".break-marker")).to_have_count(1)
        await page.locator("#mode-performance").tap()
        await settled()
        checks.append("Assignment guidance row removed; break insert/edit/remove/undo through real fenced HTTP; no assign/split actions on a break")

        await near_break()
        await page.locator("#scroll-toggle").tap()
        await expect(page.locator("#break-hold")).to_be_visible()
        before = await page.evaluate("window.scrollY")
        await wait_frames(1300)
        assert abs(await page.evaluate("window.scrollY") - before) < 2
        assert "sec" not in await page.locator("#break-hold>span").inner_text()
        marker = await page.locator(".break-marker").bounding_box()
        next_line = await page.locator(".break-marker + .lyric-entry").bounding_box()
        assert marker["y"] > 120 and next_line["y"] + next_line["height"] < 1024
        # A tiny recent user gesture must not misclassify the following Font+
        # layout movement as continued seeking.
        await page.mouse.move(380, 700)
        await page.mouse.wheel(0, 1)
        await page.locator("#open-setup").tap()
        await expect(page.locator("#scroll-toggle")).to_have_attribute("aria-pressed", "false")
        await page.locator("#library-tab-settings").tap()
        await page.locator("#font-increase").tap()
        await settled()
        await page.locator('[data-close="setup-dialog"]').tap()
        await expect(page.locator("#break-hold")).to_be_visible()
        await expect(page.locator("#scroll-toggle")).to_have_attribute("aria-pressed", "false")
        # Settings pauses playback. Explicit Start must resume the retained hold,
        # not clear it or restart motion past the marker.
        await page.locator("#scroll-toggle").tap()
        await wait_frames(300)
        resized_y = await page.evaluate("window.scrollY")
        resized_marker = await page.locator(".break-marker").bounding_box()
        assert abs(resized_y - before) > 24, (before, resized_y)  # Actual layout anchoring occurred.
        assert 120 < resized_marker["y"] < 260, (marker, resized_marker)
        await expect(page.locator("#break-hold")).to_be_visible()
        await expect(page.locator("#scroll-toggle")).to_have_attribute("aria-pressed", "true")
        await wait_frames(1200)
        assert abs(await page.evaluate("window.scrollY") - resized_y) < 2
        await expect(page.locator("#break-hold")).to_be_visible()
        before = resized_y
        checks.append("Real Chromium after 25 lines: Settings pauses playback; Font+ anchors scrollY by >24px but keeps the manual hold and visible marker through explicit Start, even after a small recent wheel gesture; no motion without Continue")
        await page.locator("#extend-break").tap()
        await settled()
        assert next(line for line in server.store.read()["sections"][0]["lines"] if "break_seconds" in line)["break_seconds"] == 11
        await expect(page.locator("#break-hold")).to_be_visible()
        await accept(server.store.read())  # Same content cannot reset/retrigger.
        await page.locator("#continue-scroll").tap()
        await expect(page.locator("#break-hold")).not_to_be_visible()
        await page.wait_for_function("y => window.scrollY > y + 3", arg=before)
        await page.locator("#scroll-toggle").tap()
        checks.append("Manual default holds beyond stored duration, upcoming lyrics visible, +10 persists, same-state poll stable, Continue resumes without cue/countdown")

        await set_hold(1, True)
        await near_break()
        await page.locator("#scroll-toggle").tap()
        await expect(page.locator("#break-hold")).to_be_visible()
        before = await page.evaluate("window.scrollY")
        await expect(page.locator("#break-hold")).not_to_be_visible(timeout=2500)
        await page.wait_for_function("y => window.scrollY > y + 3", arg=before)
        await page.locator("#scroll-toggle").tap()
        checks.append("Explicit 1-second automatic hold runs in real Chromium monotonic frames and quietly resumes")

        await set_hold(1, True)
        await near_break()
        await page.locator("#scroll-toggle").tap()
        await expect(page.locator("#break-hold")).to_be_visible()
        await page.locator("#scroll-toggle").tap()
        await wait_frames(1200)
        await expect(page.locator("#break-hold")).to_be_visible()
        await page.locator("#scroll-toggle").tap()
        await expect(page.locator("#break-hold")).not_to_be_visible(timeout=2500)
        await page.locator("#scroll-toggle").tap()
        await set_hold(1, True)
        await near_break()
        await page.locator("#scroll-toggle").tap()
        await expect(page.locator("#break-hold")).to_be_visible()
        await page.locator("#extend-break").tap()
        await settled()
        await wait_frames(1300)
        await expect(page.locator("#break-hold")).to_be_visible()
        await page.mouse.move(380, 25)  # Wheel over pinned chrome still scrolls the sheet.
        await page.mouse.wheel(0, 180)
        await expect(page.locator("#break-hold")).not_to_be_visible()
        await wait_frames(200)
        await expect(page.locator("#break-hold")).not_to_be_visible()
        await page.locator("#scroll-toggle").tap()
        checks.append("Pause freezes auto hold; +10 extends active auto hold after save; seek cancels once without retrigger")
        await set_hold(1, False)
        await page.locator("#scroll-top").tap()
        await page.locator(".break-marker").evaluate("""node => {
          window.scrollTo(0, window.scrollY + node.getBoundingClientRect().top - 700);
        }""")
        await page.locator("#scroll-toggle").tap()
        await expect(page.locator("#break-hold")).not_to_be_visible()
        await page.mouse.move(380, 25)
        await page.mouse.wheel(0, 589)
        await page.wait_for_function("""() => {
          const r=document.querySelector('.break-marker').getBoundingClientRect();
          const top=document.querySelector('.app-header').getBoundingClientRect().bottom;
          return r.top>top && r.top<top+120;
        }""")
        skipped_y = await page.evaluate("window.scrollY")
        await wait_frames(500)
        await expect(page.locator("#break-hold")).not_to_be_visible()
        await page.wait_for_function("y => window.scrollY > y + 3", arg=skipped_y)
        await page.locator("#scroll-toggle").tap()
        checks.append("Trusted wheel over pinned chrome clears an old hold and passes an unseen visible marker across the guide without a retroactive hold")
        await page.locator("#scroll-top").tap()
        await page.locator(".break-marker").evaluate("""node => {
          window.scrollTo(0, window.scrollY + node.getBoundingClientRect().top - 1000);
        }""")
        await page.locator("#scroll-toggle").tap()
        await page.locator("#scroll-toggle").focus()
        await page.keyboard.press("PageDown")
        await page.wait_for_function("""() => {
          const r=document.querySelector('.break-marker').getBoundingClientRect();
          const top=document.querySelector('.app-header').getBoundingClientRect().bottom;
          return r.top>top && r.top<top+120;
        }""")
        skipped_y = await page.evaluate("window.scrollY")
        await wait_frames(500)
        await expect(page.locator("#break-hold")).not_to_be_visible()
        await page.wait_for_function("y => window.scrollY > y + 3", arg=skipped_y)
        await page.locator("#scroll-toggle").tap()
        checks.append("PageDown with Start/Pause button focused crosses the guide while marker remains visible; no retroactive hold")
        # Controlled RAF advances small monotonic frames, never a huge stalled-frame
        # jump. This distinguishes adding remaining time from restarting a hold.
        await set_hold(5, True)
        await near_break()
        await page.evaluate("""() => {
          const callbacks = new Map(); let id = 0, now = performance.now();
          window.__realRAF = window.requestAnimationFrame;
          window.__realCancelRAF = window.cancelAnimationFrame;
          window.requestAnimationFrame = callback => { callbacks.set(++id, callback); return id; };
          window.cancelAnimationFrame = key => callbacks.delete(key);
          window.__advanceStage = ms => {
            for (let elapsed=0; elapsed<ms; elapsed+=100) {
              now+=100; const batch=[...callbacks.values()]; callbacks.clear();
              batch.forEach(callback => callback(now));
            }
          };
        }""")
        await page.locator("#scroll-toggle").dispatch_event("click")
        await page.evaluate("window.__advanceStage(300)")
        # Marker starts just below guide; put it just above without a seek.
        await page.locator(".break-marker").evaluate("""node => {
          const top=document.querySelector('.app-header').getBoundingClientRect().bottom;
          window.scrollTo(0,window.scrollY+node.getBoundingClientRect().top-top-119);
        }""")
        await page.evaluate("window.__advanceStage(500)")
        await expect(page.locator("#break-hold")).to_be_visible()
        await page.evaluate("window.__advanceStage(2000)")
        await page.locator("#scroll-toggle").dispatch_event("click")
        await page.locator("#extend-break").dispatch_event("click")
        await settled()
        await page.evaluate("window.__advanceStage(20000)")
        await expect(page.locator("#break-hold")).to_be_visible()  # Paused remains frozen.
        await page.locator("#scroll-toggle").dispatch_event("click")
        await page.evaluate("window.__advanceStage(12200)")
        await expect(page.locator("#break-hold")).to_be_visible()
        await page.evaluate("window.__advanceStage(1500)")
        await expect(page.locator("#break-hold")).not_to_be_visible()
        await page.locator("#scroll-toggle").dispatch_event("click")
        await page.evaluate("""() => {
          window.requestAnimationFrame=window.__realRAF;
          window.cancelAnimationFrame=window.__realCancelRAF;
        }""")
        checks.append("Controlled 100ms RAF: paused +10 persists, freeze survives long elapsed frames, remaining time extends rather than resetting the 5-second hold")
        # The cap is enforced, and an extension that loses its revision race
        # cannot mutate the new song or report an extension.
        await set_hold(1800, False)
        await near_break()
        await page.locator("#scroll-toggle").tap()
        await expect(page.locator("#break-hold")).to_be_visible()
        await expect(page.locator("#extend-break")).to_be_disabled()
        await page.locator("#scroll-toggle").tap()
        await set_hold(30, False)
        await near_break()
        await page.locator("#scroll-toggle").tap()
        await expect(page.locator("#break-hold")).to_be_visible()
        started, gate = asyncio.Event(), asyncio.Event()

        async def stale_extension(route):
            started.set()
            await gate.wait()
            await route.continue_()

        await page.route("**/api/actions", stale_extension)
        await page.locator("#extend-break").tap()
        await asyncio.wait_for(started.wait(), 5)
        await expect(page.locator("#extend-break")).to_be_disabled()
        await accept(act("open_song", {"id": second}))
        gate.set()
        await expect(page.locator("#mode-performance")).to_be_enabled()
        await expect(page.locator("#notice")).to_contain_text("changed elsewhere")
        await expect(page.locator("#break-hold")).not_to_be_visible()
        assert server.store.read()["song_id"] == second
        await page.unroute("**/api/actions", stale_extension)
        await accept(act("open_song", {"id": first}))
        assert next(line for line in server.store.read()["sections"][0]["lines"] if "break_seconds" in line)["break_seconds"] == 30
        checks.append("1800-second cap disables +10; pending extension locks repeat taps and stale-song race fails closed without old-marker edit")
        # Hidden marker never holds; print retains marker label but not controls.
        await accept(act("set_line_hidden", {"line_ids": [marker_id], "hidden": True}))
        await expect(page.locator(".break-marker")).to_have_count(0)
        await accept(act("set_line_hidden", {"line_ids": [marker_id], "hidden": False}))
        await page.emulate_media(media="print")
        await expect(page.locator(".break-marker")).to_be_visible()
        await expect(page.locator("#break-hold")).not_to_be_visible()
        await page.emulate_media(media="screen")
        await page.locator("#scroll-top").tap()
        await page.screenshot(path="/tmp/vocal-stage-ipad.png", full_page=False)
        await page.locator("#open-setup").tap()
        await page.locator("#library-tab-songs").tap()
        await page.screenshot(path="/tmp/vocal-library-ipad.png", full_page=False)
        await page.locator('[data-close="setup-dialog"]').tap()
        # Keep the browser's cached [A,B] list while only state receives a newer
        # server [B,A] revision. Use must send the cached revision, not state.rev.
        created = act("create_setlist", {"name": "Revision race set", "song_ids": [first, second]})
        race_list = next(item for item in server.store.library()["setlists"] if item["name"] == "Revision race set")
        third = act("new_song", {"title": "Synthetic C"})["song_id"]
        await accept(server.store.read())
        await page.locator("#open-setup").tap()
        await page.locator("#library-tab-setlists").tap()
        await expect(page.locator(f'[data-use-setlist="{race_list["id"]}"]')).to_be_visible()
        cached_revision = server.store.read()["revision"]
        latest = act("update_setlist", {"id": race_list["id"], "song_ids": [second, first]})
        await accept(latest)  # State-only poll equivalent; library remains cached.
        sent_revisions = []

        async def record_action(route):
            sent_revisions.append(route.request.post_data_json["expected_revision"])
            await route.continue_()

        await page.route("**/api/actions", record_action)
        await page.locator(f'[data-use-setlist="{race_list["id"]}"]').tap()
        await expect(page.locator("#notice")).to_contain_text("changed elsewhere")
        await expect(page.locator("#setup-dialog")).to_be_visible()
        await expect(page.locator("#mode-performance")).to_be_enabled()
        assert server.store.read()["song_id"] == third
        assert sent_revisions == [cached_revision], sent_revisions
        # Conflict refreshed the library, but did not automatically retry.
        await page.locator(f'[data-use-setlist="{race_list["id"]}"]').tap()
        await expect(page.locator("#setup-dialog")).not_to_be_visible()
        assert server.store.read()["song_id"] == second
        assert len(sent_revisions) == 2
        await page.unroute("**/api/actions", record_action)
        checks.append("Real HTTP/SQLite stale [A,B] list vs state-only [B,A] update: Use conflicts at cached revision, stays open on C, explicit second tap opens B")
        await page.reload()
        await settled()
        await expect(page.locator("#scroll-toggle")).to_have_attribute("aria-pressed", "false")
        await page.locator("#open-setup").tap()
        await page.locator("#library-tab-songs").tap()
        await page.locator("#new-song").tap()
        await expect(page.locator("#setup-dialog")).not_to_be_visible()
        await expect(page.locator("#import-dialog")).to_be_visible()
        await expect(page.locator("#mode-assignment")).to_have_attribute("aria-pressed", "true")
        await expect(page.locator("#import-new")).not_to_be_checked()
        await settled()
        assert server.store.library()["settings"]["mode"] == "assignment"
        await page.locator("#close-import").tap()
        await page.locator("#mode-performance").tap()
        await settled()
        # Delay a completed New song response and open a newer Library session.
        # The late response must not switch mode or open Import over that session.
        started, gate = asyncio.Event(), asyncio.Event()
        await page.route("**/api/actions", delay)
        await page.locator("#open-setup").tap()
        await page.locator("#new-song").tap()
        await asyncio.wait_for(started.wait(), 5)
        await page.locator('[data-close="setup-dialog"]').tap()
        await page.locator("#open-setup").tap()
        gate.set()
        await expect(page.locator("#new-song")).to_be_enabled()
        await expect(page.locator("#setup-dialog")).to_be_visible()
        await expect(page.locator("#import-dialog")).not_to_be_visible()
        await expect(page.locator("#mode-performance")).to_have_attribute("aria-pressed", "true")
        await page.unroute("**/api/actions", delay)
        # A newer import draft likewise keeps its session, checkbox and mode.
        # The busy UI prevents opening Import, so inject its input event to
        # exercise the generation fence without bypassing a disabled button.
        started, gate = asyncio.Event(), asyncio.Event()
        await page.route("**/api/actions", delay)
        await page.locator("#new-song").tap()
        await asyncio.wait_for(started.wait(), 5)
        await page.locator("#import-title").evaluate("""node => {
          node.value = 'Newer original draft';
          node.dispatchEvent(new Event('input', {bubbles:true}));
          document.getElementById('import-new').checked = true;
        }""")
        gate.set()
        await expect(page.locator("#confirm-import")).to_be_enabled()
        await expect(page.locator("#import-dialog")).not_to_be_visible()
        await expect(page.locator("#setup-dialog")).to_be_visible()
        await expect(page.locator("#import-title")).to_have_value("Newer original draft")
        await expect(page.locator("#import-new")).to_be_checked()
        await expect(page.locator("#mode-performance")).to_have_attribute("aria-pressed", "true")
        await page.unroute("**/api/actions", delay)
        checks.append("New song opens Import in saved Assignment mode; delayed New song cannot override newer Library/import sessions or drafts")
        assert not errors, errors
        await browser.close()
    print(json.dumps({"result": "pass", "coverage": "real Chromium touch + temporary HTTP/SQLite; original synthetic lyrics only",
                      "checks": checks, "javascript_errors": errors}, indent=2))


def main():
    with tempfile.TemporaryDirectory() as directory:
        server = AppServer(("127.0.0.1", 0), directory, "/missing/runtime", "/missing/home")
        first = server.store.act("update_song", {"title": "Synthetic A", "artist": "Original artist"}, 0)["song_id"]
        revision = server.store.read()["revision"]
        server.store.act("import_lyrics", {"title": "Synthetic A", "artist": "Original artist",
                         "text": "[Original verse]\n" + "\n".join(f"Original rehearsal phrase {i}, the paper holds our place." for i in range(60))}, revision)
        second = server.store.act("new_song", {"title": "Synthetic B"}, server.store.read()["revision"])["song_id"]
        server.store.act("open_song", {"id": first}, server.store.read()["revision"])
        server.store.act("update_settings", {"font_size": 70, "scroll_speed": 90}, server.store.read()["revision"])
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            asyncio.run(check(server, first, second))
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == "__main__":
    main()