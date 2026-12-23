"""One-time source migration: wire the production bundle builder to safe assembly.

Run from repository root: python tools/integrate_pdf_bundle.py
Idempotent; fails closed if the expected source boundaries have changed.
"""
from pathlib import Path

server = Path(__file__).resolve().parents[1] / 'aip_agent' / 'server.py'
source = server.read_text(encoding='utf-8')
start = source.index('def build_bundle(icao: str):\n')
end = source.index('\ndef write_manifest(', start)
if 'assemble_chart_bundle(' in source[start:end]:
    print('Production builder already integrated')
else:
    replacement = '''def build_bundle(icao: str):
    """Assemble verified publisher PDFs without removing any source pages."""
    import pymupdf as fitz
    from .pdf_bundle_safety import assemble_chart_bundle

    folder = CHARTS / icao
    order_map = {}
    with db() as c:
        rows = c.execute(
            "SELECT filename,chart_title,category,source_order FROM downloads WHERE airport_icao=?",
            (icao,),
        ).fetchall()
        for row in rows:
            order_map[row["filename"]] = {
                "title": row["chart_title"],
                "category": row["category"],
                "source_order": row["source_order"],
            }
    inputs = sorted(
        (p for p in folder.glob("*.pdf")
         if "_AIP_Charts_" not in p.name
         and chart_belongs_to_airport(
             icao, p.name, order_map.get(p.name, {}).get("title", ""))),
        key=lambda p: chart_page_order(p, order_map),
    )
    if not inputs:
        return None
    bundle = folder / f"{icao}_AIP_Charts_{datetime.now().astimezone().date().isoformat()}.pdf"
    titles = {name: info["title"] for name, info in order_map.items() if info["title"]}
    result = assemble_chart_bundle(
        inputs, bundle, fitz,
        chart_metadata=order_map,
        group_for_chart=bookmark_group_for_chart,
        title_for_chart=lambda path: bookmark_title_for_chart(path, icao, titles),
    )
    if result and result.get("rejected_inputs"):
        for rejected in result["rejected_inputs"]:
            log("bundle_input_rejected", f"{icao}: {rejected['filename']}: {rejected['error']}", "warning")
    return result
'''
    updated = source[:start] + replacement + source[end:]
    compile(updated, str(server), 'exec')
    server.write_text(updated, encoding='utf-8', newline='')
    print('Integrated production bundle builder')
