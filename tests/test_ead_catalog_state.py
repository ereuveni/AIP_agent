"""Offline tests for EAD scan/cache lifecycle; no browser or network required."""
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from aip_agent import server


EAD_SOURCE = {"adapter": "ead_basic_browser", "index_url": "https://<scrubbed-url-domain>/ead"}


class EADCatalogStateTests(unittest.TestCase):
    def setUp(self):
        self.old_catalogs = server.ead_catalogs.copy()
        self.old_browser_state = server.browser_state.copy()
        self.context = object()
        server.ead_catalogs.clear()
        server.browser_state.update({"context": self.context, "page": None, "active_icao": "EBBR"})
        self.source_patch = patch.object(server, "source_for", return_value=EAD_SOURCE)
        self.log_patch = patch.object(server, "log")
        self.source_patch.start()
        self.log_patch.start()

    def tearDown(self):
        self.log_patch.stop()
        self.source_patch.stop()
        server.ead_catalogs.clear()
        server.ead_catalogs.update(self.old_catalogs)
        server.browser_state.clear()
        server.browser_state.update(self.old_browser_state)

    def seed_catalog(self):
        server.ead_catalogs["EBBR"] = {
            "status": "ok", "discovered": 1,
            "charts": [{"title": "previous", "category": "IAC", "is_pdf": True,
                        "url": "https://<scrubbed-url-domain>/old.pdf"}],
            "_browser_context_id": id(self.context),
        }

    def test_partial_rescan_clears_previous_catalog(self):
        self.seed_catalog()
        with patch.object(server, "_call_browser", return_value={
            "status": "partial_results", "message": "pagination incomplete", "charts": []
        }):
            result = server.scan_airport(server.AirportRequest(icao="ebbr"))
        self.assertEqual(result["status"], "partial_results")
        self.assertNotIn("EBBR", server.ead_catalogs)
        with self.assertRaises(HTTPException) as caught:
            server.download_airport(server.AirportRequest(icao="EBBR"))
        self.assertEqual(caught.exception.status_code, 409)

    def test_scan_exception_clears_previous_catalog(self):
        self.seed_catalog()
        with patch.object(server, "_call_browser", side_effect=RuntimeError("search failed")):
            with self.assertRaises(HTTPException) as caught:
                server.scan_airport(server.AirportRequest(icao="EBBR"))
        self.assertEqual(caught.exception.status_code, 502)
        self.assertNotIn("EBBR", server.ead_catalogs)

    def test_successful_scan_binds_catalog_to_context(self):
        with patch.object(server, "_call_browser", return_value={
            "status": "ok", "discovered": 1, "charts": [
                {"icao": "EBBR", "title": "chart", "category": "IAC", "is_pdf": True,
                 "url": "https://<scrubbed-url-domain>/new.pdf"}
            ]
        }):
            server.scan_airport(server.AirportRequest(icao="EBBR"))
        self.assertEqual(server.ead_catalogs["EBBR"]["_browser_context_id"], id(self.context))

    def test_download_rejects_different_browser_context(self):
        self.seed_catalog()
        server.browser_state["context"] = object()
        with self.assertRaises(HTTPException) as caught:
            server.download_airport(server.AirportRequest(icao="EBBR"))
        self.assertEqual(caught.exception.status_code, 409)
        self.assertNotIn("EBBR", server.ead_catalogs)

    def test_download_rejects_changed_airport(self):
        self.seed_catalog()
        server.browser_state["active_icao"] = "EBAW"
        with self.assertRaises(HTTPException) as caught:
            server.download_airport(server.AirportRequest(icao="EBBR"))
        self.assertEqual(caught.exception.status_code, 409)
        self.assertNotIn("EBBR", server.ead_catalogs)

    def test_browser_close_invalidates_catalogs(self):
        self.seed_catalog()
        # No real browser worker is running in this test.
        with patch.object(server, "browser_thread", None), patch.object(server, "browser_commands", None):
            server.stop_browser()
        self.assertEqual(server.ead_catalogs, {})


if __name__ == "__main__":
    unittest.main()
