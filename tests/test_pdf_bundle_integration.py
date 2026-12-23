"""Tests for the production bundle assembler, including damaged charts."""
import tempfile
import unittest
from pathlib import Path

try:
    import pymupdf as fitz
except ImportError:
    fitz = None

from aip_agent.pdf_bundle_safety import assemble_chart_bundle


@unittest.skipIf(fitz is None, "PyMuPDF not installed")
class BundleIntegrationTests(unittest.TestCase):
    def test_preserves_all_pages_and_bookmarks(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            source = folder / "EBBR_IAC_1.pdf"
            with fitz.open() as doc:
                doc.new_page()
                doc.new_page()
                doc.save(source)
            result = assemble_chart_bundle([source], folder / "bundle.pdf", fitz,
                chart_metadata={source.name: {"category": "IAC", "title": "ILS"}},
                group_for_chart=lambda category, title: ("Approach Charts", "ILS"),
                title_for_chart=lambda path: "ILS Approach")
            self.assertEqual(result["pages"], 2)
            self.assertEqual(result["removed_blank_pages"], 0)
            with fitz.open(result["path"]) as doc:
                self.assertEqual(doc.page_count, 2)
                self.assertEqual([row[1] for row in doc.get_toc()],
                                 ["Approach Charts", "ILS", "ILS Approach"])

    def test_corrupt_input_is_skipped_and_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            bad = folder / "broken.pdf"
            bad.write_bytes(b"not a pdf")
            good = folder / "good.pdf"
            with fitz.open() as doc:
                doc.new_page()
                doc.save(good)
            result = assemble_chart_bundle([bad, good], folder / "bundle.pdf", fitz)
            self.assertEqual(result["included_files"], ["good.pdf"])
            self.assertEqual(result["rejected_inputs"][0]["filename"], "broken.pdf")

    def test_all_invalid_preserves_existing_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            output = folder / "bundle.pdf"
            output.write_bytes(b"previous bundle")
            bad = folder / "broken.pdf"
            bad.write_bytes(b"bad")
            self.assertIsNone(assemble_chart_bundle([bad], output, fitz))
            self.assertEqual(output.read_bytes(), b"previous bundle")


if __name__ == "__main__":
    unittest.main()
