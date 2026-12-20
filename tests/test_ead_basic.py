"""Offline regression tests for EAD chart parsing. Run: python -m unittest discover -s tests -v"""
import unittest
import warnings
from pathlib import Path

from aip_agent.ead_basic import _belongs_to_airport, _classify, _result_page_signature


class FakeLocator:
    def __init__(self, result):
        self.result = result
        self.script = None

    def evaluate_all(self, script):
        self.script = script
        return self.result


class FakePage:
    def __init__(self):
        self.chart_links = FakeLocator("AD 2 EBBR chart.pdf|/aip/redirect/123")
        self.rows = FakeLocator("row")

    def locator(self, selector):
        if selector == "a[href*='/aip/redirect']":
            return self.chart_links
        if selector == r"#mainForm\:searchResults_data tr":
            return self.rows
        raise AssertionError(f"Unexpected selector: {selector}")


class EadParserTests(unittest.TestCase):
    def test_airport_reference_accepts_ebbr(self):
        self.assertTrue(_belongs_to_airport("AD 2 EBBR ILS RWY 25", "EBBR"))
        self.assertTrue(_belongs_to_airport("AD_2_EBBR_IAC.pdf", "EBBR"))

    def test_airport_reference_rejects_neighbour(self):
        self.assertFalse(_belongs_to_airport("AD 2 EBAW ILS, via EBBR", "EBBR"))

    def test_category_recognition(self):
        self.assertEqual(_classify("AD 2 EBBR ILS RWY 25 IAC"), "IAC")
        self.assertEqual(_classify("AD 2 EBBR SID RWY 25"), "SID")
        self.assertEqual(_classify("AD 2 EBBR parking PDC"), "PARKING")

    def test_excluded_category(self):
        self.assertIsNone(_classify("AD 2 EBBR VAC"))
        self.assertIsNone(_classify("AD 2 EBBR ATC chart"))

    def test_embedded_javascript_regex_is_preserved(self):
        page = FakePage()
        result = _result_page_signature(page)
        self.assertEqual(result, page.chart_links.result)
        self.assertIn(r"/\.pdf\s*$/i", page.chart_links.script)
        self.assertIn(r"join('\n')", page.chart_links.script)

    def test_source_compiles_without_syntaxwarnings(self):
        source_file = Path(__file__).resolve().parents[1] / "aip_agent" / "ead_basic.py"
        with warnings.catch_warnings():
            warnings.simplefilter("error", SyntaxWarning)
            compile(source_file.read_text(encoding="utf-8"), str(source_file), "exec")


if __name__ == "__main__":
    unittest.main()
