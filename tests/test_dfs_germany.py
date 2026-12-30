"""Offline regression tests for the DFS AIP IFR (Germany) source."""
import json
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    import requests  # noqa: F401
except ImportError:
    sys.modules["requests"] = types.ModuleType("requests")

from aip_agent import dfs_germany as dfs

BASE = "https://aip.dfs.de/BasicIFR/2026DEC24/chapter/"


def folder(href, name):
    return (f'<li class="folder-item"><a class="folder-link" href="{href}.html">'
            f'<span lang="de" class="folder-name">DE {name}</span><span lang="en" class="folder-name">{name} </span>'
            '<span class="folder-arrow">&raquo;</span></a></li>')


def document(number, name):
    return (f'<li class="document-item"><a class="document-link" href="../pages/{number:032X}.html">'
            f'<span lang="de" class="document-name">{name}</span><span lang="en" class="document-name">{name}</span>'
            '<span class="document-icon"><img src="data:image/png;base64,AAAA"></span></a></li>')


class FakeSession:
    pages = {}

    def get(self, url, **kwargs):
        final = BASE + "home.html" if url == dfs.LANDING else url
        body = self.pages[final]
        return types.SimpleNamespace(url=final, content=body.encode("utf-8"), raise_for_status=lambda: None)


def site(airports):
    pages = {BASE + "home.html": folder("gen", "GEN General") + folder("ad", "AD Aerodromes"),
             BASE + "ad.html": folder("ad1", "AD 1 Introduction") + folder("ad2", "AD 2 Aerodromes")
             + folder("ad3", "AD 3 Heliports") + folder("mil", "MIL-AD 2"),
             BASE + "ad3.html": "", BASE + "mil.html": "",
             BASE + "ad2.html": "".join(folder(f"a{i}", name) for i, (name, _) in enumerate(airports))}
    for i, (_, documents) in enumerate(airports):
        pages[BASE + f"a{i}.html"] = "".join(document(n + 1, d) for n, d in enumerate(documents))
    return pages


class DfsGermanyTests(unittest.TestCase):
    def discover(self, icao, airports):
        FakeSession.pages = site(airports)
        with patch.object(dfs.requests, "Session", FakeSession, create=True):
            return dfs.discover(icao, {"index_url": dfs.LANDING})

    def test_scan_resolves_issue_and_print_address(self):
        result = self.discover("EDDH", [("Köln/Bonn", ["AD 2 EDDK 2-5 Aerodrome Chart - ICAO"]),
                                        ("Hamburg", ["AD 2 EDDH 1-1 EDDH", "AD 2 EDDH 2-5 Aerodrome Chart - ICAO"])])
        self.assertEqual(result["publisher_effective_date"], "2026-12-24")
        self.assertEqual(result["discovered"], 1)
        self.assertEqual(result["charts"][0]["url"],
                         f"https://aip.dfs.de/BasicIFR/print/AD/{2:032X}/AD%202%20EDDH%202-5")
        self.assertEqual(result["charts"][0]["title"], "AD 2 EDDH 2-5 Aerodrome Chart - ICAO")

    def test_new_or_renamed_aerodrome_is_found_by_icao(self):
        result = self.discover("EDDH", [("Hamburg Airport", ["AD 2 EDDH 2-5 Aerodrome Chart - ICAO"])])
        self.assertEqual(result["discovered"], 1)

    def test_other_airport_is_never_returned(self):
        with self.assertRaisesRegex(ValueError, "not in the DFS AIP IFR"):
            self.discover("EDDH", [("Hamburg", ["AD 2 EDDK 2-5 Aerodrome Chart - ICAO"])])

    def test_categories(self):
        for section, military, title, expected in (
            ("2", False, "Heliport Chart - ICAO", "ADC"),
            ("2", False, "Aircraft Parking/Docking Chart - ICAO", "PARKING"),
            ("2", False, "Aerodrome Ground Movement Chart - ICAO", "GMC"),
            ("2", False, "Aerodrome Obstacle Chart - ICAO TYPE A RWY 05/23", None),
            ("2", False, "Precision Approach Terrain Chart - ICAO RWY 23", None),
            ("3", False, "STANDARD INSTRUMENT ARRIVAL ROUTES (STAR) RNAV RWY 05", "STAR"),
            ("3", False, "GPS / FMS RNAV ARRIVAL CHART TRANSITION TO FINAL APPROACH RWY 08", "TRAN"),
            ("3", False, "RNAV HOLDING IDENTIFICATION", None),
            ("4", False, "INSTRUMENT APPROACH CHART - ICAO GLS Z CAT I & II RWY 07C", "IAC"),
            ("4", False, "INSTRUMENT APPROACH PROCEDURE TABULAR DESCRIPTION ILS RWY 25", None),
            ("4", False, "FAS DATA BLOCK - RNP RWY 03", None),
            ("4", False, "", "IAC"),
            ("4", True, "", "SID"),
            ("4", True, "INSTRUMENT DEPARTURE CHART SI 106 - 124", "SID"),
            ("5", False, "GPS / FMS RNAV DEPARTURE CHART - INSTRUMENT (OVERLAY) RWY 08", "SID"),
            ("5", False, "OMNIDIRECTIONAL INSTRUMENT DEPARTURE ROUTES (OID) RWY 07", "SID"),
        ):
            with self.subTest(title=title, section=section):
                self.assertEqual(dfs.classify(section, military, title), expected)

    def test_page_numbers(self):
        page = dfs._Listing()
        page.feed(document(1, "AD 2 EDQD 5-7-5  5-7-5 STANDARD INSTRUMENT DEPARTURE ROUTES (SID) RWY 24")
                  + document(2, "AD 2 EDQD 2-9A Aircraft Parking/Docking Chart - ICAO")
                  + document(3, "AD 2 EDQD 5-7-10 STANDARD INSTRUMENT DEPARTURE ROUTES (SID) RWY 24")
                  + document(4, "AD 2 EDQD 2-5 5 Aerodrome Chart - ICAO"))
        charts = dfs.chart_records("EDQD", BASE + "x.html", page.documents)
        self.assertEqual([c["chart_id"] for c in charts],
                         ["AD-2-EDQD-5-7-05", "AD-2-EDQD-2-09A", "AD-2-EDQD-5-7-10", "AD-2-EDQD-2-05"])
        self.assertEqual(charts[0]["title"], "AD 2 EDQD 5-7-5 STANDARD INSTRUMENT DEPARTURE ROUTES (SID) RWY 24")
        self.assertEqual(charts[3]["title"], "AD 2 EDQD 2-5 Aerodrome Chart - ICAO")

    def test_route_tables_are_told_from_charts(self):
        url = "https://aip.dfs.de/BasicIFR/print/AD/X/AD%202%20EDDH%205-7-7"
        table = "HAMBURG\nDesignator\nRoute\nPath\nTermina\ntor"
        routes = "AD 2 EDDH 5-7-7 STANDARD INSTRUMENT DEPARTURE ROUTES (SID) RNAV RWY 05"
        for source, title, text, expected in (
            (url, routes, table, True),
            (url, routes + " GPS / FMS RNAV Departure Chart - Instrument (OVERLAY) RWY 33", table, True),
            (url, "AD 2 EDDH 3-1-13 (untitled by DFS)", "HOLDING\nPath\nTerminator", True),
            (url, "AD 2 EDWE 5-7-3 Standard Departure Routes - Instrument HEL", "EMDEN JUIST 2G", False),
            (url, "AD 2 EDAY 4-6-1 (untitled by DFS)", "MISSED APPROACH PROCEDURE", False),
            (url, "AD 2 EDDH 5-7-6 STANDARD DEPARTURE CHART - INSTRUMENT (SID)", table, False),
            ("https://example.com/chart.pdf", routes, table, False),
        ):
            with self.subTest(title=title, source=source):
                self.assertEqual(dfs.is_route_table(source, title, text), expected)

    def test_official_addresses_only(self):
        self.assertTrue(dfs.official_url("https://aip.dfs.de/basicIFR/"))
        for url in ("http://aip.dfs.de/BasicIFR/x", "https://aip.dfs.de.evil.example/BasicIFR/x",
                    "https://user@aip.dfs.de/BasicIFR/x", "https://aip.dfs.de:bad/BasicIFR/x",
                    "https://aip.dfs.de/BasicVFR/x"):
            with self.subTest(url=url):
                self.assertFalse(dfs.official_url(url))

    def test_german_prefixes_use_dfs(self):
        config = Path(__file__).resolve().parent.parent / "config" / "aip_sources.json"
        sources = json.loads(config.read_text(encoding="utf-8"))["sources"]
        source = next(s for s in sources if s["adapter"] == "dfs_germany")
        self.assertEqual(source["airport_prefixes"], ["ED", "ET"])


if __name__ == "__main__":
    unittest.main()
