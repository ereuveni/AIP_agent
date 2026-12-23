"""Conservative validation and assembly of original aviation chart PDFs."""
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


def assemble_chart_bundle(paths, destination, fitz, *, chart_metadata=None,
                          group_for_chart=None, title_for_chart=None):
    """Build an atomic, bookmarked bundle without removing original pages.

    Invalid PDFs are reported and skipped. The source PDFs are never changed.
    Returns None if no usable source exists; the existing bundle is preserved.
    """
    valid, rejected = verified_pdf_inputs(paths, fitz)
    if not valid:
        return None
    metadata = chart_metadata or {}
    merged = fitz.open()
    toc, sections, subsections = [], set(), set()
    try:
        for path in valid:
            with fitz.open(path) as source:
                if not source.page_count:
                    continue
                start = merged.page_count + 1
                merged.insert_pdf(source)
                info = metadata.get(path.name, {})
                category, title = info.get("category", ""), info.get("title", "")
                section, subsection = (group_for_chart(category, title)
                                       if group_for_chart else ("Charts", None))
                if section not in sections:
                    toc.append([1, section, start])
                    sections.add(section)
                if subsection:
                    key = (section, subsection)
                    if key not in subsections:
                        toc.append([2, subsection, start])
                        subsections.add(key)
                    level = 3
                else:
                    level = 2
                label = title_for_chart(path) if title_for_chart else path.stem
                toc.append([level, label or path.stem, start])
        if not merged.page_count:
            return None
        merged.set_toc(toc)
        publish_verified_bundle(merged, destination, fitz)
        return {"path": Path(destination), "pages": merged.page_count,
                "removed_blank_pages": 0, "rejected_inputs": rejected,
                "included_files": [path.name for path in valid]}
    finally:
        merged.close()
