"""Opt-in live Constellation smoke against an ORIGINAL demo sheet only.

Run: .venv/bin/python tests/smoke_agent.py --live
Uses paid provider access already configured on the local application server.
"""
import argparse
import json
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--base", default="http://127.0.0.1:8766")
    parser.add_argument("--data", default=".data")
    args = parser.parse_args()
    token = (Path(args.data) / "access-token").read_text().strip()

    def api(path, body=None):
        headers = {"Authorization": "Bearer " + token}
        if body is not None: headers["Content-Type"] = "application/json"
        req = Request(args.base + path, data=json.dumps(body).encode() if body is not None else None, headers=headers)
        try:
            with urlopen(req, timeout=260) as response: return json.load(response)
        except HTTPError as exc:
            with exc: raise RuntimeError(exc.read().decode()) from None

    initial = api("/api/state")
    if initial["artist"] != "Original practice song" or initial["title"] != "Meet in the Middle":
        raise SystemExit("Refusing: live smoke may edit only the bundled original practice song.")
    result = api("/api/chat", {"message": "Assign all lines in Verse 1 to You alone, all lines in Verse 2 to Your duet partner alone, and both Chorus sections to both vocalists singing together. Make these changes now, then give a brief summary.", "selected_line_ids": []})
    state = api("/api/state")
    for section in state["sections"]:
        expected = ["voice-1"] if section["label"] == "Verse 1" else ["voice-2"] if section["label"] == "Verse 2" else ["voice-1", "voice-2"]
        for line in section["lines"]:
            assert set(line["vocalist_ids"]) == set(expected), (section["label"], line["vocalist_ids"])
    assert state["revision"] > initial["revision"], "No saved edit occurred"
    assert state["sections"] == result["state"]["sections"]
    receipt = {"verified": "real Constellation ACP provider -> permissioned MCP -> saved SQLite -> HTTP readback", "initial_revision": initial["revision"], "saved_revision": state["revision"], "sections": [{"label": s["label"], "line_count": len(s["lines"]), "vocalist_ids": s["lines"][0]["vocalist_ids"]} for s in state["sections"]], "reply": result["reply"], "status": api("/api/status")}
    print(json.dumps(receipt, indent=2))


if __name__ == "__main__":
    main()
