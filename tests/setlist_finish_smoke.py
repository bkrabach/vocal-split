"""Touch setlist finish saves before closing; real HTTP/SQLite, no providers."""
import asyncio
import json
import tempfile
import threading

from playwright.async_api import async_playwright, expect
from vocal_split.server import AppServer


async def check(server):
    base = f'http://127.0.0.1:{server.server_address[1]}'
    errors, checks = [], []
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page(viewport={'width': 768, 'height': 1024}, has_touch=True)
        page.on('pageerror', lambda error: errors.append(str(error)))
        await page.goto(base + '/?access=' + server.access)
        await expect(page.locator('#save-status')).to_have_text('All changes saved')
        await page.locator('#open-setup').tap()
        await page.locator('#library-tab-setlists').tap()
        await page.locator('#setlist-name').fill('Original rehearsal set')
        await page.locator('#create-setlist button').tap()
        await expect(page.locator('#setlist-editor')).to_be_visible()
        await expect(page.locator('#finish-setlist')).to_be_enabled()
        sid = server.store.library()['setlists'][0]['id']
        song = server.store.read()['song_id']
        await page.locator('#setlist-add-song').select_option(song)
        await expect(page.locator('#finish-setlist')).to_be_enabled()
        await page.locator('#setlist-rename').fill('Ready to rehearse')
        await page.locator('#finish-setlist').tap()
        await expect(page.locator('#setup-dialog')).not_to_be_visible()
        await expect(page.locator('#open-setup')).to_be_focused()
        await expect(page.locator('#set-position')).to_contain_text('Ready to rehearse')
        saved = server.store.library()['setlists'][0]
        assert saved['id'] == sid and saved['name'] == 'Ready to rehearse' and saved['song_ids'] == [song]
        await page.reload()
        await expect(page.locator('#set-position')).to_contain_text('Ready to rehearse')
        checks.append('Done saves the pending name, keeps saved song order and selected setlist, closes Library and restores focus; selection survives reload')
        await page.locator('#open-setup').tap()
        await page.locator('#library-tab-songs').tap()
        before = server.store.read()['revision']
        await page.locator('#setlist-filter').select_option(sid)
        await expect(page.locator('#setlist-editor')).not_to_be_visible()
        await page.locator('#library-tab-setlists').tap()
        await expect(page.locator('#setlist-editor')).not_to_be_visible()
        assert server.store.read()['revision'] == before, 'Browsing a setlist must not mutate it'
        await page.locator(f'[data-edit-setlist="{sid}"]').tap()
        await expect(page.locator('#setlist-editor')).to_be_visible()
        await page.locator('#finish-setlist').tap()
        await expect(page.locator('#setup-dialog')).not_to_be_visible()
        assert server.store.read()['revision'] == before
        await page.locator('#open-setup').tap()
        await page.locator('#setlist-rename').fill('Renamed and finished')
        await page.locator('#rename-setlist').tap()
        await expect(page.locator('#setup-dialog')).not_to_be_visible()
        await expect(page.locator('#set-position')).to_contain_text('Renamed and finished')
        checks.append('Browse does not implicitly edit or mutate; explicit Edit opens the editor; unchanged Done does not mutate; successful Save & close closes automatically')
        await page.locator('#open-setup').tap()
        await page.locator('#setlist-rename').fill('   ')
        await page.locator('#finish-setlist').tap()
        await expect(page.locator('#setup-dialog')).to_be_visible()
        await expect(page.locator('#setlist-rename')).to_be_focused()
        assert server.store.library()['setlists'][0]['name'] == 'Renamed and finished'
        # Definite conflict leaves editor and draft available; no retry.
        async def conflict(route):
            await route.fulfill(status=409, json={'error': 'Synthetic conflicting setlist revision'})
        await page.route('**/api/actions', conflict)
        await page.locator('#setlist-rename').fill('Keep failed draft')
        await page.locator('#finish-setlist').tap()
        await expect(page.locator('#finish-setlist')).to_be_enabled()
        await expect(page.locator('#setup-dialog')).to_be_visible()
        await expect(page.locator('#setlist-rename')).to_have_value('Keep failed draft')
        await page.unroute('**/api/actions', conflict)
        checks.append('Blank name and failed save keep editor open and preserve the recoverable draft')
        # Delay delivery of a completed real save; allow newer typing while it waits.
        gate, started = asyncio.Event(), asyncio.Event()
        async def delay(route):
            response = await route.fetch()
            started.set()
            await gate.wait()
            await route.fulfill(response=response)
        await page.route('**/api/actions', delay)
        await page.locator('#setlist-rename').fill('Submitted name A')
        await page.locator('#finish-setlist').tap()
        await asyncio.wait_for(started.wait(), 5)
        await expect(page.locator('#finish-setlist')).to_be_disabled()
        await page.locator('#setlist-rename').fill('Newer draft B')
        gate.set()
        await expect(page.locator('#finish-setlist')).to_be_enabled()
        await expect(page.locator('#setup-dialog')).to_be_visible()
        await expect(page.locator('#setlist-rename')).to_have_value('Newer draft B')
        assert server.store.library()['setlists'][0]['name'] == 'Submitted name A'
        await page.unroute('**/api/actions', delay)
        checks.append('New typing during a delayed successful save is not dismissed or discarded')
        gate, started = asyncio.Event(), asyncio.Event()
        await page.route('**/api/actions', delay)
        await page.locator('#setlist-rename').fill('Submitted name C')
        await page.locator('#finish-setlist').tap()
        await asyncio.wait_for(started.wait(), 5)
        await page.locator('#setup-dialog [data-close="setup-dialog"]').tap()
        await page.locator('#open-setup').tap()
        gate.set()
        await expect(page.locator('#finish-setlist')).to_be_enabled()
        await expect(page.locator('#setup-dialog')).to_be_visible()
        await page.unroute('**/api/actions', delay)
        checks.append('A late save response cannot close a newly reopened Library session')
        await page.locator('#finish-setlist').tap()
        await expect(page.locator('#setup-dialog')).not_to_be_visible()
        await page.locator('#open-setup').tap()
        await expect(page.locator('#setlist-rename')).to_have_value('Submitted name C')
        cached_state, cached_library = server.store.read(), server.store.library()
        async def stale_state(route):
            await route.fulfill(json=cached_state)
        async def stale_library(route):
            await route.fulfill(json=cached_library)
        async def lost_save_response(route):
            # Persist the actual HTTP action, then simulate losing its response.
            response = await route.fetch()
            assert response.status == 200
            await route.fulfill(status=503, json={'error': 'Synthetic lost confirmation after commit'})
        await page.route('**/api/state', stale_state)
        await page.route('**/api/library', stale_library)
        await page.route('**/api/actions', lost_save_response)
        await page.locator('#setlist-rename').fill('Committed without confirmation')
        await page.locator('#finish-setlist').tap()
        await expect(page.locator('#finish-setlist')).to_be_enabled()
        await expect(page.locator('#setup-dialog')).to_be_visible()
        assert server.store.library()['setlists'][0]['name'] == 'Committed without confirmation'
        await page.unroute('**/api/actions', lost_save_response)
        await page.locator('#setlist-rename').fill('Submitted name C')
        await page.locator('#finish-setlist').tap()
        await expect(page.locator('#finish-setlist')).to_be_enabled()
        await expect(page.locator('#setup-dialog')).to_be_visible()
        assert server.store.library()['setlists'][0]['name'] == 'Committed without confirmation'
        await page.unroute('**/api/state', stale_state)
        await page.unroute('**/api/library', stale_library)
        await page.evaluate('state => window.VocalSplit.acceptState(state)', server.store.read())
        await page.locator('#setup-dialog [data-close="setup-dialog"]').tap()
        await page.locator('#open-setup').tap()
        await expect(page.locator('#setlist-rename')).to_have_value('Submitted name C')
        await page.locator('#finish-setlist').tap()
        await expect(page.locator('#setup-dialog')).not_to_be_visible()
        assert server.store.library()['setlists'][0]['name'] == 'Submitted name C'
        checks.append('An explicit draft matching a stale cached name is not mistaken for no changes after a committed save loses its confirmation')
        assert not errors, errors
        await browser.close()
    print(json.dumps({'result': 'pass', 'coverage': 'real Chromium touch/HTTP/SQLite; delayed response and conflict fixtures only', 'checks': checks, 'javascript_errors': errors}, indent=2))


def main():
    with tempfile.TemporaryDirectory() as data:
        server = AppServer(('127.0.0.1', 0), data, '/missing/runtime', '/missing/home')
        thread = threading.Thread(target=server.serve_forever, daemon=True);thread.start()
        try: asyncio.run(check(server))
        finally: server.shutdown();server.server_close();thread.join()


if __name__ == '__main__': main()
