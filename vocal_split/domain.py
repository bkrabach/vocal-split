"""One transactional action boundary, shared by HTTP controls and MCP tools."""
from __future__ import annotations

import copy
import colorsys
import json
import re
import sqlite3
import unicodedata
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

COLORS = ("#be6045", "#4c7c75", "#79639b", "#b58a32", "#567f9c", "#b86383")
MAX_TEXT = 100_000
DEFAULT_SETTINGS = {"mode": "performance", "font_size": 34, "scroll_speed": 24, "theme": "light", "shared_alignment": "center"}
ALIGNMENTS = ("left", "center", "right")


class Invalid(ValueError):
    pass


class Conflict(Invalid):
    pass


def uid():
    return uuid.uuid4().hex[:12]


def text(value, name, maximum=200, empty=False):
    if not isinstance(value, str) or (not empty and not value.strip()) or len(value) > maximum:
        raise Invalid(f"{name} must be {'nonempty ' if not empty else ''}text of at most {maximum} characters.")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise Invalid(f"{name} contains invalid Unicode.") from None
    return value.strip()


def color(value):
    if not isinstance(value, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
        raise Invalid("Color must be a six-digit hex color, such as #4c7c75.")
    return value.lower()


def alignment(value):
    if not isinstance(value, str) or value not in ALIGNMENTS:
        raise Invalid("Alignment must be left, center or right.")
    return value


def break_seconds(value):
    if type(value) is not int or not 1 <= value <= 1800:
        raise Invalid("Break seconds must be an integer from 1 to 1800.")
    return value


def break_auto_resume(value):
    if type(value) is not bool:
        raise Invalid("Break auto_resume must be true or false.")
    return value


def next_vocalist_color(vocalists):
    """Keep existing choices; select an unused default on the shared boundary."""
    used = {v["color"].lower() for v in vocalists}
    for candidate in COLORS:
        if candidate not in used:
            return candidate
    # Beyond the small default palette, spread new defaults away from the
    # current roster rather than cycling back onto an already-used swatch.
    candidates = []
    for index in range(72):
        rgb = tuple(round(component * 255) for component in colorsys.hls_to_rgb(
            (index * 0.61803398875) % 1, 0.43 if index % 2 else 0.58, 0.52))
        candidate = "#" + "".join(f"{component:02x}" for component in rgb)
        if candidate not in used:
            candidates.append((candidate, rgb))
    existing = [tuple(int(value[i:i + 2], 16) for i in (1, 3, 5)) for value in used]
    return max(candidates, key=lambda entry: min(
        sum((a - b) ** 2 for a, b in zip(entry[1], rgb)) for rgb in existing))[0]


def split_text_at(value, at):
    """Split at a Unicode codepoint offset, never within a common text cluster."""
    if type(at) is not int or not 0 < at < len(value):
        raise Invalid("Choose a split point inside the line, leaving text on both sides.")
    before, after = value[at - 1], value[at]
    mark = unicodedata.category(after).startswith("M")
    modifier = 0x1F3FB <= ord(after) <= 0x1F3FF
    if mark or modifier or before == "\u200d" or after == "\u200d":
        raise Invalid("Choose a split point between complete characters, not inside a combined character or emoji.")
    # A pair of regional indicators forms one flag; only split between pairs.
    if 0x1F1E6 <= ord(before) <= 0x1F1FF and 0x1F1E6 <= ord(after) <= 0x1F1FF:
        count = 0
        for previous in reversed(value[:at]):
            if not 0x1F1E6 <= ord(previous) <= 0x1F1FF:
                break
            count += 1
        if count % 2:
            raise Invalid("Choose a split point outside the flag emoji.")
    left, right = value[:at].strip(), value[at:].strip()
    if not left or not right:
        raise Invalid("Both new lines need lyric text. Choose another split point.")
    return left, right


def parse_lyrics(raw):
    raw = text(raw, "Lyrics", MAX_TEXT).replace("\r\n", "\n").replace("\r", "\n")
    sections, current = [], None
    for line in raw.split("\n"):
        line = line.strip()
        if not line:
            if current is not None and current["lines"]:
                current = None
            continue
        heading = re.fullmatch(r"\[([^\]\n]{1,100})\]", line)
        if heading:
            current = {"id": uid(), "label": heading[1], "lines": []}
            sections.append(current)
        else:
            if current is None:
                current = {"id": uid(), "label": f"Section {len(sections) + 1}", "lines": []}
                sections.append(current)
            current["lines"].append({"id": uid(), "text": line, "vocalist_ids": []})
    sections = [s for s in sections if s["lines"]]
    if not sections:
        raise Invalid("Include at least one lyric line, not just section headings.")
    return sections


def demo():
    """Original sample, not a copyrighted song or fetched search result."""
    sections = parse_lyrics("[Verse 1]\nLeave a little light on\nI'll find my way to you\nThrough the quiet of the city\nThere's a song we never knew\n\n[Chorus]\nMeet me in the middle\nWhere the two roads turn to one\nWe can sing a little louder\nTill the morning comes\n\n[Verse 2]\nYou can take the high road\nI will keep the time\nEvery note a little closer\nYour melody and mine\n\n[Chorus]\nMeet me in the middle\nWhere the two roads turn to one\nWe can sing a little louder\nTill the morning comes")
    return {"revision": 0, "title": "Meet in the Middle", "artist": "Original practice song", "source_url": None,
            "vocalists": [{"id": "voice-1", "name": "You", "color": COLORS[0]},
                          {"id": "voice-2", "name": "Your duet partner", "color": COLORS[1]}], "sections": sections}


def validate_document(doc):
    if not isinstance(doc, dict):
        raise Invalid("Arrangement must be a JSON object.")
    result = {"title": text(doc.get("title"), "Title"),
              "artist": text(doc.get("artist", ""), "Artist", empty=True),
              "source_url": doc.get("source_url"), "vocalists": [], "sections": []}
    if result["source_url"] is not None:
        source = text(result["source_url"], "Source URL", 2000)
        if not source.startswith("https://"):
            raise Invalid("Source URL must use HTTPS.")
    singers = doc.get("vocalists")
    sections = doc.get("sections")
    if not isinstance(singers, list) or len(singers) > 30 or not isinstance(sections, list) or len(sections) > 1000:
        raise Invalid("Arrangement must contain up to 30 vocalists and 1000 sections.")
    ids, names = set(), set()
    for s in singers:
        if not isinstance(s, dict):
            raise Invalid("Invalid vocalist.")
        sid = text(s.get("id"), "Vocalist ID", 100)
        if sid in ids:
            raise Invalid("Duplicate vocalist IDs.")
        ids.add(sid)
        name = text(s.get("name"), "Name", 80)
        if name.casefold() in names:
            raise Invalid("Choose unique vocalist names.")
        names.add(name.casefold())
        singer = {"id": sid, "name": name, "color": color(s.get("color"))}
        # Absence retains legacy document bytes; UI resolves left/right defaults
        # from roster order until the user chooses a persistent alignment.
        if "alignment" in s:
            singer["alignment"] = alignment(s["alignment"])
        result["vocalists"].append(singer)
    used, total = set(), 0
    for s in sections:
        if not isinstance(s, dict):
            raise Invalid("Invalid section.")
        sid = text(s.get("id"), "Section ID", 100)
        if sid in used:
            raise Invalid("Duplicate section or line IDs.")
        used.add(sid)
        lines = s.get("lines")
        if not isinstance(lines, list) or not lines:
            raise Invalid("Every section needs at least one line.")
        new = {"id": sid, "label": text(s.get("label"), "Section label", 100), "lines": []}
        for line in lines:
            if not isinstance(line, dict):
                raise Invalid("Invalid lyric line.")
            lid = text(line.get("id"), "Line ID", 100)
            if lid in used:
                raise Invalid("Duplicate section or line IDs.")
            used.add(lid)
            words = text(line.get("text"), "Lyric line", 5000)
            total += len(words)
            voices = line.get("vocalist_ids")
            if not isinstance(voices, list) or any(not isinstance(v, str) for v in voices) or len(voices) != len(set(voices)) or not set(voices) <= ids:
                raise Invalid("Each lyric line must reference existing vocalists without duplicates.")
            hidden = line.get("hidden", False)
            if type(hidden) is not bool:
                raise Invalid("Line hidden must be true or false.")
            validated = {"id": lid, "text": words, "vocalist_ids": voices}
            if "break_seconds" in line:
                validated["break_seconds"] = break_seconds(line["break_seconds"])
                if voices:
                    raise Invalid("Break markers cannot have vocalist assignments.")
                # Absence means manual Continue; preserve it on JSON restore.
                if "break_auto_resume" in line:
                    validated["break_auto_resume"] = break_auto_resume(line["break_auto_resume"])
            elif "break_auto_resume" in line:
                raise Invalid("break_auto_resume is only valid on break markers.")
            # Preserve legacy documents byte-for-byte until edited. Absence is
            # visible; only explicit visibility choices need a persisted field.
            if "hidden" in line:
                validated["hidden"] = hidden
            new["lines"].append(validated)
        result["sections"].append(new)
    if total > MAX_TEXT:
        raise Invalid("Lyrics exceed 100,000 characters.")
    return result


def join_phrases(phrases):
    """Preserve words and existing punctuation; add a comma only when needed."""
    result = phrases[0].strip()
    for phrase in phrases[1:]:
        separator = " " if re.search(r"[,.;:!?…][\"'’”)]*$", result) else ", "
        result += separator + phrase.strip()
    return result


def merge_lines(lines):
    if any("break_seconds" in line for line in lines):
        raise Invalid("Break markers cannot be merged with lyric lines or other breaks.")
    if len({frozenset(line["vocalist_ids"]) for line in lines}) != 1:
        raise Invalid("Merged lines must have the same vocalist assignments.")
    if len({line.get("hidden", False) for line in lines}) != 1:
        raise Invalid("Merged lines must have the same visibility. Show or hide them consistently first.")
    return {**lines[0], "text": text(join_phrases([line["text"] for line in lines]), "Lyric line", 5000)}


def collapse_lines(lines, maximum):
    """Greedy, sentence-aware packing reaches a fixed point in one pass."""
    result = []
    for line in lines:
        joined = join_phrases([result[-1]["text"], line["text"]]) if result else None
        if result and (
            "break_seconds" not in result[-1] and "break_seconds" not in line
            and set(result[-1]["vocalist_ids"]) == set(line["vocalist_ids"])
            and not result[-1].get("hidden", False) and not line.get("hidden", False)
            and not re.search(r"[.!?;:…][\"'’”)]*$", result[-1]["text"])
            and len(joined) <= maximum
        ):
            result[-1] = {**result[-1], "text": joined}
        else:
            result.append(copy.deepcopy(line))
    return result


def apply_action(doc, action, args):
    if not isinstance(args, dict):
        raise Invalid("Action arguments must be an object.")
    d = copy.deepcopy(doc)
    singers = {v["id"]: v for v in d["vocalists"]}
    if action == "add_vocalist":
        if len(singers) >= 30:
            raise Invalid("Maximum 30 vocalists.")
        name = text(args.get("name"), "Name", 80)
        if any(v["name"].casefold() == name.casefold() for v in singers.values()):
            raise Invalid("Choose a unique vocalist name.")
        d["vocalists"].append({"id": uid(), "name": name, "color": color(args.get("color", next_vocalist_color(d["vocalists"]))),
                               "alignment": alignment(args.get("alignment", "left" if len(singers) % 2 == 0 else "right"))})
    elif action in ("update_vocalist", "remove_vocalist"):
        sid = text(args.get("id"), "Vocalist ID", 100)
        if sid not in singers:
            raise Invalid("Vocalist no longer exists. Refresh the arrangement.")
        if action == "remove_vocalist":
            d["vocalists"] = [v for v in d["vocalists"] if v["id"] != sid]
            for s in d["sections"]:
                for line in s["lines"]:
                    line["vocalist_ids"] = [v for v in line["vocalist_ids"] if v != sid]
        else:
            if "name" in args:
                name = text(args["name"], "Name", 80)
                if any(v["id"] != sid and v["name"].casefold() == name.casefold() for v in singers.values()):
                    raise Invalid("Choose a unique vocalist name.")
                singers[sid]["name"] = name
            if "color" in args:
                singers[sid]["color"] = color(args["color"])
            if "alignment" in args:
                singers[sid]["alignment"] = alignment(args["alignment"])
    elif action == "assign_lines":
        lids, vids = args.get("line_ids"), args.get("vocalist_ids")
        if not isinstance(lids, list) or not lids or not isinstance(vids, list) or any(not isinstance(x, str) for x in lids + vids):
            raise Invalid("Choose at least one lyric line and a list of vocalist IDs.")
        lines = {l["id"]: l for s in d["sections"] for l in s["lines"]}
        if not set(lids) <= lines.keys() or not set(vids) <= singers.keys():
            raise Invalid("Unknown lyric line or vocalist. Refresh the arrangement.")
        if vids and any("break_seconds" in lines[lid] for lid in lids):
            raise Invalid("Break markers cannot have vocalist assignments.")
        for lid in set(lids):
            lines[lid]["vocalist_ids"] = list(dict.fromkeys(vids))
    elif action == "insert_break":
        sid = text(args.get("section_id"), "Section ID", 100)
        section = next((s for s in d["sections"] if s["id"] == sid), None)
        if section is None:
            raise Invalid("Section no longer exists.")
        placement = [key for key in ("before_line_id", "after_line_id") if key in args]
        if len(placement) > 1:
            raise Invalid("Choose at most one of before_line_id or after_line_id.")
        index = len(section["lines"])
        if placement:
            key = placement[0]
            lid = text(args[key], "Placement line ID", 100)
            index = next((i for i, line in enumerate(section["lines"]) if line["id"] == lid), None)
            if index is None:
                raise Invalid("Placement line must exist in the chosen section.")
            if key == "after_line_id":
                index += 1
        section["lines"].insert(index, {
            "id": uid(), "text": text(args.get("text", "Instrumental break"), "Break label", 5000),
            "vocalist_ids": [], "break_seconds": break_seconds(args.get("seconds")),
            "break_auto_resume": break_auto_resume(args.get("auto_resume", False)),
        })
    elif action in ("update_break", "remove_break"):
        lid = text(args.get("id"), "Break ID", 100)
        found = next(((section, index, line) for section in d["sections"]
                      for index, line in enumerate(section["lines"]) if line["id"] == lid), None)
        if found is None or "break_seconds" not in found[2]:
            raise Invalid("Break marker no longer exists.")
        section, index, line = found
        if action == "remove_break":
            section["lines"].pop(index)
            if not section["lines"]:
                d["sections"].remove(section)
        else:
            line["break_seconds"] = break_seconds(args.get("seconds"))
            if "text" in args:
                line["text"] = text(args["text"], "Break label", 5000)
            if "auto_resume" in args:
                line["break_auto_resume"] = break_auto_resume(args["auto_resume"])
    elif action == "rename_section":
        section = next((s for s in d["sections"] if s["id"] == args.get("id")), None)
        if section is None:
            raise Invalid("Section no longer exists.")
        section["label"] = text(args.get("label"), "Section label", 100)
    elif action == "update_line":
        line = next((line for s in d["sections"] for line in s["lines"] if line["id"] == args.get("id")), None)
        if line is None:
            raise Invalid("Lyric line no longer exists.")
        line["text"] = text(args.get("text"), "Lyric line", 5000)
    elif action == "split_line":
        sid = args.get("id")
        found = next(((section, index, line) for section in d["sections"]
                      for index, line in enumerate(section["lines"]) if line["id"] == sid), None)
        if found is None:
            raise Invalid("Lyric line no longer exists. Refresh the sheet.")
        section, index, line = found
        if "break_seconds" in line:
            raise Invalid("Break markers cannot be split.")
        left, right = split_text_at(line["text"], args.get("at"))
        section["lines"][index:index + 1] = [
            {**copy.deepcopy(line), "text": left},
            {**copy.deepcopy(line), "id": uid(), "text": right},
        ]
    elif action == "set_line_hidden":
        lids, hidden = args.get("line_ids"), args.get("hidden")
        if not isinstance(lids, list) or not lids or any(not isinstance(lid, str) for lid in lids) or type(hidden) is not bool:
            raise Invalid("Choose lyric line IDs and a boolean hidden value.")
        lines = {line["id"]: line for section in d["sections"] for line in section["lines"]}
        if not set(lids) <= lines.keys():
            raise Invalid("Lyric line no longer exists. Refresh the sheet.")
        for lid in set(lids):
            lines[lid]["hidden"] = hidden
    elif action == "merge_lines":
        lids = args.get("line_ids")
        if not isinstance(lids, list) or len(lids) < 2 or any(not isinstance(lid, str) for lid in lids) or len(lids) != len(set(lids)):
            raise Invalid("Choose at least two distinct adjacent lyric lines in one section.")
        section = next((s for s in d["sections"] if set(lids) <= {line["id"] for line in s["lines"]}), None)
        if section is None:
            raise Invalid("Merged lines must exist within one section.")
        positions = [i for i, line in enumerate(section["lines"]) if line["id"] in lids]
        first, last = positions[0], positions[-1]
        if last - first + 1 != len(lids):
            raise Invalid("Merged lines must be adjacent.")
        section["lines"][first:last + 1] = [merge_lines(section["lines"][first:last + 1])]
    elif action == "auto_collapse":
        maximum = args.get("max_chars", 72)
        if type(maximum) is not int or not 1 <= maximum <= 5000:
            raise Invalid("max_chars must be an integer from 1 to 5000.")
        sections = d["sections"]
        if "section_id" in args:
            sections = [s for s in sections if s["id"] == args["section_id"]]
            if not sections:
                raise Invalid("Section no longer exists.")
        for section in sections:
            section["lines"] = collapse_lines(section["lines"], maximum)
    elif action in ("import_lyrics", "new_song"):
        d["title"] = text(args.get("title", "Untitled song"), "Title")
        d["artist"] = text(args.get("artist", ""), "Artist", empty=True)
        d["source_url"] = args.get("source_url") if action == "import_lyrics" else None
        d["sections"] = parse_lyrics(args.get("text")) if action == "import_lyrics" else []
    elif action == "update_song":
        for key in ("title", "artist"):
            if key in args:
                d[key] = text(args[key], key.capitalize(), empty=(key == "artist"))
    elif action == "restore_document":
        d = validate_document(args.get("document"))
    else:
        raise Invalid(f"Unknown action: {action}")
    return validate_document(d)


class Store:
    """One global revision, persistent songs, and independent per-song undo."""
    def __init__(self, path):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS state (id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL, body TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS history (seq INTEGER PRIMARY KEY AUTOINCREMENT, body TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS songs (id TEXT PRIMARY KEY, body TEXT NOT NULL, updated_at TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS library_state (id INTEGER PRIMARY KEY CHECK(id=1), current_song_id TEXT NOT NULL, settings TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS setlists (id TEXT PRIMARY KEY, name TEXT NOT NULL, song_ids TEXT NOT NULL)")
            if "song_id" not in {row[1] for row in db.execute("PRAGMA table_info(history)")}:
                db.execute("ALTER TABLE history ADD COLUMN song_id TEXT")
            db.execute("CREATE INDEX IF NOT EXISTS history_song ON history(song_id, seq)")
            if not db.execute("SELECT 1 FROM state WHERE id=1").fetchone():
                db.execute("INSERT INTO state VALUES (1, 0, ?)", (json.dumps(demo()),))
            if not db.execute("SELECT 1 FROM library_state WHERE id=1").fetchone():
                # One atomic, idempotent migration: never rewrite the legacy body
                # or revision, and attach all existing undo entries to that song.
                song_id = uid()
                raw = db.execute("SELECT body FROM state WHERE id=1").fetchone()[0]
                db.execute("INSERT INTO songs VALUES (?, ?, ?)", (song_id, raw, self._now()))
                db.execute("INSERT INTO library_state VALUES (1, ?, ?)", (song_id, json.dumps(DEFAULT_SETTINGS)))
                db.execute("UPDATE history SET song_id=? WHERE song_id IS NULL", (song_id,))
            # Speeds belong to songs, not the global display preferences. On the
            # first migration keep the former speed for the currently open song;
            # there is no historical per-song speed to infer for other songs.
            db.execute("CREATE TABLE IF NOT EXISTS song_settings (song_id TEXT PRIMARY KEY, scroll_speed REAL NOT NULL)")
            current, raw_settings = db.execute("SELECT current_song_id,settings FROM library_state WHERE id=1").fetchone()
            legacy_speed = self._settings_patch({"scroll_speed": json.loads(raw_settings).get("scroll_speed", 24)})["scroll_speed"]
            db.execute("INSERT OR IGNORE INTO song_settings SELECT id, CASE WHEN id=? THEN ? ELSE 24 END FROM songs",
                       (current, legacy_speed))
            # Stable singer IDs are shared by inherited/duplicated song rosters.
            # Keep their presentation separate from per-song lyric snapshots.
            db.execute("CREATE TABLE IF NOT EXISTS vocalist_styles (id TEXT PRIMARY KEY, color TEXT NOT NULL, alignment TEXT NOT NULL)")
            # Prefer the currently visible choices if legacy song copies differ.
            self._seed_styles(db, json.loads(db.execute("SELECT body FROM state WHERE id=1").fetchone()[0]))
            for (raw,) in db.execute("SELECT body FROM songs ORDER BY updated_at DESC,id").fetchall():
                self._seed_styles(db, json.loads(raw))

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        try:
            db.execute("PRAGMA busy_timeout=10000")
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _seed_styles(db, doc):
        for index, singer in enumerate(doc["vocalists"]):
            db.execute("INSERT OR IGNORE INTO vocalist_styles VALUES (?, ?, ?)",
                       (singer["id"], color(singer["color"]),
                        alignment(singer.get("alignment", "left" if index % 2 == 0 else "right"))))

    @staticmethod
    def _with_styles(db, doc):
        styles = {sid: (shade, align) for sid, shade, align in db.execute("SELECT id,color,alignment FROM vocalist_styles")}
        for singer in doc["vocalists"]:
            if singer["id"] in styles:
                singer["color"], singer["alignment"] = styles[singer["id"]]
        return doc

    @staticmethod
    def _song_content(doc):
        result = {key: copy.deepcopy(value) for key, value in doc.items()
                  if key not in ("revision", "song_id", "can_undo", "scroll_speed")}
        for singer in result["vocalists"]:
            singer.pop("color", None)
            singer.pop("alignment", None)
        return result

    @staticmethod
    def _read(db):
        revision, raw = db.execute("SELECT revision, body FROM state WHERE id=1").fetchone()
        doc = json.loads(raw)
        doc["revision"] = revision
        doc["song_id"] = db.execute("SELECT current_song_id FROM library_state WHERE id=1").fetchone()[0]
        doc["scroll_speed"] = db.execute("SELECT scroll_speed FROM song_settings WHERE song_id=?", (doc["song_id"],)).fetchone()[0]
        doc["can_undo"] = bool(db.execute("SELECT 1 FROM history WHERE song_id=? LIMIT 1", (doc["song_id"],)).fetchone())
        return Store._with_styles(db, doc)

    def read(self):
        with self.connect() as db:
            db.execute("BEGIN")
            return self._read(db)

    @staticmethod
    def _now():
        return datetime.now(timezone.utc).isoformat()

    def library(self):
        with self.connect() as db:
            db.execute("BEGIN")
            revision = db.execute("SELECT revision FROM state WHERE id=1").fetchone()[0]
            song_id, settings = db.execute("SELECT current_song_id, settings FROM library_state WHERE id=1").fetchone()
            songs = []
            for sid, body, updated_at in db.execute("SELECT id, body, updated_at FROM songs ORDER BY updated_at DESC, id"):
                doc = json.loads(body)
                songs.append({"id": sid, "title": doc["title"], "artist": doc.get("artist", ""), "updated_at": updated_at})
            setlists = [{"id": sid, "name": name, "song_ids": json.loads(ids)}
                        for sid, name, ids in db.execute("SELECT id, name, song_ids FROM setlists ORDER BY rowid")]
            effective_settings = json.loads(settings)
            effective_settings["scroll_speed"] = db.execute("SELECT scroll_speed FROM song_settings WHERE song_id=?", (song_id,)).fetchone()[0]
            return {"revision": revision, "current_song_id": song_id, "songs": songs,
                    "setlists": setlists, "settings": effective_settings}

    @staticmethod
    def _song_ids(db, value):
        if not isinstance(value, list) or len(value) > 1000 or any(not isinstance(sid, str) for sid in value):
            raise Invalid("song_ids must be a list of up to 1000 song IDs.")
        known = {row[0] for row in db.execute("SELECT id FROM songs")}
        if not set(value) <= known:
            raise Invalid("Setlist contains an unknown song.")
        return list(dict.fromkeys(value))

    @staticmethod
    def _settings_patch(args):
        if not args.keys() <= DEFAULT_SETTINGS.keys():
            raise Invalid("Unknown setting. Supported settings: mode, font_size, scroll_speed, theme, shared_alignment.")
        for key, allowed in (("mode", ("performance", "assignment")), ("theme", ("light", "dark")), ("shared_alignment", ALIGNMENTS)):
            if key in args and args[key] not in allowed:
                raise Invalid(f"{key} must be one of: {', '.join(allowed)}.")
        for key, low, high in (("font_size", 20, 80), ("scroll_speed", 1, 120)):
            if key in args and (type(args[key]) not in (int, float) or not low <= args[key] <= high):
                raise Invalid(f"{key} must be a number from {low} to {high}.")
        return args

    def _library_action(self, db, old, action, args):
        """Return the active document; all mutations share act's transaction."""
        new, song_id = copy.deepcopy(old), old["song_id"]
        if action in ("new_song", "duplicate_song"):
            if action == "new_song":
                new = apply_action(old, action, args)
            else:
                new = validate_document(old)
                new["title"] = text(args.get("title", old["title"][:193] + " (copy)"), "Title")
            song_id = uid()
            db.execute("INSERT INTO songs VALUES (?, ?, ?)", (song_id, json.dumps(new), self._now()))
            db.execute("INSERT INTO song_settings VALUES (?, ?)", (song_id, old["scroll_speed"] if action == "duplicate_song" else 24))
        elif action == "open_song":
            song_id = text(args.get("id"), "Song ID", 100)
            row = db.execute("SELECT body FROM songs WHERE id=?", (song_id,)).fetchone()
            if row is None:
                raise Invalid("Song no longer exists.")
            new = json.loads(row[0])
        elif action == "delete_song":
            target = text(args.get("id"), "Song ID", 100)
            if not db.execute("SELECT 1 FROM songs WHERE id=?", (target,)).fetchone():
                raise Invalid("Song no longer exists.")
            db.execute("DELETE FROM songs WHERE id=?", (target,))
            db.execute("DELETE FROM song_settings WHERE song_id=?", (target,))
            db.execute("DELETE FROM history WHERE song_id=?", (target,))
            for sid, ids in db.execute("SELECT id, song_ids FROM setlists").fetchall():
                db.execute("UPDATE setlists SET song_ids=? WHERE id=?", (json.dumps([s for s in json.loads(ids) if s != target]), sid))
            if target == song_id:
                row = db.execute("SELECT id, body FROM songs ORDER BY updated_at DESC, id LIMIT 1").fetchone()
                if row:
                    song_id, raw = row
                    new = json.loads(raw)
                else:
                    song_id = uid()
                    new = apply_action(old, "new_song", {})
                    db.execute("INSERT INTO songs VALUES (?, ?, ?)", (song_id, json.dumps(new), self._now()))
                    db.execute("INSERT INTO song_settings VALUES (?, 24)", (song_id,))
        elif action in ("create_setlist", "update_setlist", "delete_setlist"):
            if action == "create_setlist":
                db.execute("INSERT INTO setlists VALUES (?, ?, ?)",
                           (uid(), text(args.get("name"), "Setlist name"), json.dumps(self._song_ids(db, args.get("song_ids", [])))))
            else:
                sid = text(args.get("id"), "Setlist ID", 100)
                row = db.execute("SELECT name, song_ids FROM setlists WHERE id=?", (sid,)).fetchone()
                if row is None:
                    raise Invalid("Setlist no longer exists.")
                if action == "delete_setlist":
                    db.execute("DELETE FROM setlists WHERE id=?", (sid,))
                else:
                    name = text(args.get("name", row[0]), "Setlist name")
                    ids = self._song_ids(db, args["song_ids"]) if "song_ids" in args else json.loads(row[1])
                    db.execute("UPDATE setlists SET name=?,song_ids=? WHERE id=?", (name, json.dumps(ids), sid))
        elif action == "update_settings":
            settings = json.loads(db.execute("SELECT settings FROM library_state WHERE id=1").fetchone()[0])
            patch = self._settings_patch(args)
            if "scroll_speed" in patch:
                db.execute("UPDATE song_settings SET scroll_speed=? WHERE song_id=?", (patch["scroll_speed"], song_id))
            settings.update({key: value for key, value in patch.items() if key != "scroll_speed"})
            db.execute("UPDATE library_state SET settings=? WHERE id=1", (json.dumps(settings),))
        elif action != "save_song":
            raise Invalid(f"Unknown action: {action}")
        db.execute("UPDATE library_state SET current_song_id=? WHERE id=1", (song_id,))
        return new

    def act(self, action, args, expected_revision):
        if type(expected_revision) is not int:
            raise Invalid("expected_revision is required. Read the latest arrangement before editing.")
        if not isinstance(args, dict):
            raise Invalid("Action arguments must be an object.")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            old = self._read(db)
            if old["revision"] != expected_revision:
                raise Conflict("The arrangement changed. Refresh it, then try your edit again.")
            if action == "undo":
                row = db.execute("SELECT seq, body FROM history WHERE song_id=? ORDER BY seq DESC LIMIT 1", (old["song_id"],)).fetchone()
                if not row:
                    raise Invalid("Nothing to undo.")
                new = json.loads(row[1])
                db.execute("DELETE FROM history WHERE seq=?", (row[0],))
            elif action in ("new_song", "save_song", "duplicate_song", "open_song", "delete_song",
                            "create_setlist", "update_setlist", "delete_setlist", "update_settings"):
                new = self._library_action(db, old, action, args)
            else:
                new = apply_action(old, action, args)
                if action == "update_vocalist" and ("color" in args or "alignment" in args):
                    singer = next(v for v in new["vocalists"] if v["id"] == text(args.get("id"), "Vocalist ID", 100))
                    db.execute("UPDATE vocalist_styles SET color=?,alignment=? WHERE id=?",
                               (singer["color"], singer["alignment"], singer["id"]))
                old_content = self._song_content(old)
                # Repeated idempotent edits still advance the global fence, but
                # must not hide real edits or evict their undo snapshots.
                if self._song_content(new) != old_content:
                    db.execute("INSERT INTO history(body, song_id) VALUES (?, ?)", (json.dumps(old), old["song_id"]))
                    db.execute("DELETE FROM history WHERE song_id=? AND seq NOT IN (SELECT seq FROM history WHERE song_id=? ORDER BY seq DESC LIMIT 100)",
                               (old["song_id"], old["song_id"]))
            # Imports/undo can introduce singers, but old snapshots never reset
            # an existing singer's global style.
            self._seed_styles(db, new)
            new = self._with_styles(db, new)
            # Transport metadata never becomes authoritative song content.
            new = {key: value for key, value in new.items() if key not in ("revision", "song_id", "can_undo", "scroll_speed")}
            raw = json.dumps(new)
            active_id = db.execute("SELECT current_song_id FROM library_state WHERE id=1").fetchone()[0]
            db.execute("UPDATE state SET revision=?,body=? WHERE id=1", (old["revision"] + 1, raw))
            if action not in ("open_song", "delete_song", "create_setlist", "update_setlist", "delete_setlist", "update_settings"):
                db.execute("UPDATE songs SET body=?,updated_at=? WHERE id=?", (raw, self._now(), active_id))
            return self._read(db)
