"""Opt-in paid feedback capture smoke, isolated demo and agent home.
Run: .venv/bin/python tests/smoke_feedback.py --live
"""
import argparse
import json
import tempfile
import threading
from pathlib import Path
from urllib.request import Request, urlopen

from vocal_split.server import AppServer
from vocal_split.setup_agent import configure


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True)
    parser.parse_args()
    root = Path.cwd()
    with tempfile.TemporaryDirectory(prefix="feedback-smoke-", dir=root / ".tools") as folder:
        folder = Path(folder)
        configure(root / ".tools/runtime/agent-runtime", folder / "agent", folder / "data/agent-workspace", "openai", "gpt-6.1-sol")
        app = AppServer(("127.0.0.1", 0), folder / "data", root / ".tools/runtime/agent-runtime", folder / "agent")
        thread = threading.Thread(target=app.serve_forever, daemon=True);thread.start()
        try:
            feedback = "Feedback for the developers: please add a foot-pedal shortcut for scrolling during rehearsal. Save this as feedback, not a song edit."
            document = app.store.read()
            request = Request("http://127.0.0.1:" + str(app.server_address[1]) + "/api/chat", data=json.dumps({"message": feedback, "selected_line_ids": [], "song_id": document["song_id"], "expected_revision": document["revision"]}).encode(), headers={"Authorization": "Bearer " + app.access, "Content-Type": "application/json"})
            with urlopen(request, timeout=240) as response: result = json.load(response)
            exported = app.capture.export()
            events = exported["events"]
            assert any(e["event_type"] == "feedback" and "foot-pedal" in json.dumps(e["payload"]) for e in events), "Agent did not save feedback"
            assert any(e["event_type"] == "chat.user" for e in events)
            assert any(e["event_type"] == "chat.assistant" for e in events)
            assert any(e["event_type"] == "acp.permission" for e in events)
            assert app.store.read()["revision"] == 0, "Feedback must not edit the song"
            print(json.dumps({"result": "pass", "verified": "real typed chat -> Constellation -> report_feedback MCP -> private persistent capture export", "event_count": len(events), "event_types": sorted({e["event_type"] for e in events}), "unchanged_song_revision": 0, "reply": result["reply"], "review_schema": exported["schema"]}, indent=2), flush=True)
        finally:
            app.shutdown();app.server_close();thread.join()


if __name__ == "__main__": main()
