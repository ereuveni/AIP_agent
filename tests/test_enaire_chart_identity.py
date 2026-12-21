"""Offline ENAIRE chart naming tests. No publisher access required."""
import re
import unittest
from unittest.mock import patch

from aip_agent.enaire import _download_chart_id, discover


class Response:
    url = "https://<scrubbed-url-domain>/AIP/index.html"
    text = """<table>
    <tr><td class="id">AD 2 LEBL IAC 1 ILS RWY 24R</td>
        <td class="desc"><a href="/pdf/ILS24R.pdf">PDF</a></td></tr>
    <tr><td class="id">AD 2 LEBL IAC 1 RNP RWY 24R</td>
        <td class="desc"><a href="/pdf/RNP24R.pdf">PDF</a></td></tr>
    </table>"""
    apparent_encoding = "utf-8"
    encoding = None

    def raise_for_status(self):
        return None


class UniqueChartIdentityTests(unittest.TestCase):
    def test_distinct_urls_do_not_share_filename_identity(self):
        with patch("aip_agent.enaire.requests.get", return_value=Response()):
            result = discover("LEBL", {"index_url": Response.url})
        identifiers = [c["chart_id"] for c in result["charts"]]
        self.assertEqual(len(identifiers), 2)
        self.assertEqual(len(set(identifiers)), 2)
        self.assertTrue(all(re.fullmatch(r"1-[A-F0-9]{16}", value) for value in identifiers))
        self.assertTrue(all(c["publisher_chart_number"] == "1" for c in result["charts"]))

    def test_stable_for_same_source(self):
        url = "https://<scrubbed-url-domain>/pdf/chart.pdf"
        self.assertEqual(_download_chart_id("2", url, "title"), _download_chart_id("2", url, "different title"))

    def test_distinct_labels_when_no_direct_url(self):
        self.assertNotEqual(
            _download_chart_id("1", "", "AD 2 LEBL IAC 1 ILS"),
            _download_chart_id("1", "", "AD 2 LEBL IAC 1 RNP"),
        )


if __name__ == "__main__":
    unittest.main()
