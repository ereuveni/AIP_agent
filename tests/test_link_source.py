import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

import pymupdf
import requests

from aip_agent import link_source as ls

SITE = "https://aip.example.org"


def pdf(*lines, links=()):
    doc = pymupdf.open()
    page = doc.new_page()
    for index, text in enumerate(lines):
        page.insert_text((60, 60 + 24 * index), text)
    for index, uri in links:
        page.insert_link({"kind": pymupdf.LINK_URI, "uri": uri, "from": pymupdf.Rect(300, 45 + 24 * index, 400, 64 + 24 * index)})
    return doc.tobytes()


class Session:
    """Answer requests from a dictionary of pages and remember what was asked."""
    def __init__(self, pages):
        self.pages, self.asked = pages, []

    def get(self, url, **_):
        self.asked.append(url)
        response = requests.Response()
        response.url = url
        body = self.pages.get(url)
        response.status_code = 404 if body is None else 200
        if isinstance(body, tuple):
            response.status_code, response.headers["location"] = body
            body = ""
        response._content = body if isinstance(body, bytes) else (body or "").encode()
        response.headers["content-type"] = "text/html; charset=utf-8"
        return response


def reader(pages, hosts=("aip.example.org",)):
    return ls.Reader(hosts, Session(pages), pause=0)


# The common EUROCONTROL layout: issue list, frames, menu, aerodrome page.
EAIP = {
    SITE + "/": '<a href="/2026-12-24-AIRAC/html/index-en-GB.html">Current</a>'
                '<a href="/2027-01-21-AIRAC/html/index-en-GB.html">Issue</a>'
                '<a href="/2026-11-26-AIRAC/html/index-en-GB.html">Issue</a>'
                '<p>No part may be reproduced without prior written permission.</p>',
    SITE + "/2026-12-24-AIRAC/html/index-en-GB.html": '<frameset><frame src="eAIP/menu-en-GB.html"></frameset>',
    SITE + "/2026-12-24-AIRAC/html/eAIP/menu-en-GB.html":
        '<a href="GM-AD-2.GMMN-en-GB.html">GMMN</a><a href="GM-AD-2.GMME-en-GB.html">GMME</a><a href="GM-GEN-1.1-en-GB.html">GEN 1.1</a>',
    SITE + "/2026-12-24-AIRAC/html/eAIP/GM-AD-2.GMMN-en-GB.html":
        '<table><tr><td>Aerodrome Chart - ICAO</td></tr><tr><td><a href="../../pdf/GMMN-1.pdf">AD 2 GMMN-1</a></td></tr>'
        '<tr><td>Instrument Approach Chart ILS RWY 35R</td><td><a href="../../pdf/GMMN-2.pdf">PDF</a></td></tr>'
        '<tr><td>Visual Approach Chart</td><td><a href="../../pdf/GMMN-3.pdf">PDF</a></td></tr>'
        '<tr><td>RNAV SID coding table</td><td><a href="../../pdf/GMMN-4.pdf">PDF</a></td></tr></table>',
    SITE + "/2026-12-24-AIRAC/pdf/GMMN-1.pdf": pdf("Aerodrome"),
}

# A PDF-only site: each aerodrome is one PDF whose links lead to untitled chart files.
PDF_SITE = {
    SITE + "/": '<script src="menu.js"></script>',
    SITE + "/menu.js": 'add("GMMN","eaip/AD/AD2GMMN.pdf");add("GMMX","eaip/AD/AD2GMMX.pdf");',
    SITE + "/eaip/AD/AD2GMMN.pdf": pdf("AD 2 GMMN", "Aerodrome chart", "Page", links=[
        (1, SITE + "/eaip/cartes/AD2GMMN/AD2GMMN39-1.pdf"), (2, SITE + "/eaip/cartes/AD2GMMN/AD2GMMN39-3.pdf"),
        (2, SITE + "/eaip/cartes/AD2GMMN/AD2GMMN39-4.pdf"), (2, SITE + "/eaip/cartes/AD2GMMX/AD2GMMX39-1.pdf")]),
    SITE + "/eaip/cartes/AD2GMMN/AD2GMMN39-1.pdf": pdf("AERODROME CHART"),
    SITE + "/eaip/cartes/AD2GMMN/AD2GMMN39-3.pdf": pdf("CARTE D'APPROCHE AUX INSTRUMENTS", "ILS Z RWY 35R", "VOR CBA"),
    SITE + "/eaip/cartes/AD2GMMN/AD2GMMN39-4.pdf": pdf("VOR CBA 116.9"),
}


class LinkSourceTests(unittest.TestCase):
    def setUp(self):
        ls._sniffed.clear()
        clock = patch.object(ls, "date", wraps=date)
        self.addCleanup(clock.stop)
        clock.start().today.return_value = date(2027, 1, 1)

    def test_learns_standard_eaip_and_uses_current_issue(self):
        source_reader = reader(EAIP)
        result = ls.inspect(SITE + "/", source_reader)
        self.assertEqual(result["status"], "ready", result)
        self.assertEqual(result["source"]["country"], "Morocco")
        self.assertEqual(result["source"]["airport_prefixes"], ["GM"])
        self.assertEqual(result["airports"], ["GMME", "GMMN"])
        self.assertEqual(result["trial"]["categories"], {"ADC": 1, "IAC": 1})
        self.assertEqual(result["trial"]["effective_date"], "2026-12-24")
        self.assertIn("prior written permission", result["terms"]["quotes"][0])
        self.assertFalse([u for u in source_reader.session.asked if "2027-01-21" in u or "2026-11-26" in u])

    def test_reads_pdf_only_site_from_script_menu(self):
        result = ls.inspect(SITE + "/", reader(PDF_SITE))
        self.assertEqual(result["status"], "ready", result)
        charts = ls.discover("GMMN", result["source"], reader(PDF_SITE))
        self.assertEqual([(c["chart_id"], c["category"]) for c in charts["charts"]],
                         [("AD2GMMN39-1", "ADC"), ("AD2GMMN39-3", "IAC")])
        self.assertIn("ILS Z RWY 35R", charts["charts"][1]["title"])
        # A chart without a readable title is reported, not guessed.
        self.assertEqual([u["url"][-15:] for u in charts["unrecognized"]], ["AD2GMMN39-4.pdf"])

    def test_sign_in_and_unknown_sites_are_not_offered(self):
        self.assertEqual(ls.inspect(SITE, reader({SITE: "<input type=password>"}))["status"], "login_required")
        self.assertEqual(ls.inspect(SITE, reader({SITE: "<p>Welcome</p>"}))["status"], "not_recognized")

    def test_bot_check_stops_the_agent(self):
        source_reader = reader({})
        blocked = requests.Response()
        blocked.status_code, blocked.url, blocked._content = 403, SITE, b"<title>Just a moment...</title>"
        blocked.headers["cf-mitigated"] = "challenge"
        source_reader.session.get = lambda *a, **k: blocked
        self.assertEqual(ls.inspect(SITE, source_reader)["status"], "bot_check")
        with self.assertRaises(ls.BotCheckError):
            ls.discover("GMMN", {"index_url": SITE}, source_reader)

    def test_robots_rules_are_obeyed(self):
        pages = {**EAIP, SITE + "/robots.txt": "User-agent: *\nDisallow: /"}
        source_reader = reader(pages)
        with self.assertRaises(ls.SourceError):
            ls.inspect(SITE + "/", source_reader)
        self.assertEqual(source_reader.session.asked, [SITE + "/robots.txt"])

    def test_private_addresses_and_foreign_redirects_are_refused(self):
        for url in ("http://127.0.0.1:8765/", "http://localhost/", "http://192.168.1.1/", "file:///etc/passwd", "http://[::1]/"):
            self.assertFalse(ls.public_url(url), url)
        with self.assertRaises(ls.SourceError):
            reader({SITE + "/": (302, "https://elsewhere.example.com/")}).get(SITE + "/")

    def test_issue_folders_and_sign_out_links(self):
        self.assertEqual(ls._issue_date("https://a.example.org/A_07-2026_2026_08_06/index.html"), date(2026, 8, 6))
        self.assertEqual(ls._issue_date("https://a.example.org/2026-12-24-AIRAC/html/index.html"), date(2026, 12, 24))
        self.assertIsNone(ls._issue_date("https://a.example.org/eaip/LI_AD_2_LIMC_6-9_en_2014-04-03.pdf"))
        self.assertLess(ls._score("https://a.example.org/eaip/logout", "Log out of LIMC", "LIMC"), 0)

    def test_headings(self):
        for text, expected in {
            "Carte d’aérodrome - OACI": ("ADC", True),
            "CARTE DE DÉPART NORMALISÉ AUX INSTRUMENTS (SID)": ("SID", True),
            "CARTE D'ARRIVEE NORMALISEE (STAR)": ("STAR", True),
            "Carte d'approche à vue": (None, True),
            "Aerodrome Obstacle Chart": (None, True),
            "VOR CBA 116.9": (None, False),
        }.items():
            self.assertEqual(ls.classify_heading(text), expected, text)


class ServerSourceTests(unittest.TestCase):
    def setUp(self):
        from aip_agent import server
        self.server = server
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        for name, value in {"LOCAL_SOURCE_FILE": Path(folder.name) / "local.json", "log": lambda *a, **k: None}.items():
            patcher = patch.object(server, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        server.source_proposals.clear()

    def test_link_in_chat_is_added_only_after_confirmation(self):
        server = self.server
        source = {"name": "Morocco AIP", "airport_prefixes": ["GM"], "airports": [], "adapter": "link_source",
                  "source_url": SITE, "index_url": SITE}
        study = {"status": "ready", "url": SITE, "message": "Found", "source": source}
        with patch.object(ls, "inspect", return_value=study) as inspect:
            answer = server.chat(server.ChatRequest(message=f"Please add {SITE}."))
        inspect.assert_called_once_with(SITE)
        self.assertEqual(answer["source_study"]["status"], "ready")
        self.assertIsNone(server.source_for("GMMN"))
        with self.assertRaises(server.HTTPException):
            server.add_source(server.AddSourceRequest(url=SITE))
        server.add_source(server.AddSourceRequest(url=SITE, terms_confirmed=True))
        self.assertEqual(server.source_for("GMMN")["adapter"], "link_source")
        self.assertEqual(server.source_for("EDDH")["adapter"], "dfs_germany")
        self.assertTrue(json.loads(server.LOCAL_SOURCE_FILE.read_text(encoding="utf-8"))["sources"][0]["terms_confirmed_by_user"])
        server.remove_source(server.SourceLinkRequest(url=SITE))
        self.assertIsNone(server.source_for("GMMN"))

    def test_bot_check_hands_over_to_the_browser_and_back(self):
        import base64
        server, site, state = self.server, Session(PDF_SITE), {"passed": False, "opened": 0}

        def fetch(function, url, timeout):
            if not state["passed"]:
                return {"url": url, "status": 403, "type": "text/html", "check": "challenge", "body": ""}
            page = site.get(url)
            return {"url": url, "status": page.status_code, "type": "text/html", "check": "",
                    "body": base64.b64encode(page.content).decode()}

        def opened(url, icao=None):
            state["opened"] += 1
        ls._sniffed.clear()
        link = SITE + "/"
        with patch.object(server, "_call_browser", fetch), patch.object(server, "browser_open", opened), \
                patch.object(server.time, "sleep"), \
                patch.object(ls, "inspect", wraps=ls.inspect) as inspect:
            inspect.side_effect = lambda url, reader=None: ({"status": "bot_check", "url": url} if reader is None
                                                            else inspect._mock_wraps(url, reader))
            self.assertEqual(server.study_link(link)["status"], "check_required")
            self.assertEqual(state["opened"], 1)
            # Clicking Continue too early asks again.
            self.assertEqual(server.study_link(link, True)["status"], "check_required")
            state["passed"] = True
            self.assertEqual(server.study_link(link, True)["status"], "ready")
            server.add_source(server.AddSourceRequest(url=link, terms_confirmed=True))
            self.assertEqual(server.source_for("GMMN")["access"], "browser")
            scan = server.scan_airport(server.AirportRequest(icao="GMMN"))
            self.assertEqual(scan["discovered"], 2)
            state["passed"] = False
            self.assertEqual(server.scan_airport(server.AirportRequest(icao="GMMN"))["status"], "check_required")

    def test_italy_waits_for_sign_in_and_then_scans(self):
        import base64
        server = self.server
        source = server.source_for("LIMC")
        self.assertEqual((source["name"], server.source_for("LIRF")["name"]), ("ENAV AIP Italia",) * 2)
        root = source["index_url"].rsplit("/", 1)[0]
        site = Session({
            source["index_url"]: "".join(
                f'<h2>{heading}</h2><table><tr><td><a href="{folder}/html/index-en-GB.html">{day}</a></td><td>12 NOV 2026</td>'
                '<td>AIRAC AMENDMENT 13/2026 - SUP 65/2026 - AIC A 09/2026</td></tr></table>'
                for heading, folder, day in (("Currently Effective Issue", "2026-12-24-AIRAC", "24 DEC 2026"),
                                             ("Next Issues", "2027-01-21-AIRAC", "21 JAN 2027"),
                                             ("Expired Issues (Archives)", "2026-11-26-AIRAC", "26 NOV 2026"))),
            root + "/2026-12-24-AIRAC/html/index-en-GB.html": '<frame src="LI-menu-en-GB.html">',
            root + "/2026-12-24-AIRAC/html/LI-menu-en-GB.html": '<a href="LI-AD-2.LIMC-en-GB.html">LIMC</a>',
            root + "/2026-12-24-AIRAC/html/LI-AD-2.LIMC-en-GB.html":
                '<table><tr><td>Instrument Approach Chart ILS RWY 35R</td><td><a href="LI_AD_2_LIMC_5-1_en.pdf">PDF</a></td></tr></table>'})
        state = {"signed_in": False, "opened": 0}

        def fetch(function, url, timeout):
            page = site.get(url)
            public = url in (source["index_url"], "https://onlineservices.enav.it/robots.txt")
            body = page.content if state["signed_in"] or public else b'<input type="password">'
            return {"url": url, "status": page.status_code, "type": "text/html", "check": "", "body": base64.b64encode(body).decode()}

        def opened(url, icao=None):
            state["opened"] += 1
        browser = {**server.browser_state, "context": object()}
        with patch.object(server, "_call_browser", fetch), patch.object(server, "browser_open", opened), \
                patch.object(server, "browser_state", browser), patch.object(server.time, "sleep"), \
                patch.object(ls, "date", wraps=date) as clock, patch.object(server, "ollama_status", dict):
            clock.today.return_value = date(2027, 1, 2)
            scan = server.scan_airport(server.AirportRequest(icao="LIMC"))
            self.assertEqual((scan["status"], scan["publisher"], state["opened"]), ("auth_required", "ENAV AIP Italia", 1))
            self.assertEqual(server.status()["link_login"], "signed_out")
            state["signed_in"] = True
            self.assertEqual(server.status()["link_login"], "signed_in")
            scan = server.scan_airport(server.AirportRequest(icao="LIMC"))
        self.assertEqual([(c["category"], c["chart_id"]) for c in scan["charts"]], [("IAC", "LI_AD_2_LIMC_5-1_en")])
        self.assertEqual(scan["publisher_effective_date"], "2026-12-24")
        self.assertFalse([u for u in site.asked if "2027-01-21" in u or "2026-11-26" in u])

    def test_sign_in_is_checked_on_the_aip_and_not_on_robots_txt(self):
        server, asked = self.server, []

        def fetch(function, url, timeout):
            asked.append(url)
            if not state["signed_in"]:
                return None
            return {"url": url, "status": 404 if url.endswith("robots.txt") else 200, "type": "text/html", "check": "", "body": ""}
        state = {"signed_in": False}
        with patch.object(server, "_call_browser", fetch), patch.object(server, "browser_open", lambda *a: None), \
                patch.object(server, "browser_state", {**server.browser_state, "context": object()}), \
                patch.object(server.time, "sleep"), patch.object(server, "ollama_status", dict):
            self.assertEqual(server.scan_airport(server.AirportRequest(icao="LIMC"))["status"], "auth_required")
            self.assertEqual(server.browser_state["sign_in_url"], server.source_for("LIMC")["index_url"])
            state["signed_in"] = True
            self.assertEqual(server.status()["link_login"], "signed_in")

    def test_issue_link_is_dated_by_its_label(self):
        self.assertEqual(ls._link_issue("https://a.example.org/current/index.html", "24 DEC 2026"), date(2026, 12, 24))
        self.assertIsNone(ls._link_issue("https://a.example.org/chart.pdf", "24 DEC 2026"))

    def test_every_public_adapter_loads(self):
        for adapter in self.server.PUBLIC_ADAPTERS:
            discover, publisher = self.server.public_adapter({"adapter": adapter, "name": "Added"})
            self.assertTrue(callable(discover) and publisher)
        self.assertIsNone(self.server.public_adapter({"adapter": "ead_basic_browser"}))


if __name__ == "__main__":
    unittest.main()
