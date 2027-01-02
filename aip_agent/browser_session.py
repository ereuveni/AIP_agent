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


def fetch_in_page(context, url: str, timeout: float):
    """Run on the browser's own thread. Return None when no open tab shows the publisher's site."""
    host = urlsplit(url).netloc
    error = None
    for page in reversed(context.pages if context else []):
        if page.is_closed() or urlsplit(page.url).netloc != host:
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
