"""Offline SIA domain-validation regression tests."""
import sys
import types
import unittest
from unittest.mock import patch

# The host checker doesn't make HTTP requests; allow the test to run before
# optional application dependencies are installed.
try:
    import requests  # noqa: F401
except ImportError:
    sys.modules["requests"] = types.ModuleType("requests")

from aip_agent.france_aipaero import _official_sia_url


class OfficialSiaHostTests(unittest.TestCase):
    def test_official_https_host_and_subdomain(self):
        self.assertTrue(_official_sia_url("https://<scrubbed-url-domain>/AD_2_LFPG_IAC.pdf"))
        self.assertTrue(_official_sia_url("https://<scrubbed-url-domain>/chart.pdf"))

    def test_reject_lookalikes_and_insecure_schemes(self):
        for url in (
            "https://<scrubbed-url-domain>/chart.pdf",
            "https://<scrubbed-url-domain>/chart.pdf",
            "https://<scrubbed-url-domain>/chart.pdf?next=sia.aviation-civile.gouv.fr",
            "http://<scrubbed-url-domain>/chart.pdf",
            "https://<scrubbed-url-domain>/chart.pdf",
            "file:///chart.pdf",
        ):
            with self.subTest(url=url):
                self.assertFalse(_official_sia_url(url))


if __name__ == "__main__":
    unittest.main()
