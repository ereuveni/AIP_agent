"""Conservative validation and assembly of original aviation chart PDFs."""
from __future__ import annotations

from pathlib import Path


def _is_truncated(path, document):
    """Tell a cut-off file from a complete one that only needed a new index.

    MuPDF repairs both, but the missing pages of a cut-off file then look blank.
    """
    if not document.is_repaired:
        return False
    with path.open("rb") as stream:
        stream.seek(max(0, path.stat().st_size - 2048))
        if b"%%EOF" not in stream.read():
            return True
    return any(not document.xref_is_stream(xref)
               for page in document for xref in page.get_contents())


def verified_pdf_inputs(paths, fitz):
    """Return valid PDFs and rejected input details without modifying any input."""
    valid, rejected = [], []
    for raw in paths:
        path = Path(raw)
        try:
            with fitz.open(path) as document:
                if document.page_count < 1:
                    raise ValueError("PDF has no pages")
                if _is_truncated(path, document):
                    raise ValueError("PDF is incomplete")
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
                          group_for_chart=None, title_for_chart=None,
                          page_is_blank=None, should_bookmark=None, on_rejected=None):
    """Build an atomic, bookmarked bundle from the usable source PDFs.

    Invalid PDFs are skipped and passed to on_rejected, even when none is usable.
    Pages for which page_is_blank(page) is true are omitted from the bundle.
    should_bookmark(path, first_page_text) can keep a file without a bookmark.
    The source PDFs are never changed. Returns None if there is nothing to
    publish; the existing bundle is preserved.
    """
    valid, rejected = verified_pdf_inputs(paths, fitz)
    if on_rejected:
        for item in rejected:
            on_rejected(item)
    if not valid:
        return None
    metadata = chart_metadata or {}
    merged = fitz.open()
    toc, sections, subsections, included = [], set(), set(), []
    removed_blank_pages = 0
    try:
        for path in valid:
            with fitz.open(path) as source:
                keep = [index for index in range(source.page_count)
                        if not (page_is_blank and page_is_blank(source[index]))]
                removed_blank_pages += source.page_count - len(keep)
                if not keep:
                    continue
                start = merged.page_count + 1
                for index in keep:
                    merged.insert_pdf(source, from_page=index, to_page=index)
                included.append(path.name)
                if should_bookmark and not should_bookmark(path, source[keep[0]].get_text("text")):
                    continue
                info = metadata.get(path.name, {})
                category, title = info.get("category") or "", info.get("title") or ""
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
                "removed_blank_pages": removed_blank_pages, "rejected_inputs": rejected,
                "included_files": included}
    finally:
        merged.close()
