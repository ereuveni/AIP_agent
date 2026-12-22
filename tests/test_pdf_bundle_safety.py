"""Offline PDF bundle safety tests."""
import tempfile
import unittest
from pathlib import Path

try:
    import pymupdf as fitz
except ImportError:
    fitz = None

from aip_agent.pdf_bundle_safety import verified_pdf_inputs, publish_verified_bundle


@unittest.skipIf(fitz is None, "PyMuPDF not installed")
class BundleSafetyTests(unittest.TestCase):
    def test_corrupt_input_is_rejected_without_changing_original(self):
        with tempfile.TemporaryDirectory() as folder:
            bad = Path(folder) / "bad.pdf"
            bad.write_bytes(b"not a pdf")
            good = Path(folder) / "good.pdf"
            with fitz.open() as doc:
                doc.new_page()
                doc.save(good)
            valid, rejected = verified_pdf_inputs([bad, good], fitz)
            self.assertEqual(valid, [good])
            self.assertEqual(rejected[0]["filename"], "bad.pdf")
            self.assertEqual(bad.read_bytes(), b"not a pdf")

    def test_empty_bundle_never_overwrites_existing_output(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "bundle.pdf"
            output.write_bytes(b"existing")
            with fitz.open() as doc:
                with self.assertRaises(ValueError):
                    publish_verified_bundle(doc, output, fitz)
            self.assertEqual(output.read_bytes(), b"existing")

    def test_published_bundle_is_readable(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "bundle.pdf"
            with fitz.open() as doc:
                doc.new_page()
                publish_verified_bundle(doc, output, fitz)
            with fitz.open(output) as check:
                self.assertEqual(check.page_count, 1)
            self.assertFalse((Path(folder) / "bundle.tmp.pdf").exists())


if __name__ == "__main__":
    unittest.main()
