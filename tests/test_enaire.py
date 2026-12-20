"""Offline tests for ENAIRE index parsing (python -m unittest discover -s tests -v)."""
import unittest
from unittest.mock import patch

from aip_agent.enaire import discover


HTML = '''<html><body>
<span>21-DEC-26</span>
<table>
<tr><td class="id highlighted">AD 2 LEBL IAC 1 Instrument Approach</td><td class="desc muted"><a href="files/LEBL-IAC.pdf?download=1">PDF</a></td></tr>
<tr><td class="id">AD 2 LEBL SID 2 Departure</td><td class="desc"><a href="javascript:openPDF()">Open</a></td></tr>
<tr><td class="id">AD 2 LEAL IAC 1 Other airport</td><td class="desc"><a href="other.pdf">PDF</a></td></tr>
</table></body></html>'''


class Response:
    url = "https://<scrubbed-url-domain>/AIP/index.html"
    text = HTML
    apparent_encoding = "utf-8"
    encoding = None

    def raise_for_status(self):
        pass


class EnaireTests(unittest.TestCase):
    @patch("aip_agent.enaire.requests.get", return_value=Response())
    def test_chart_records_and_airport_scope(self, get):
        data = discover("lebl", {"index_url": Response.url})
        self.assertEqual(data["status"], "ok")
        self.assertEqual(data["discovered"], 2)
        self.assertEqual(data["downloadable"], 1)
        iac, sid = data["charts"]
        self.assertEqual(iac["icao"], "LEBL")
        self.assertEqual(iac["category"], "IAC")
        self.assertEqual(iac["title"], "AD 2 LEBL IAC 1 Instrument Approach")
        self.assertEqual(iac["description"], "Instrument Approach")
        self.assertTrue(iac["is_pdf"])
        self.assertEqual(iac["effective_date"], "21-DEC-26")
        self.assertEqual(iac["url"], "https://<scrubbed-url-domain>/AIP/files/LEBL-IAC.pdf?download=1")
        self.assertEqual(sid["url"], "")
        self.assertFalse(sid["is_pdf"])
        get.assert_called_once()

    @patch("aip_agent.enaire.requests.get", return_value=Response())
    def test_no_charts_is_not_success(self, get):
        data = discover("EBBR", {"index_url": Response.url})
        self.assertEqual(data["status"], "no_charts")
        self.assertEqual(data["discovered"], 0)


if __name__ == "__main__":
    unittest.main()
