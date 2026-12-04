"""Song search filtering tests. Fixtures never establish provider availability."""
import unittest
from vocal_split.domain import Invalid
from vocal_split.lyrics import search_songs


class SearchTests(unittest.TestCase):
    def test_only_exact_azlyrics_song_pages_survive_web_index(self):
        calls = []
        def search(query, **kwargs):
            calls.append(query)
            return [
                {"title": "Artist - Song Lyrics", "href": "https://www.azlyrics.com/lyrics/artist/song.html"},
                {"title": "Duplicate", "href": "https://azlyrics.com/lyrics/artist/song.html"},
                {"title": "Other site", "href": "https://evil.test/lyrics/artist/song.html"},
                {"title": "Search route", "href": "https://www.azlyrics.com/search/?q=song"},
                {"title": "http", "href": "http://www.azlyrics.com/lyrics/artist/song.html"},
                {"title": "Redirect target", "href": "https://www.azlyrics.com/lyrics/artist/song.html?redirect=evil"},
            ]
        result = search_songs("Artist Song", searcher=search)
        self.assertEqual(calls, ["site:azlyrics.com/lyrics/ Artist Song"])
        self.assertEqual(len(result["results"]), 1)
        self.assertEqual(result["results"][0]["title"], "Artist - Song Lyrics")
        self.assertNotIn("text", result["results"][0], "Search results are not fetched lyrics")

    def test_empty_result_is_not_invented_and_failure_is_visible(self):
        self.assertEqual(search_songs("No result", searcher=lambda *a, **k: [])["results"], [])
        def failure(*a, **kwargs): raise TimeoutError()
        with self.assertRaisesRegex(Invalid, "temporarily unavailable"):
            search_songs("Song", searcher=failure)
        with self.assertRaises(Invalid): search_songs("", searcher=failure)


if __name__ == "__main__": unittest.main()
