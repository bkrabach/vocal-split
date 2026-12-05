"""Song-specific speed through real touch UI, HTTP/SQLite, reload and setlists."""
import asyncio
import json
import tempfile
import threading
from pathlib import Path

from playwright.async_api import async_playwright, expect
from vocal_split.server import AppServer


async def open_speed(page):
    if page.viewport_size['width'] < 768:
        if not await page.locator('#speed-control').is_visible():
            await page.locator('#stage-more > summary').tap()
        await page.locator('#speed-control').tap()
        await expect(page.locator('#speed-dialog')).to_be_visible()
    else:
        await expect(page.locator('#speed-inline-host #scroll-speed')).to_be_visible()


async def close_speed(page):
    if await page.locator('#speed-dialog').is_visible():
        await page.locator('[data-close="speed-dialog"]').tap()


async def set_speed(page, value):
    await open_speed(page)
    if value > 60:
        await page.locator('#speed-full-range').check()
    async with page.expect_response(
        lambda response: response.url.endswith('/api/actions')
        and response.request.post_data_json.get('action') == 'update_settings'
    ) as saved:
        await page.locator('#scroll-speed').evaluate("""(node, value) => {
          node.value = value;
          node.dispatchEvent(new Event('input', {bubbles:true}));
          node.dispatchEvent(new Event('change', {bubbles:true}));
        }""", str(value))
    assert (await saved.value).status == 200
    await expect(page.locator('#scroll-speed')).to_be_enabled()
    await expect(page.locator('#scroll-speed-value')).to_have_text(str(value))
    await close_speed(page)


async def open_library_song(page, title):
    await page.locator('#open-setup').tap()
    await page.locator('#library-tab-songs').tap()
    await page.get_by_role('button', name='Open ' + title, exact=True).tap()
    await expect(page.locator('#setup-dialog')).not_to_be_visible()
    await expect(page.locator('#performance-title')).to_have_text(title)


async def check(server, first, second):
    errors, checks = [], []
    base = f'http://127.0.0.1:{server.server_address[1]}'
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page(viewport={'width': 768, 'height': 1024}, has_touch=True)
        page.on('pageerror', lambda error: errors.append(str(error)))
        await page.goto(base + '/?access=' + server.access)
        await expect(page.locator('#performance-title')).to_have_text('Original speed A')
        await expect(page.locator('#scroll-speed')).to_have_value('24')
        await expect(page.locator('#scroll-speed')).to_have_attribute('max', '60')
        await set_speed(page, 19)
        assert server.store.read()['scroll_speed'] == 19
        await open_library_song(page, 'Original speed B')
        await expect(page.locator('#scroll-speed')).to_have_value('24')
        await set_speed(page, 67)
        assert server.store.read()['scroll_speed'] == 67
        await page.reload()
        await expect(page.locator('#scroll-speed')).to_have_value('67')
        await expect(page.locator('#scroll-speed')).to_have_attribute('max', '120')
        await expect(page.locator('#speed-full-range')).to_be_checked()
        await open_library_song(page, 'Original speed A')
        await expect(page.locator('#scroll-speed')).to_have_value('19')
        checks.append('Inline speed saves A19/B67 independently; common range is 1–60, explicit full range permits 67 and reload preserves it; opening a song closes Library')
        # Build a setlist with the actual store, then choose it from the UI.
        doc = server.store.read()
        updated = server.store.act('create_setlist', {'name': 'Original speed set', 'song_ids': [first, second]}, doc['revision'])
        await page.wait_for_function('revision => window.VocalSplit.state.revision === revision', arg=updated['revision'])
        await page.locator('#open-setup').tap()
        await page.locator('#library-tab-songs').tap()
        await expect(page.locator('#setlist-filter option')).to_have_count(2)
        await page.locator('#setlist-filter').select_option(label='Original speed set')
        await expect(page.locator('#setlist-editor')).not_to_be_visible()
        await page.locator('#setup-dialog [data-close="setup-dialog"]').tap()
        await page.locator('#next-song').tap()
        await expect(page.locator('#next-song')).to_be_disabled()
        await expect(page.locator('#scroll-speed')).to_have_value('67')
        await page.locator('#previous-song').tap()
        await expect(page.locator('#previous-song')).to_be_disabled()
        await expect(page.locator('#scroll-speed')).to_have_value('19')
        checks.append('Setlist previous/next uses the selected song speed, not the last global slider value')
        # Start a slider gesture, then switch songs externally before its release.
        await open_speed(page)
        await page.locator('#speed-full-range').check()
        await page.locator('#scroll-speed').evaluate("node => { node.value = '88'; }")
        await page.locator('#scroll-speed').dispatch_event('input')
        current = server.store.read()
        changed = server.store.act('open_song', {'id': second}, current['revision'])
        await page.evaluate('doc=>window.VocalSplit.acceptState(doc)', changed)
        await expect(page.locator('#scroll-speed')).to_have_value('67')
        # The same physical gesture may emit more input after navigation. It
        # must still carry A's original context, never rebind to B.
        await page.locator('#scroll-speed').evaluate("node => { node.value = '58'; }")
        await page.locator('#scroll-speed').dispatch_event('input')
        await page.locator('#scroll-speed').dispatch_event('change')
        await expect(page.locator('#notice')).to_contain_text('song changed')
        assert server.store.read()['scroll_speed'] == 67
        await expect(page.locator('#scroll-speed')).to_have_value('67')
        await close_speed(page)
        await page.reload()
        await expect(page.locator('#scroll-speed')).to_have_value('67')
        checks.append('A delayed slider release cannot write the old song gesture into a newly opened song')
        # An out-of-order library response cannot replace active-song speed.
        stale = server.store.library()
        stale['revision'] -= 1
        stale['current_song_id'] = first
        stale['settings']['scroll_speed'] = 3
        await page.route('**/api/library', lambda route: route.fulfill(json=stale))
        await page.locator('#open-setup').tap()
        await expect(page.locator('#setup-dialog')).to_be_visible()
        await page.locator('#setup-dialog [data-close="setup-dialog"]').tap()
        await expect(page.locator('#scroll-speed')).to_have_value('67')
        checks.append('Late library state from another song does not replace the current song speed')
        assert not errors, errors
        await browser.close()
    print(json.dumps({'result': 'pass', 'coverage': 'real Chromium touch/HTTP/SQLite; no providers or production data', 'checks': checks, 'javascript_errors': errors}, indent=2))


def main():
    with tempfile.TemporaryDirectory() as directory:
        server = AppServer(('127.0.0.1', 0), directory, '/missing/runtime', '/missing/home')
        first = server.store.act('update_song', {'title': 'Original speed A'}, 0)['song_id']
        second = server.store.act('new_song', {'title': 'Original speed B'}, 1)['song_id']
        server.store.act('open_song', {'id': first}, 2)
        thread = threading.Thread(target=server.serve_forever, daemon=True);thread.start()
        try: asyncio.run(check(server, first, second))
        finally: server.shutdown();server.server_close();thread.join()


if __name__ == '__main__': main()
