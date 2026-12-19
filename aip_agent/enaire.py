"""Small, deterministic adapter for ENAIRE's public AIP chart index."""
from __future__ import annotations

import re
from html.parser import HTMLParser
from urllib.parse import urljoin

import requests


class _Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self._current = None
        self.rows = []
        self._row = None
        self._chart_cell = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag.lower() == "tr":
            self._row = {"attrs": attrs, "text": [], "hrefs": []}
        if tag.lower() == "td":
            self._chart_cell = attrs.get("class", "").lower() in {"id", "desc"}
        if tag.lower() == "a":
            self._current = {"attrs": attrs, "text": []}
            if self._row and attrs.get("href"):
                self._row["hrefs"].append(attrs["href"])

    def handle_data(self, data):
        if self._current is not None:
            self._current["text"].append(data)
        if self._row is not None and self._chart_cell:
            self._row["text"].append(data)

    def handle_endtag(self, tag):
        if tag.lower() == "a" and self._current is not None:
            self._current["label"] = " ".join(" ".join(self._current["text"]).split())
            self.links.append(self._current)
            self._current = None
        if tag.lower() == "td":
            self._chart_cell = False
        if tag.lower() == "tr" and self._row is not None:
            self._row["label"] = " ".join(" ".join(self._row["text"]).split())
            self.rows.append(self._row)
            self._row = None


CHART = re.compile(r"^AD\s+2\s+(?P<icao>[A-Z]{4})\s+(?P<kind>ADC|PDC|GMC|SID|STAR|TRAN|IAC)\s+(?P<number>[0-9]+(?:\.[0-9]+)?)\b", re.I)
INCLUDED = {"ADC", "PDC", "GMC", "SID", "STAR", "TRAN", "IAC"}


def discover(icao: str, source: dict) -> dict:
    icao = icao.upper().strip()
    index_url = source.get("index_url", "https://aip.enaire.es/AIP/")
    response = requests.get(index_url, timeout=45, headers={"User-Agent": "AIP-Chart-Agent/1.0"})
    response.raise_for_status()
    response.encoding = response.apparent_encoding or "utf-8"
    parser = _Links()
    parser.feed(response.text)
    found = []
    for link in parser.rows:
        label = link["label"]
        match = CHART.match(label)
        if not match or match.group("icao").upper() != icao or match.group("kind").upper() not in INCLUDED:
            continue
        raw = next((href for href in link["hrefs"] if ".pdf" in href.lower()), "")
        url = urljoin(response.url, raw) if raw and not raw.lower().startswith("javascript:") else ""
        kind = match.group("kind").upper()
        number = match.group("number")
        remainder = re.sub(rf"^AD\s+2\s+{icao}\s+{kind}\s+{re.escape(number)}\s+", "", label, flags=re.I)
        description = re.sub(rf"^{kind}\s+{re.escape(number)}\s*[-:]?\s*", "", remainder, flags=re.I).strip()
        found.append({
            "icao": icao, "category": kind,
            "chart_id": number, "label": label, "description": description,
            "url": url, "onclick": link["attrs"].get("onclick", "")
        })
    cycle = re.search(r"\b(\d{1,2}-[A-Z]{3}-\d{2})\b", response.text, re.I)
    return {"icao": icao, "source": response.url, "publisher_effective_date": cycle.group(1).upper() if cycle else None, "charts": found,
            "downloadable": sum(1 for c in found if c["url"]),
            "discovered": len(found)}
