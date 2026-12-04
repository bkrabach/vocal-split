"""Narrow AZLyrics import: exact public song URLs only, no bypass or crawl."""
from __future__ import annotations

import html
import re
import threading
import time
from html.parser import HTMLParser
from urllib.error import HTTPError, URLError
from urllib.parse import quote_plus, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .domain import Invalid, text

_search_cache = {}
_search_lock = threading.Lock()


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def song_url(value):
    value = text(value, "AZLyrics URL", 2000)
    url = urlsplit(value)
    if (url.scheme != "https" or url.netloc not in ("www.azlyrics.com", "azlyrics.com")
            or not re.fullmatch(r"/lyrics/[a-z0-9]+/[a-z0-9]+\.html", url.path)
            or url.query or url.fragment or url.username or url.password):
        raise Invalid("Use an exact HTTPS AZLyrics song URL, such as https://www.azlyrics.com/lyrics/artist/song.html.")
    return "https://www.azlyrics.com" + url.path


class LyricsParser(HTMLParser):
    """Recognize AZLyrics' explicit lyric-block marker, not unrelated page text."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.in_title = False
        self.title = []
        self.parts = []
        self.active = False
        self.finished = False

    def handle_comment(self, data):
        if "Usage of azlyrics.com content" in data and not self.finished:
            self.active = True

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self.in_title = True
        if self.active and tag == "br":
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False
        if self.active and tag == "div":
            self.active = False
            self.finished = True

    def handle_data(self, data):
        if self.in_title:
            self.title.append(data)
        if self.active:
            # Source newlines format the HTML; only <br> defines sung lines.
            self.parts.append(data.replace("\r", "").replace("\n", ""))


def parse_page(body, url):
    parser = LyricsParser()
    parser.feed(body)
    raw = "".join(parser.parts)
    raw = re.sub(r"\n{3,}", "\n\n", raw).strip()
    if not parser.finished or not raw or len(raw) > 100_000:
        raise Invalid("AZLyrics did not return a recognizable lyric sheet. Open the song in your browser and paste lyrics you have permission to use.")
    title = html.unescape("".join(parser.title))
    match = re.match(r'(.+?)\s+-\s+["\u201c]?(.+?)["\u201d]?\s+Lyrics(?:\s*\|.*)?$', title, re.I)
    artist, name = (match[1].strip(), match[2].strip('"\u201c\u201d ')) if match else ("", "Imported song")
    return {"title": name, "artist": artist, "text": raw, "source_url": url}


def fetch_lyrics(value):
    url = song_url(value)
    request = Request(url, headers={"User-Agent": "VocalSplit/0.1 (personal lyric arrangement; single-page import)", "Accept": "text/html"})
    try:
        with build_opener(NoRedirect()).open(request, timeout=15) as response:
            content_type = response.headers.get("Content-Type", "")
            if "text/html" not in content_type:
                raise Invalid("AZLyrics returned a non-HTML response. Paste the lyrics instead.")
            body = response.read(2_000_001)
            if len(body) > 2_000_000:
                raise Invalid("AZLyrics response is too large.")
            return parse_page(body.decode("utf-8", errors="replace"), url)
    except (HTTPError, URLError, TimeoutError, OSError) as exc:
        code = getattr(exc, "code", None)
        detail = f" (HTTP {code})" if code else ""
        raise Invalid(f"AZLyrics could not be imported{detail}. No access controls were bypassed. Open the song in your browser and paste lyrics you have permission to use.") from None


def search_link(query):
    query = text(query, "Song or artist", 200)
    return {"url": "https://search.azlyrics.com/search.php?q=" + quote_plus(query),
            "notice": "Search opens AZLyrics in your browser. Automated AZLyrics search is not used. Copy a song URL back here, or paste lyrics you have permission to use."}


def search_songs(query, searcher=None):
    """Search a web index for song pages, not AZLyrics' blocked search route."""
    query = text(query, "Song or artist", 200)
    key = query.casefold()
    public_search = searcher is None
    with _search_lock:
        cached = _search_cache.get(key)
        if searcher is None and cached and time.monotonic() - cached[0] < 300:
            return {**cached[1], "cached": True}
    try:
        if searcher is None:
            from ddgs import DDGS
            searcher = DDGS(timeout=10).text
        matches = searcher("site:azlyrics.com/lyrics/ " + query, max_results=12)
    except Exception:
        raise Invalid("Song search is temporarily unavailable. Try again later, or use the exact-URL/paste option. No song was imported.") from None
    results, seen = [], set()
    for result in matches:
        if not isinstance(result, dict):
            continue
        try:
            url = song_url(result.get("href") or result.get("url"))
            title = text(result.get("title"), "Search title", 500)
        except Invalid:
            continue
        if url in seen:
            continue
        seen.add(url)
        results.append({"title": title, "url": url})
        if len(results) == 10:
            break
    answer = {"query": query, "results": results, "cached": False, "source": "web-index",
              "notice": "AZLyrics song pages found through a web search index. Choose a result to preview and import; search results are not lyrics. Source access restrictions remain in effect."}
    if public_search:
        with _search_lock:
            if len(_search_cache) >= 64:
                _search_cache.pop(next(iter(_search_cache)))
            _search_cache[key] = (time.monotonic(), answer)
    return answer
