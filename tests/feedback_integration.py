"""Latest feedback through real HTTP, browser acknowledgments and saved preferences.
No model/provider calls; tools/call is driven directly as an admitted app tool.
"""
import asyncio
import json
import tempfile
import threading
import uuid
from urllib.request import Request, urlopen

from playwright.async_api import async_playwright, expect
from vocal_split.server import AppServer


def mcp(server, command, browser_id, song_id):
    server.agent.request_browser_id = browser_id
    server.agent.request_song_id = song_id
    body = {'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call', 'params': {'name': 'control_performance', 'arguments': {'command': command}}}
    req = Request(f'http://127.0.0.1:{server.server_address[1]}/mcp', data=json.dumps(body).encode(), headers={'Authorization': 'Bearer ' + server.mcp_token, 'Content-Type': 'application/json'})
    try:
        with urlopen(req, timeout=12) as response:
            return json.load(response)['result']
    finally:
        server.agent.request_browser_id = None
        server.agent.request_song_id = None


async def check(server):
    errors, checks = [], []
    base = f'http://127.0.0.1:{server.server_address[1]}'
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page(viewport={'width': 768, 'height': 1024}, has_touch=True)
        page.on('pageerror', lambda error: errors.append(str(error)))
        await page.goto(base + '/?access=' + server.access)
        await expect(page.locator('#performance-title')).to_have_text('Original feedback test')
        await expect(page.locator('#mode-performance')).to_be_enabled()
        browser_id = await page.evaluate('window.VocalSplit.browserId')
        assert str(uuid.UUID(browser_id)) == browser_id
        await page.wait_for_function("async()=>{const p=await fetch('/api/performance?'+new URLSearchParams({client_id:window.VocalSplit.browserId,song_id:window.VocalSplit.state.song_id,mode:'performance',visible:'true'}));return p.ok;}")
        song_id = server.store.read()['song_id']
        # Opening Chat must not make voice scrolling unusable. Only this safe
        # drawer may close on explicit start; no unsaved editors are dismissed.
        await page.locator('#open-assistant').tap()
        start = await asyncio.to_thread(mcp, server, 'start', browser_id, song_id)
        assert not start['isError'], start
        result = json.loads(start['content'][0]['text'])
        assert result['performed'] and result['state']['scrolling']
        await expect(page.locator('#assistant-dialog')).not_to_be_visible()
        await page.wait_for_function('() => scrollY>10')
        paused = await asyncio.to_thread(mcp, server, 'pause', browser_id, song_id)
        assert not paused['isError'], paused
        await expect(page.locator('#scroll-toggle')).to_have_attribute('aria-pressed', 'false')
        topped = await asyncio.to_thread(mcp, server, 'top', browser_id, song_id)
        assert not topped['isError'], topped
        assert await page.evaluate('scrollY') == 0
        checks.append('Real MCP start/pause/top resolves only after the initiating visible browser executes and acknowledges shared manual functions; Chat closes safely without stopping voice')
        await page.locator('#mode-assignment').tap()
        await expect(page.locator('#mode-assignment')).to_be_enabled()
        rejected = await asyncio.to_thread(mcp, server, 'start', browser_id, song_id)
        assert rejected['isError']
        assert await page.locator('#scroll-toggle').get_attribute('aria-pressed') == 'false'
        missing = await asyncio.to_thread(mcp, server, 'top', str(uuid.uuid4()), song_id)
        assert missing['isError']
        checks.append('Assignment-mode start and unregistered browser are rejected, not broadcast or reported performed')
        assert await page.locator('#open-search').count() == 0
        await page.locator('#open-setup').tap()
        await page.locator('#library-tab-settings').tap()
        await page.locator('[data-singer-alignment="voice-1"]').select_option('right')
        await expect(page.locator('[data-singer-alignment="voice-1"]')).to_be_enabled()
        await page.locator('#shared-alignment').select_option('left')
        await expect(page.locator('#shared-alignment')).to_be_enabled()
        assert server.store.read()['vocalists'][0]['alignment'] == 'right'
        assert server.store.library()['settings']['shared_alignment'] == 'left'
        await expect(page.locator('[data-open-search]')).not_to_be_visible()
        await page.locator('#library-tab-songs').tap()
        await page.locator('[data-open-search]').tap()
        await expect(page.locator('#search-dialog')).to_be_visible()
        await page.locator('#search-dialog [data-close="search-dialog"]').tap()
        await page.locator('#setup-dialog [data-close="setup-dialog"]').tap()
        await page.locator('#mode-performance').tap()
        await expect(page.locator('#mode-performance')).to_be_enabled()
        await page.reload()
        await expect(page.locator('#performance-title')).to_have_text('Original feedback test')
        lines = page.locator('.line-text')
        assert await lines.nth(0).evaluate('n=>getComputedStyle(n).textAlign') == 'right'
        assert await lines.nth(1).evaluate('n=>getComputedStyle(n).textAlign') == 'right'
        assert await lines.nth(2).evaluate('n=>getComputedStyle(n).textAlign') == 'left'
        checks.append('Settings-tab vocalist/shared alignment persists across reload and renders right/right/left; search is reachable only in the Songs tab')
        for width, height in [(768, 1024), (1024, 768), (1440, 1000)]:
            await page.set_viewport_size({'width': width, 'height': height})
            right_edges = []
            for mode in ('assignment', 'performance'):
                await page.locator('#mode-' + mode).tap()
                await expect(page.locator('#mode-' + mode)).to_be_enabled()
                right_edges.append(await page.locator('.set-navigation').evaluate('n=>n.getBoundingClientRect().right'))
                assert await page.evaluate("""() => {
                  const h=document.querySelector('.app-header').getBoundingClientRect(),
                    n=document.querySelector('.set-navigation').getBoundingClientRect(),
                    c=document.querySelector('#open-assistant').getBoundingClientRect(),
                    l=document.querySelector('#open-setup').getBoundingClientRect();
                  return h.left<=n.left && n.right<=c.left && c.right<=l.left
                    && l.right<=h.right && n.top>=h.top && n.bottom<=h.bottom;
                }"""), (width, mode, 'Header controls overlap or wrap')
            assert abs(right_edges[0]-right_edges[1]) < 2, right_edges
            if width < 1440:
                await page.locator('#open-assistant').tap()
                box = await page.locator('#end-live').bounding_box()
                assert box and box['y'] >= 0 and box['y'] + box['height'] <= height, box
                await page.locator('#assistant-dialog [data-close="assistant-dialog"]').tap()
            assert await page.evaluate('document.documentElement.scrollWidth<=innerWidth')
        checks.append('Song navigation remains anchored at same right edge across modes; End Live visible in tablet drawer without scrolling whole drawer')
        assert not errors, errors
        await browser.close()
    print(json.dumps({'result': 'pass', 'coverage': 'real HTTP/SQLite/MCP/Chromium touch; no provider calls', 'checks': checks, 'javascript_errors': errors}, indent=2))


def main():
    with tempfile.TemporaryDirectory() as data:
        server = AppServer(('127.0.0.1', 0), data, '/missing/runtime', '/missing/home')
        doc = server.store.act('import_lyrics', {'title': 'Original feedback test', 'text': '[Verse]\n' + '\n'.join(f'Original phrase number {i} for a rehearsal test' for i in range(50))}, 0)
        ids = [line['id'] for line in doc['sections'][0]['lines']]
        for index, voices in enumerate([['voice-1'], ['voice-2'], ['voice-1', 'voice-2']]):
            server.store.act('assign_lines', {'line_ids': [ids[index]], 'vocalist_ids': voices}, server.store.read()['revision'])
        thread = threading.Thread(target=server.serve_forever, daemon=True);thread.start()
        try: asyncio.run(check(server))
        finally: server.shutdown();server.server_close();thread.join()


if __name__ == '__main__': main()
