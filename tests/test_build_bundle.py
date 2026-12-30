"""Production build_bundle: damaged files, blank pages and unbookmarked route tables."""
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

try:
    import pymupdf as fitz
except ImportError:
    fitz = None

from aip_agent import server


@unittest.skipIf(fitz is None, "PyMuPDF not installed")
class BuildBundleTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.folder = root / "charts" / "EDDF"
        self.folder.mkdir(parents=True)
        self.db_path = root / "agent.sqlite3"
        with closing(sqlite3.connect(self.db_path)) as c, c:
            c.execute("CREATE TABLE downloads(id INTEGER PRIMARY KEY, filename, chart_title, category, "
                      "source_order, source_url, airport_icao)")
            c.execute("CREATE TABLE activity(timestamp, action, details, status)")
        for target in (patch.object(server, "CHARTS", root / "charts"), patch.object(server, "db", self.db)):
            target.start()
            self.addCleanup(target.stop)

    def db(self):
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        self.addCleanup(connection.close)
        return connection

    def add(self, name, title, category, order, pages, url="https://example.org/a.pdf"):
        """Write a PDF with one page per text; an empty text gives a blank page."""
        with fitz.open() as doc:
            for text in pages:
                page = doc.new_page()
                if text:
                    page.insert_text((72, 72), text)
            doc.save(self.folder / name)
        with closing(self.db()) as c, c:
            c.execute("INSERT INTO downloads(filename,chart_title,category,source_order,source_url,airport_icao) "
                      "VALUES(?,?,?,?,?,'EDDF')", (name, title, category, order, url))

    def activity(self):
        with closing(self.db()) as c:
            return [tuple(row) for row in c.execute("SELECT action,details,status FROM activity")]

    def test_damaged_pdf_is_skipped_and_logged(self):
        self.add("good.pdf", "Aerodrome", "ADC", 1, ["Chart"])
        (self.folder / "broken.pdf").write_bytes(b"not a pdf")
        result = server.build_bundle("EDDF")
        self.assertEqual(result["pages"], 1)
        [(action, details, status)] = self.activity()
        self.assertEqual((action, status), ("bundle_input_rejected", "warning"))
        self.assertIn("EDDF: broken.pdf: ", details)

    def test_damaged_pdf_is_logged_when_nothing_is_usable(self):
        (self.folder / "broken.pdf").write_bytes(b"not a pdf")
        self.assertIsNone(server.build_bundle("EDDF"))
        self.assertEqual([row[0] for row in self.activity()], ["bundle_input_rejected"])

    def test_blank_pages_are_omitted_and_bookmarks_follow(self):
        self.add("a.pdf", "Aerodrome", "ADC", 1, ["", "One", "This page is intentionally left blank", "Two"])
        self.add("b.pdf", "Empty", "GMC", 2, [""])
        self.add("c.pdf", "ILS RWY 07", "IAC", 3, ["Three"])
        original = (self.folder / "a.pdf").read_bytes()
        result = server.build_bundle("EDDF")
        self.assertEqual((result["pages"], result["removed_blank_pages"]), (3, 3))
        with fitz.open(result["path"]) as doc:
            self.assertEqual([page.get_text().strip() for page in doc], ["One", "Two", "Three"])
            self.assertEqual(doc.get_toc(), [
                [1, "Aerodrome Charts", 1], [2, "Aerodrome", 1],
                [1, "Approach Charts", 3], [2, "ILS", 3], [3, "ILS RWY 07", 3]])
        self.assertEqual((self.folder / "a.pdf").read_bytes(), original)

    def test_only_blank_pages_keeps_existing_bundle(self):
        self.add("a.pdf", "Aerodrome", "ADC", 1, ["Chart"])
        path = server.build_bundle("EDDF")["path"]
        before = path.read_bytes()
        self.add("a.pdf", "Aerodrome", "ADC", 1, [""])
        self.assertIsNone(server.build_bundle("EDDF"))
        self.assertEqual(path.read_bytes(), before)

    def test_german_route_table_is_kept_without_bookmark(self):
        url = "https://aip.dfs.de/basicIFR/page.html"
        self.add("a.pdf", "SID RWY 07", "SID", 1, ["Map"], url)
        self.add("b.pdf", "SID Routes RWY 07", "SID", 2, ["Designator"], url)
        result = server.build_bundle("EDDF")
        self.assertEqual(result["pages"], 2)
        with fitz.open(result["path"]) as doc:
            self.assertEqual([row[1] for row in doc.get_toc()], ["SIDs", "SID RWY 07"])


if __name__ == "__main__":
    unittest.main()
