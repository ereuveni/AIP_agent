"""Resolve the current NATS UK AIP and read an aerodrome's chart links."""
from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import PurePosixPath
from urllib.parse import unquote, urljoin, urlsplit

import requests

from .ead_basic import _classify
from .israel_eaip import _LandingLinks


LANDING = "https://nats-uk.ead-it.com/cms-nats/opencms/en/Publications/AIP/"
ISSUE = re.compile(r"/Publications/(\d{4}-\d{2}-\d{2})-AIRAC/", re.I)


def _publication_url(url: str) -> bool:
    parts = urlsplit(url)
    return (parts.scheme == "https" and parts.hostname == "www.aurora.nats.co.uk"
            and bool(ISSUE.search(parts.path)))


class _ChartsSection(HTMLParser):
    """Collect PDF anchors in AD 2.24 with their surrounding row labels."""
    def __init__(self, icao: str):
        super().__init__()
        self.icao = icao
        self.active = False
        self.found = False
        self.rows = []
        self.blocks = []
        self.anchor = None
        self.heading = None
        self.previous_row = ""

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        marker = " ".join(attrs.get(k, "") or "" for k in ("id", "name"))
        if re.search(rf"AD[-_. ]*2[. _-]*{self.icao}[-_. ]*24(?:\b|$)", marker, re.I):
            self.active = self.found = True
        if re.fullmatch(r"h[1-6]", tag):
            self.heading = []
        if self.active and tag in {"tr", "li", "p"}:
            self.blocks.append({"tag": tag, "text": [], "links": []})
        if self.active and tag == "a" and attrs.get("href"):
            self.anchor = {"href": attrs["href"], "text": [attrs.get("title", "") or ""]}
        if self.anchor is not None and tag == "img":
            self.anchor["text"].append(attrs.get("alt", "") or "")

    def handle_data(self, data):
        if self.heading is not None:
            self.heading.append(data)
        if self.anchor is not None:
            self.anchor["text"].append(data)
        for block in self.blocks:
            block["text"].append(data)

    def handle_endtag(self, tag):
        if re.fullmatch(r"h[1-6]", tag) and self.heading is not None:
            heading = " ".join(" ".join(self.heading).split())
            if re.search(r"\bAD\s*2[. ]24\b.*CHARTS? RELATED TO AN AERODROME", heading, re.I):
                self.active = self.found = True
            elif self.active and re.search(r"\bAD\s*(?:2[. ](?:25|26)|3[. ])", heading, re.I):
                self.active = False
            self.heading = None
        if tag == "a" and self.anchor is not None:
            if self.blocks:
                self.blocks[0]["links"].append(self.anchor)
            else:
                self.rows.append(self.anchor)
            self.anchor = None
        if self.blocks and tag == self.blocks[-1]["tag"]:
            block = self.blocks.pop()
            if self.blocks:
                self.blocks[0]["links"].extend(block["links"])
            else:
                label = " ".join(" ".join(block["text"]).split())
                # NATS publishes the chart description in a row immediately
                # before the row containing its AD 2 reference and PDF link.
                description = self.previous_row if block["tag"] == "tr" else ""
                for link in block["links"]:
                    link["row"] = " ".join(x for x in (description, label) if x)
                    self.rows.append(link)
                if block["tag"] == "tr":
                    self.previous_row = "" if block["links"] else label


def discover(icao: str, source: dict) -> dict:
    icao = icao.strip().upper()
    if not re.fullmatch(r"EG[A-Z]{2}", icao):
        raise ValueError("A UK EG ICAO code is required.")
    headers = {"User-Agent": "AIP-Chart-Agent/1.0"}
    session = requests.Session()
    landing = session.get(source.get("index_url") or LANDING, timeout=45, headers=headers)
    landing.raise_for_status()
    links = _LandingLinks()
    links.feed(landing.text)
    # NATS lists the current Online Version first, followed by future AIRACs.
    index = next((urljoin(landing.url, a["href"]) for a in links.links
                  if a["label"].strip().casefold() == "online version"
                  and _publication_url(urljoin(landing.url, a["href"]))), None)
    if not index:
        raise ValueError("NATS did not expose a current Online Version link.")
    airport_url = urljoin(index, f"eAIP/EG-AD-2.{icao}-en-GB.html")
    response = session.get(airport_url, timeout=45, headers=headers)
    response.raise_for_status()
    if not _publication_url(response.url) or f"EG-AD-2.{icao}-en-GB.html".lower() not in response.url.lower():
        raise ValueError("NATS did not return the requested aerodrome page.")
    parser = _ChartsSection(icao)
    parser.feed(response.text)
    if not parser.found:
        raise ValueError("The requested aerodrome's AD 2.24 section was not found.")
    charts, seen = [], set()
    for item in parser.rows:
        url = urljoin(response.url, item["href"])
        if not _publication_url(url) or not urlsplit(url).path.lower().endswith(".pdf") or url in seen:
            continue
        label = " ".join(" ".join(item["text"]).split())
        row = item.get("row", "")
        title = row or label
        if re.search(r"\bCODING TABLES?\b", title, re.I):
            continue
        category = _classify(f"{label} {row}")
        if not category and re.search(r"\bINITIAL APPROACH PROCEDURES?\b", title, re.I):
            category = "TRAN"
        if not category and re.search(r"\b(?:NON[- ]AIRWAY|INSTRUMENT) DEPARTURES?\b", title, re.I):
            category = "SID"
        if not category and re.search(r"\b(?:NON[- ]AIRWAY|INSTRUMENT) ARRIVALS?\b", title, re.I):
            category = "STAR"
        if not category:
            continue
        seen.add(url)
        reference = re.search(rf"AD\s*2[ .-]+{icao}[ .-]+(\d+(?:[-.]\d+)*)", title, re.I)
        chart_id = f"{icao}-{reference.group(1)}" if reference else PurePosixPath(unquote(urlsplit(url).path)).stem
        charts.append({"icao": icao, "category": category, "chart_id": chart_id,
                       "title": title or chart_id, "description": title or chart_id,
                       "url": url, "is_pdf": True})
    issue = ISSUE.search(urlsplit(index).path)
    return {"status": "ok" if charts else "no_charts", "icao": icao, "source": landing.url,
            "current_issue_index": index, "airport_page": response.url,
            "publisher_effective_date": issue.group(1) if issue else None,
            "message": "NATS AD 2.24 contained no recognized chart PDFs." if not charts else "NATS AD 2.24 charts found.",
            "charts": charts, "discovered": len(charts), "downloadable": len(charts)}
