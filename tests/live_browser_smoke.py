"""Browser Live lifecycle tests with explicit fake WebRTC/provider fixtures.
No microphone, OpenAI, or Constellation request is made.
"""
import asyncio
import json
import tempfile
import threading
from pathlib import Path

from playwright.async_api import async_playwright, expect
from vocal_split.server import AppServer

FAKE_WEBRTC = """(() => {
 window.testMedia=[];window.testPeers=[];window.deferMic=false;window.pendingMic=[];
 const stream=()=>{const track={enabled:true,stopped:false,stop(){this.stopped=true;}};
  const s={getTracks:()=>[track],getAudioTracks:()=>[track]};testMedia.push(s);return s;};
 Object.defineProperty(navigator,'mediaDevices',{value:{getUserMedia:()=>{
  if(window.deferMic)return new Promise((resolve,reject)=>pendingMic.push({resolve:()=>resolve(stream()),reject}));
  return Promise.resolve(stream());}},configurable:true});
 window.RTCPeerConnection=class {
  constructor(){this.iceGatheringState='complete';this.connectionState='new';testPeers.push(this);}
  addTrack(){} createDataChannel(){this.channel={readyState:'open',close(){this.readyState='closed';}};return this.channel;}
  async createOffer(){return {type:'offer',sdp:'v=0\\r\\no=test\\r\\n'};}
  async setLocalDescription(offer){this.localDescription=offer;}
  async setRemoteDescription(){this.connectionState='connected';setTimeout(()=>this.emit({type:'session.started',event_id:'started-'+testPeers.indexOf(this)}),10);}
  emit(e){this.channel.onmessage?.({data:JSON.stringify(e)});}
  close(){this.closed=true;this.connectionState='closed';}
  addEventListener(){}removeEventListener(){}
 };
})();"""


async def check(server):
    base = "http://127.0.0.1:" + str(server.server_address[1])
    calls, closes, errors, checks = [], [], [], []
    saved = {}
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page(viewport={"width": 1024, "height": 768})
        page.on("pageerror", lambda e: errors.append(str(e)))
        await page.add_init_script(FAKE_WEBRTC)
        await page.route("**/api/status", lambda route: route.fulfill(json={"agent": {"available": True}, "voice": {"live": {"model": "gpt-live-1.1", "available": True, "detail": "SIMULATED Live browser lifecycle"}}}))
        async def create(route):
            body = route.request.post_data_json
            calls.append(body)
            saved.update({"id": body["request_id"], "status": "connected", "finalized": False, "backend_status": "idle", "detail": "Connected fixture"})
            await route.fulfill(status=201, json={**saved, "session": {"id": "live_test"}, "transport": {"sdp": "v=0\r\nanswer\r\n", "type": "webrtc"}})
        async def close(route):
            closes.append(route.request.post_data_json)
            saved.update(status="closed", finalized=True, detail="Closed fixture")
            await route.fulfill(json=saved)
        await page.route("**/api/live/calls", create)
        await page.route("**/api/live/context", lambda route: route.fulfill(json=saved))
        await page.route("**/api/live/heartbeat", lambda route: route.fulfill(json=saved))
        await page.route("**/api/live/close", close)
        await page.goto(base + "/?access=" + server.access)
        await page.locator("#open-assistant").click()
        await expect(page.locator("#start-live")).to_be_enabled()
        await page.locator("#start-live").click()
        await expect(page.locator("#mute-live")).to_be_enabled()
        await expect(page.locator("#chat-message")).to_be_disabled()
        assert len(calls) == 1
        await page.locator("#mute-live").click()
        assert await page.evaluate("!testMedia[0].getTracks()[0].enabled")
        await page.locator("#mute-live").click()
        assert await page.evaluate("testMedia[0].getTracks()[0].enabled")
        await page.evaluate("testPeers[0].emit({type:'session.input_transcript.delta',event_id:'speech',delta:'Please change the chorus.',start_ms:1,end_ms:10})")
        await expect(page.locator("#chat-log")).to_contain_text("Please change the chorus.")
        await page.locator("#end-live").click()
        await expect(page.locator("#start-live")).to_be_enabled()
        assert await page.evaluate("testMedia[0].getTracks()[0].stopped")
        assert len(closes) == 1 and closes[0]["id"] == calls[0]["request_id"]
        checks.append("Start/mute/unmute/captions/end with server-confirmed closure; media released; legacy controls restored")
        # Old rejected microphone promise must not tear down a newer attempt.
        await page.evaluate("deferMic=true")
        await page.locator("#start-live").click()
        await expect(page.locator("#end-live")).to_be_enabled()
        await page.locator("#end-live").click()
        await expect(page.locator("#start-live")).to_be_enabled()
        await page.locator("#start-live").click()
        await page.evaluate("pendingMic[0].reject(new Error('old permission rejected'));pendingMic[1].resolve()")
        await expect(page.locator("#mute-live")).to_be_enabled()
        assert len(calls) == 2
        checks.append("Late rejected permission from canceled startup cannot close a newer generation")
        # Data channel loss must close, not continually renew the orphan call.
        await page.evaluate("testPeers[1].channel.onclose()")
        await expect(page.locator("#start-live")).to_be_enabled()
        assert len(closes) == 2
        checks.append("Data-channel loss triggers bounded close instead of keeping orphan heartbeat alive")
        await browser.close()
    assert not errors, errors
    print(json.dumps({"result": "pass", "browser": "real Chromium with explicit fake WebRTC/provider boundaries", "checks": checks, "javascript_errors": errors, "paid_calls": 0}, indent=2))


def main():
    with tempfile.TemporaryDirectory() as data:
        server = AppServer(("127.0.0.1", 0), data, "/missing/runtime", "/missing/home")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try: asyncio.run(check(server))
        finally:
            server.shutdown();server.server_close();thread.join()


if __name__ == "__main__": main()
