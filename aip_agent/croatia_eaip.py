"""Read Croatia Control's currently effective eAIP in the user's browser session."""
from __future__ import annotations

import re
import time
from pathlib import PurePosixPath
from urllib.parse import unquote, urlsplit

from .ead_basic import _classify

LANDING = "https://aim.crocontrol.hr/rest/aim_shop/api/products/2457601/explore/start.html"
PORTAL = "https://aim.crocontrol.hr/#/"
ISSUE = re.compile(r"/(\d{4}-\d{2}-\d{2})-AIRAC/html/index-en-HR\.html$", re.I)


def _current_issue(page):
    """Match the publisher's effective date to its rendered issue link."""
    body = page.locator("body").inner_text(timeout=5000)
    heading = re.search(r"Currently\s+Effective\s+Issue", body, re.I)
    if not heading:
        return None
    listing = re.split(r"Next\s+Issues|Previous\s+Issues", body[heading.end():],
                       maxsplit=1, flags=re.I)[0]
    date = re.search(r"\b(\d{1,2})\s+(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)\s+(\d{4})\b",
                     listing, re.I)
    if not date:
        return None
    months = "JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split()
    iso_date = f"{date[3]}-{months.index(date[2].upper()) + 1:02d}-{int(date[1]):02d}"
    links = page.locator("a[href]").evaluate_all(
        "els => els.map(a => ({href: a.href, label: (a.innerText || a.textContent || '').trim()}))")
    for link in links:
        url = link["href"]
        match = ISSUE.search(urlsplit(url).path)
        if _official(url) and match and match[1] == iso_date:
            return url
    return None


def _official(url):
    p = urlsplit(url)
    return p.scheme == "https" and p.hostname == "aim.crocontrol.hr"


def login_status(page):
    if page is None or page.is_closed() or not _official(page.url):
        return "unknown"
    try:
        body = page.locator("body").inner_text(timeout=3000)
    except Exception:
        return "unknown"
    if re.search(r"Currently Effective Issue|\bSign out\b|\bLog out\b", body, re.I):
        return "signed_in"
    if re.search(r"No user authenticated|\bSign in\b|\bLog in\b", body, re.I):
        return "signed_out"
    return "unknown"


def _category(filename):
    # Croatia uses APDC for parking and chart codes in underscore-separated filenames.
    words = filename.upper().replace("_", " ")
    if re.search(r"\bAPDC\b", words):
        return "PARKING"
    return _classify(words)


def discover(page, icao, source):
    icao = icao.strip().upper()
    if not re.fullmatch(r"LD[A-Z]{2}", icao):
        raise ValueError("A Croatian LD ICAO code is required.")
    landing = source.get("index_url") or LANDING
    page.goto(landing, wait_until="domcontentloaded", timeout=60000)
    try:
        page.get_by_text(re.compile(r"Currently Effective Issue|No user authenticated", re.I)).first.wait_for(timeout=20000)
    except Exception:
        if login_status(page) == "signed_out":
            page.goto(PORTAL, wait_until="domcontentloaded", timeout=60000)
            return {"status": "auth_required", "provider": "croatia"}
        raise ValueError("Croatia Control's effective issue listing was not detected.")
    if login_status(page) == "signed_out":
        page.goto(PORTAL, wait_until="domcontentloaded", timeout=60000)
        return {"status": "auth_required", "provider": "croatia"}
    issue = _current_issue(page)
    if not issue:
        raise ValueError("No currently effective Croatian AIP link was found.")
    date = ISSUE.search(urlsplit(issue).path).group(1)
    page.goto(issue, wait_until="domcontentloaded", timeout=60000)
    # The eAIS package loads the AD menu in a frame.
    pattern = re.compile(rf"/LD-AD-2\.{icao}-en-HR\.html$", re.I)
    airport = None
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline and not airport:
        for frame in page.frames:
            try:
                links = frame.locator("a[href]").evaluate_all("els => els.map(a => a.href)")
                airport = next((url for url in links if _official(url) and pattern.search(urlsplit(url).path)), None)
                if airport:
                    break
            except Exception:
                continue
        if not airport:
            page.wait_for_timeout(500)
    if not airport:
        raise ValueError(f"{icao} was not listed in the current Croatian AIP AD 2 menu.")
    page.goto(airport, wait_until="domcontentloaded", timeout=60000)
    # The viewer's TOC anchors do not reliably resolve in a standalone page.
    # Croatia's chart PDFs identify the aerodrome and chart code in the filename.
    links = page.locator("a[href]").evaluate_all("els => els.map(a => a.href)")
    charts, seen = [], set()
    for url in links:
        path = urlsplit(url).path
        filename = unquote(PurePosixPath(path).name)
        identity = re.search(rf"_LD_AD_2_{icao}_\d+_(.+)\.pdf$", filename, re.I)
        if (not _official(url) or f"/{date}-AIRAC/graphics/eAIP/".lower() not in path.lower()
                or not filename.lower().endswith(".pdf")
                or not identity or url in seen):
            continue
        chart_code = identity[1]
        if not re.match(r"(?:ADC|APDC|PDC|GMC|SID|STAR|IAC|TRAN|TRANS|INITIAL_CLIMB)(?:_|\.|$)",
                        chart_code, re.I):
            continue
        category = _category(chart_code)
        if not category:
            continue
        seen.add(url)
        title = re.sub(r"^\d+_LD_AD_2_" + icao + r"_", "", filename[:-4], flags=re.I)
        title = re.sub(r"_en$", "", title, flags=re.I).replace("_", " ")
        chart_id = re.sub(r"^\d+_LD_AD_2_" + icao + r"_", "", filename[:-4], flags=re.I)
        charts.append({"icao": icao, "category": category, "chart_id": chart_id,
                       "title": title, "description": title, "url": url,
                       "effective_date": date, "is_pdf": True})
    return {"status": "ok" if charts else "no_charts", "icao": icao, "source": landing,
            "current_issue_index": issue, "airport_page": airport,
            "publisher_effective_date": date, "charts": charts,
            "discovered": len(charts), "downloadable": len(charts),
            "message": "Croatia Control AD 2.24 chart links found." if charts else "No recognized Croatian chart PDFs found."}
