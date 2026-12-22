"""Conservative validation helpers for aviation PDF bundles.

The original publisher PDFs must never be modified by these helpers.
"""
from __future__ import annotations

from pathlib import Path


def verified_pdf_inputs(paths, fitz):
    """Return valid PDFs and rejected input details without modifying any input."""
    valid, rejected = [], []
    for raw in paths:
        path = Path(raw)
        try:
            with fitz.open(path) as document:
                if document.page_count < 1:
                    raise ValueError("PDF has no pages")
                # Force each page to be parsed, not just the document header.
                for page in document:
                    page.get_text("text")
            valid.append(path)
        except Exception as error:
            rejected.append({"filename": path.name, "error": str(error)})
    return valid, rejected


def publish_verified_bundle(document, destination, fitz):
    """Validate a temporary bundle before atomically replacing the destination."""
    destination = Path(destination)
    temporary = destination.with_name(destination.stem + ".tmp.pdf")
    try:
        if document.page_count < 1:
            raise ValueError("Refusing to publish an empty PDF bundle")
        document.save(temporary, garbage=4, deflate=True)
        with fitz.open(temporary) as check:
            if check.page_count != document.page_count:
                raise ValueError("Bundle page count changed during serialization")
            for page in check:
                page.get_text("text")
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
