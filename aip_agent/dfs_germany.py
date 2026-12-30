"""Resolve the current DFS AIP IFR (Germany) and read an aerodrome's chart links."""
from __future__ import annotations

import re
from datetime import datetime
from html.parser import HTMLParser
from urllib.parse import quote, urljoin, urlsplit

import requests

from .ead_basic import _classify


LANDING = "https://aip.dfs.de/basicIFR/"
HEADERS = {"User-Agent": "AIP-Chart-Agent/1.0"}
ISSUE = re.compile(r"^/BasicIFR/(\d{4}[A-Z]{3}\d{2})/", re.I)
DOCUMENT = re.compile(r"^AD [23] ([A-Z]{4}) (\d+)((?:-\d+)+)([A-Z]?)(?: (.*))?$")

# DFS lists aerodromes by name only; the ICAO code first appears inside each
# aerodrome's own page. A wrong or renamed entry is detected in discover(),
# which then checks the folders this table does not know.
AERODROMES = {
    "EDAB": "Bautzen", "EDAC": "Leipzig-Altenburg Airport", "EDAH": "Heringsdorf",
    "EDAY": "Strausberg", "EDAZ": "Schönhagen", "EDBC": "Magdeburg/Cochstedt",
    "EDBH": "Barth", "EDBM": "Magdeburg/City", "EDBN": "Neubrandenburg",
    "EDDB": "Berlin Brandenburg", "EDDC": "Dresden", "EDDE": "Erfurt-Weimar",
    "EDDF": "Frankfurt Main", "EDDG": "Münster/Osnabrück", "EDDH": "Hamburg",
    "EDDK": "Köln/Bonn", "EDDL": "Düsseldorf", "EDDM": "München", "EDDN": "Nürnberg",
    "EDDP": "Leipzig/Halle", "EDDR": "Saarbrücken", "EDDS": "Stuttgart",
    "EDDV": "Hannover", "EDDW": "Bremen", "EDFH": "Frankfurt-Hahn",
    "EDFM": "Mannheim City", "EDFQ": "Allendorf/Eder", "EDGS": "Siegerland",
    "EDHI": "Hamburg-Finkenwerder", "EDHK": "Kiel-Holtenau",
    "EDHL": "Lübeck-Blankensee", "EDJA": "Memmingen", "EDLN": "Mönchengladbach",
    "EDLP": "Paderborn/Lippstadt", "EDLV": "Niederrhein", "EDLW": "Dortmund",
    "EDMA": "Augsburg", "EDME": "Eggenfelden", "EDMO": "Oberpfaffenhofen",
    "EDMS": "Straubing", "EDMX": "Oberschleißheim HEL", "EDNY": "Friedrichshafen",
    "EDPR": "Donauwörth HEL", "EDQA": "Bamberg-Breitenau", "EDQC": "Coburg-Brandensteinsebene",
    "EDQD": "Bayreuth", "EDQG": "Giebelstadt", "EDQM": "Hof-Plauen", "EDRY": "Speyer",
    "EDRZ": "Zweibrücken", "EDSB": "Karlsruhe/Baden-Baden", "EDTD": "Donaueschingen-Villingen",
    "EDTL": "Lahr", "EDTM": "Mengen-Hohentengen", "EDTY": "Schwäbisch Hall",
    "EDVE": "Braunschweig-Wolfsburg", "EDVK": "Kassel-Calden", "EDWE": "Emden",
    "EDWI": "Wilhelmshaven JadeWeserAirport", "EDXW": "Sylt",
    "ETHN": "Niederstetten", "ETMN": "Nordholz", "ETNL": "Laage (Rostock-Laage)",
    "ETSI": "Ingolstadt/Manching",
}

# Supporting pages that are not charts: obstacle and terrain profiles, vectoring
# altitudes, and FMS coding data.
EXCLUDED = re.compile(
    r"\b(?:OBSTACLES? CHART|TERRAIN CHART|VECTORING ALTITUDES?|LIST OF COORDINATES|LONGITUDINAL PROFILES?|"
    r"WAY ?POINT LIST|TABULAR DESCRIPTION|FAS DATA ?BLOCK|HOLDING IDENTIFICATION)\b", re.I)


UNTITLED = "(untitled by DFS)"


def is_route_table(source_url: str, title: str, text: str) -> bool:
    """Tell a DFS route description table from a chart.

    Titles alone are not enough: DFS gives at least one map a "Routes" title and
    leaves some tables untitled, so the page must also carry the table's headers.
    """
    if not official_url(source_url or ""):
        return False
    title = title or ""
    if not re.search(r"\bROUTES?\b", title, re.I) and not title.endswith(UNTITLED):
        return False
    return bool(re.search(r"\bDesignator\b|\bPath\s*Termin", text or "", re.I))


def official_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
        return (parts.scheme == "https" and parts.hostname == "aip.dfs.de" and parts.port in (None, 443)
                and not parts.username and parts.path.lower().startswith("/basicifr/"))
    except ValueError:
        return False


class _Listing(HTMLParser):
    """Collect the folder and document links of one DFS chapter page."""
    def __init__(self):
        super().__init__()
        self.folders = []
        self.documents = []
        self.link = None
        self.reading = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = (attrs.get("class") or "").split()
        if tag == "a" and attrs.get("href"):
            target = (self.folders if "folder-link" in classes
                      else self.documents if "document-link" in classes else None)
            if target is not None:
                self.link = {"href": attrs["href"], "name": ""}
                target.append(self.link)
        elif tag == "span" and self.link is not None:
            self.reading = (attrs.get("lang") == "en"
                            and bool({"folder-name", "document-name"} & set(classes)))

    def handle_data(self, data):
        if self.reading and self.link is not None:
            self.link["name"] += data

    def handle_endtag(self, tag):
        if tag == "span":
            self.reading = False
        elif tag == "a" and self.link is not None:
            self.link["name"] = " ".join(self.link["name"].split())
            self.link = None


def _listing(session, url):
    if not official_url(url):
        raise ValueError("DFS linked to an unexpected address.")
    response = session.get(url, timeout=60, headers=HEADERS)
    response.raise_for_status()
    if not official_url(response.url):
        raise ValueError("DFS redirected to an unexpected address.")
    page = _Listing()
    page.feed(response.content.decode("utf-8", "replace"))
    return response.url, page


def _airport_code(page):
    """Return the ICAO code that an aerodrome page's documents name."""
    for document in page.documents:
        match = DOCUMENT.match(document["name"])
        if match:
            return match.group(1)
    return None


def classify(section: str, military: bool, title: str):
    """Map a DFS document title to a chart category, or None for non-chart pages."""
    if EXCLUDED.search(title):
        return None
    if not title:
        # DFS leaves a few procedure pages untitled. The page number still says
        # what they are; military aerodromes use 3 and 4 differently.
        return ({"3": "IAC", "4": "SID"} if military else
                {"3": "STAR", "4": "IAC", "5": "SID"}).get(section)
    if re.search(r"\bHELIPORT CHART\b", title, re.I):
        return "ADC"
    category = _classify(title)
    if not category and re.search(r"\bINSTRUMENT DEPARTURE\b|\bDEPARTURE CHART\b", title, re.I):
        return "SID"
    return category


def chart_records(icao: str, page_url: str, documents: list) -> list:
    charts, seen = [], set()
    for document in documents:
        match = DOCUMENT.match(document["name"])
        if not match or match.group(1) != icao:
            continue
        _, section, rest, suffix, title = match.groups()
        # Section 1 is the aerodrome's text; 6 is its waypoint list.
        if section == "1" or section == "6":
            continue
        # Some titles repeat the page number, in full or as its last part.
        page_number = section + rest + suffix
        title = re.sub(rf"^(?:{re.escape(page_number)}|{re.escape((rest + suffix)[1:])}) ", "", title or "")
        category = classify(section, icao.startswith("ET"), title)
        page_id = re.search(r"/pages/([0-9A-F]{32})\.html$", urljoin(page_url, document["href"]), re.I)
        if not category or not page_id or page_id.group(1) in seen:
            continue
        seen.add(page_id.group(1))
        reference = document["name"].split(page_number, 1)[0] + page_number
        # The same address as the site's own print button: the original PDF.
        url = urljoin(page_url, f"/BasicIFR/print/AD/{page_id.group(1)}/{quote(reference)}")
        if not official_url(url):
            continue
        # Pad the last number so that file names sort 3-1-2 before 3-1-10.
        numbers = page_number.removesuffix(suffix).split("-")
        chart_id = "-".join(["AD", document["name"][3], icao, *numbers[:-1], numbers[-1].zfill(2) + suffix])
        charts.append({"icao": icao, "category": category, "chart_id": chart_id,
                       "title": f"{reference} {title or UNTITLED}",
                       "description": title, "url": url, "is_pdf": True})
    return charts


def discover(icao: str, source: dict) -> dict:
    icao = icao.strip().upper()
    if not re.fullmatch(r"E[DT][A-Z]{2}", icao):
        raise ValueError("A German ED or ET ICAO code is required.")
    session = requests.Session()
    # The landing address redirects to the currently effective issue.
    index, home = _listing(session, source.get("index_url") or LANDING)
    issue = ISSUE.match(urlsplit(index).path)
    if not issue:
        raise ValueError("DFS did not expose a currently effective AIP IFR issue.")
    effective = datetime.strptime(issue.group(1).title(), "%Y%b%d").date().isoformat()

    chapter = next((f for f in home.folders if re.match(r"AD\b", f["name"])), None)
    if not chapter:
        raise ValueError("The DFS aerodrome chapter was not found.")
    chapter_url, aerodromes = _listing(session, urljoin(index, chapter["href"]))
    sections = [f for f in aerodromes.folders if re.match(r"(?:MIL-)?AD [23]\b", f["name"])]
    if not sections:
        raise ValueError("The DFS aerodrome lists were not found.")
    if icao.startswith("ET"):
        sections.sort(key=lambda f: not f["name"].startswith("MIL-"))

    known, unknown, page, page_url = AERODROMES.get(icao), [], None, None
    for section in sections:
        section_url, names = _listing(session, urljoin(chapter_url, section["href"]))
        for folder in names.folders:
            url = urljoin(section_url, folder["href"])
            if folder["name"] == known:
                candidate_url, candidate = _listing(session, url)
                if _airport_code(candidate) == icao:
                    page_url, page = candidate_url, candidate
                    break
            elif folder["name"] not in AERODROMES.values():
                unknown.append(url)
        if page:
            break
    if not page:
        for url in unknown:
            candidate_url, candidate = _listing(session, url)
            if _airport_code(candidate) == icao:
                page_url, page = candidate_url, candidate
                break
    if not page:
        raise ValueError(f"{icao} is not in the DFS AIP IFR. Aerodromes with only visual procedures are not covered.")

    charts = chart_records(icao, page_url, page.documents)
    return {"status": "ok" if charts else "no_charts", "icao": icao,
            "source": source.get("source_url") or LANDING,
            "current_issue_index": index, "airport_page": page_url,
            "publisher_effective_date": effective,
            "message": "DFS AIP IFR charts found." if charts else "The DFS aerodrome page contained no recognized charts.",
            "charts": charts, "discovered": len(charts), "downloadable": len(charts)}
