from __future__ import annotations
import importlib, json, os, re, sqlite3, threading, time, hashlib
import shutil
import subprocess
import queue
from concurrent.futures import Future
from contextlib import asynccontextmanager
from pathlib import Path
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import urlsplit
import requests
from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel
import uvicorn

ROOT = Path(__file__).resolve().parent.parent
SETTINGS = json.loads((ROOT / "config" / "settings.json").read_text(encoding="utf-8"))
DB_PATH = ROOT / "data" / "agent.sqlite3"
DOWNLOADS = ROOT / SETTINGS["download_directory"]
CHARTS = ROOT / SETTINGS["chart_directory"]
PROFILE = ROOT / SETTINGS["browser_profile"]
SOURCE_FILE = ROOT / "config" / "aip_sources.json"
# Sources the user added from a link. Kept apart so that updating the app never conflicts with them.
LOCAL_SOURCE_FILE = ROOT / "config" / "aip_sources.local.json"
# Adapters that read a public site directly: module name and publisher name.
PUBLIC_ADAPTERS = {
    "enaire_public_index": ("enaire", "ENAIRE index"),
    "israel_eaip": ("israel_eaip", "Israel eAIP"),
    "aipaero_france": ("france_aipaero", "AIP:Aero France / French SIA"),
    "nats_uk_aip": ("nats_uk", "NATS UK AIP"),
    "dfs_germany": ("dfs_germany", "DFS AIP IFR"),
    "link_source": ("link_source", None),
}
ollama_process = None
ollama_loader = None
agent_server = None


def load_ollama_model():
    """Start a local Ollama service if needed, then load the configured model."""
    global ollama_process
    url = SETTINGS["ollama_url"].rstrip("/")
    if not ollama_status()["online"]:
        if not re.match(r"^http://(?:127\.0\.0\.1|localhost)(?::\d+)?$", url, re.I):
            return
        executable = shutil.which("ollama")
        if not executable:
            return
        try:
            ollama_process = subprocess.Popen(
                [executable, "serve"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            for _ in range(60):
                if ollama_status()["online"]:
                    break
                if ollama_process.poll() is not None:
                    return
                time.sleep(0.5)
        except OSError:
            return
    try:
        requests.post(url + "/api/generate", json={
            "model": SETTINGS["ollama_model"], "stream": False,
            "keep_alive": SETTINGS.get("ollama_keep_alive", -1),
            "options": {"num_ctx": int(SETTINGS.get("ollama_num_ctx", 8192))},
        }, timeout=300).raise_for_status()
    except requests.RequestException:
        pass


def unload_ollama_model():
    """Release the agent's model and stop only the service we started."""
    try:
        requests.post(SETTINGS["ollama_url"].rstrip("/") + "/api/generate", json={
            "model": SETTINGS["ollama_model"], "keep_alive": 0, "stream": False,
        }, timeout=15).raise_for_status()
    except requests.RequestException:
        pass
    if ollama_process is not None and ollama_process.poll() is None:
        ollama_process.terminate()
for p in (DOWNLOADS, CHARTS, PROFILE, ROOT / "logs", ROOT / "data"):
    (ROOT / p).mkdir(parents=True, exist_ok=True) if not p.is_absolute() else p.mkdir(parents=True, exist_ok=True)

@asynccontextmanager
async def lifespan(app: FastAPI):
    global ollama_loader
    init_db()
    ollama_loader = threading.Thread(target=load_ollama_model, name="AIP-Ollama-Load", daemon=True)
    ollama_loader.start()
    try:
        yield
    finally:
        stop_browser()
        if ollama_loader is not None:
            ollama_loader.join(timeout=330)
        unload_ollama_model()

app = FastAPI(title="European AIP Chart Agent", docs_url=None, redoc_url=None, lifespan=lifespan)
browser_lock = threading.Lock()
browser_state = {"playwright": None, "context": None, "page": None, "active_icao": None}
browser_commands = None
browser_thread = None
ead_catalogs = {}
source_overrides = {}
source_proposals = {}
local_sources_lock = threading.Lock()


def local_sources():
    if not LOCAL_SOURCE_FILE.exists():
        return []
    return json.loads(LOCAL_SOURCE_FILE.read_text(encoding="utf-8")).get("sources", [])


def save_local_sources(items):
    part = LOCAL_SOURCE_FILE.with_suffix(".part")
    part.write_text(json.dumps({"sources": items}, indent=2, ensure_ascii=False), encoding="utf-8")
    part.replace(LOCAL_SOURCE_FILE)


def load_sources():
    """All sources; the ones the user added come first, so they win for a shared prefix."""
    return local_sources() + json.loads(SOURCE_FILE.read_text(encoding="utf-8")).get("sources", [])


def public_adapter(source):
    """Return the discover function and publisher name of a public source, or None."""
    entry = PUBLIC_ADAPTERS.get(source.get("adapter"))
    if not entry:
        return None
    module = importlib.import_module(f".{entry[0]}", __package__ or "aip_agent")
    return module.discover, entry[1] or source.get("name") or "Publisher"


def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    with db() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS downloads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            filename TEXT NOT NULL, path TEXT NOT NULL, source_url TEXT,
            airport_icao TEXT, category TEXT, airac_cycle TEXT,
            sha256 TEXT, downloaded_at TEXT NOT NULL, status TEXT NOT NULL,
            chart_title TEXT, source_order INTEGER
        )""")
        columns = {row[1] for row in c.execute("PRAGMA table_info(downloads)").fetchall()}
        if "chart_title" not in columns:
            c.execute("ALTER TABLE downloads ADD COLUMN chart_title TEXT")
        if "source_order" not in columns:
            c.execute("ALTER TABLE downloads ADD COLUMN source_order INTEGER")
        c.execute("""CREATE TABLE IF NOT EXISTS activity (
            id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp TEXT NOT NULL,
            action TEXT NOT NULL, details TEXT NOT NULL, status TEXT NOT NULL
        )""")
        c.execute("""CREATE TABLE IF NOT EXISTS airports (
            icao TEXT PRIMARY KEY, country TEXT, name TEXT, notes TEXT
        )""")

def log(action, details, status="info"):
    with db() as c:
        c.execute("INSERT INTO activity(timestamp,action,details,status) VALUES(?,?,?,?)",
                  (datetime.now(timezone.utc).isoformat(), action, str(details)[:2000], status))

def pdf_effective_date(path: Path):
    """Read an explicit effective date from original PDF text; never infer a cycle."""
    try:
        import pymupdf as fitz
        with fitz.open(path) as doc:
            text = "\n".join(page.get_text() for page in doc[:3])
        patterns = [r"\b(?:WEF|EFFECTIVE(?:\s+DATE)?|IN FORCE)\s*[:\-]?\s*(\d{1,2}[- ](?:JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)[- ]\d{2,4})\b",
                    r"\bAIRAC\s*(\d{2}/\d{2})\b"]
        for pattern in patterns:
            match = re.search(pattern, text, re.I)
            if match: return re.sub(r"\s+", "-", match.group(1).upper())
    except Exception:
        pass
    return None

def filename_chart(filename: str):
    name = filename.upper()
    airport = next((code for code in ("LIMC", "LEBL") if code in name), None)
    category = next((code for code in ("INITIAL_CLIMB", "ADC", "PDC", "GMC", "SID", "STAR", "TRAN", "IAC") if re.search(rf"(?<![A-Z]){code}(?![A-Z])", name)), None)
    return airport, category

INTENTIONALLY_BLANK_RE = re.compile(
    r"\b(?:intentionally|deliberately)\s+(?:been\s+)?left\s+blank\b|"
    r"\b(?:this\s+)?page\s+is\s+(?:intentionally|deliberately)\s+blank\b",
    re.I,
)


def page_is_empty(page, fitz):
    """Identify truly blank pages and explicit blank-page notices conservatively."""
    text = ""
    try:
        text = page.get_text("text") or ""
    except Exception:
        pass
    if INTENTIONALLY_BLANK_RE.search(text):
        return True

    try:
        drawings = page.get_drawings()
        links = page.get_links()
    except Exception:
        drawings, links = [], []
    has_annotations = False
    try:
        has_annotations = page.first_annot is not None
    except Exception:
        pass

    # A text/searchable blank notice is definitive, even if the page also has
    # a logo, a link, or other small marks.
    if text.strip() or drawings or links or has_annotations:
        return False

    images = []
    try:
        images = page.get_images(full=True)
    except Exception:
        pass

    # Use OCR when PyMuPDF is built with Tesseract support. It is optional so
    # the agent still runs on installations without an OCR engine.
    if images:
        try:
            ocr_page = page.get_textpage_ocr(language="eng", dpi=180, full=True)
            if INTENTIONALLY_BLANK_RE.search(ocr_page.extractText() or ""):
                return True
        except Exception:
            pass

    pix = page.get_pixmap(matrix=fitz.Matrix(0.35, 0.35), colorspace=fitz.csGRAY, alpha=False)
    samples = pix.samples
    dark_pixels = 0
    min_x, min_y, max_x, max_y = pix.width, pix.height, -1, -1
    for index, value in enumerate(samples):
        if value < 245:
            dark_pixels += 1
            x, y = index % pix.width, index // pix.width
            min_x, min_y = min(min_x, x), min(min_y, y)
            max_x, max_y = max(max_x, x), max(max_y, y)

    if dark_pixels <= max(2, len(samples) // 100000):
        return True

    # For image-only pages without OCR, remove only a near-white scan with a
    # tiny, centered text-like mark. Large or spread-out raster content remains.
    if images and dark_pixels / max(1, pix.width * pix.height) <= 0.006:
        span_w = (max_x - min_x + 1) / max(1, pix.width)
        span_h = (max_y - min_y + 1) / max(1, pix.height)
        center_x = ((min_x + max_x) / 2) / max(1, pix.width)
        center_y = ((min_y + max_y) / 2) / max(1, pix.height)
        if span_w <= 0.55 and span_h <= 0.08 and 0.25 <= center_x <= 0.75 and 0.35 <= center_y <= 0.65:
            return True

    return False

def chart_group_order(category: str, title: str = ""):
    """Global AIP chart sequence, with departure and arrival transitions separated."""
    category = (category or "").upper()
    from .ead_basic import is_ina_transition
    if category == "IAC" and is_ina_transition(title):
        return (7, 0)
    # Previously collected initial approach charts may be stored as IAC.
    if category == "IAC" and re.search(r"\bINITIAL[\s_-]+APPROACH[\s_-]+(?:PROCEDURES?|CHARTS?)\b", title or "", re.I):
        return (7, 0)
    ranks = {"ADC": 0, "PARKING": 1, "PDC": 1, "GMC": 2,
             "INITIAL_CLIMB": 3, "SID": 4, "TRAN": 5, "STAR": 6, "IAC": 8}
    if category == "TRAN":
        upper = (title or "").upper()
        if re.search(r"\b(?:ARR(?:IVAL)?|STAR)\b", upper):
            return (7, 0)
        if re.search(r"\b(?:DEP(?:ARTURE)?|SID)\b", upper):
            return (5, 0)
        if re.search(r"\b(?:ENROUTE|EN-ROUTE|TO ENR|TO ENROUTE)\b", upper):
            return (5, 0)
        return (7, 0)  # Unspecified transitions are usually approach transitions.
    return (ranks.get(category, 8), 0)


def order_chart_records(charts):
    """Apply category order, then numbered chart-page order, then source table order."""
    def key(item):
        index, chart = item
        title = " ".join(str(chart.get(k) or "") for k in ("title", "description", "chart_id"))
        group = chart_group_order(chart.get("category", ""), title)
        airport = re.escape(str(chart.get("icao") or "[A-Z]{4}"))
        url_name = str(chart.get("url") or "").rsplit("/", 1)[-1]
        page = re.search(rf"(?:{airport}[_ -]AD[_ -]2[_ -]|AD[_ -]2[_ -]{airport}[_ -]|{airport}[_ -])(\d+)[_-](\d+)(?=[_.-]|$)", url_name, re.I)
        if not page:
            page = re.search(rf"(?:^|[_ -]){airport}[_ -](\d+)[_-](\d+)(?=[_.-]|$)", url_name, re.I)
        if page:
            return (*group, 0, int(page.group(1)), int(page.group(2)), index)
        return (*group, 1, 0, 0, index)
    ordered = [chart for _, chart in sorted(enumerate(charts), key=key)]
    for index, chart in enumerate(ordered, 1):
        chart["_collection_order"] = index
    return ordered


def chart_page_order(path: Path, order_map=None):
    """Sort by global chart family, then page numbering or source-table order."""
    metadata = (order_map or {}).get(path.name, {})
    category = metadata.get("category", "")
    title = metadata.get("title", "")
    group = chart_group_order(category, title)
    # Keep approach types contiguous so their hierarchical PDF bookmarks cannot
    # accidentally absorb charts of another type. Preserve page order per type.
    approach_type_order = {"Visual Approaches": 0, "ILS": 1, "RNP / RNAV": 2,
                           "Localizer": 3, "VOR": 4, "NDB": 5,
                           "Other Approaches": 6}
    subtype_rank = -1
    if (category or "").upper() == "IAC":
        _, subtype = bookmark_group_for_chart(category, title)
        subtype_rank = approach_type_order.get(subtype, 6)
    # Prefer the official x-y / x_y page number wherever it occurs in the
    # downloaded filename, then support simple numbered chart names (IAC_1).
    match = re.search(r"AD[_ -]2[_ -][A-Z]{4}[_ -](\d+)[_-](\d+)(?=[_.-]|$)", path.name, re.I)
    if not match:
        match = re.search(r"(?:^|\s)[A-Z]{4}_[A-Z]+_(\d+)[_-](\d+)(?=[_.-]|$)", path.name, re.I)
    if match:
        return (*group, subtype_rank, 0, int(match.group(1)), int(match.group(2)), path.name.casefold())
    single = re.search(r"_[A-Z]+_(\d+)(?:_|\.pdf$)", path.name, re.I)
    if single:
        return (*group, subtype_rank, 0, int(single.group(1)), 0, path.name.casefold())
    return (*group, subtype_rank, 1, metadata.get("source_order") if metadata.get("source_order") is not None else 10**9,
            0, path.name.casefold())


def bookmark_title_for_chart(path: Path, icao: str, titles: dict[str, str]):
    """Return a concise bookmark label without embedding the source PDF filename."""
    title = str(titles.get(path.name) or "")
    title = re.sub(r"^\s*\d{4}-\d{2}-\d{2}\s+", "", title)
    title = re.sub(r"\b[^\s]+\.pdf\b", "", title, flags=re.I)
    title = re.sub(r"^\s*AIRAC\s+", "", title, flags=re.I)
    # EAD's table status is useful in source metadata but not in bookmark names.
    title = re.sub(r"\bNON-AIRAC\b", "", title, flags=re.I)
    title = re.sub(rf"^\s*AD\s+\d+\s+{re.escape(icao)}\s+", "", title, flags=re.I)
    title = " ".join(title.split()).strip(" :-|")
    if title:
        return title

    categories = {
        "ADC": "Aerodrome Chart", "GMC": "Ground Movement Chart",
        "PARKING": "Parking and Docking Chart", "PDC": "Parking and Docking Chart",
        "SID": "SID", "INITIAL_CLIMB": "Initial Climb", "STAR": "STAR", "IAC": "Approach Chart", "TRAN": "Transition Chart"
    }
    category_match = re.match(rf"^{re.escape(icao)}_(INITIAL_CLIMB|[A-Z]+)_", path.name, re.I)
    category = categories.get(category_match.group(1).upper(), "Chart") if category_match else "Chart"
    page_match = re.search(rf"_AD_2_{re.escape(icao)}_(\d+(?:[-_]\d+)?)_EN(?:_|\.pdf$)", path.name, re.I)
    page_id = page_match.group(1).replace("_", "-") if page_match else ""
    return f"{category} {page_id}".strip()


def chart_belongs_to_airport(icao: str, filename: str = "", title: str = ""):
    """Reject a chart whose official AD 2 reference names another aerodrome."""
    reference = re.compile(r"(?:^|[^A-Z0-9])AD[\s_-]+2[\s_-]+([A-Z]{4})(?:$|[^A-Z0-9])", re.I)
    for value in (filename or "", title or ""):
        match = reference.search(value)
        if match:
            return match.group(1).upper() == icao.upper()
    return True


def bookmark_group_for_chart(category: str, title: str = ""):
    """Return the section and optional subsection for a chart bookmark."""
    category = (category or "").upper()
    upper = (title or "").upper()
    from .ead_basic import is_ina_transition
    if category in {"IAC", "TRAN"} and is_ina_transition(title):
        return "Approach Transitions", None
    if category in {"IAC", "TRAN"} and re.search(r"\bINITIAL[\s_-]+APPROACH[\s_-]+(?:PROCEDURES?|CHARTS?)\b", upper):
        return "Approach Transitions", None
    if category == "ADC":
        return "Aerodrome Charts", None
    if category in {"PARKING", "PDC"}:
        return "Parking Charts", None
    if category == "GMC":
        return "Ground Movement & Taxi Charts", None
    if category == "SID":
        return "SIDs", None
    if category == "INITIAL_CLIMB":
        return "Initial Climb Charts", None
    if category == "STAR":
        return "STARs", None
    if category == "TRAN":
        return ("Departures (Transitions)" if chart_group_order(category, title)[0] == 5
                else "Approach Transitions"), None
    if category == "IAC":
        if re.search(r"\b(?:VISUAL APPROACH|VAC)\b", upper):
            subtype = "Visual Approaches"
        elif re.search(r"\bILS\b", upper):
            subtype = "ILS"
        elif re.search(r"\b(?:RNP|RNAV)\b", upper):
            subtype = "RNP / RNAV"
        elif re.search(r"\bLOC(?:ALIZER)?\b", upper):
            subtype = "Localizer"
        elif re.search(r"\bVOR\b", upper):
            subtype = "VOR"
        elif re.search(r"\bNDB\b", upper):
            subtype = "NDB"
        else:
            subtype = "Other Approaches"
        return "Approach Charts", subtype
    return "Other Charts", None


def build_bundle(icao: str):
    """Combine an airport's chart PDFs, omitting blank pages and skipping damaged files."""
    import pymupdf as fitz
    from .dfs_germany import is_route_table
    from .pdf_bundle_safety import assemble_chart_bundle
    folder = CHARTS / icao
    order_map = {}
    with db() as c:
        for row in c.execute("SELECT filename,chart_title,category,source_order,source_url FROM downloads WHERE airport_icao=? ORDER BY id", (icao,)).fetchall():
            order_map[row["filename"]] = {"title": row["chart_title"], "category": row["category"], "source_order": row["source_order"],
                                         "source_url": row["source_url"]}
    inputs = sorted((p for p in folder.glob("*.pdf") if "_AIP_Charts_" not in p.name
                     and chart_belongs_to_airport(icao, p.name, order_map.get(p.name, {}).get("title", ""))),
                    key=lambda p: chart_page_order(p, order_map))
    if not inputs:
        return None
    bundle = folder / f"{icao}_AIP_Charts_{datetime.now().astimezone().date().isoformat()}.pdf"
    titles = {name: info["title"] for name, info in order_map.items() if info["title"]}

    def is_chart(path, text):
        # Route description tables stay in the PDF, but only charts are bookmarked.
        return not is_route_table(order_map.get(path.name, {}).get("source_url"), titles.get(path.name, ""), text)

    return assemble_chart_bundle(
        inputs, bundle, fitz,
        chart_metadata=order_map,
        group_for_chart=bookmark_group_for_chart,
        title_for_chart=lambda path: bookmark_title_for_chart(path, icao, titles),
        page_is_blank=lambda page: page_is_empty(page, fitz),
        should_bookmark=is_chart,
        on_rejected=lambda item: log("bundle_input_rejected", f"{icao}: {item['filename']}: {item['error']}", "warning"),
    )

def write_manifest(icao: str, publisher_effective_date=None, bundle_info=None):
    folder = CHARTS / icao
    folder.mkdir(parents=True, exist_ok=True)
    latest = {}
    with db() as c:
        rows = c.execute("""SELECT filename,path,source_url,category,airac_cycle,sha256,downloaded_at,status,chart_title
                            FROM downloads WHERE airport_icao=? ORDER BY id DESC""", (icao,)).fetchall()
    for row in rows:
        if not chart_belongs_to_airport(icao, row["filename"], row["chart_title"]):
            continue
        if row["filename"] not in latest:
            latest[row["filename"]] = {"filename": row["filename"], "path": row["path"], "source_url": row["source_url"],
                                       "category": row["category"], "title": row["chart_title"], "effective_date": row["airac_cycle"],
                                       "sha256": row["sha256"], "downloaded_at": row["downloaded_at"], "status": row["status"]}
    source = source_for(icao) or {}
    manifest = {"icao": icao, "source": source.get("source_url"), "publisher_effective_date": publisher_effective_date,
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "blank_pages_removed_from_bundle": (bundle_info or {}).get("removed_blank_pages", 0),
                "bundle_pages": (bundle_info or {}).get("pages"), "charts": list(latest.values())}
    temp = folder / "manifest.json.part"
    temp.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    temp.replace(folder / "manifest.json")
    return folder / "manifest.json"

def ollama_status():
    try:
        r = requests.get(SETTINGS["ollama_url"] + "/api/tags", timeout=2)
        r.raise_for_status()
        models = [m.get("name") for m in r.json().get("models", [])]
        return {"online": True, "models": models, "selected_model": SETTINGS["ollama_model"]}
    except Exception as e:
        return {"online": False, "error": str(e), "models": [], "selected_model": SETTINGS["ollama_model"]}

def _browser_worker(commands):
    while True:
        item = commands.get()
        if item is None:
            return
        function, args, kwargs, future = item
        if not future.set_running_or_notify_cancel():
            continue
        try:
            future.set_result(function(*args, **kwargs))
        except BaseException as error:
            future.set_exception(error)


def _submit_browser_locked(function, *args, **kwargs):
    global browser_commands, browser_thread
    if browser_thread is None or not browser_thread.is_alive():
        browser_commands = queue.Queue()
        browser_thread = threading.Thread(target=_browser_worker, args=(browser_commands,),
                                          name="AIP-Playwright", daemon=True)
        browser_thread.start()
    future = Future()
    browser_commands.put((function, args, kwargs, future))
    return future.result()


def _call_browser(function, *args, **kwargs):
    with browser_lock:
        return _submit_browser_locked(function, *args, **kwargs)


def _close_browser_on_owner_thread():
    ctx = browser_state.get("context")
    pw = browser_state.get("playwright")
    try:
        if ctx:
            ctx.close()
    except Exception:
        pass
    try:
        if pw:
            pw.stop()
    except Exception:
        pass
    finally:
        browser_state.update({"playwright": None, "context": None, "page": None, "active_icao": None})


def stop_browser():
    global browser_commands, browser_thread
    with browser_lock:
        # A catalog belongs to the browser session that produced it.
        # Explicit closes and browser recovery both invalidate all EAD scans.
        ead_catalogs.clear()
        thread = browser_thread
        commands = browser_commands
        if thread is not None and thread.is_alive() and commands is not None:
            future = Future()
            commands.put((_close_browser_on_owner_thread, (), {}, future))
            try:
                future.result(timeout=15)
            except Exception:
                pass
            commands.put(None)
            if thread is not threading.current_thread():
                thread.join(timeout=5)
        else:
            browser_state.update({"playwright": None, "context": None, "page": None, "active_icao": None})
        browser_commands = None
        browser_thread = None

def _browser_open_on_owner_thread(url: str, icao: Optional[str] = None):
    from playwright.sync_api import sync_playwright
    if browser_state["context"] is None:
        pw = sync_playwright().start()
        try:
            context = pw.chromium.launch_persistent_context(
                user_data_dir=str(PROFILE),
                channel="chrome",
                headless=bool(SETTINGS.get("browser_headless", False)),
                accept_downloads=True,
                downloads_path=str(DOWNLOADS),
                args=["--disable-background-networking", "--disable-component-update"]
            )
        except Exception:
            pw.stop()
            raise
        page = context.pages[0] if context.pages else context.new_page()
        browser_state.update({"playwright": pw, "context": context, "page": page})
        page.on("download", lambda d: save_download(d))
        # Publishers often open charts in a new tab.
        context.on("page", lambda tab: tab.on("download", lambda d: save_download(d)))
    page = browser_state["page"]
    browser_state["active_icao"] = icao.upper() if icao and re.fullmatch(r"[A-Za-z]{4}", icao) else None
    page.goto(url, wait_until="domcontentloaded", timeout=60000)
    return {"url": page.url, "title": page.title()}


def browser_open(url: str, icao: Optional[str] = None):
    if not re.match(r"^https?://", url.strip(), re.I):
        raise ValueError("Only http:// and https:// URLs are allowed.")
    # Navigating independently of a scan can invalidate its selected links.
    ead_catalogs.clear()
    return _call_browser(_browser_open_on_owner_thread, url, icao)


def _search_ead_on_owner_thread(icao, categories):
    from .ead_basic import search_charts
    previous_source = browser_state.get("active_source")
    browser_state["active_source"] = "ead"
    browser_state["active_icao"] = icao
    context = browser_state.get("context")
    page = browser_state.get("page")
    if context is None or page is None or page.is_closed():
        _browser_open_on_owner_thread("https://<scrubbed-url-domain>/fwf-eadbasic/public/cms/cmscontent.faces?configKey=default.home.page", icao)
        page = browser_state.get("page")
    if previous_source in {"croatia", "link"} and page is not None:
        sources = load_sources()
        ead = next(s for s in sources if s.get("adapter") == "ead_basic_browser")
        page.goto(ead["index_url"], wait_until="domcontentloaded", timeout=60000)
    return search_charts(page, icao, categories)


def _search_croatia_on_owner_thread(icao, source):
    from .croatia_eaip import discover, PORTAL
    context = browser_state.get("context")
    page = browser_state.get("page")
    if context is None or page is None or page.is_closed():
        if context is not None and page is not None and page.is_closed():
            pages = [p for p in context.pages if not p.is_closed()]
            if pages:
                browser_state["page"] = page = pages[-1]
            else:
                _close_browser_on_owner_thread()
                page = None
        if page is None or browser_state.get("context") is None:
            _browser_open_on_owner_thread(PORTAL, icao)
            page = browser_state["page"]
    browser_state.update(active_icao=icao, active_source="croatia")
    return discover(page, icao, source)


def _croatia_login_status_on_owner_thread():
    from .croatia_eaip import login_status
    context = browser_state.get("context")
    if context:
        for page in reversed(context.pages):
            if login_status(page) == "signed_in":
                browser_state["page"] = page
                return "signed_in"
    return login_status(browser_state.get("page"))


def _ead_login_status_on_owner_thread():
    from .ead_basic import login_status
    context = browser_state.get("context")
    if not context:
        return "unknown"
    from .ead_basic import _visible
    pages = [p for p in context.pages if not p.is_closed()]
    for page in reversed(pages):
        try:
            if _visible(page.locator("input[type=password]")):
                continue
            state = login_status(page)
            if state == "signed_in":
                browser_state["page"] = page
                return state
        except Exception:
            continue
    return login_status(browser_state.get("page"))


def _fetch_in_page_on_owner_thread(url, timeout):
    from .browser_session import fetch_in_page
    return fetch_in_page(browser_state.get("context"), url, timeout)


def link_browser_session():
    from .browser_session import BrowserSession
    return BrowserSession(lambda url, timeout: _call_browser(_fetch_in_page_on_owner_thread, url, timeout))


def link_reader(hosts):
    from .browser_session import PAUSE
    from .link_source import Reader
    return Reader(hosts, link_browser_session(), pause=PAUSE)


def read_through_browser(url, work):
    """Do the work in the dedicated browser. Open the site once if needed; the user passes any check."""
    from .link_source import BotCheckError
    try:
        return work()
    except BotCheckError:
        browser_state["active_source"] = "link"
        browser_open(url)
        # An earlier check may still be valid in the saved browser profile.
        time.sleep(2)
        return work()


def check_required(url, again=False):
    message = ("The site is still asking for its check. If it comes back every time you pass it, the site does not accept "
               "the agent's browser. In that case, save the chart PDFs with your normal browser and use Import saved charts."
               if again else "Pass the site's check in the dedicated browser window, then click Continue.")
    return {"status": "check_required", "url": url, "message": message, "repeated": again}


def _browser_request_bytes_on_owner_thread(url, timeout):
    response = browser_state["context"].request.get(url, timeout=timeout)
    return response.ok, response.status, response.body()

def import_chart(filename: str, content: bytes, icao: str = ""):
    """File a chart PDF that the user saved with their own browser. The bundle is built separately."""
    from .link_source import NAMES, _is_aerodrome_document, codes_in, identify_file
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "-", filename.replace("\\", "/").rsplit("/", 1)[-1])
    # Browsers save a second copy of AD2GMMN39-3.pdf as "AD2GMMN39-3 (1).pdf".
    stem = re.sub(r"\s*\(\d+\)$", "", Path(name).stem).strip(" .")
    if not stem or Path(name).suffix.lower() != ".pdf" or not content.startswith(b"%PDF-"):
        raise ValueError("This is not a PDF.")
    airport = next(iter(codes_in(stem)), None) or icao.strip().upper()
    if not re.fullmatch(r"[A-Z]{4}", airport):
        raise ValueError("The file name does not say which airport this is. Enter the ICAO code next to Import and try again.")
    if _is_aerodrome_document(f"https://file/{stem}", airport):
        raise ValueError("This is the airport's text, not a chart, so it was left out.")
    folder = CHARTS / airport
    folder.mkdir(parents=True, exist_ok=True)
    target, part = folder / f"{stem}.pdf", folder / f"{stem}.part"
    existed = target.exists()
    try:
        part.write_bytes(content)
        _, category, title = identify_file(part)
        # AD2GMMN39-10 follows AD2GMMN39-9 in the combined PDF.
        page = re.search(r"(\d+)(?:[-_.](\d+))?[A-Z]?$", stem, re.I)
        order = int(page[1][-4:]) * 1000 + int((page[2] or "0")[-3:]) if page else None
        part.replace(target)
        record_official_pdf(target, airport, {"category": category, "chart_id": stem, "source_order": order,
                                              "title": f"{stem} {title or '(type not recognized)'}"}, None)
    finally:
        part.unlink(missing_ok=True)
    return {"icao": airport, "file": target.name, "category": category, "type": NAMES.get(category), "updated": existed}


def save_download(download):
    try:
        suggested = Path(download.suggested_filename).name
        target = DOWNLOADS / suggested
        if target.exists():
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            target = DOWNLOADS / f"{target.stem}_{stamp}{target.suffix}"
        download.save_as(str(target))
        import hashlib
        h = hashlib.sha256(target.read_bytes()).hexdigest()
        is_pdf = target.suffix.lower() == ".pdf"
        airport, category = filename_chart(target.name)
        title = None
        valid = True
        if is_pdf:
            try:
                import pymupdf as fitz
                doc = fitz.open(target)
                valid = doc.page_count > 0
                doc.close()
            except Exception:
                valid = False
        if is_pdf and valid and not (airport and category):
            from .link_source import identify_file
            named, printed, title = identify_file(target)
            airport, category = airport or named, category or printed
        airport = airport or browser_state.get("active_icao")
        with db() as c:
            page = browser_state.get("page")
            c.execute("""INSERT INTO downloads(filename,path,source_url,airport_icao,category,airac_cycle,sha256,downloaded_at,status,chart_title)
                         VALUES(?,?,?,?,?,?,?,?,?,?)""",
                      (target.name, str(target.relative_to(ROOT)), page.url if page else None, airport, category,
                       pdf_effective_date(target) if is_pdf and valid else None, h, datetime.now(timezone.utc).isoformat(),
                       "verified_pdf" if is_pdf and valid else ("invalid_pdf" if is_pdf else "downloaded"), title))
        if is_pdf and valid and airport:
            curated = CHARTS / airport
            curated.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target, curated / target.name)
            bundle_info = build_bundle(airport)
            write_manifest(airport, bundle_info=bundle_info)
        log("download", f"{target.name}; valid_pdf={valid}", "success" if valid else "warning")
    except Exception as e:
        log("download_error", str(e), "error")

class ChatRequest(BaseModel):
    message: str

class OpenRequest(BaseModel):
    url: str
    icao: Optional[str] = None

class AirportRequest(BaseModel):
    icao: str

class SourceLinkRequest(BaseModel):
    url: str

class StudySourceRequest(SourceLinkRequest):
    use_browser: bool = False

class AddSourceRequest(BaseModel):
    url: str
    terms_confirmed: bool = False

def source_for(icao: str):
    sources = load_sources()
    exact = next((s for s in sources if icao in s.get("airports", [])), None)
    if exact:
        return exact
    if icao in source_overrides:
        return source_overrides[icao]
    prefix_source = next((s for s in sources if s.get("adapter") != "ead_basic_browser" and
                          icao[:2] in s.get("airport_prefixes", [])), None)
    if prefix_source:
        return prefix_source
    return next((s for s in sources if s.get("adapter") == "ead_basic_browser" and
                 icao[:2] in s.get("airport_prefixes", [])), None)

def airport_sources():
    return {icao: src for src in load_sources() for icao in src.get("airports", [])}

def record_official_pdf(path: Path, icao: str, chart: dict, url: str):
    import pymupdf as fitz
    doc = fitz.open(path)
    if not doc.page_count:
        raise ValueError("PDF contains no pages")
    doc.close()
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    effective = pdf_effective_date(path) or chart.get("effective_date")
    source_order = chart.get("_collection_order", chart.get("source_order"))
    title = chart.get("title") or (f"{icao} {chart['category']} {chart['chart_id']}" + (f" - {chart['description']}" if chart.get("description") else ""))
    with db() as c:
        row = c.execute("SELECT id FROM downloads WHERE filename=? AND airport_icao=? AND sha256=? ORDER BY id DESC LIMIT 1",
                        (path.name, icao, digest)).fetchone()
        if row:
            c.execute("""UPDATE downloads SET path=?,source_url=?,category=?,airac_cycle=?,chart_title=?,source_order=?,status='verified_pdf' WHERE id=?""",
                      (str(path.relative_to(ROOT)), url, chart["category"], effective, title, source_order, row["id"]))
        else:
            c.execute("""INSERT INTO downloads(filename,path,source_url,airport_icao,category,airac_cycle,sha256,downloaded_at,status,chart_title,source_order)
                         VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                      (path.name, str(path.relative_to(ROOT)), url, icao, chart["category"], effective, digest,
                       datetime.now(timezone.utc).isoformat(), "verified_pdf", title, source_order))
    return digest

@app.get("/", response_class=HTMLResponse)
def home():
    return (ROOT / "aip_agent" / "index.html").read_text(encoding="utf-8")

@app.get("/api/status")
def status():
    ead_login = "unknown"
    croatia_login = "unknown"
    if browser_state.get("context") is not None:
        try:
            if browser_state.get("active_source") == "croatia":
                croatia_login = _call_browser(_croatia_login_status_on_owner_thread)
            else:
                ead_login = _call_browser(_ead_login_status_on_owner_thread)
        except Exception:
            pass
    return {"ollama": ollama_status(), "browser_open": browser_state["context"] is not None,
            "ead_login": ead_login, "croatia_login": croatia_login,
            "model_loading": SETTINGS["ollama_keep_alive"], "chart_root": str(CHARTS)}

@app.post("/api/chat")
def chat(req: ChatRequest):
    msg = req.message.strip()
    if not msg: raise HTTPException(400, "Message is empty.")
    link = re.search(r"https?://[^\s<>\"']+", msg, re.I)
    if link:
        # A link is a request to learn a source. Fixed rules do this, not the language model.
        study = study_link(link[0].rstrip(".,;:!?)"))
        return {"answer": study["message"], "model": None, "source_study": study}
    system = """You are the planning assistant for a European AIP chart retrieval application.
You do NOT generate, edit, reconstruct, interpret for operational use, or certify aeronautical charts.
Your scope is retrieving and organizing ORIGINAL documents from verified OFFICIAL AIP publishers.
Included categories: AD/ADC, GMC, parking/docking, SID, STAR, IAC, and IFR transition procedures.
Excluded: VAC, en-route charts, and ATC charts.
EUROCONTROL EAD Basic is configured as a reusable browser search adapter for supported European ICAO prefixes.
After sign-in, the Airport chart collection controls open PAMS Light, set AIP Type=Charts and Part=AD, search by
airport ICAO, filter requested chart families, and download matching PDFs. LEBL uses ENAIRE's public AIP index.
A user can add another official AIP site by pasting its link in this chat; the application then studies the site itself.
When EAD returns no chart links for a French LF airport, the agent falls back to AIP:Aero's index and downloads
only chart PDFs linked from the official French SIA publisher; report the AIRAC date and source.
Never claim a chart was downloaded,
checked, current, or updated unless the activity/download records confirm it. Do not invent AIRAC dates or coverage.
If asked for a chart type, include only the configured categories and report missing categories as missing.
Keep answers concise but precise. Ask for an ICAO code if needed."""
    try:
        payload = {
            "model": SETTINGS["ollama_model"],
            "messages": [{"role":"system","content":system},{"role":"user","content":msg}],
            "stream": False,
            "keep_alive": SETTINGS.get("ollama_keep_alive", "0"),
            "options": {"num_ctx": int(SETTINGS.get("ollama_num_ctx", 8192)), "temperature": 0.2}
        }
        r = requests.post(SETTINGS["ollama_url"] + "/api/chat", json=payload, timeout=300)
        r.raise_for_status()
        answer = r.json().get("message", {}).get("content", "No response from local model.")
        log("chat", msg, "success")
        return {"answer": answer, "model": SETTINGS["ollama_model"]}
    except requests.exceptions.ConnectionError:
        raise HTTPException(503, "Ollama is not running. Start Ollama, then try again.")
    except requests.exceptions.Timeout:
        raise HTTPException(504, "The local model did not respond before the timeout.")
    except Exception as e:
        log("chat_error", str(e), "error")
        raise HTTPException(500, f"Local model error: {e}")

@app.post("/api/charts/import")
async def import_saved_chart(request: Request, filename: str, icao: str = ""):
    # Asking for this type keeps other websites from posting files to the local app.
    if request.headers.get("content-type", "").split(";")[0] != "application/pdf":
        raise HTTPException(415, "Send a PDF.")
    content = await request.body()
    try:
        result = await run_in_threadpool(import_chart, filename, content, icao)
    except Exception as e:
        raise HTTPException(400, str(e))
    log("chart_import", f"{result['icao']}: {result['file']}", "success")
    return result


@app.post("/api/charts/bundle")
def bundle_charts(req: AirportRequest):
    icao = req.icao.strip().upper()
    if not re.fullmatch(r"[A-Z]{4}", icao) or not (CHARTS / icao).is_dir():
        raise HTTPException(404, "No charts are saved for this airport.")
    bundle_info = build_bundle(icao)
    write_manifest(icao, bundle_info=bundle_info)
    return {"icao": icao, "bundle": str(bundle_info["path"]) if bundle_info else None}


@app.post("/api/browser/open")
def open_site(req: OpenRequest):
    try:
        result = browser_open(req.url, req.icao)
        log("browser_open", result["url"], "success")
        return result
    except Exception as e:
        log("browser_error", str(e), "error")
        raise HTTPException(400, str(e))

@app.post("/api/browser/close")
def close_site():
    stop_browser()
    log("browser_close", "Dedicated browser profile closed", "success")
    return {"closed": True}


@app.post("/api/shutdown")
def shutdown_agent():
    """Stop the local server so the waiting start.bat process can exit."""
    def stop_process():
        time.sleep(0.5)
        if agent_server is not None:
            agent_server.should_exit = True
        else:
            stop_browser()
            if ollama_loader is not None:
                ollama_loader.join(timeout=330)
            unload_ollama_model()
            os._exit(0)
    threading.Thread(target=stop_process, name="AIP-Shutdown", daemon=True).start()
    return {"status": "shutting_down"}

@app.get("/api/downloads")
def downloads():
    with db() as c:
        rows = c.execute("SELECT * FROM downloads ORDER BY id DESC LIMIT 100").fetchall()
    return [dict(x) for x in rows]

@app.get("/api/activity")
def activity():
    with db() as c:
        rows = c.execute("SELECT * FROM activity ORDER BY id DESC LIMIT 100").fetchall()
    return [dict(x) for x in rows]

@app.get("/api/sources")
def sources():
    added = {s.get("source_url") for s in local_sources()}
    items = [{**s, "added_from_link": s.get("source_url") in added} for s in load_sources()]
    return {"configured_sources": len(items), "sources": items}


def study_link(url: str, use_browser: bool = False):
    """Study a publisher link and keep the proposal until the user confirms it."""
    from .link_source import BotCheckError, inspect, public_url
    try:
        if use_browser:
            if not public_url(url):
                raise ValueError("Enter the publisher's public web address.")

            def study():
                found = inspect(url, link_reader([urlsplit(url).hostname]))
                if found["status"] == "bot_check":
                    raise BotCheckError()
                return found
            try:
                result = read_through_browser(url, study)
            except BotCheckError:
                return check_required(url, again=True)
            if result.get("source"):
                result["source"]["access"] = "browser"
        else:
            result = inspect(url)
            if result["status"] == "bot_check":
                log("source_study", f"{result['url']}: bot check; waiting for the user", "info")
                try:
                    browser_state["active_source"] = "link"
                    browser_open(result["url"])
                except Exception as e:
                    raise HTTPException(502, f"The site asks for a bot check, and the dedicated browser could not be opened: {e}")
                return check_required(result["url"])
    except HTTPException:
        raise
    except requests.exceptions.SSLError:
        raise HTTPException(502, "The site's security certificate could not be verified, so it was not read.")
    except requests.RequestException as e:
        log("source_study_error", f"{url}: {e}", "error")
        raise HTTPException(502, f"The site could not be read: {e}")
    except ValueError as e:
        raise HTTPException(400, str(e))
    if result["status"] == "ready":
        source_proposals[result["url"]] = result["source"]
        prefixes = set(result["source"]["airport_prefixes"])
        result["replaces"] = sorted({s["name"] for s in load_sources()
                                     if prefixes & set(s.get("airport_prefixes", []))})
    log("source_study", f"{result['url']}: {result['status']} - {result['message']}",
        "success" if result["status"] == "ready" else "warning")
    return result


@app.post("/api/sources/study")
def study_source(req: StudySourceRequest):
    return study_link(req.url, req.use_browser)


@app.post("/api/sources/add")
def add_source(req: AddSourceRequest):
    source = source_proposals.get(req.url)
    if not source:
        raise HTTPException(409, "Study this link first, then add it.")
    if not req.terms_confirmed:
        raise HTTPException(400, "Confirm that the publisher's terms allow you to download its charts automatically.")
    added = {**source, "added_at": datetime.now(timezone.utc).isoformat(), "terms_confirmed_by_user": True}
    with local_sources_lock:
        save_local_sources([added] + [s for s in local_sources() if s.get("source_url") != req.url])
    source_proposals.pop(req.url, None)
    log("source_added", f"{added['name']}: {', '.join(added['airport_prefixes'])}", "success")
    return {"added": added}


@app.post("/api/sources/remove")
def remove_source(req: SourceLinkRequest):
    with local_sources_lock:
        items = local_sources()
        kept = [s for s in items if s.get("source_url") != req.url]
        if len(kept) == len(items):
            raise HTTPException(404, "Only sources added from a link can be removed here.")
        save_local_sources(kept)
    log("source_removed", req.url, "success")
    return {"removed": req.url}

@app.get("/api/airports")
def airports():
    result = []
    for icao, source in airport_sources().items():
        result.append({"icao": icao, "country": source.get("country"), "source_name": source.get("name"),
                       "source_url": source.get("index_url"), "method": source.get("method"),
                       "categories": SETTINGS["included_chart_categories"]})
    sources = load_sources()
    prefixes = next((s.get("airport_prefixes", []) for s in sources if s.get("adapter") == "ead_basic_browser"), [])
    return {"airports": result, "ead_supported_prefixes": prefixes}

@app.post("/api/airport/scan")
def scan_airport(req: AirportRequest):
    icao = req.icao.strip().upper()
    if not re.fullmatch(r"[A-Z]{4}", icao): raise HTTPException(400, "Enter a four-letter ICAO code.")
    # A failed, partial, or exceptional rescan must never leave prior links downloadable.
    ead_catalogs.pop(icao, None)
    source = source_for(icao)
    if not source: raise HTTPException(404, f"No configured official AIP source for {icao}.")
    if source.get("adapter") == "croatia_eaip_browser":
        try:
            try:
                result = _call_browser(_search_croatia_on_owner_thread, icao, source)
            except Exception as first_error:
                if not any(token in str(first_error).lower() for token in
                           ("target page", "context or browser has been closed", "browser has been closed")):
                    raise
                stop_browser()
                result = _call_browser(_search_croatia_on_owner_thread, icao, source)
            if result.get("status") == "ok":
                result["charts"] = order_chart_records(result["charts"])
                result["_browser_context_id"] = id(browser_state.get("context"))
                ead_catalogs[icao] = result
            return {**{k: v for k, v in result.items() if not k.startswith("_")},
                    "categories": SETTINGS["included_chart_categories"], "method": "croatia_eaip_browser"}
        except Exception as e:
            log("airport_scan_error", f"{icao}: {e}", "error")
            raise HTTPException(502, f"Croatia Control eAIP scan failed: {e}")
    adapter = public_adapter(source)
    if adapter:
        discover, publisher = adapter
        try:
            if source.get("access") == "browser":
                from .link_source import BotCheckError
                try:
                    result = read_through_browser(source["index_url"], lambda: discover(icao, source, link_reader(source["hosts"])))
                except BotCheckError:
                    return {**check_required(source["index_url"], again=True), "icao": icao}
            else:
                result = discover(icao, source)
            result["charts"] = order_chart_records(result.get("charts", []))
            log("airport_scan", f"{icao} via {publisher}: discovered {result['discovered']} charts; direct links {result['downloadable']}", "success")
            return result
        except Exception as e:
            log("airport_scan_error", f"{icao}: {e}", "error")
            raise HTTPException(502, f"{publisher} could not be read: {e}")
    if source.get("adapter") == "ead_basic_browser":
        try:
            browser_state["active_icao"] = icao
            if browser_state.get("context") is None:
                browser_open(source.get("index_url"), icao)
            from .ead_basic import search_charts
            try:
                result = _call_browser(_search_ead_on_owner_thread, icao, set(SETTINGS["included_chart_categories"]))
            except Exception as first_error:
                if not any(token in str(first_error).lower() for token in ("target page", "context or browser has been closed", "browser has been closed")):
                    raise
                stop_browser()
                browser_open(source.get("index_url"), icao)
                result = _call_browser(_search_ead_on_owner_thread, icao, set(SETTINGS["included_chart_categories"]))
            active_page = result.pop("_page_obj", None)
            if active_page is not None:
                browser_state["page"] = active_page
            if not result.get("charts") and result.get("status") not in {"partial_results", "filter_not_applied"} and icao.startswith("LF"):
                france = next((s for s in load_sources() if s.get("adapter") == "aipaero_france"), None)
                if france:
                    try:
                        from .france_aipaero import discover
                        fallback = discover(icao, france)
                        if fallback.get("charts"):
                            source_overrides[icao] = france
                            ead_catalogs.pop(icao, None)
                            fallback["charts"] = order_chart_records(fallback.get("charts", []))
                            fallback["fallback_from"] = "EUROCONTROL EAD Basic returned no chart links"
                            fallback["categories"] = SETTINGS["included_chart_categories"]
                            log("airport_scan", f"{icao}: EAD returned no chart links; using AIP:Aero chart index with official French SIA PDFs", "success")
                            return fallback
                    except Exception as fallback_error:
                        log("airport_scan_fallback_error", f"{icao}: AIP:Aero fallback failed: {fallback_error}", "warning")
            if result.get("status") == "ok":
                source_overrides.pop(icao, None)
                result["charts"] = order_chart_records(result.get("charts", []))
                # Bind only complete search results to the producing Playwright context.
                result["_browser_context_id"] = id(browser_state.get("context"))
                ead_catalogs[icao] = result
                log("ead_search", f"{icao}: found {result['discovered']} requested chart links", "success")
            else:
                walk = result.get("page_walk") or {}
                page_summary = f" pages={len(walk.get('visited', []))}/{walk.get('planned', '?')}"
                page_errors = [p.get("error") for p in walk.get("pages", []) if p.get("error")]
                error_summary = f" page_errors={page_errors}" if page_errors else ""
                log("ead_search", f"{icao}: {result.get('status')} — {result.get('message')};{page_summary}{error_summary}", "info")
            return {**result, "categories": SETTINGS["included_chart_categories"],
                    "source": source.get("index_url"), "method": "ead_basic_browser"}
        except Exception as e:
            log("ead_search_error", f"{icao}: {e}", "error")
            raise HTTPException(502, f"EAD Basic search failed: {e}")
    raise HTTPException(400, "Configured source has no supported chart search adapter.")

@app.post("/api/airport/download")
def download_airport(req: AirportRequest):
    icao = req.icao.strip().upper()
    source = source_for(icao)
    if not source:
        raise HTTPException(404, f"No configured official AIP source for {icao}.")
    if source.get("adapter") in {"ead_basic_browser", "croatia_eaip_browser"}:
        publisher = "Croatia Control" if source.get("adapter") == "croatia_eaip_browser" else "EAD Basic"
        catalog = ead_catalogs.get(icao)
        if not catalog or catalog.get("status") != "ok":
            raise HTTPException(409, f"Scan this airport successfully in {publisher} before downloading charts.")
        context = browser_state.get("context")
        if context is None:
            raise HTTPException(409, f"The {publisher} browser session is closed. Scan the airport again to reopen it.")
        if (catalog.get("_browser_context_id") != id(context)
                or browser_state.get("active_icao") != icao):
            ead_catalogs.pop(icao, None)
            raise HTTPException(409, f"{publisher} results belong to a different browser state. Scan this airport again.")
        direct = order_chart_records([chart for chart in catalog.get("charts", []) if chart.get("is_pdf") and chart.get("url")])
        if not direct:
            raise HTTPException(409, f"{publisher} found no direct PDF links for the requested charts.")
        destination = CHARTS / icao
        destination.mkdir(parents=True, exist_ok=True)
        saved, updated, skipped, errors = [], [], [], []
        for chart in direct:
            raw_id = Path(chart.get("chart_id") or chart["title"]).stem
            safe_id = re.sub(r"[^A-Z0-9._-]+", "-", raw_id.upper()).strip("-._")[:70] or chart["category"]
            name = f"{icao}_{chart['category']}_{safe_id}.pdf"
            target = destination / name
            existed = target.exists()
            try:
                ok, status_code, content = _call_browser(_browser_request_bytes_on_owner_thread, chart["url"], 60000)
                if not ok:
                    raise ValueError(f"publisher returned HTTP {status_code}")
                if not content.startswith(b"%PDF-"):
                    raise ValueError(f"publisher response was not a PDF; keep the {publisher} session open")
                digest = hashlib.sha256(content).hexdigest()
                if target.exists() and hashlib.sha256(target.read_bytes()).hexdigest() == digest:
                    record_official_pdf(target, icao, chart, chart["url"])
                    skipped.append(name)
                    continue
                part = target.with_suffix(".part")
                part.write_bytes(content)
                import pymupdf as fitz
                with fitz.open(part) as doc:
                    if not doc.page_count: raise ValueError("PDF contains no pages")
                part.replace(target)
                record_official_pdf(target, icao, chart, chart["url"])
                (updated if existed else saved).append(name)
            except Exception as e:
                target.with_suffix(".part").unlink(missing_ok=True)
                errors.append({"chart": name, "error": str(e)})
        bundle_info = build_bundle(icao)
        manifest = write_manifest(icao, bundle_info=bundle_info)
        log("ead_download", f"{icao}: saved={len(saved)} updated={len(updated)} unchanged={len(skipped)} errors={len(errors)}", "success" if saved or updated else "warning")
        return {"icao": icao, "saved": saved, "updated": updated, "skipped": skipped, "errors": errors,
                "coverage_found": catalog["discovered"], "downloadable_found": len(direct),
                "blank_pages_removed": bundle_info["removed_blank_pages"] if bundle_info else 0,
                "folder": str(destination), "bundle": str(bundle_info["path"]) if bundle_info else None,
                "manifest": str(manifest)}
    adapter = public_adapter(source)
    if not adapter:
        raise HTTPException(400, "Configured source has no supported chart downloader.")
    try:
        discover, _ = adapter
        from .link_source import BotCheckError
        in_browser = source.get("access") == "browser"
        if in_browser:
            try:
                catalog = read_through_browser(source["index_url"], lambda: discover(icao, source, link_reader(source["hosts"])))
            except BotCheckError as e:
                raise HTTPException(409, f"{e} Then scan {icao} again.")
        else:
            catalog = discover(icao, source)
        direct = order_chart_records([c for c in catalog["charts"] if c.get("url", "").lower().split("?")[0].endswith(".pdf")
                                      # DFS serves its PDFs from addresses without a .pdf suffix.
                                      or (source.get("adapter") == "dfs_germany" and c.get("is_pdf"))])
        if not direct:
            raise HTTPException(409, "The official index listed charts, but did not expose direct PDF links. Open the source in the dedicated browser and download its chart links there.")
        destination = CHARTS / icao
        destination.mkdir(parents=True, exist_ok=True)
        saved, updated, skipped, errors = [], [], [], []
        session = link_browser_session() if in_browser else requests.Session()
        for chart in direct:
            if in_browser:
                time.sleep(1)
            safe_id = re.sub(r"[^A-Z0-9._-]+", "-", str(chart.get("chart_id") or "chart").upper()).strip("-._")[:90]
            name = f"{icao}_{chart['category']}_{safe_id or 'chart'}.pdf"
            target = destination / name
            was_existing = target.exists()
            try:
                response = session.get(chart["url"], timeout=60, headers={"User-Agent": "AIP-Chart-Agent/1.0"})
                response.raise_for_status()
                if not response.content.startswith(b"%PDF-"):
                    raise ValueError("publisher response was not a PDF")
                digest = hashlib.sha256(response.content).hexdigest()
                if target.exists() and hashlib.sha256(target.read_bytes()).hexdigest() == digest:
                    record_official_pdf(target, icao, chart, chart["url"])
                    skipped.append(name); continue
                part = target.with_suffix(".part")
                part.write_bytes(response.content)
                import pymupdf as fitz
                with fitz.open(part) as doc:
                    if doc.page_count < 1: raise ValueError("PDF contains no pages")
                part.replace(target)
                record_official_pdf(target, icao, chart, chart["url"])
                (updated if was_existing else saved).append(name)
            except BotCheckError as e:
                # Ask the user again rather than knocking on every remaining chart.
                errors.append({"chart": name, "error": f"{e} The remaining charts were not requested."})
                break
            except Exception as e:
                target.with_suffix(".part").unlink(missing_ok=True)
                errors.append({"chart": name, "error": str(e)})
        bundle_info = build_bundle(icao)
        manifest = write_manifest(icao, catalog.get("publisher_effective_date"), bundle_info)
        log("airport_download", f"{icao}: saved={len(saved)} updated={len(updated)} skipped={len(skipped)} errors={len(errors)}", "success" if saved or updated else "warning")
        return {"icao": icao, "saved": saved, "updated": updated, "skipped": skipped, "errors": errors,
                "coverage_found": catalog["discovered"], "downloadable_found": len(direct),
                "publisher_effective_date": catalog.get("publisher_effective_date"),
                "blank_pages_removed": bundle_info["removed_blank_pages"] if bundle_info else 0,
                "folder": str(destination), "bundle": str(bundle_info["path"]) if bundle_info else None, "manifest": str(manifest)}
    except HTTPException:
        raise
    except Exception as e:
        log("airport_download_error", f"{icao}: {e}", "error")
        raise HTTPException(502, f"Download failed: {e}")

if __name__ == "__main__":
    agent_server = uvicorn.Server(uvicorn.Config(
        app, host=SETTINGS["app_host"], port=SETTINGS["app_port"], log_level="warning"))
    agent_server.run()
