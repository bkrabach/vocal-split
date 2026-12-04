"""Opt-in PAID Live 1.1 -> real Constellation -> saved edit smoke.

Uses Chromium's prerecorded synthetic microphone, an isolated original demo
arrangement and a separate Constellation home. Never captures a human microphone.
Run from project root: .venv/bin/python tests/smoke_live.py --live --audio .tools/live-command.wav
The audio should say: 'Please assign the first verse to You alone. Leave the other sections unchanged.'
"""
import argparse
import asyncio
import json
import tempfile
import threading
import time
import uuid
from pathlib import Path

from playwright.async_api import async_playwright

from vocal_split.server import AppServer
from vocal_split.setup_agent import configure


async def run(server, audio):
    base = "http://127.0.0.1:" + str(server.server_address[1])
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True, args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream", "--use-file-for-fake-audio-capture=" + str(audio), "--autoplay-policy=no-user-gesture-required"])
        page = await browser.new_page()
        # Use only an isolated loopback page; no app frontend bridge is required.
        await page.goto(base + "/?access=" + server.access)
        request_id = str(uuid.uuid4())
        try:
            answer = await page.evaluate("""async (id) => {
              window.receivedLive = []; window.testStream = await navigator.mediaDevices.getUserMedia({audio:true});
              window.testPeer = new RTCPeerConnection();
              const audio = document.createElement('audio'); audio.autoplay=true;document.body.append(audio);
              testPeer.ontrack=(e)=>{audio.srcObject=e.streams[0];void audio.play();};
              testStream.getTracks().forEach(t=>testPeer.addTrack(t,testStream));
              const dc=testPeer.createDataChannel('oai-events');window.testChannel=dc;
              dc.onmessage=e=>{const d=JSON.parse(e.data);receivedLive.push(d);};
              await testPeer.setLocalDescription(await testPeer.createOffer());
              if(testPeer.iceGatheringState!=='complete')await new Promise((ok,fail)=>{
                const timer=setTimeout(()=>fail(Error('ICE timeout')),10000);
                testPeer.addEventListener('icegatheringstatechange',()=>{if(testPeer.iceGatheringState==='complete'){clearTimeout(timer);ok();}});
              });
              const current=await (await fetch('/api/state')).json();
              const response=await fetch('/api/live/calls',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({request_id:id,sdp:testPeer.localDescription.sdp,selected_line_ids:[],song_id:current.song_id,expected_revision:current.revision})});
              const result=await response.json();if(!response.ok)throw Error(result.error);
              await testPeer.setRemoteDescription({type:'answer',sdp:result.transport.sdp});
              return {id:result.id,session:result.session};
            }""", request_id)
            print(json.dumps({"created": answer}), flush=True)
            end, last_beat = time.monotonic() + 95, 0
            changed = False
            while time.monotonic() < end:
                if time.monotonic() - last_beat > 5:
                    server.live.heartbeat({"id": request_id})
                    last_beat = time.monotonic()
                state = server.store.read()
                if state["revision"] > 0:
                    changed = True
                    break
                # Only wait for a state-change condition; no second paid request.
                await asyncio.sleep(0.2)
            events = await page.evaluate("receivedLive")
            state = server.store.read()
            assert changed, "No saved arrangement edit observed. Events: " + json.dumps(events)[-3000:]
            first = state["sections"][0]
            assert all(l["vocalist_ids"] == ["voice-1"] for l in first["lines"]), first
            assert all(not l["vocalist_ids"] for s in state["sections"][1:] for l in s["lines"]), "Unrelated sections changed"
            # Keep HTTP/MCP alive until Constellation completes its admitted
            # work; an early spoken acknowledgment is NOT the backend result.
            deadline = time.monotonic() + 60
            while server.live.get(request_id).get("backend_status") not in ("complete", "failed") and time.monotonic() < deadline:
                server.live.heartbeat({"id": request_id})
                await asyncio.sleep(0.2)
            assert server.live.get(request_id)["backend_status"] == "complete", "Backend did not complete"
            await page.wait_for_function("() => receivedLive.filter(e=>e.type==='session.output_transcript.delta').map(e=>e.delta).join('').toLowerCase().includes('verse')", timeout=30000)
            events = await page.evaluate("receivedLive")
            print(json.dumps({"verified": "synthetic spoken audio -> GPT Live 1.1 -> server sideband -> Constellation ACP -> shared MCP -> saved original demo arrangement",
                              "model": "gpt-live-1.1", "request_id": request_id, "session_id": answer["session"]["id"],
                              "saved_revision": state["revision"], "changed_section": first["label"], "changed_lines": len(first["lines"]),
                              "input_caption": "".join(e.get("delta", "") for e in events if e["type"] == "session.input_transcript.delta"),
                              "output_caption": "".join(e.get("delta", "") for e in events if e["type"] == "session.output_transcript.delta"),
                              "physical_microphone": "NOT tested; prerecorded synthetic speech"}), flush=True)
        finally:
            try:
                result = server.live.close_call({"id": request_id})
                end = time.monotonic() + 22
                while not server.live.get(request_id).get("finalized") and time.monotonic() < end:
                    await asyncio.sleep(0.1)
                print(json.dumps({"final_call": server.live.get(request_id)}), flush=True)
            finally:
                await page.evaluate("testStream?.getTracks().forEach(t=>t.stop());testPeer?.close()")
                await browser.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--audio", type=Path, required=True)
    args = parser.parse_args()
    root = Path.cwd()
    with tempfile.TemporaryDirectory(prefix="live-smoke-", dir=root / ".tools") as temp:
        temp = Path(temp)
        data = temp / "data"
        configure(root / ".tools/runtime/agent-runtime", temp / "agent", data / "agent-workspace", "openai", "gpt-6.1-sol")
        server = AppServer(("127.0.0.1", 0), data, root / ".tools/runtime/agent-runtime", temp / "agent")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            asyncio.run(run(server, args.audio.resolve()))
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == "__main__": main()
