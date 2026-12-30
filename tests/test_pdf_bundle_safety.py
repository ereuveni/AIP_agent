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

    def test_truncated_pdf_is_rejected_but_bad_index_is_accepted(self):
        with fitz.open() as doc:
            for number in range(4):
                page = doc.new_page()
                for line in range(60):
                    page.insert_text((50, 50 + line * 10), f"Page {number} line {line}")
            data = doc.tobytes()
        with tempfile.TemporaryDirectory() as folder:
            cut = [Path(folder) / f"cut{percent}.pdf" for percent in (30, 60, 90)]
            for path, percent in zip(cut, (30, 60, 90)):
                path.write_bytes(data[:len(data) * percent // 100])
            bad_index = Path(folder) / "bad_index.pdf"
            start = data.rindex(b"startxref")
            bad_index.write_bytes(data[:start] + b"startxref\n7\n%%EOF\n")
            with fitz.open(bad_index) as check:
                self.assertTrue(check.is_repaired)
            valid, rejected = verified_pdf_inputs([*cut, bad_index], fitz)
            self.assertEqual(valid, [bad_index])
            self.assertEqual([item["filename"] for item in rejected], [path.name for path in cut])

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
