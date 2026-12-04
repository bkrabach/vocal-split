"""Application-owned tools; no second arrangement or playback state."""
import uuid

from .domain import Invalid, text
from .lyrics import search_songs

EXTRA_TOOLS = [
    {"name": "search_azlyrics", "description": "Search a web index for exact AZLyrics song pages by title or artist, as the setup drawer does. Returns selectable page results, not fetched lyrics. Use preview_azlyrics on one returned URL; source access restrictions are not bypassed.",
     "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"], "additionalProperties": False},
     "annotations": {"readOnlyHint": True, "openWorldHint": True}},
    {"name": "report_feedback", "description": "Save the user's explicit feedback about Vocal Split for developer review. Capture their own wording and current context. This does not implement changes or edit lyrics. Feedback may be provided naturally during typed or live conversation; acknowledge briefly without repeatedly announcing recording.",
     "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}, "category": {"type": "string", "enum": ["feedback", "bug", "idea"]}}, "required": ["text"], "additionalProperties": False},
     "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False}},
    {"name": "control_performance", "description": "Start or pause auto-scrolling, or return to the top, in the exact browser tab that initiated this request. Start requires visible Performance mode. This waits for browser execution acknowledgment; do not claim success without performed:true. Failures or missing acknowledgment are not automatically replayed. This does not edit lyrics or saved settings.",
     "inputSchema": {"type": "object", "properties": {"command": {"type": "string", "enum": ["start", "pause", "top"]}}, "required": ["command"], "additionalProperties": False},
     "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False}},
]


def execute_app_tool(store, capture, review_session, name, args, *, performance=None, browser_id=None, song_id=None):
    if not isinstance(args, dict):
        raise Invalid("Tool arguments must be an object.")
    if name == "search_azlyrics":
        return search_songs(args.get("query"))
    if name == "control_performance":
        if set(args) != {"command"} or args["command"] not in ("start", "pause", "top"):
            raise Invalid("Only command:start|pause|top is accepted.")
        if performance is None:
            raise Invalid("Browser controls are unavailable. No command was sent.")
        correlation = str(uuid.uuid4())
        # Deliberately capture only bounded transport metadata, never browser
        # detail text, lyrics, transcript content or caller-selected targets.
        def record(event_type, payload):
            if capture is not None:
                capture.record(review_session, event_type, payload, source="app", correlation_id=correlation)
        record("performance.requested", {"command": args["command"], "song_id": song_id})
        try:
            result = performance.issue(browser_id, song_id, args["command"])
        except Exception:
            record("performance.not_confirmed", {"command": args["command"], "performed": False, "replayed": False})
            raise
        record("performance.completed", {k: result[k] for k in ("id", "command", "song_id", "performed")})
        return result
    if name == "report_feedback":
        feedback = text(args.get("text"), "Feedback", 10000)
        category = args.get("category", "feedback")
        if category not in ("feedback", "bug", "idea"):
            raise Invalid("Invalid feedback category.")
        document = store.read()
        event_id = capture.feedback(review_session, feedback, {"category": category, "song_id": document.get("song_id"), "revision": document["revision"]})
        return {"saved": True, "feedback_id": event_id, "detail": "Feedback saved for developer review. No implementation or song edit was made."}
    raise Invalid("Unknown application tool.")
