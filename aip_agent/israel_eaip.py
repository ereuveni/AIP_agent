"""Dynamic adapter for Israel's public eAIP AIRAC publication."""
from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import PurePosixPath
from urllib.parse import unquote, urljoin, urlsplit

import requests

ISSUE_PATH = re.compile(r"(?P<issue>\d{4}-\d{2}-\d{2}-AIRAC)/html/index\.html", re.I)


class _LandingLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self._anchor = None

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "a":
            attrs = dict(attrs)
            self._anchor = {"href": attrs.get("href", ""), "text": []}

    def handle_data(self, data):
        if self._anchor is not None:
            self._anchor["text"].append(data)

    def handle_endtag(self, tag):
        if tag.lower() == "a" and self._anchor is not None:
            self._anchor["label"] = " ".join(" ".join(self._anchor["text"]).split())
            self.links.append(self._anchor)
            self._anchor = None


class _ChartSection(HTMLParser):
    def __init__(self, icao: str):
        super().__init__()
        self.icao = icao
        self.in_section = False
        self.section_level = 0
        self._heading = None
        self._heading_level = 0
        self._row = None
        self._cell = None
        self.current_title = ""
        self.rows = []

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if re.fullmatch(r"h[1-6]", tag):
            level = int(tag[1])
            if self.in_section and level <= self.section_level:
                self.in_section = False
            self._heading = []
            self._heading_level = level
        elif tag == "tr" and self.in_section:
            self._row = {"cells": [], "hrefs": []}
        elif tag == "td" and self._row is not None:
            self._cell = []
        elif tag == "a" and self._row is not None:
            href = dict(attrs).get("href", "")
            if href:
                self._row["hrefs"].append(href)

    def handle_data(self, data):
        if self._heading is not None:
            self._heading.append(data)
        if self._cell is not None:
            self._cell.append(data)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if re.fullmatch(r"h[1-6]", tag) and self._heading is not None:
            heading = " ".join(" ".join(self._heading).split())
            if (self.icao in heading.upper() and re.search(r"AD\s*2\.24", heading, re.I)
                    and re.search(r"CHARTS RELATED TO AN AERODROME", heading, re.I)):
                self.in_section = True
                self.section_level = self._heading_level
            self._heading = None
        elif tag == "td" and self._row is not None and self._cell is not None:
            self._row["cells"].append(" ".join(" ".join(self._cell).split()))
            self._cell = None
        elif tag == "tr" and self._row is not None:
            cells = self._row["cells"]
            row_text = " ".join(c for c in cells if c).strip()
            first = cells[0] if cells else ""
            if first and first != "^":
                self.current_title = first
            for href in self._row["hrefs"]:
                if ".pdf" in href.lower():
                    self.rows.append({"title": self.current_title or row_text, "href": href})
            self._row = None
            self._cell = None


def _category(filename: str):
    name = filename.upper()
    if re.search(r"(?:^|_)INITIAL[_ -]CLIMB(?:[-_]|\.)", name):
        return "INITIAL_CLIMB"
    if re.search(r"(?:^|_)ADC(?:_|\.)", name):
        return "ADC"
    if re.search(r"(?:^|_)(?:APDC[A-Z0-9]*|PDC|PARKING)(?:_|\.)", name):
        return "PARKING"
    if re.search(r"(?:^|_)(?:GMC|GROUND|TAXI)(?:_|\.)", name):
        return "GMC"
    if re.search(r"(?:^|_)SID(?:[-_]|\.)", name):
        return "SID"
    if re.search(r"(?:^|_)STAR(?:[-_]|\.)", name):
        return "STAR"
    if re.search(r"(?:^|_)(?:TRANS|TRAN)(?:[-_]|\.)", name):
        return "TRAN"
    if re.search(r"(?:^|_)IAC(?:[-_]|\.)", name):
        return "IAC"
    return None


def _version(filename: str) -> int:
    match = re.search(r"_V(\d+)(?:_|\.)", filename, re.I)
    return int(match.group(1)) if match else 0


def _base_chart_key(filename: str) -> str:
    stem = PurePosixPath(urlsplit(filename).path).stem
    stem = re.sub(r"_V\d+", "", stem, flags=re.I)
    return stem.casefold()


def _friendly_title(kind: str, filename: str, source_title: str = ""):
    if source_title and re.match(r"^LLBG\s+-", source_title, re.I):
        return source_title.strip()
    stem = PurePosixPath(filename).stem
    stem = re.sub(r"^LL_AD_2_LLBG_", "", stem, flags=re.I)
    stem = re.sub(r"_V\d+", "", stem, flags=re.I)
    stem = re.sub(r"_en$", "", stem, flags=re.I)
    stem = stem.replace("_", " ").strip(" -")
    if kind == "INITIAL_CLIMB":
        return "Initial Climb Chart — " + re.sub(r"^INITIAL[ -]CLIMB\s*", "", stem, flags=re.I).strip(" -")
    if kind == "ADC":
        return "Aerodrome Chart — ICAO"
    if kind == "PARKING":
        detail = re.sub(r"^APDC?", "", stem, flags=re.I).strip(" -")
        detail = re.sub(r"^T(\d+)$", r"Terminal \1", detail, flags=re.I)
        return "Aircraft Parking/Docking Chart" + (f" — {detail}" if detail else "")
    if kind == "SID":
        return "SID " + re.sub(r"^SID\s*", "", stem, flags=re.I)
    if kind == "STAR":
        return "STAR " + re.sub(r"^STAR\s*", "", stem, flags=re.I)
    if kind == "TRAN":
        return "RNAV Transition " + re.sub(r"^(?:TRANS|TRAN)\s*", "", stem, flags=re.I)
    if kind == "IAC":
        match = re.search(r"(?:IAC\s*)?(?:ILS|RNP|LOC)?[_ -]*(\d{2})(.*)", stem, re.I)
        if match:
            procedure = re.search(r"ILS|RNP|LOC", stem, re.I)
            if procedure:
                return f"Instrument Approach — {procedure.group(0).upper()} RWY {match.group(1)}"
            return f"Instrument Approach Chart — RWY {match.group(1)} {match.group(2).strip(' -')}".strip()
        return "Instrument Approach Chart " + stem
    return kind + (f" {stem}" if stem else " Chart")


def discover(icao: str, source: dict) -> dict:
    icao = icao.upper().strip()
    root_url = source.get("index_url") or source.get("source_url") or "https://e-aip.azurefd.net/"
    session = requests.Session()
    headers = {"User-Agent": "AIP-Chart-Agent/1.0"}
    landing = session.get(root_url, timeout=45, headers=headers)
    landing.raise_for_status()
    landing.encoding = landing.apparent_encoding or "utf-8"

    links = _LandingLinks()
    links.feed(landing.text)
    issue_link = next((item["href"] for item in links.links if ISSUE_PATH.search(item.get("href", ""))), None)
    if not issue_link:
        raise ValueError("The Israel AIP landing page did not expose a current AIRAC index link.")
    issue_index = urljoin(landing.url, issue_link)
    issue_match = ISSUE_PATH.search(issue_index)
    issue_date = issue_match.group("issue")[:10] if issue_match else None
    airport_url = urljoin(issue_index, f"eAIP/LL-AD-2.{icao}-en-GB.html")
    response = session.get(airport_url, timeout=45, headers=headers)
    response.raise_for_status()
    response.encoding = response.apparent_encoding or "utf-8"

    parser = _ChartSection(icao)
    parser.feed(response.text)
    candidates = {}
    for item in parser.rows:
        url = urljoin(response.url, item["href"])
        filename = unquote(PurePosixPath(urlsplit(url).path).name)
        kind = _category(filename)
        if not kind:
            continue
        key = (kind, _base_chart_key(filename))
        title = _friendly_title(kind, filename, item.get("title", ""))
        chart = {
            "icao": icao, "category": kind,
            "chart_id": title,
            "title": title, "description": title,
            "url": url, "effective_date": issue_date,
            "is_pdf": True,
        }
        previous = candidates.get(key)
        if previous is None or _version(filename) > _version(PurePosixPath(urlsplit(previous["url"]).path).name):
            candidates[key] = chart

    charts = list(candidates.values())
    return {
        "status": "ok", "icao": icao, "source": root_url,
        "current_issue_index": issue_index, "airport_page": response.url,
        "publisher_effective_date": issue_date,
        "charts": charts, "discovered": len(charts),
        "downloadable": sum(1 for chart in charts if chart["url"]),
    }
