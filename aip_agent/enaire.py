"""Small, deterministic adapter for ENAIRE's public AIP chart index."""
from __future__ import annotations

import hashlib
import re
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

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
            classes = set(attrs.get("class", "").lower().split())
            self._chart_cell = bool(classes.intersection({"id", "desc"}))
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


CHART = re.compile(r"^AD\s+2\s+(?P<icao>[A-Z]{4})\s+(?P<kind>INITIAL\s+CLIMB|ADC|PDC|GMC|SID|STAR|TRAN|IAC)\s+(?P<number>[0-9]+(?:\.[0-9]+)?)\b", re.I)
INCLUDED = {"ADC", "PDC", "GMC", "SID", "STAR", "TRAN", "IAC", "INITIAL_CLIMB"}


def _direct_pdf_url(base_url: str, hrefs: list[str]) -> str:
    """Return only direct HTTP(S) PDF references; never rely on link text alone."""
    for href in hrefs:
        candidate = urljoin(base_url, href.strip())
        parts = urlsplit(candidate)
        if parts.scheme in {"https", "http"} and parts.netloc and parts.path.lower().endswith(".pdf"):
            return candidate
    return ""


def _download_chart_id(number: str, url: str, label: str) -> str:
    """Distinguish charts that share a publisher page number.

    The app uses chart_id to name downloaded PDFs. Prefix with the official
    page number for readability and add an identity suffix so same-numbered
    procedures cannot silently overwrite each other. Hash the full source URL
    when available; otherwise use the chart label for display-only entries.
    """
    identity = url if url else label
    stamp = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16].upper()
    return f"{number}-{stamp}"


def discover(icao: str, source: dict) -> dict:
    icao = icao.upper().strip()
    index_url = source.get("index_url", "https://<scrubbed-url-domain>/AIP/")
    response = requests.get(index_url, timeout=45, headers={"User-Agent": "AIP-Chart-Agent/1.0"})
    response.raise_for_status()
    response.encoding = response.apparent_encoding or "utf-8"
    parser = _Links()
    parser.feed(response.text)
    cycle = re.search(r"\b(\d{1,2}-[A-Z]{3}-\d{2})\b", response.text, re.I)
    effective_date = cycle.group(1).upper() if cycle else None
    found = []
    for row in parser.rows:
        label = re.sub(r"\s+PDF$", "", row["label"], flags=re.I)
        match = CHART.match(label)
        if not match or match.group("icao").upper() != icao or match.group("kind").upper() not in INCLUDED:
            continue
        kind = re.sub(r"\s+", "_", match.group("kind").upper())
        number = match.group("number")
        description = label[match.end():].strip(" :-")
        url = _direct_pdf_url(response.url, row["hrefs"])
        found.append({
            "icao": icao,
            "category": kind,
            "chart_id": _download_chart_id(number, url, label),
            "publisher_chart_number": number,
            "title": label,
            "label": label,
            "description": description,
            "url": url,
            "is_pdf": bool(url),
            "effective_date": effective_date,
            "onclick": row["attrs"].get("onclick", ""),
        })
    return {
        "status": "ok" if found else "no_charts",
        "icao": icao,
        "source": response.url,
        "publisher_effective_date": effective_date,
        "charts": found,
        "downloadable": sum(1 for chart in found if chart["is_pdf"]),
        "discovered": len(found),
    }
