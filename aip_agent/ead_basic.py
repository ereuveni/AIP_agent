"""Authenticated browser workflow for EUROCONTROL EAD Basic's AIP Library."""
from __future__ import annotations

import re
from urllib.parse import parse_qs, urljoin, urlsplit


CHART_PATTERNS = [
    ("INITIAL_CLIMB", re.compile(r"(?<![A-Z0-9])INITIAL[\s_-]+CLIMB(?![A-Z0-9])", re.I)),
    ("TRAN", re.compile(r"\b(?:TRAN|TRANSITION)\b", re.I)),
    ("SID", re.compile(r"\b(?:SID|STANDARD (?:INSTRUMENT )?DEPARTURE|OMNIDIRECTIONAL DEPARTURE)\b", re.I)),
    ("STAR", re.compile(r"\b(?:STAR|STANDARD (?:INSTRUMENT )?ARRIVAL)\b", re.I)),
    ("IAC", re.compile(r"\b(?:IAC|INSTRUMENT APPROACH|APPROACH CHART|ILS|LOC|VOR|NDB|RNP)\b", re.I)),
    ("GMC", re.compile(r"\b(?:GMC|GROUND MOVEMENT|TAXI(?:WAY)? CHART)\b", re.I)),
    ("PARKING", re.compile(r"\b(?:PDC|PARKING|DOCKING|STAND CHART)\b", re.I)),
    ("ADC", re.compile(r"\b(?:ADC|AERODROME CHART|AERODROME\/HELIPORT CHART)\b", re.I)),
]


def _visible(locator):
    try:
        return locator.count() > 0 and locator.first.is_visible()
    except Exception:
        return False


def _page_after_click(page, locator):
    context = page.context
    before = set(context.pages)
    try:
        locator.first.click(timeout=5000)
    except Exception:
        return page
    try:
        page.wait_for_load_state("domcontentloaded", timeout=8000)
    except Exception:
        pass
    new_pages = [p for p in context.pages if p not in before]
    if new_pages:
        page = new_pages[-1]
        try:
            page.wait_for_load_state("domcontentloaded", timeout=8000)
        except Exception:
            pass
    return page


def _open_aip_library(page):
    # EAD may gate the application behind a terms modal after login. Give the
    # user time to read and accept it before looking for PAMS/AIP controls.
    for _ in range(120):
        try:
            if page.is_closed():
                return page
            body = page.locator("body").inner_text(timeout=1500)
            if not re.search(r"terms (?:and|&) conditions|terms of use|conditions of use", body, re.I):
                break
            page.wait_for_timeout(1000)
        except Exception:
            break
    # PAMS Light is the EAD Basic AIP application. It can open in the same tab or a new tab.
    pams = page.get_by_text(re.compile(r"PAMS\s*Light.*AIP", re.I))
    if _visible(pams):
        page = _page_after_click(page, pams)
    library = page.get_by_text(re.compile(r"AIP\s+Library", re.I))
    if _visible(library):
        # Avoid repeatedly clicking the navigation item once its search form is already shown.
        if page.locator("select:visible").count() < 3:
            page = _page_after_click(page, library)
    try:
        page.wait_for_timeout(700)
    except Exception:
        pass
    return page


def _options(select):
    try:
        return [(o.get_attribute("value") or "", (o.inner_text() or "").strip())
                for o in select.locator("option").all()]
    except Exception:
        return []


def _choose(page, predicate, *, reverse=False):
    selects = page.locator("select:visible")
    indexes = range(selects.count() - 1, -1, -1) if reverse else range(selects.count())
    for index in indexes:
        select = selects.nth(index)
        for value, label in _options(select):
            if predicate(label):
                try:
                    if value:
                        select.select_option(value=value, timeout=5000)
                        # Verify the applied value; an AJAX refresh might have
                        # replaced the form while the selection was in flight.
                        if select.input_value(timeout=5000) != value:
                            continue
                    else:
                        select.select_option(label=label, timeout=5000)
                        selected = select.locator("option:checked").first.inner_text(timeout=5000).strip()
                        if selected != label:
                            continue
                    return label
                except Exception:
                    continue
    return None


def _missing_required_filters(authority, aip_type, part):
    """Fail closed when the official publisher, Charts type, or AD scope is unknown."""
    return [name for name, value in (("authority", authority), ("AIP type=Charts", aip_type),
                                     ("part=AD", part)) if not value]


def _click_advanced(page):
    try:
        checkbox = page.locator("input[type=checkbox][id*=enableAdvancedSearch], input[type=checkbox][name*=enableAdvancedSearch]")
        if checkbox.count():
            if not checkbox.first.is_checked():
                checkbox.first.check(timeout=5000)
            try:
                page.locator('input[name="mainForm:documentHeader"]').wait_for(state="visible", timeout=8000)
            except Exception:
                pass
            return
    except Exception:
        pass
    try:
        checkbox = page.get_by_label(re.compile("Advanced Search", re.I))
        if checkbox.count():
            if not checkbox.first.is_checked():
                checkbox.first.check(timeout=5000)
            try:
                page.locator('input[name="mainForm:documentHeader"]').wait_for(state="visible", timeout=8000)
            except Exception:
                pass
            return
    except Exception:
        pass
    try:
        label = page.get_by_text(re.compile("Advanced Search", re.I)).first
        if label.count():
            label.click(timeout=3000)
    except Exception:
        pass
    try:
        page.locator('input[name="mainForm:documentHeader"]').wait_for(state="visible", timeout=8000)
    except Exception:
        pass


def _set_document_heading(page, icao):
    try:
        field = page.locator('input[name="mainForm:documentHeader"]').first
        if field.count() and field.is_visible() and not field.is_disabled():
            field.fill(icao, timeout=5000)
            field.press("Tab", timeout=3000)
            return field.input_value().strip().upper() == icao
    except Exception:
        pass
    try:
        field = page.get_by_label(re.compile("Document Heading", re.I))
        if field.count() and field.first.is_visible():
            field.first.fill(icao)
            return True
    except Exception:
        pass
    inputs = page.locator("input:visible, textarea:visible")
    for i in range(inputs.count()):
        field = inputs.nth(i)
        attrs = " ".join(str(field.get_attribute(k) or "") for k in ("name", "id", "placeholder", "aria-label", "title"))
        if re.search(r"document.?heading", attrs, re.I):
            field.fill(icao)
            return True
    try:
        for label in page.locator("label:visible").all():
            if re.search(r"Document Heading", label.inner_text() or "", re.I):
                target = label.get_attribute("for")
                if target:
                    field = page.locator("#" + target.replace(":", r"\:")).first
                    if field.is_visible():
                        field.fill(icao)
                        return True
    except Exception:
        pass
    return False


def _click_search(page):
    for loc in (page.get_by_role("button", name=re.compile(r"^\s*Search\s*$", re.I)),
                page.get_by_text(re.compile(r"^\s*Search\s*$", re.I))):
        try:
            if loc.count() and loc.first.is_visible():
                loc.first.click(timeout=5000)
                return True
        except Exception:
            pass
    for button in page.locator("input[type=submit],button").all():
        try:
            if re.fullmatch(r"\s*Search\s*", button.inner_text() or button.get_attribute("value") or "", re.I):
                button.click(timeout=5000)
                return True
        except Exception:
            pass
    return False


def inspect(page):
    text = ""
    try:
        text = page.locator("body").inner_text(timeout=3000)
    except Exception:
        pass
    links = []
    try:
        for a in page.locator("a").all()[:100]:
            links.append({"text": (a.inner_text() or "").strip()[:120], "href": a.get_attribute("href") or ""})
    except Exception:
        pass
    fields = []
    try:
        for s in page.locator("select:visible").all():
            fields.append({"type": "select", "options": [label for _, label in _options(s)][:40]})
        for i in page.locator("input:visible").all():
            fields.append({"type": i.get_attribute("type"), "name": i.get_attribute("name"), "id": i.get_attribute("id"), "placeholder": i.get_attribute("placeholder"), "value": i.input_value()})
        for i in page.locator("textarea:visible").all():
            fields.append({"type": "textarea", "name": i.get_attribute("name"), "id": i.get_attribute("id"), "placeholder": i.get_attribute("placeholder"), "value": i.input_value()})
        for i in page.locator("input[type=checkbox]").all():
            fields.append({"type": "checkbox", "name": i.get_attribute("name"), "id": i.get_attribute("id"), "checked": i.is_checked()})
    except Exception:
        pass
    return {"url": page.url, "title": page.title(), "text": text[:5000], "links": links, "fields": fields}


def login_status(page):
    """Check whether an EAD page is still showing login or is authenticated."""
    if not page:
        return "unknown"
    try:
        if page.is_closed():
            return "unknown"
        if _visible(page.locator("input[type=password]")):
            return "signed_out"
        url = page.url.lower()
        title = (page.title() or "").lower()
        text = page.locator("body").inner_text(timeout=2000).lower()
        if "eadbasic" in url or "pams" in url or "aip library" in title or "aip library" in text:
            return "signed_in"
        return "unknown"
    except Exception:
        return "unknown"


def is_ina_transition(text):
    """Identify named INA charts while retaining FNA approach charts."""
    text = (text or "").upper()
    return bool(re.search(r"(?<![A-Z0-9])INA(?![A-Z0-9])", text)
                and not re.search(r"(?<![A-Z0-9])FNA(?![A-Z0-9])", text))


def _classify(text):
    # Explicit non-target procedures take precedence over broad approach terms.
    upper = text.upper()
    is_transition = bool(re.search(r"\bTRANSITION(?:S| SEGMENTS?)?\b", upper))
    is_omnidirectional_departure = "OMNIDIRECTIONAL DEPARTURE" in upper
    if re.search(r"\b(?:ATCSMAC|ATC)\b", upper) and not is_omnidirectional_departure:
        return None
    if "VAC" in upper and not re.search(r"\b(?:ILS|LOC|VOR|NDB|RNP|INSTRUMENT APPROACH)\b", upper):
        return None
    if re.search(r"\bENROUTE\b", upper) and not is_transition:
        return None
    # Initial approach procedures can mention ILS or other approach aids.
    # Keep these charts in the transition group before matching those aids.
    if re.search(r"\bINITIAL[\s_-]+APPROACH[\s_-]+(?:PROCEDURES?|CHARTS?)\b", upper):
        return "TRAN"
    if is_ina_transition(text) and re.search(r"(?<![A-Z0-9])(?:RNP|RNAV)(?![A-Z0-9])", upper):
        return "TRAN"
    for category, pattern in CHART_PATTERNS:
        if pattern.search(text):
            return category
    return None


def _belongs_to_airport(text, icao):
    """Match the ICAO in the chart reference, not incidental text in a title."""
    # EAD result rows can mention other airports in route notes (for example,
    # an EHEH STAR whose list of connected airports includes EHAM). The official
    # chart identity is the ICAO immediately following AD 2 in its heading or
    # filename, so only that position is suitable for airport scoping.
    pattern = rf"(?:^|[^A-Z0-9])AD[\s_-]+2[\s_-]+{re.escape(icao)}(?:$|[^A-Z0-9])"
    return bool(re.search(pattern, text or "", re.I))


def _collect_results(page, icao):
    records = []
    seen = set()
    try:
        anchors = page.locator("a[href]").evaluate_all("""els => els.map(a => {
            const row = a.closest('tr');
            return {href: a.href || a.getAttribute('href') || '', label: (a.innerText || a.textContent || '').trim(),
                    row_text: row ? (row.innerText || row.textContent || '').trim() : '',
                    download: a.getAttribute('download') || ''};
        })""")
    except Exception:
        anchors = []
    for item in anchors:
        try:
            href = (item.get("href") or "").strip()
            label = " ".join((item.get("label") or "").split())
            row_text = " ".join((item.get("row_text") or "").split())
            text = " ".join(x for x in (label, row_text, href) if x)
            if not _belongs_to_airport(text, icao):
                continue
            category = _classify(text)
            if not category:
                continue
            url = urljoin(page.url, href) if href and not href.lower().startswith("javascript:") else ""
            # EAD renders a second, empty redirect anchor in each result row
            # for its row/document action. It shares the chart's row text but
            # is not a downloadable document and must not count as a chart.
            parts = urlsplit(url)
            if "/aip/redirect" in parts.path.lower():
                target = parse_qs(parts.query, keep_blank_values=True).get("link", [""])[0]
                if not target.strip():
                    continue
            if not url or url in seen:
                continue
            # Use a PDF link if available; non-PDF links are returned for diagnostic purposes only.
            seen.add(url)
            title = row_text or label or href.rsplit("/", 1)[-1]
            name_match = re.search(r"(?:^|[/_])([A-Z0-9]+_[A-Z0-9_-]+\.pdf)\b", href, re.I)
            chart_id = name_match.group(1) if name_match else (label or category)
            date_match = re.search(r"\b(\d{4}-\d{2}-\d{2}|\d{2}-[A-Z]{3}-\d{2,4})\b", text, re.I)
            records.append({"icao": icao, "category": category, "chart_id": chart_id,
                            "title": title[:300], "description": title[:300], "url": url,
                            "effective_date": date_match.group(1).upper() if date_match else None,
                            "is_pdf": bool(item.get("download")) or ".pdf" in href.lower() or ".pdf" in label.lower()})
        except Exception:
            continue
    return records


def _result_page_signature(page):
    """Identify a result page by its actual PDF chart links, not surrounding page text."""
    try:
        links = page.locator("a[href*='/aip/redirect']").evaluate_all(r"""els => els
            .filter(a => /\.pdf\s*$/i.test((a.innerText || a.textContent || '').trim()))
            .map(a => (a.innerText || a.textContent || '').trim() + '|' + (a.getAttribute('href') || ''))
            .sort().join('\n')""")
        if links:
            return links
    except Exception:
        pass
    try:
        return page.locator(r"#mainForm\:searchResults_data tr").evaluate_all(
            "rows => rows.map(r => (r.innerText || '').trim()).filter(Boolean).join('\n')")
    except Exception:
        try:
            return page.locator("body").inner_text(timeout=3000)
        except Exception:
            return ""

def _click_page_control(page, label):
    before = _result_page_signature(page)
    try:
        # PrimeFaces labels these links "Page 1", "Page 2", etc.; the
        # anchor text is not just the numeric suffix. Match the accessible
        # name so all result pages are actually visited.
        name = f"Page {label}" if str(label).isdigit() else str(label)
        control = page.get_by_role("link", name=name, exact=True)
        if not control.count():
            paginator_classes = {
                "First Page": "ui-paginator-first",
                "Previous Page": "ui-paginator-prev",
                "Next Page": "ui-paginator-next",
                "Last Page": "ui-paginator-last",
            }
            css_class = paginator_classes.get(str(label))
            if css_class:
                control = page.locator(f"#mainForm\\:searchResults_paginator_bottom a.{css_class}")
        if not control.count(): return False
        clicked = False
        for index in range(control.count()):
            candidate = control.nth(index)
            try:
                if not candidate.is_visible() or candidate.get_attribute("aria-disabled") == "true":
                    continue
                candidate.click(timeout=4000)
                clicked = True
                break
            except Exception:
                continue
        if not clicked: return False
        try:
            page.wait_for_function("""before => {
                const t = document.body.innerText;
                const s = t.indexOf('Number of search results');
                if (s < 0) return false;
                const e = t.indexOf('\\nF\\nP', s);
                const now = t.slice(s, e < 0 ? s + 5000 : e);
                return now !== before;
            }""", before, timeout=10000)
        except Exception:
            try: page.wait_for_load_state("networkidle", timeout=5000)
            except Exception: pass
        return _result_page_signature(page) != before
    except Exception:
        return False


def _collect_all_result_pages(page, icao, page_limit=30):
    # EAD's PrimeFaces numeric links can be exposed before their AJAX state is
    # ready and only show a sliding window of page numbers. Use EAD's reported
    # result count and the number of rows on the first page to calculate the
    # actual page count; then walk with Next Page and verify every page change.
    page_links = page.get_by_role("link", name=re.compile(r"^Page \d+$"))
    reported_count = None
    try:
        body_text = page.locator("body").inner_text(timeout=3000)
        count_match = re.search(r"Number of search results:\s*(\d+)", body_text, re.I)
        if count_match:
            reported_count = int(count_match.group(1))
    except Exception:
        pass
    try:
        row_count = page.locator("#mainForm\\:searchResults_data tr").evaluate_all(
            "rows => rows.filter(r => (r.innerText || '').trim()).length")
    except Exception:
        try:
            row_count = page.locator("#mainForm\\:searchResults_data tr").count()
        except Exception:
            row_count = 0
    if reported_count is not None and row_count:
        planned_pages = max(1, (reported_count + row_count - 1) // row_count)
    else:
        # Fallback for EAD variants that omit the total-count label.
        try:
            labels = page_links.all_inner_texts()
            numeric_pages = [int(re.search(r"\d+", label).group()) for label in labels if re.search(r"\d+", label)]
            planned_pages = max(numeric_pages, default=page_links.count())
        except Exception:
            planned_pages = 1
    page_count = min(planned_pages, page_limit)

    all_records, seen_urls, visited_pages, page_details = [], set(), [], []
    for number in range(1, page_count + 1):
        signature = _result_page_signature(page)
        records = _collect_results(page, icao)
        visited_pages.append(number)
        page_details.append({"page": number, "rows_signature_length": len(signature),
                             "matching_links": len(records),
                             "categories": sorted({r["category"] for r in records})})
        for record in records:
            if record["url"] not in seen_urls:
                seen_urls.add(record["url"])
                all_records.append(record)
        if number == page_count:
            break

        next_link = page.get_by_role("link", name="Next Page", exact=True)
        if not next_link.count():
            next_link = page.locator("a.ui-paginator-next")
        try:
            if not next_link.count() or not next_link.first.is_visible():
                raise RuntimeError("EAD Next Page control is unavailable")
            try:
                next_link.first.click(timeout=8000)
            except Exception:
                clicked = page.evaluate("""() => {
                    const links = [...document.querySelectorAll('a')];
                    const el = links.find(a => a.title === 'Next Page' ||
                        a.getAttribute('aria-label') === 'Next Page' ||
                        a.classList.contains('ui-paginator-next'));
                    if (!el) return false;
                    el.click(); return true;
                }""")
                if not clicked:
                    raise RuntimeError("EAD Next Page control could not be clicked")
            before_urls = {record["url"] for record in records}
            page_changed = False
            # EAD updates the table asynchronously; Playwright's click can return
            # before its AJAX response is applied. Poll the actual chart links and
            # the target-family rows rather than treating click completion as success.
            for _ in range(40):
                try: page.wait_for_timeout(500)
                except Exception: pass
                current_signature = _result_page_signature(page)
                current_records = _collect_results(page, icao)
                has_new_chart = any(record["url"] not in before_urls for record in current_records)
                if current_signature != signature or has_new_chart:
                    page_changed = True
                    break
            if not page_changed:
                # If the native locator click was accepted but EAD ignored its
                # event, dispatch the paginator anchor click and poll once more.
                clicked = page.evaluate("""() => {
                    const els = [...document.querySelectorAll('a')];
                    const el = els.find(a => a.classList.contains('ui-paginator-next') ||
                        a.title === 'Next Page' || a.getAttribute('aria-label') === 'Next Page');
                    if (!el) return false;
                    el.click(); return true;
                }""")
                if clicked:
                    for _ in range(20):
                        try: page.wait_for_timeout(500)
                        except Exception: pass
                        current_signature = _result_page_signature(page)
                        current_records = _collect_results(page, icao)
                        has_new_chart = any(record["url"] not in before_urls for record in current_records)
                        if current_signature != signature or has_new_chart:
                            page_changed = True
                            break
            if not page_changed:
                raise RuntimeError(f"EAD did not load result page {number + 1}")
        except Exception as error:
            page_details.append({"page": number + 1, "error": str(error)[:200]})
            break

    return all_records, {"planned": planned_pages, "visited": visited_pages,
                         "pages": page_details, "complete": len(visited_pages) == planned_pages}

def search_charts(page, icao, category_prefixes):
    if not page:
        return {"status": "browser_closed", "message": "Open the EAD Basic browser first."}
    if _visible(page.locator("input[type=password]")):
        return {"status": "auth_required", "message": "Sign in to EAD Basic in the dedicated browser, then scan again.", **inspect(page)}
    page = _open_aip_library(page)
    if _visible(page.locator("input[type=password]")):
        return {"status": "auth_required", "message": "Sign in to EAD Basic in the dedicated browser, then scan again.", **inspect(page)}

    selects = page.locator("select:visible")
    if selects.count() < 3:
        return {"status": "screen_not_found", "message": "The EAD AIP Library search form was not detected. The agent left the browser open for inspection.", **inspect(page)}

    prefix = icao[:2].upper()
    authority = _choose(page, lambda label: bool(re.search(rf"\({prefix}\)\s*$", label, re.I)))
    authority = authority or _choose(page, lambda label: bool(re.search(rf"\b{prefix}\b", label.upper())))
    authority_type = _choose(page, lambda label: label.strip().lower() == "civil")
    language = _choose(page, lambda label: label.strip().upper() == "ENGLISH" or bool(re.match(r"^EN(?:\b|\s*[-(])", label.strip(), re.I)))
    aip_type = _choose(page, lambda label: label.strip().lower() == "charts")
    part = _choose(page, lambda label: bool(re.match(r"^AD(?:\b|\s*[-(])", label.strip(), re.I)), reverse=True)
    missing = _missing_required_filters(authority, aip_type, part)
    if missing:
        return {"status": "filter_not_applied", "message": "EAD did not confirm required search filters: " + ", ".join(missing) + ". Search was not submitted.",
                "icao": icao, "authority": authority, "aip_type": aip_type, "part": part, **inspect(page)}
    # Authority changes may trigger an asynchronous form refresh. Let it
    # settle before writing the per-airport document heading, or the response
    # can restore the previous airport's value over our edit.
    try:
        page.wait_for_load_state("networkidle", timeout=8000)
    except Exception:
        pass
    try:
        page.wait_for_timeout(500)
    except Exception:
        pass
    _click_advanced(page)
    # EAD retains the paginator's active page across searches and airports.
    # Reset it before submitting every new airport query so page walking starts
    # from the first result page.
    try:
        page.locator("#mainForm\\:searchResults_paginator_bottom a.ui-paginator-first").click(timeout=4000)
        page.wait_for_timeout(500)
    except Exception:
        pass
    doc_heading_set = _set_document_heading(page, icao)
    if not doc_heading_set:
        return {"status": "screen_not_found", "message": "The EAD Document Heading field was not detected; search was not run to avoid returning another airport's charts.", **inspect(page)}
    try:
        page.wait_for_timeout(300)
        field_value = page.locator('input[name="mainForm:documentHeader"]').first.input_value().strip().upper()
    except Exception:
        field_value = ""
    if field_value and field_value != icao:
        return {"status": "screen_not_found", "message": f"EAD did not retain the requested Document Heading {icao}; search was not run to prevent stale-airport results.", **inspect(page)}
    if not _click_search(page):
        return {"status": "screen_not_found", "message": "The EAD search controls were found but Search could not be triggered.", **inspect(page)}
    try:
        page.wait_for_load_state("networkidle", timeout=8000)
    except Exception:
        pass
    try:
        page.wait_for_timeout(1200)
    except Exception:
        pass
    results, page_walk = _collect_all_result_pages(page, icao)
    # Do not silently return charts from a different authority or document scope.
    filtered = [x for x in results if x["category"] in category_prefixes]
    body_text = ""
    try: body_text = page.locator("body").inner_text(timeout=3000)
    except Exception: pass
    count_match = re.search(r"Number of search results:\s*(\d+)", body_text, re.I)
    reported_count = int(count_match.group(1)) if count_match else None
    status = "ok"
    message = "EAD search completed" if filtered else "EAD search completed, but no matching chart result links were detected."
    if not filtered and reported_count and reported_count > 250:
        status = "filter_not_applied"
        message = f"EAD returned {reported_count} broad results; the airport heading filter may not have applied, so the agent did not download anything."
    elif not filtered:
        # Empty coverage is distinguishable from a successful chart discovery.
        status = "no_matching_links" if reported_count else "no_results"
    if not page_walk.get("complete"):
        status = "partial_results"
        message = "EAD did not load every result page. The agent kept the partial chart list from download so it cannot be mistaken for complete coverage."
    return {"status": status, "icao": icao, "source": page.url, "method": "ead_basic_browser",
            "authority": authority, "authority_type": authority_type, "language": language,
            "aip_type": aip_type, "part": part, "document_heading_filter": doc_heading_set,
            "charts": filtered, "discovered": len(filtered),
            "downloadable": sum(1 for x in filtered if x["is_pdf"]),
            "message": message, "reported_result_count": reported_count,
            "page": inspect(page), "page_walk": page_walk, "_page_obj": page}
