"""Real Chromium checks for the public, sample-only Pages site.

Run with an existing environment containing Playwright and Chromium:
    python tests/site_smoke.py
Optional screenshots are written only to the explicitly selected directory:
    python tests/site_smoke.py --screenshots /tmp/vocal-split-site-review
No app server, private data, provider access, or external network is used.
"""
from __future__ import annotations

import argparse
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from threading import Thread
from urllib.parse import unquote, urlsplit

from playwright.sync_api import sync_playwright


ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "site"
PREFIX = "/vocal-split/"
ASSETS = {"index.html", "style.css", "demo.js"}
INITIAL = ["one", "two", "one", "both", "both", "both"]


class ProjectPageHandler(SimpleHTTPRequestHandler):
    """Serve only the three site files, at the actual Pages project subpath."""

    def do_GET(self):
        path = unquote(urlsplit(self.path).path)
        name = path[len(PREFIX):] if path.startswith(PREFIX) else None
        if name not in ASSETS | {""}:
            self.send_error(404)
            return
        self.path = "/" + (name or "index.html")
        super().do_GET()

    def log_message(self, *_args):
        pass


def assignments(page):
    return page.locator(".lyric-row").evaluate_all("rows => rows.map(row => row.dataset.assignment)")


def assert_layout(page, width):
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), f"Horizontal overflow at {width}"
    small = page.locator("button:visible, nav a:visible, .button:visible").evaluate_all("""els => els
      .map(el => ({text: el.textContent.trim(), ...(() => {
        const rect = el.getBoundingClientRect(); return {width: rect.width, height: rect.height};
      })()})).filter(rect => rect.width < 43.9 || rect.height < 43.9)""")
    assert not small, f"Small touch targets at {width}: {small}"
    clipped = page.locator(".lyric-line:visible .line-text, .performance-line:visible > span:first-child").evaluate_all(
        "els => els.filter(el => el.scrollWidth > el.clientWidth + 1).map(el => el.textContent)"
    )
    assert not clipped, f"Clipped lyrics at {width}: {clipped}"


def assert_private_boundary(page, context):
    assert page.locator("input, textarea, form, [contenteditable], iframe, audio, video").count() == 0
    assert not context.cookies()
    assert page.evaluate("Object.keys(localStorage).length") == 0
    assert page.evaluate("Object.keys(sessionStorage).length") == 0
    assert page.evaluate("async () => (await navigator.serviceWorker.getRegistrations()).length") == 0
    assert page.evaluate("async () => (await indexedDB.databases()).length") == 0
    assert page.evaluate("async () => (await caches.keys()).length") == 0


def inspect_width(browser, origin, width, screenshots):
    context = browser.new_context(viewport={"width": width, "height": 1000}, device_scale_factor=1,
                                  is_mobile=True, has_touch=True, reduced_motion="reduce")
    page = context.new_page()
    errors, requests, external, responses = [], [], [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: errors.append(f"console {message.type}: {message.text}")
            if message.type in {"error", "warning"} else None)
    page.on("response", lambda response: responses.append((response.status, response.url)))

    def route_request(route):
        url = route.request.url
        requests.append(url)
        if not url.startswith(origin + PREFIX):
            external.append(url)
            route.abort()
        else:
            route.continue_()

    context.route("**/*", route_request)
    try:
        response = page.goto(origin + PREFIX, wait_until="networkidle")
        assert response.status == 200
        assert page.title() == "Vocal Split — Give every voice its place"
        assert page.locator("h1").inner_text() == "Give every voice\nits place."
        download = page.locator("#download").inner_text()
        assert "v0.2.1 are Developer ID–signed and Apple-notarized" in download
        assert "Windows installer is unsigned" in download and "Windows SmartScreen" in download
        assert "These early builds have no publisher" not in download
        assert "ChatGPT agent access is not ready" in download
        assert "Signing in does not enable chat or voice" in download
        assert page.locator("#download > a").get_attribute("href") == \
            "https://github.com/bkrabach/vocal-split/releases/latest"
        assert page.locator(".lyric-row").count() == 6
        assert assignments(page) == INITIAL
        assert page.evaluate("matchMedia('(prefers-reduced-motion: reduce)').matches")
        assert_layout(page, width)
        if screenshots:
            page.screenshot(path=str(screenshots / f"site-{width}-full.png"), full_page=True)
            page.screenshot(path=str(screenshots / f"site-{width}-top.png"))
            page.locator("#demo").screenshot(path=str(screenshots / f"site-{width}-sample.png"))

        page.get_by_role("link", name="Try the sample", exact=True).tap()
        assert page.evaluate("location.hash") == "#sample"
        page.get_by_role("button", name="Singer 2", exact=True).tap()
        assert page.get_by_role("button", name="Singer 2", exact=True).get_attribute("aria-pressed") == "true"
        page.locator(".lyric-line").first.tap()
        assert assignments(page)[0] == "two"
        assert "Singer 2" in page.locator(".lyric-line").first.get_attribute("aria-label")
        assert "Line 1 assigned to Singer 2" in page.locator("#demo-status").inner_text()

        page.get_by_role("button", name="Both singers", exact=True).tap()
        page.get_by_role("button", name="Assign verse", exact=True).tap()
        assert assignments(page)[:3] == ["both"] * 3
        assert page.locator(".lyric-row").first.evaluate("el => getComputedStyle(el).backgroundImage").startswith("linear-gradient")
        page.get_by_role("button", name="Unassigned", exact=True).tap()
        page.get_by_role("button", name="Assign chorus", exact=True).tap()
        assert assignments(page)[3:] == ["none"] * 3
        assert page.locator(".lyric-row").nth(3).locator(".voice-tag").first.inner_text() == "Unassigned"

        # Native keyboard semantics: a focused lyric button activates with Enter.
        page.get_by_role("button", name="Singer 1", exact=True).focus()
        page.keyboard.press("Enter")
        focused = page.get_by_role("button", name="Singer 1", exact=True).evaluate("""el => {
          const style = getComputedStyle(el);
          return [el.matches(':focus-visible'), style.outlineWidth, style.outlineOffset];
        }""")
        assert focused == [True, "3px", "4px"], f"Selected voice needs distinct focus: {focused}"
        page.locator(".lyric-line").nth(1).focus()
        page.keyboard.press("Enter")
        assert assignments(page)[1] == "one"
        modified = assignments(page)

        page.get_by_role("button", name="Performance", exact=True).tap()
        assert page.get_by_role("button", name="Performance", exact=True).get_attribute("aria-pressed") == "true"
        assert page.locator(".lyric-line:visible").count() == 0
        assert page.locator(".performance-line:visible").count() == 6
        assert page.locator(".voice-panel:visible, .section-assign:visible").count() == 0
        assert assignments(page) == modified
        assert_layout(page, width)
        if screenshots:
            page.locator("#demo").screenshot(path=str(screenshots / f"site-{width}-performance.png"))
        page.get_by_role("button", name="Arrange", exact=True).tap()
        assert page.locator(".lyric-line:visible").count() == 6
        assert assignments(page) == modified

        page.get_by_role("button", name="Reset sample").tap()
        assert assignments(page) == INITIAL
        assert page.get_by_role("button", name="Singer 1", exact=True).get_attribute("aria-pressed") == "true"
        page.get_by_role("button", name="Both singers", exact=True).tap()
        page.get_by_role("button", name="Assign verse", exact=True).tap()
        page.reload(wait_until="networkidle")
        assert assignments(page) == INITIAL, "Refresh must discard sample changes"
        assert_private_boundary(page, context)
        assert not external, f"Non-static-origin network attempted: {external}"
        assert not errors, f"Browser errors at {width}: {errors}"
        assert all(status == 200 for status, _url in responses), responses
        requested_files = {urlsplit(url).path.removeprefix(PREFIX) for url in requests}
        assert requested_files == {"", "style.css", "demo.js"}, requested_files
        return {"width": width, "touch": True, "keyboard": True, "layout": "pass", "demo": "pass",
                "privacy": "pass", "js_errors": errors, "non_static_requests": external,
                "requested_files": sorted(requested_files)}
    finally:
        context.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(ProjectPageHandler, directory=str(SITE)))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    checks = []
    try:
        origin = f"http://127.0.0.1:{server.server_port}"
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            try:
                checks = [inspect_width(browser, origin, width, args.screenshots) for width in (390, 768, 1024)]
                no_js = browser.new_context(java_script_enabled=False, viewport={"width": 390, "height": 844})
                page = no_js.new_page()
                page.goto(origin + PREFIX, wait_until="networkidle")
                assert page.locator(".noscript-note").is_visible()
                assert page.locator(".line-text:visible").count() == 6
                assert page.locator("#setup").is_visible()
                no_js.close()
            finally:
                browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()
    print(json.dumps({"status": "PASS", "project_subpath": PREFIX, "checks": checks,
                      "no_javascript_content": "pass", "server": "stopped", "browser": "closed"}, indent=2))


if __name__ == "__main__":
    main()
