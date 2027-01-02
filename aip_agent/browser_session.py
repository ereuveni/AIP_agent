"""Read a publisher's site through the dedicated browser, after the user has passed its bot check there.

The user passes the check; nothing here answers, hides from or retries one. Requests are
made by the open page itself, one at a time, and a new check stops the work at once.
"""
from __future__ import annotations

import base64
import re
from urllib.parse import urlsplit

import requests

from .link_source import BotCheckError, SignInRequired, is_bot_check

PAUSE = 1.0

FETCH = """async ([url, timeout]) => {
  const r = await fetch(url, {credentials: 'same-origin', signal: AbortSignal.timeout(timeout)});
  const bytes = new Uint8Array(await r.arrayBuffer());
  let text = '';
  for (let i = 0; i < bytes.length; i += 32768) text += String.fromCharCode(...bytes.subarray(i, i + 32768));
  return {url: r.url, status: r.status, type: r.headers.get('content-type') || '',
          check: r.headers.get('cf-mitigated') || '', body: btoa(text)};
}"""


def open_tabs(context):
    """List (page, address) as the browser reports them now.

    Playwright updates page.url only while it handles browser events. Between scans nothing does, so
    after the user signs in page.url still holds the sign-in address. Asking each page refreshes it.
    """
    tabs = []
    for _ in range(2):  # the first pass also reveals tabs the user opened meanwhile
        tabs = []
        for page in list(context.pages if context else []):
            try:
                tabs.append((page, page.evaluate("location.href")))
            except Exception:
                continue  # closed, or between two pages; the next check will see it
    return tabs


def fetch_in_page(context, url: str, timeout: float):
    """Run on the browser's own thread. Return None when no open tab shows the publisher's site."""
    host = urlsplit(url).netloc
    error = None
    for page, address in reversed(open_tabs(context)):
        if urlsplit(address).netloc != host:
            continue
        try:
            return page.evaluate(FETCH, [url, int(timeout * 1000)])
        except Exception as problem:
            error = problem
    if error:
        raise requests.ConnectionError(f"The browser could not read {url}: {str(error).splitlines()[0]}")
    return None


def needs_sign_in(response) -> bool:
    if response.status_code in {401, 403}:
        return True
    return ("html" in response.headers["content-type"]
            and bool(re.search(rb"<input[^>]+type\s*=\s*[\"']?password", response.content, re.I)))


def reopen_after_sign_in(context, url: str) -> bool:
    """Open the publisher's page in a new tab when sign-in ended on another page of the same publisher."""
    site = ".".join(urlsplit(url).hostname.split(".")[-2:])
    for page, address in open_tabs(context):
        host = urlsplit(address).hostname or ""
        if host != site and not host.endswith("." + site):
            continue
        try:
            waiting = page.locator("input[type=password]").count() or re.match(r"(?:auth|login|sso|idp|iam)\b", host)
        except Exception:
            continue
        if not waiting:
            context.new_page().goto(url, wait_until="domcontentloaded", timeout=30000)
            return True
    return False


class BrowserSession:
    """The part of requests.Session that the source adapters use."""
    def __init__(self, fetch, sign_in=False):
        self.fetch = fetch
        self.sign_in = sign_in

    def get(self, url, timeout=60, **_):
        try:
            result = self.fetch(url, timeout)
        except requests.ConnectionError:
            # A page cannot follow a redirect to a sign-in service on another host.
            if self.sign_in:
                raise SignInRequired(url) from None
            raise
        if result is None:
            raise SignInRequired(url) if self.sign_in else BotCheckError()
        response = requests.Response()
        response.url, response.status_code = result["url"], result["status"]
        response._content = base64.b64decode(result["body"])
        response.headers.update({"content-type": result["type"], "cf-mitigated": result["check"]})
        if is_bot_check(response):
            raise BotCheckError()
        if self.sign_in and not urlsplit(url).path == "/robots.txt" and needs_sign_in(response):
            raise SignInRequired(url)
        return response
