"""Chromium touch/keyboard tests against explicit synthetic ChatGPT API fixtures.

No real login, tokens, network provider, microphone or user data is used.
This checks the browser contract; test_codex_agent checks the server/transport.
"""
from __future__ import annotations

import argparse
import asyncio
import copy
from pathlib import Path
from urllib.parse import urlsplit

from playwright.async_api import async_playwright, expect

from ipad_smoke import Fixture as LibraryFixture


class Fixture(LibraryFixture):
    def __init__(self):
        super().__init__()
        self.account = {"backend": "codex", "available": True, "signed_in": False, "plan": None,
                        "verified": False, "detail": "SIMULATED: Not signed in.", "login": {"status": "idle"}}
        self.requests = []
        self.external = []
        self.untrusted_link = False
        self.fail_next_account = False
        self.lose_next_login_response = False
        self.stall_next_login = False
        self.browser_opened = False  # explicit native-opener result fixture
        self.stalled_login = asyncio.Event()
        self.release_login = asyncio.Event()
        self.songs["song1"]["vocalists"] = [{"id": "a", "name": "Singer 1", "color": "#b8cd91"},
                                                {"id": "b", "name": "Singer 2", "color": "#9ebdd1"}]
        self.songs["song1"]["title"] = "Synthetic login test"
        self.songs["song1"]["artist"] = ""

    async def route(self, route):
        request = route.request
        url = urlsplit(request.url)
        if url.netloc != "fixture.local":
            self.external.append(request.url)
            return await route.abort()
        path = url.path
        if path.startswith("/api/agent/"):
            self.requests.append((request.method, path, copy.deepcopy(request.post_data_json) if request.method == "POST" else None))
            if path == "/api/agent/account":
                if self.fail_next_account:
                    self.fail_next_account = False
                    return await route.abort()
            elif path == "/api/agent/login":
                method = request.post_data_json["method"]
                self.account["login"] = {"status": "pending", "method": method,
                    "auth_url": "https://untrusted.invalid/login" if self.untrusted_link else "https://auth.openai.com/device",
                    "browser_opened": self.browser_opened}
                if method == "device":
                    self.account["login"]["user_code"] = "TEST-ONLY"
                if self.lose_next_login_response:
                    self.lose_next_login_response = False
                    return await route.abort()
                if self.stall_next_login:
                    self.stall_next_login = False
                    self.stalled_login.set()
                    await self.release_login.wait()
            elif path == "/api/agent/login/cancel":
                self.account["login"] = {"status": "cancelled"}
            elif path == "/api/agent/logout":
                self.account.update(signed_in=False, plan=None, detail="SIMULATED: Signed out.", login={"status": "idle"})
            else:
                raise AssertionError(path)
            return await route.fulfill(json=copy.deepcopy(self.account))
        if path == "/api/status":
            # Deliberately exclude login URL and code from passive app status.
            safe = {key: value for key, value in self.account.items() if key != "login"}
            return await route.fulfill(json={"agent": safe, "voice": {"live": {"available": False, "detail": "Separate API setup required."}}})
        if path == "/api/performance":
            return await route.fulfill(json={"commands": []})
        return await super().route(route)


async def check(browser, width, screenshots):
    fixture = Fixture()
    errors = []
    context = await browser.new_context(viewport={"width": width, "height": 900}, has_touch=True)
    page = await context.new_page()
    await page.add_init_script("""window.SpeechRecognition = class {
      constructor() { window.fixtureRecognition = this; }
      start() { window.fixtureListening = true; this.onstart?.(); }
      stop() { window.fixtureListening = false; this.onend?.(); }
      abort() { window.fixtureListening = false; this.onend?.(); }
    };""")
    page.on("pageerror", lambda error: errors.append(str(error)))
    await page.route("**/*", fixture.route)
    try:
        await page.goto("https://fixture.local/")
        await expect(page.locator("#performance-title")).to_have_text("Synthetic login test")
        await expect(page.locator("#send-chat")).to_be_disabled()
        assert not fixture.requests, "Page load must not begin sign-in or spawn an account lookup"
        if width <= 700:
            await expect(page.locator("#open-assistant")).not_to_be_visible()
            await page.locator("#stage-more summary").tap()
            await expect(page.locator("#open-assistant")).to_be_visible()
        await page.locator("#open-assistant").tap()
        await expect(page.locator("#chatgpt-account")).to_be_visible()
        await expect(page.locator("#account-status")).to_contain_text("Not signed in")
        await expect(page.locator("#chatgpt-refresh")).to_be_enabled()
        assert fixture.requests == [("GET", "/api/agent/account", None)]
        await page.locator("#chatgpt-login").tap()
        await expect(page.locator("#chatgpt-auth-link")).to_have_attribute("href", "https://auth.openai.com/device")
        await expect(page.locator("#chatgpt-login")).to_be_disabled()
        await expect(page.locator("#chatgpt-cancel")).to_be_visible()
        await expect(page.locator("#send-chat")).to_be_disabled()
        assert fixture.requests[-1] == ("POST", "/api/agent/login", {"method": "browser"})
        await expect(page.locator("#account-status")).to_contain_text("Open the sign-in page")
        await expect(page.locator("#chatgpt-auth-link")).to_have_text("Open sign-in page ↗")
        if screenshots:
            await page.screenshot(path=str(screenshots / f"chatgpt-{width}-pending.png"))
        await page.locator("#chatgpt-cancel").tap()
        await expect(page.locator("#chatgpt-auth-link")).not_to_be_visible()
        await expect(page.locator("#account-status")).to_contain_text("Sign-in cancelled")
        await expect(page.locator("#chatgpt-login")).to_be_enabled()
        fixture.browser_opened = True
        await page.locator("#chatgpt-login").tap()
        await expect(page.locator("#account-status")).to_contain_text("browser that opened")
        await expect(page.locator("#chatgpt-auth-link")).to_have_text("Reopen sign-in page ↗")
        fixture.account["login"] = {"status": "failed", "error": "RAW-ERROR-CANARY?token=synthetic"}
        await page.locator("#chatgpt-refresh").tap()
        await expect(page.locator("#account-status")).to_contain_text("sign-in did not complete")
        await expect(page.locator("#chatgpt-auth-link")).not_to_have_attribute("href")
        assert "RAW-ERROR-CANARY" not in await page.locator("body").inner_text()
        await expect(page.locator("#chatgpt-login")).to_be_enabled()
        fixture.account["login"] = {"status": "pending", "method": "browser",
                                    "auth_url": "https://auth.openai.com/device",
                                    "browser_opened": False, "browser_open_status": "unknown"}
        await page.locator("#chatgpt-refresh").tap()
        await expect(page.locator("#account-status")).to_contain_text("may still open later")
        await expect(page.locator("#chatgpt-auth-link")).to_have_attribute("href", "https://auth.openai.com/device")
        await page.locator("#chatgpt-cancel").tap()
        await page.locator("#chatgpt-alternative summary").tap()
        await page.locator("#chatgpt-device").tap()
        await expect(page.locator("#chatgpt-code")).to_have_text("TEST-ONLY")
        assert fixture.requests[-1] == ("POST", "/api/agent/login", {"method": "device"})
        fixture.account.update(signed_in=True, plan="plus", login={"status": "completed"}, detail="SIMULATED signed in.")
        await page.locator("#chatgpt-refresh").tap()
        await expect(page.locator("#account-status")).to_contain_text("Signed in with ChatGPT (plus)")
        await expect(page.locator("#chatgpt-code")).not_to_be_visible()
        await expect(page.locator("#chatgpt-auth-link")).not_to_be_visible()
        await expect(page.locator("#send-chat")).to_be_disabled()
        await expect(page.locator("#microphone")).to_be_disabled()
        await expect(page.locator("#account-status")).to_contain_text("Agent chat is disabled")
        fixture.account["chat_available"] = False
        await page.locator("#chatgpt-refresh").tap()
        await expect(page.locator("#send-chat")).to_be_disabled()
        # Hypothetical capable fixture exercises UI behavior only. Production
        # Codex 0.174.0 always reports false and never starts inference.
        fixture.account["chat_available"] = True
        await page.locator("#chatgpt-refresh").tap()
        await expect(page.locator("#send-chat")).to_be_enabled()
        await page.locator("#chat-message").fill("Read the synthetic sheet.")
        await page.locator("#send-chat").tap()
        await expect(page.locator("#chat-log")).to_contain_text("SIMULATED response")
        await expect(page.locator("#chat-log .message-label").last).to_have_text("CHATGPT · CODEX")
        await page.locator("#microphone").tap()
        await expect(page.locator("#microphone")).to_have_text("Stop & send")
        fixture.fail_next_account = True
        await page.locator("#chatgpt-refresh").tap()
        await expect(page.locator("#account-status")).to_contain_text("could not be confirmed")
        assert not await page.evaluate("window.fixtureListening"), "Uncertain account must stop microphone"
        await expect(page.locator("#microphone")).to_be_disabled()
        await page.locator("#chatgpt-refresh").tap()
        await expect(page.locator("#microphone")).to_be_enabled()
        await page.locator("#microphone").tap()
        await page.locator("#chatgpt-logout").tap()
        assert not await page.evaluate("window.fixtureListening"), "Auth transition must stop microphone"
        await expect(page.locator("#account-status")).to_contain_text("Signed out")
        await expect(page.locator("#send-chat")).to_be_disabled()
        # Defense in depth: untrusted URL must never become a clickable link.
        fixture.untrusted_link = True
        await page.locator("#chatgpt-login").tap()
        await expect(page.locator("#account-status")).to_contain_text("supported OpenAI sign-in link")
        assert not await page.locator("#chatgpt-auth-link").get_attribute("href")
        await page.locator("#chatgpt-cancel").tap()
        before = len([r for r in fixture.requests if r[0] == "POST"])
        fixture.fail_next_account = True
        await page.locator("#chatgpt-refresh").tap()
        await expect(page.locator("#account-status")).to_contain_text("could not be confirmed")
        assert len([r for r in fixture.requests if r[0] == "POST"]) == before, "Failed GET cannot retry login"
        assert not await page.locator("#chatgpt-auth-link").get_attribute("href")
        await page.locator("#chatgpt-refresh").tap()
        await expect(page.locator("#chatgpt-login")).to_be_enabled()
        await page.locator("#chatgpt-login").focus()
        await page.keyboard.press("Enter")
        await expect(page.locator("#chatgpt-cancel")).to_be_visible()
        await page.locator("#chatgpt-cancel").tap()
        await expect(page.locator("#chatgpt-cancel")).not_to_be_visible()
        await expect(page.locator("#chatgpt-login")).to_be_enabled()
        fixture.untrusted_link = False
        fixture.lose_next_login_response = True
        await page.locator("#chatgpt-login").tap()
        await expect(page.locator("#account-status")).to_contain_text("could not be confirmed")
        await expect(page.locator("#chatgpt-login")).to_be_disabled()
        posts = len([r for r in fixture.requests if r[0] == "POST"])
        await page.locator("#chatgpt-refresh").tap()
        await expect(page.locator("#chatgpt-cancel")).to_be_visible()
        assert len([r for r in fixture.requests if r[0] == "POST"]) == posts
        await page.locator("#chatgpt-cancel").tap()
        await expect(page.locator("#chatgpt-login")).to_be_enabled()
        # A hanging accepted POST needs a bounded unknown outcome, not a replay.
        await page.clock.install()
        fixture.stall_next_login = True
        await page.locator("#chatgpt-login").tap()
        await fixture.stalled_login.wait()
        # A cold runtime may initialize before it starts account login. The UI
        # must not abandon that accepted operation at the old 20-second limit.
        await page.clock.run_for(21000)
        await expect(page.locator("#chatgpt-login")).to_be_disabled()
        await expect(page.locator("#account-status")).to_contain_text("Contacting")
        await page.clock.run_for(110000)
        await expect(page.locator("#account-status")).to_contain_text("could not be confirmed")
        await expect(page.locator("#chatgpt-refresh")).to_be_enabled()
        posts = len([r for r in fixture.requests if r[0] == "POST"])
        await page.locator("#chatgpt-refresh").tap()
        await expect(page.locator("#chatgpt-cancel")).to_be_visible()
        assert len([r for r in fixture.requests if r[0] == "POST"]) == posts
        fixture.release_login.set()
        await page.locator("#chatgpt-cancel").tap()
        await expect(page.locator("#chatgpt-login")).to_be_enabled()
        assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert await page.locator("#assistant-dialog").evaluate("el => el.scrollWidth <= el.clientWidth")
        sizes = await page.locator("#chatgpt-account button:visible, #chatgpt-account summary:visible").evaluate_all(
            "els => els.map(el => ({text:el.textContent, width:el.getBoundingClientRect().width, height:el.getBoundingClientRect().height})).filter(r => r.width < 44 || r.height < 44)")
        assert not sizes, sizes
        assert not errors, errors
        assert not fixture.external, fixture.external
        return {"width": width, "status": "PASS", "provider_calls": 0,
                "checks": ["no-eager-auth", "browser-login", "cancel", "device-code", "fail-closed-agent", "synthetic-capable-chat", "logout", "reject-untrusted-link", "no-retry", "bounded-wait", "speech-stops-on-auth", "keyboard", "touch", "layout"]}
    finally:
        await context.close()


async def main(screenshots):
    if screenshots:
        screenshots.mkdir(parents=True, exist_ok=True)
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            checks = [await check(browser, width, screenshots) for width in (390, 768, 1024)]
            print({"status": "PASS", "checks": checks, "evidence": "synthetic browser fixtures, not a live ChatGPT login"})
        finally:
            await browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    asyncio.run(main(args.screenshots))
