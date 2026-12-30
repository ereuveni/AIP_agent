"""Discover French AIP chart PDFs linked by AIP:Aero to the official SIA site."""
from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import PurePosixPath
from urllib.parse import urljoin, urlsplit, unquote

import requests

from .ead_basic import is_ina_transition


SIA_HOST = "sia.aviation-civile.gouv.fr"


def _official_sia_url(url: str) -> bool:
    """Accept HTTPS on the official host or a dot-delimited subdomain only."""
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower().rstrip(".")
        # Accessing .port also validates malformed port syntax.
        if parts.port is not None or parts.username is not None or parts.password is not None:
            return False
    except ValueError:
        return False
    return parts.scheme.lower() == "https" and (
        host == SIA_HOST or host.endswith("." + SIA_HOST)
    )


class _ChartLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self._anchor = None

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "a":
            self._anchor = {"href": dict(attrs).get("href", ""), "text": []}

    def handle_data(self, data):
        if self._anchor is not None:
            self._anchor["text"].append(data)

    def handle_endtag(self, tag):
        if tag.lower() == "a" and self._anchor is not None:
            self._anchor["label"] = " ".join(" ".join(self._anchor["text"]).split())
            self.links.append(self._anchor)
            self._anchor = None


def _category(stem: str):
    name = stem.upper()
    # DATA_* files are coding tables, not the published procedure charts.
    if re.match(r"^AD_2_[A-Z]{4}_DATA_", name):
        return None
    if re.search(r"(?:^|_)IAC(?:_|$)", name) and is_ina_transition(name):
        return "TRAN"
    if re.search(r"(?:^|_)INITIAL_CLIMB(?:_|$)", name):
        return "INITIAL_CLIMB"
    if re.search(r"(?:^|_)ADC(?:_|$)", name):
        return "ADC"
    if re.search(r"(?:^|_)APDC(?:_|$)", name):
        return "PARKING"
    if re.search(r"(?:^|_)GMC(?:_|$)", name):
        return "GMC"
    if re.search(r"(?:^|_)SID(?:_|$)", name):
        return "SID"
    if re.search(r"(?:^|_)STAR(?:_|$)", name):
        return "STAR"
    if re.search(r"(?:^|_)(?:TRAN|TRANS)(?:_|$)", name):
        return "TRAN"
    if re.search(r"(?:^|_)IAC(?:_|$)", name):
        return "IAC"
    return None


def discover(icao: str, source: dict) -> dict:
    icao = icao.upper().strip()
    base_url = source.get("index_url") or "https://aip.aero/fr/en/aeroports/"
    response = requests.get(base_url, params={icao: ""}, timeout=45,
                            headers={"User-Agent": "AIP-Chart-Agent/1.0"})
    response.raise_for_status()
    response.encoding = response.apparent_encoding or "utf-8"

    parser = _ChartLinks()
    parser.feed(response.text)
    official_page = next((urljoin(response.url, item.get("href", "")) for item in parser.links
                          if item.get("href")
                          and _official_sia_url(urljoin(response.url, item["href"]))
                          and re.search(rf"(?:FR|EN)-AD-2\.{re.escape(icao)}-", urlsplit(urljoin(response.url, item["href"])).path, re.I)), None)
    if not official_page:
        raise ValueError(f"AIP:Aero did not link to the official SIA AD page for {icao}.")

    airport_response = requests.get(official_page, timeout=45,
                                    headers={"User-Agent": "AIP-Chart-Agent/1.0"})
    airport_response.raise_for_status()
    if not _official_sia_url(airport_response.url):
        raise ValueError("The official SIA AD page redirected to an unapproved host.")
    airport_response.encoding = airport_response.apparent_encoding or "utf-8"
    chart_parser = _ChartLinks()
    chart_parser.feed(airport_response.text)
    charts = []
    seen = set()
    for item in chart_parser.links:
        href = item.get("href", "")
        url = urljoin(airport_response.url, href)
        parts = urlsplit(url)
        filename = unquote(PurePosixPath(parts.path).name)
        if not filename.lower().endswith(".pdf"):
            continue
        # AIP:Aero is a discovery index. Retrieve chart files only from the
        # French official AIS publisher, not third-party VFR or cached copies.
        if not _official_sia_url(url):
            continue
        stem = PurePosixPath(filename).stem
        if not re.match(rf"^AD_2_{re.escape(icao)}_", stem, re.I):
            continue
        category = _category(stem)
        if not category or url in seen:
            continue
        seen.add(url)
        family = {
            "ADC": "Aerodrome Chart",
            "PARKING": "Aircraft Parking/Docking Chart",
            "GMC": "Ground Movement Chart",
            "SID": "Standard Instrument Departure",
            "INITIAL_CLIMB": "Initial Climb Chart",
            "STAR": "Standard Instrument Arrival",
            "TRAN": "Instrument Transition Chart",
            "IAC": "Instrument Approach Chart",
        }[category]
        detail = re.sub(rf"^AD_2_{re.escape(icao)}_", "", stem, flags=re.I)
        detail = re.sub(r"^(?:INITIAL_CLIMB|ADC|APDC|GMC|SID|STAR|TRAN|TRANS|IAC)_?", "", detail, flags=re.I)
        title = f"{family} — {detail.replace('_', ' ')}".strip(" —")
        charts.append({
            "icao": icao,
            "category": category,
            "chart_id": stem,
            "title": title,
            "description": title,
            "url": url,
            "is_pdf": True,
        })
    match = re.search(r"/AIRAC-(\d{4}-\d{2}-\d{2})/", airport_response.url, re.I)
    issue_date = match.group(1) if match else None

    return {
        "status": "ok" if charts else "no_charts",
        "icao": icao,
        "source": airport_response.url,
        "index": response.url,
        "method": "aipaero_france",
        "authority": "French SIA",
        "publisher_effective_date": issue_date,
        "charts": charts,
        "discovered": len(charts),
        "downloadable": len(charts),
        "message": "Chart links are sourced from AIP:Aero and point to the French SIA publisher." if charts else "No supported official chart PDF links were listed for this airport.",
    }
