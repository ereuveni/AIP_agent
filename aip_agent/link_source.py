"""Learn an AIP source from a link, and read its charts afterwards.

Publishers lay their sites out differently, but nearly all of them name an
aerodrome's documents after its "AD 2 <ICAO>" section. This adapter follows that
naming through a small, bounded crawl of the publisher's own pages, so one
adapter can read many sites. It is deliberately conservative: a document it
cannot identify is reported, never guessed at.
"""
from __future__ import annotations

import heapq
import ipaddress
import re
import time
import unicodedata
from datetime import date
from html.parser import HTMLParser
from pathlib import PurePosixPath
from urllib.parse import quote, unquote, urldefrag, urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

import requests

from .dfs_germany import EXCLUDED
from .ead_basic import _classify
from .icao_prefixes import COUNTRIES

ADAPTER = "link_source"
USER_AGENT = "AIP-Chart-Agent/1.0"
MAX_PAGES = 40
MAX_BYTES = 40 * 1024 * 1024
MAX_EXTRA_HOSTS = 3
PAUSE = 0.2
SNIFF_TTL = 6 * 3600

# "AD 2 GMMN", "AD-2.LDZA", "AD2GMMN39-3", "AD_2_LLBG"
AD2 = re.compile(r"(?<![A-Z])AD[\s._-]*2[\s._-]*([A-Z]{4})(?![A-Z])", re.I)
CODE_LABEL = re.compile(r"^\W*([A-Z]{4})\s*(?:[-–—/:]|$)|\(([A-Z]{4})\)")
NOT_CODES = {"LIST", "DATA", "PAGE", "MAIN", "MENU", "TEXT", "INFO", "HOME", "FILE", "MAPS", "FROM", "HELP", "LINK"}
# "2026-12-24-AIRAC/" and "A_07-2026_2026_08_06/"
ISSUE = re.compile(r"(?<!\d)(20\d\d([-_])\d\d\2\d\d)(?=[-_](?:NON-?)?AIRAC|/)", re.I)
MONTHS = "JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split()
SIGN_OUT = re.compile(r"\b(?:log|sign)[\s_-]?(?:out|off)\b|\besci\b|\bdisconnetti\b|d[eé]connexion", re.I)
STALE = re.compile(r"\b(?:next|future|upcoming|previous|archives?|expired|superseded|prochaine?|pr[eé]c[eé]dente?)\b", re.I)
OFF_TOPIC = re.compile(r"\b(?:NOTAM|SUP(?:PLEMENTS?)?|AIC|GEN|ENR|AMDT|contact|news|login|logout)\b|/(?:sup|amdt|e?aic|gen|enr)/", re.I)
ON_TOPIC = re.compile(r"\b(?:e?AIP|AIRAC|AD|aerodromes?|a[eé]rodromes?|airports?|charts?|cartes?|menu|toc|index|current|effective|en vigueur)\b|e-?aip", re.I)
VENDOR_JS = re.compile(r"jquery|bootstrap|popper|analytics|gtag|recaptcha|polyfill|font-?awesome|modernizr", re.I)
SCRIPT_URL = re.compile(r"""["']([^"'<>\n\\]{1,300}?\.(?:pdf|html?|php|aspx?)(?:[?#][^"'<>\s]*)?)["']""", re.I)
TERMS_LINK = re.compile(r"\b(?:terms|conditions|disclaimer|legal|copyright|mentions l[eé]gales|avertissement|robots?)\b", re.I)
TERMS_TEXT = re.compile(
    r"automat(?:ed|ic|ically|is[eé])|\brobots?\b|scrap|crawl|prior (?:written )?(?:consent|permission|approval|authori[sz]ation)|"
    r"(?:without|no part).{0,80}(?:permission|reproduc)|autorisation (?:pr[eé]alable|[eé]crite)|reproduction .{0,60}interdite|"
    r"all rights reserved|tous droits r[eé]serv[eé]s", re.I)

# Headings printed on the charts themselves. Only whole titles are listed: the
# body of any chart mentions VOR, ILS or SID names that say nothing about its type.
# None marks a chart type that the agent leaves out.
HEADINGS = [
    (None, r"VISUAL APPROACH CHART|CARTE D.?APPROCHE A VUE|VISUAL OPERATION CHART|AERODROME OBSTACLES? CHART|"
           r"CARTE D.?OBSTACLES|PRECISION APPROACH TERRAIN|TERRAIN ET D.?OBSTACLES|(?:RADAR|SURVEILLANCE) MINIMUM ALTITUDE|MINIMUM ALTITUDE CHART|"
           r"ALTITUDES? MINIM\w+|AREA CHART|CARTE REGIONALE|EN-?ROUTE CHART|CODING TABLES?|WAY ?POINTS? LIST"),
    ("INITIAL_CLIMB", r"INITIAL CLIMB"),
    ("TRAN", r"INITIAL APPROACH (?:PROCEDURES?|CHART)|(?:RNAV|RNP|ARRIVAL|APPROACH) TRANSITIONS?\b"),
    ("SID", r"STANDARD (?:INSTRUMENT )?DEPARTURES?(?: CHART)?|STANDARD DEPARTURE CHART|DEPARTS? NORMALISES?|"
            r"DEPARTS? (?:AUX INSTRUMENTS )?STANDARD|SALIDA NORMALIZADA|SAIDA NORMALIZADA|INSTRUMENT DEPARTURE CHART|OMNIDIRECTIONAL DEPARTURES?"),
    ("STAR", r"STANDARD (?:INSTRUMENT )?ARRIVALS?(?: CHART)?|STANDARD ARRIVAL CHART|ARRIVEES? NORMALISEES?|"
             r"ARRIVEES? (?:AUX INSTRUMENTS )?STANDARD|LLEGADA NORMALIZADA|CHEGADA NORMALIZADA"),
    ("IAC", r"INSTRUMENT APPROACH (?:CHART|PROCEDURE)|CARTE D.?APPROCHE AUX INSTRUMENTS|APPROCHE AUX INSTRUMENTS|"
            r"APROXIMACION POR INSTRUMENTOS|APROXIMACAO POR INSTRUMENTOS"),
    ("PARKING", r"(?:AIRCRAFT )?PARKING ?(?:/|AND|-)? ?DOCKING CHART|AIRCRAFT PARKING CHART|CARTE DE STATIONNEMENT|AIRES? DE STATIONNEMENT"),
    ("GMC", r"(?:AERODROME )?GROUND MOVEMENT CHART|MOUVEMENTS? (?:A LA|EN|DE) SURFACE|CARTE DES MOUVEMENTS"),
    ("ADC", r"AERODROME(?: ?/ ?HELIPORT)? CHART|HELIPORT CHART|CARTE D.?(?:AERODROME|HELISTATION)|PLANO DE AERODROMO|CARTA DE AERODROMO"),
]
HEADINGS = [(category, re.compile(rf"\b(?:{pattern})", re.I)) for category, pattern in HEADINGS]
NAMES = {"ADC": "Aerodrome Chart", "GMC": "Ground Movement Chart", "PARKING": "Parking and Docking Chart", "SID": "SID",
         "STAR": "STAR", "IAC": "Instrument Approach Chart", "TRAN": "Transition Chart", "INITIAL_CLIMB": "Initial Climb Chart"}
RUNWAY = r"(?:RWY|RUNWAY|PISTE|QFU)S?\s*\d{2}\s*[LRCG]?(?:\s*[/&]\s*\d{2}\s*[LRCG]?)*(?![\dA-Z])"
PROCEDURE = re.compile(rf"\b(?:ILS|LOC|RNP|RNAV|VOR|NDB|GNSS|DME|CAT)\b[^\n]{{0,40}}?{RUNWAY}", re.I)

_sniffed = {}


class SourceError(ValueError):
    """A problem worth showing to the user as it is."""


class UserActionRequired(SourceError):
    """The user has to do something in the dedicated browser before the work can continue."""


class SignInRequired(UserActionRequired):
    """The publisher wants a sign-in. Only the user enters credentials, in the browser."""
    def __init__(self, url):
        super().__init__("The publisher asks you to sign in, in the dedicated browser window.")
        self.url = url


class BotCheckError(UserActionRequired):
    """The publisher screens out automated readers. That is its decision, so the agent stops."""
    def __init__(self):
        super().__init__("The publisher's site asks for a bot check, so the agent stopped. "
                         "Only you can pass it, in the dedicated browser window.")


def is_bot_check(response) -> bool:
    if response.headers.get("cf-mitigated", "").lower() == "challenge":
        return True
    return response.status_code in {403, 429, 503} and bool(re.search(
        r"challenge-platform|cf-chl|captcha|_Incapsula_|verify you are (?:a )?human", response.text[:20000], re.I))


def plain(text: str) -> str:
    """Drop accents and collapse spaces so French and Spanish titles match simple patterns."""
    text = unicodedata.normalize("NFKD", text or "").replace("’", "'")
    return " ".join("".join(c for c in text if not unicodedata.combining(c)).split())


def classify_heading(text: str):
    """Return (category, known) for the first chart title printed in the text."""
    text = plain(text)
    hits = [(m.start(), rank, category) for rank, (category, pattern) in enumerate(HEADINGS)
            if (m := pattern.search(text))]
    if not hits:
        return None, False
    return min(hits)[2], True


def classify_label(text: str):
    """Classify a publisher's own link text or table row: (category, known)."""
    category, known = classify_heading(text)
    if known:
        return category, True
    text = plain(text).replace("_", " ")
    if EXCLUDED.search(text):
        return None, True
    category = _classify(text)
    return category, bool(category)


def public_url(url: str) -> bool:
    """Accept web addresses only, and never this computer or the local network."""
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        if parts.scheme not in {"http", "https"} or "." not in host or parts.username:
            return False
        if host.endswith((".local", ".localhost", ".internal", ".lan")):
            return False
        try:
            return ipaddress.ip_address(host).is_global
        except ValueError:
            return True
    except ValueError:
        return False


def _absolute(base: str, href: str):
    href = (href or "").strip().replace("\\", "/")
    if not href or re.match(r"(?:mailto|tel|data|javascript|about):", href, re.I):
        return None
    try:
        parts = urlsplit(urldefrag(urljoin(base, href))[0])
        url = urlunsplit(parts._replace(path=quote(parts.path, safe="/%:@!$&'()*+,;=~-._"),
                                        query=quote(parts.query, safe="/%:@!$&'()*+,;=~-._?")))
    except ValueError:
        return None
    return url if public_url(url) else None


def _is_pdf(url: str) -> bool:
    return urlsplit(url).path.lower().endswith(".pdf")


def codes_in(text: str) -> list[str]:
    return [c.upper() for c in AD2.findall(unquote(text or "")) if c.upper() not in NOT_CODES]


def _issue_date(url: str):
    found = ISSUE.findall(unquote(urlsplit(url).path))
    for value, _ in reversed(found):
        try:
            return date.fromisoformat(value.replace("_", "-"))
        except ValueError:
            continue
    return None


def _link_issue(url: str, label: str):
    """Date an issue link by its label, such as "24 DEC 2026", or else by its folder name."""
    match = re.fullmatch(r"\W*(\d{1,2})[ -]([A-Z]{3})[A-Z]*[ -](20\d\d)\W*", label.strip(), re.I)
    if match and match[2].upper() in MONTHS and not _is_pdf(url):
        try:
            return date(int(match[3]), MONTHS.index(match[2].upper()) + 1, int(match[1]))
        except ValueError:
            pass
    return _issue_date(url)


class _PageParser(HTMLParser):
    """Collect links, frames and script addresses, with the table row around each link."""
    def __init__(self):
        super().__init__()
        self.links, self.frames, self.scripts, self.text = [], [], [], []
        self.base = None
        self.password = False
        self.anchor = None
        self.rows = []
        self.previous = ""
        self.in_script = False
        self.in_style = False

    def handle_starttag(self, tag, attrs):
        attrs = {k: v or "" for k, v in attrs}
        if tag == "base" and attrs.get("href"):
            self.base = attrs["href"]
        elif tag in {"frame", "iframe"} and attrs.get("src"):
            self.frames.append(attrs["src"])
        elif tag == "object" and attrs.get("data"):
            self.frames.append(attrs["data"])
        elif tag == "meta" and attrs.get("http-equiv", "").lower() == "refresh":
            target = re.search(r"url\s*=\s*['\"]?([^'\";]+)", attrs.get("content", ""), re.I)
            if target:
                self.frames.append(target[1])
        elif tag == "script":
            self.in_script = True
            if attrs.get("src"):
                self.scripts.append(attrs["src"])
        elif tag == "style":
            self.in_style = True
        elif tag == "input" and attrs.get("type", "").lower() == "password":
            self.password = True
        elif tag == "option" and re.search(r"\.(?:pdf|html?)\b", attrs.get("value", ""), re.I):
            self._add(attrs["value"], attrs.get("label", ""))
        if tag in {"tr", "li"}:
            self.rows.append({"text": [], "links": []})
        if tag == "a":
            self._close_anchor()
            self.anchor = {"href": attrs.get("href", ""), "parts": [attrs.get("title", "")]}
        elif tag == "img" and self.anchor is not None:
            self.anchor["parts"].append(attrs.get("alt", ""))
        # Some menus open their documents from a script call instead of a plain link.
        for value in (attrs.get("onclick", ""), attrs.get("href", "") if attrs.get("href", "").lower().startswith("javascript:") else ""):
            for match in SCRIPT_URL.findall(value):
                if self.anchor is not None and tag == "a":
                    self.anchor["href"] = match
                else:
                    self._add(match, "")

    def _add(self, href, label):
        link = {"href": href, "label": " ".join(label.split()), "row": "", "previous": "", "shared": 0}
        self.links.append(link)
        if self.rows:
            self.rows[-1]["links"].append(link)

    def _close_anchor(self):
        if self.anchor is not None and self.anchor["href"]:
            self._add(self.anchor["href"], " ".join(self.anchor["parts"]))
        self.anchor = None

    def handle_data(self, data):
        if self.in_script:
            for match in SCRIPT_URL.findall(data):
                self._add(match, "")
            return
        if self.in_style:
            return
        self.text.append(data)
        if self.anchor is not None:
            self.anchor["parts"].append(data)
        if self.rows:
            self.rows[-1]["text"].append(data)

    def handle_endtag(self, tag):
        if tag == "script":
            self.in_script = False
        elif tag == "style":
            self.in_style = False
        elif tag == "a":
            self._close_anchor()
        elif tag in {"tr", "li"} and self.rows:
            self._close_anchor()
            row = self.rows.pop()
            text = " ".join(" ".join(row["text"]).split())
            for link in row["links"]:
                link.update(row=text[:300], previous=self.previous[:300],
                            shared=len({item["href"] for item in row["links"]}))
            self.previous = "" if row["links"] else text

    def close(self):
        super().close()
        self._close_anchor()


def _pdf_page(content: bytes, url: str) -> dict:
    """Read an aerodrome PDF's links, each with the text printed on the same line."""
    import pymupdf
    links, texts = [], []
    with pymupdf.open(stream=content, filetype="pdf") as doc:
        for page in list(doc)[:80]:
            words = page.get_text("words")
            texts.append(page.get_text())
            for item in page.get_links():
                href = item.get("uri") or item.get("file")
                if not href:
                    continue
                box = item["from"]
                middle = (box.y0 + box.y1) / 2
                row = " ".join(w[4] for w in sorted(words, key=lambda w: (w[5], w[6], w[7])) if w[1] - 1 <= middle <= w[3] + 1)
                label = " ".join(w[4] for w in words if box.contains(pymupdf.Point((w[0] + w[2]) / 2, (w[1] + w[3]) / 2)))
                links.append({"href": href, "label": label, "row": row[:300], "previous": "", "shared": 1})
    return {"url": url, "links": links, "frames": [], "scripts": [], "text": "\n".join(texts), "password": False}


class Reader:
    """Fetch pages from the publisher's own hosts, slowly and within its robots.txt."""
    def __init__(self, hosts, session=None, pause=PAUSE):
        self.hosts = set(hosts)
        self.session = session or requests.Session()
        self.pause = pause
        self.robots = {}
        self.blocked = []

    def allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        if parts.hostname not in self.hosts:
            return False
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in self.robots:
            rules = RobotFileParser()
            rules.parse([])
            try:
                response = self.session.get(origin + "/robots.txt", timeout=20, headers={"User-Agent": USER_AGENT})
                # Some servers answer every unknown address with an HTML page.
                if response.ok and "<html" not in response.text[:2000].lower():
                    rules.parse(response.text.splitlines())
            except requests.RequestException:
                pass
            self.robots[origin] = rules
        if self.robots[origin].can_fetch(USER_AGENT, url):
            return True
        self.blocked.append(url)
        return False

    def get(self, url: str):
        if not self.allowed(url):
            raise SourceError("The publisher's robots.txt does not allow this page to be read automatically."
                              if url in self.blocked else "The page is outside the publisher's site.")
        time.sleep(self.pause)
        for _ in range(6):
            response = self.session.get(url, timeout=60, headers={"User-Agent": USER_AGENT}, allow_redirects=False)
            if not response.is_redirect:
                break
            url = _absolute(response.url, response.headers.get("location"))
            if not url or not self.allowed(url):
                raise SourceError("The publisher redirected to an address outside its site.")
        if is_bot_check(response):
            raise BotCheckError()
        # A browser follows redirects by itself, so check where it ended up.
        if urlsplit(response.url).hostname not in self.hosts:
            raise SourceError("The publisher redirected to an address outside its site.")
        response.raise_for_status()
        if len(response.content) > MAX_BYTES:
            raise SourceError("A publisher document was too large to read.")
        return response

    def page(self, url: str) -> dict:
        response = self.get(url)
        if response.content.startswith(b"%PDF-"):
            return _pdf_page(response.content, response.url)
        kind = response.headers.get("content-type", "").lower()
        if "javascript" in kind or urlsplit(response.url).path.lower().endswith(".js"):
            links = [{"href": h, "label": "", "row": "", "previous": "", "shared": 0} for h in SCRIPT_URL.findall(response.text)]
            return {"url": response.url, "links": links, "frames": [], "scripts": [], "text": "", "password": False}
        if "charset" not in kind:
            response.encoding = response.apparent_encoding or "utf-8"
        parser = _PageParser()
        parser.feed(response.text)
        parser.close()
        base = urljoin(response.url, parser.base) if parser.base else response.url
        return {"url": base, "links": parser.links, "frames": parser.frames, "scripts": parser.scripts,
                "text": " ".join(" ".join(parser.text).split()), "password": parser.password}


def _score(url: str, label: str, icao) -> int:
    """Rank a page to open next; a negative score means it is not worth opening."""
    path = unquote(urlsplit(url).path)
    text = f"{path} {label}"
    if SIGN_OUT.search(text):
        return -1
    codes = codes_in(path) or codes_in(label)
    if icao:
        if icao in codes or re.search(rf"(?<![A-Z]){icao}(?![A-Z])", text, re.I):
            score = 100
        elif codes:
            return -1
        else:
            score = 0
    else:
        # While learning a site one aerodrome page is enough; lists matter more.
        score = -1 if codes else 0
        if codes:
            return score
    if STALE.search(label):
        return -1
    if OFF_TOPIC.search(text) and score < 100:
        return -1
    if _is_pdf(url) and score < 100:
        return -1
    if ON_TOPIC.search(text):
        score += 20
    if re.search(r"(?:^|[-_/.])en(?:[-_/.]|$)|\benglish\b", text, re.I):
        score += 5
    if re.search(r"\bAD[\s._-]*2\b", text, re.I):
        score += 10
    return score


def crawl(reader: Reader, start: str, icao=None, learn_hosts=False, limit=MAX_PAGES, today=None) -> dict:
    """Walk the publisher's pages best-first and gather every document link seen."""
    today = today or date.today()
    queue, queued, documents, pages, errors = [], set(), {}, [], []
    state = {"password": False, "issue": None, "terms": [], "terms_links": []}
    order = 0

    def push(url, score):
        nonlocal order
        if url and score >= 0 and url not in queued:
            queued.add(url)
            order += 1
            heapq.heappush(queue, (-score, order, url))

    push(start, 1000)
    while queue and len(pages) + len(errors) < limit:
        # Everything that names the aerodrome has been read and it gave chart links.
        if icao and -queue[0][0] < 100 and any(icao in d["codes"] and _is_pdf(u) for u, d in documents.items()):
            break
        _, _, url = heapq.heappop(queue)
        try:
            page = reader.page(url)
        except (requests.RequestException, RuntimeError, ValueError) as error:
            if url == start or isinstance(error, UserActionRequired):
                raise
            errors.append({"url": url, "error": str(error)[:200]})
            continue
        pages.append(url)
        state["password"] = state["password"] or page["password"]
        for sentence in re.split(r"(?<=[.!?])\s+", page["text"] if not _is_pdf(url) else ""):
            if TERMS_TEXT.search(sentence) and len(state["terms"]) < 5:
                match = TERMS_TEXT.search(sentence)
                state["terms"].append(sentence[max(0, match.start() - 150):match.end() + 150].strip())
        page_codes = codes_in(urlsplit(url).path)
        if icao and re.search(rf"(?<![A-Z]){icao}(?![A-Z])", unquote(urlsplit(url).path), re.I):
            page_codes = [icao]

        links = [(target, link) for link in page["links"] if (target := _absolute(page["url"], link["href"]))]
        # A landing page may list past, current and future issues side by side.
        issues = {d for target, link in links if (d := _link_issue(target, link["label"])) and d <= today}
        current = max(issues, default=None)
        for target, link in links:
            issue = _link_issue(target, link["label"])
            if issue and issue != current:
                continue
            label = " ".join(x for x in (link["label"], link["row"]) if x)
            host = urlsplit(target).hostname
            named = codes_in(urlsplit(target).path)
            if host not in reader.hosts:
                publication = named or issue or re.search(r"/e-?aip/", target, re.I)
                if not (learn_hosts and publication and len(reader.hosts) <= MAX_EXTRA_HOSTS):
                    continue
                reader.hosts.add(host)
            if issue and (state["issue"] is None or issue > state["issue"]):
                state["issue"] = issue
            if TERMS_LINK.search(link["label"]) and not _is_pdf(target) and target not in state["terms_links"]:
                state["terms_links"].append(target)
            codes = named or codes_in(link["label"]) or codes_in(link["row"] if link["shared"] <= 2 else "")
            weak = [a or b for a, b in CODE_LABEL.findall(link["label"])]
            weak = [c for c in weak if c[:2] in COUNTRIES and c not in NOT_CODES]
            inherited = not codes and bool(page_codes)
            entry = documents.setdefault(target, {**link, "codes": codes or page_codes[:1] or weak, "strong": bool(codes),
                                                  "weak": bool(weak) and not codes and not page_codes,
                                                  "inherited": inherited, "order": len(documents)})
            if len(link["label"]) > len(entry["label"]):
                entry.update(label=link["label"], row=link["row"], previous=link["previous"], shared=link["shared"])
            # A chart inside an aerodrome's own document needs no further reading.
            if icao and _is_pdf(target) and not _is_aerodrome_document(target, icao):
                continue
            score = _score(target, label, icao)
            if issue and issue != _issue_date(url) and not _is_pdf(target) and not codes:
                # The row beside an issue lists its supplements and circulars; the link is still the AIP.
                score = max(score, 90)
            push(target, score)
        for frame in page["frames"]:
            target = _absolute(page["url"], frame)
            if target and urlsplit(target).hostname in reader.hosts and not _is_pdf(target):
                issue = _issue_date(target)
                if not issue or issue <= today:
                    push(target, 90)
        for script in page["scripts"]:
            target = _absolute(page["url"], script)
            if target and urlsplit(target).hostname in reader.hosts and not VENDOR_JS.search(target):
                push(target, 15)
        if not state["issue"]:
            state["issue"] = _issue_date(url)
    return {**state, "documents": documents, "pages": pages, "errors": errors}


def _is_aerodrome_document(url: str, icao: str) -> bool:
    """Tell an aerodrome's own AD 2 text, such as AD2GMMN.pdf, from its numbered charts."""
    stem = PurePosixPath(unquote(urlsplit(url).path)).stem
    return bool(re.fullmatch(rf"(?:[A-Z]{{2}}[\s._-]*)?(?:AD[\s._-]*2[\s._-]*)?{icao}(?:[\s._-]*(?:EN|FR|[A-Z]{{2}}-[A-Z]{{2}}))*", stem, re.I))


def _language_key(url: str) -> str:
    return re.sub(r"[-_.](?:en|fr|es|pt|ar)(?:[-_][a-z]{2})?(?=\.pdf$)", "", unquote(urlsplit(url).path), flags=re.I).casefold()


def _printed_title(text: str):
    category, known = classify_heading(text)
    title = ""
    if category:
        detail = PROCEDURE.search(text) or re.search(RUNWAY, text, re.I)
        title = " ".join([NAMES[category], *([" ".join(detail[0].split())] if detail else [])])
    return category, known, title


def read_chart(reader: Reader, url: str):
    """Classify a chart from the title printed on it: (category, known, title)."""
    cached = _sniffed.get(url)
    if cached and time.monotonic() - cached[0] < SNIFF_TTL:
        return cached[1]
    import pymupdf
    content = reader.get(url).content
    if not content.startswith(b"%PDF-"):
        raise SourceError("the link did not return a PDF")
    with pymupdf.open(stream=content, filetype="pdf") as doc:
        text = doc[0].get_text() if doc.page_count else ""
    result = _printed_title(text)
    _sniffed[url] = (time.monotonic(), result)
    return result


def chart_records(reader: Reader, icao: str, documents: dict, issue, limit=None):
    """Turn document links into chart records; also return the links nobody could identify."""
    charts, unknown, seen = [], [], set()
    ranked = sorted(documents.items(), key=lambda item: (not re.search(r"[-_.]en(?:[-_.]|$)", item[0], re.I), item[1]["order"]))
    for url, link in ranked:
        if not _is_pdf(url) or icao not in link["codes"] or _is_aerodrome_document(url, icao):
            continue
        key = _language_key(url)
        if key in seen:
            continue
        seen.add(key)
        stem = PurePosixPath(unquote(urlsplit(url).path)).stem
        candidates = [link["label"]]
        if link["shared"] <= 2:
            candidates += [link["row"], f"{link['previous']} {link['row']}"]
        category, known, title = None, False, ""
        for candidate in candidates:
            category, known = classify_label(candidate)
            if known:
                title = candidate
                break
        if not known:
            category, known = classify_label(re.sub(r"[_.-]+", " ", stem))
            title = re.sub(r"[_]+", " ", stem) if known else ""
        if not known:
            try:
                category, known, title = read_chart(reader, url)
            except UserActionRequired:
                raise
            except (requests.RequestException, RuntimeError, ValueError) as error:
                unknown.append({"url": url, "reason": str(error)[:200]})
                continue
        if not known:
            # Links inherited from the aerodrome page may be unrelated documents.
            unknown.append({"url": url, "reason": "no chart title was recognized"})
            continue
        if not category:
            continue
        title = " ".join(title.split())
        charts.append({"icao": icao, "category": category, "chart_id": stem, "title": title or stem,
                       "description": title or stem, "url": url, "is_pdf": True, "order": link["order"],
                       "effective_date": issue.isoformat() if issue else None})
        if limit and len(charts) >= limit:
            break
    charts.sort(key=lambda chart: chart.pop("order"))
    # Files are named after chart_id, so two documents must never share one.
    used = {}
    for chart in charts:
        count = used[chart["chart_id"].casefold()] = used.get(chart["chart_id"].casefold(), 0) + 1
        if count > 1:
            chart["chart_id"] += f"-{count}"
    return charts, unknown


def discover(icao: str, source: dict, reader=None, limit=None) -> dict:
    icao = icao.strip().upper()
    if not re.fullmatch(r"[A-Z]{4}", icao):
        raise ValueError("A four-letter ICAO code is required.")
    start = source["index_url"]
    reader = reader or Reader(source.get("hosts") or [urlsplit(start).hostname])
    found = crawl(reader, start, icao)
    charts, unknown = chart_records(reader, icao, found["documents"], found["issue"], limit)
    if charts:
        message = f"{source.get('name', 'Publisher')} charts found."
    elif any(icao in d["codes"] for d in found["documents"].values()):
        message = f"{icao} was found, but none of its documents could be recognized as a separate chart PDF."
    else:
        message = f"{icao} was not found on the publisher's site."
    if unknown:
        message += f" {len(unknown)} linked PDFs could not be identified and were left out."
    return {"status": "ok" if charts else "no_charts", "icao": icao, "source": start,
            "publisher_effective_date": found["issue"].isoformat() if found["issue"] else None,
            "message": message, "charts": charts, "unrecognized": unknown,
            "pages_read": found["pages"], "page_errors": found["errors"],
            "discovered": len(charts), "downloadable": len(charts)}


def _airports(documents: dict) -> dict:
    """Group the aerodromes a site names by country prefix, strongest evidence first."""
    strong = {c for d in documents.values() if d["strong"] for c in d["codes"]}
    weak = {c for d in documents.values() if d["weak"] for c in d["codes"]}
    for codes, minimum in ((strong, 1), (weak, 3)):
        groups = {}
        for code in codes:
            groups.setdefault(code[:2], set()).add(code)
        # A stray word or a cross-reference to a neighbour must not claim a country.
        groups = {p: c for p, c in groups.items() if p in COUNTRIES and len(c) >= max(minimum, 0.1 * len(codes))}
        if groups:
            return groups
    return {}


def inspect(url: str, reader=None) -> dict:
    """Study a link and propose a source for it. Nothing is saved here."""
    url = url.strip()
    if not re.match(r"https?://", url, re.I):
        url = "https://" + url
    if not public_url(url):
        raise SourceError("Enter the publisher's public web address, for example https://aip.example.org/.")
    host = urlsplit(url).hostname
    reader = reader or Reader([host])
    try:
        found = crawl(reader, url, learn_hosts=True)
    except BotCheckError as error:
        return {"status": "bot_check", "url": url, "message": str(error)}
    except requests.HTTPError as error:
        if error.response is not None and error.response.status_code in {401, 403}:
            return {"status": "login_required", "url": url,
                    "message": "The publisher refused the page. It may need a sign-in, which this kind of source does not support."}
        raise
    groups = _airports(found["documents"])
    terms = {"links": found["terms_links"][:3], "quotes": list(found["terms"])}
    for link in terms["links"]:
        if link not in found["pages"] and urlsplit(link).hostname in reader.hosts:
            try:
                text = reader.page(link)["text"]
            except (requests.RequestException, ValueError, RuntimeError):
                continue
            for sentence in re.split(r"(?<=[.!?])\s+", text):
                match = TERMS_TEXT.search(sentence)
                if match and len(terms["quotes"]) < 5:
                    terms["quotes"].append(sentence[max(0, match.start() - 150):match.end() + 150].strip())
    base = {"url": url, "terms": terms, "pages_read": len(found["pages"]), "robots_blocked": len(set(reader.blocked))}
    if not groups:
        if found["password"]:
            return {**base, "status": "login_required",
                    "message": "The site asks for a sign-in before it lists any aerodromes. Sources added from a link cannot sign in, so this one needs its own adapter."}
        return {**base, "status": "not_recognized",
                "message": "No aerodrome (AD 2) pages were found from this link. Try the address of the page that lists the current AIP. If that fails, the site probably builds its menu with scripts and needs its own adapter."}

    prefixes = sorted(groups)
    airports = sorted(code for codes in groups.values() for code in codes)
    countries = list(dict.fromkeys(COUNTRIES[p] for p in prefixes))
    source = {"name": f"{' / '.join(countries)} AIP ({host})", "country": " / ".join(countries), "airports": [],
              "airport_prefixes": prefixes, "source_url": url, "index_url": url, "hosts": sorted(reader.hosts),
              "adapter": ADAPTER, "method": "learned_from_link",
              "notes": "Added from a link. Each scan walks the publisher's pages to the requested aerodrome's chart PDFs."}
    # Prove that it works before offering it: read one aerodrome and open one of its charts.
    counts = {}
    for document in found["documents"].values():
        for code in document["codes"]:
            counts[code] = counts.get(code, 0) + 1
    trial, problem = None, ""
    for icao in sorted(airports, key=lambda code: -counts.get(code, 0))[:3]:
        result = discover(icao, source, reader)
        problem = result["message"]
        if not result["charts"]:
            continue
        if not reader.get(result["charts"][0]["url"]).content.startswith(b"%PDF-"):
            problem = "The chart links did not return PDF files."
            continue
        categories = {}
        for chart in result["charts"]:
            categories[chart["category"]] = categories.get(chart["category"], 0) + 1
        trial = {"icao": icao, "charts": len(result["charts"]), "categories": categories,
                 "examples": [chart["title"] for chart in result["charts"][:5]],
                 "unrecognized": len(result["unrecognized"]), "effective_date": result["publisher_effective_date"]}
        break
    base.update(source=source, airports=airports)
    if not trial:
        return {**base, "status": "no_charts",
                "message": f"Found {len(airports)} aerodromes, but a trial scan got no charts. {problem}".strip()}
    return {**base, "status": "ready", "trial": trial,
            "message": f"Found {len(airports)} aerodromes in {source['country']}. A trial scan of {trial['icao']} found {trial['charts']} charts."}
