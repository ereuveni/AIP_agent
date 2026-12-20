"""Offline SIA domain-validation regression tests."""
import sys
import types
import unittest

# The host checker doesn't make HTTP requests; allow the test to run before
# optional application dependencies are installed.
try:
    import requests  # noqa: F401
except ImportError:
    sys.modules["requests"] = types.ModuleType("requests")

from aip_agent.france_aipaero import _official_sia_url


class OfficialSiaHostTests(unittest.TestCase):
    def test_official_https_host_and_subdomain(self):
        self.assertTrue(_official_sia_url("https://sia.aviation-civile.gouv.fr/AD_2_LFPG_IAC.pdf"))
        self.assertTrue(_official_sia_url("https://charts.sia.aviation-civile.gouv.fr/chart.pdf"))
        self.assertTrue(_official_sia_url("https://sia.aviation-civile.gouv.fr./chart.pdf"))

    def test_reject_lookalikes_and_insecure_schemes(self):
        for url in (
            "https://fakesia.aviation-civile.gouv.fr/chart.pdf",
            "https://sia.aviation-civile.gouv.fr.evil.example/chart.pdf",
            "https://evil.example/chart.pdf?next=sia.aviation-civile.gouv.fr",
            "http://sia.aviation-civile.gouv.fr/chart.pdf",
            "https://user@sia.aviation-civile.gouv.fr/chart.pdf",
            "https://sia.aviation-civile.gouv.fr:bad/chart.pdf",
            "file:///chart.pdf",
        ):
            with self.subTest(url=url):
                self.assertFalse(_official_sia_url(url))


if __name__ == "__main__":
    unittest.main()
