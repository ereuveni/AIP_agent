# European AIP Chart Agent

A local Windows application scaffold for retrieving and organizing **original official AIP PDFs**. It does not generate, modify, reconstruct, or certify charts.

## Current implementation status

Implemented:
- Local web interface at `http://127.0.0.1:8765`
- Ollama chat integration (Qwen3 14B by default)
- Model loading at agent startup and unloading when the agent closes
- Dedicated persistent Playwright Chromium profile
- Manual website login and persistent browser session
- Browser download capture into `downloads/inbox`
- SHA-256 checksum and basic PDF validity check
- SQLite download and activity records
- Source configuration and LIMC/LEBL airport collection controls
- ENAIRE index scanning for ADC, PDC, GMC, SID, STAR, TRAN and IAC charts, with direct PDF downloads and change detection
- NATS UK AIP scanning for EG airports, resolving the current online edition and downloading charts from AD 2.24
- DFS AIP IFR scanning for German ED and ET airports, resolving the currently effective issue and downloading the original chart PDFs
- ENAV AIP Italia scanning for LI airports, including LIMC, with your own ENAV sign-in in the dedicated browser
- EUROCONTROL EAD Basic browser search for supported European ICAO prefixes
- Download records with airport/category labels and explicit PDF effective date when readable
- A combined airport PDF with informative chart-title bookmarks; clearly empty pages are omitted from the combined PDF, damaged PDFs are skipped and noted in the activity log, and original chart PDFs remain unchanged
- A `manifest.json` with chart source, checksum, download time and explicit per-chart effective dates for future update checks

The EAD service is authenticated, so sign in in the dedicated browser. Airport scan then navigates to PAMS Light, selects the authority from the airport's ICAO prefix, searches AIP Type `Charts` / Part `AD`, enters the ICAO in **Document Heading**, pages through matching results, filters requested chart families, and downloads matching PDFs through the authenticated session. Downloads are filed under `charts/<ICAO>` and added to the combined PDF and manifest. Supported European ICAO prefixes are listed in `config/aip_sources.json`; a specific national source such as ENAIRE for LEBL takes precedence. The agent does not store credentials or bypass login. EAD Basic is for general purposes only, not operational use.

## Requirements

- Windows 10/11, 64-bit
- Python 3.11 or 3.12
- Google Chrome (stable) is required; Playwright launches Chrome with a dedicated persistent profile.
- Ollama for Windows
- NVIDIA driver supporting your RTX 3090

## Installation

1. Extract the ZIP to a permanent folder, for example `C:\\AIP_Agent`.
2. Run `install.bat`.
3. Install Ollama from https://ollama.com/download/windows if not already installed.
4. Open Command Prompt and run:

   ```bat
   ollama pull qwen3:14b
   ```

5. Run `start.bat`.
6. Open `http://127.0.0.1:8765` if it does not open automatically.

The first model download is several GB. The model tag is configurable in `config/settings.json`.

## GPU-first configuration

The default settings use Qwen3 14B and context 8192. The agent loads the model in the background at startup and keeps it loaded between requests. Close Agent unloads the model. If Ollama is offline, the agent starts the local service when the `ollama` executable is on PATH and stops that service when it closes. An already running Ollama service stays running. Ollama normally selects the NVIDIA GPU automatically when supported.

Check GPU use in another terminal:

```bat
nvidia-smi -l 1
```

If Ollama is not using the GPU, update the NVIDIA driver and check Ollama's Windows logs before changing model settings. Do not assume GPU offload is active merely because the model responds.

## Browser profile and authentication

Click **Open in dedicated browser** and enter the official AIP publisher URL. The first time, complete login and any 2FA manually. The profile is stored in `browser_profile/` and persists between application runs.

Do not share this folder: it may contain authenticated cookies and session data. Do not put passwords or API keys in the source code.

Downloads triggered in the managed browser are saved to `downloads/inbox`. PDFs receive a basic structural validity check and SHA-256 hash. This does not validate aeronautical content, currency, completeness, or operational suitability.

## AIP source adapter development

Add only official publisher sources to `config/aip_sources.json` after verifying:
- The publisher is the national AIS/AIP authority or its officially designated provider.
- The page is the correct AIP publication, not an unofficial mirror.
- The applicable AIRAC/effective date is explicit.
- Chart categories and identifiers can be mapped reliably.
- Download access complies with the publisher's terms and authentication rules.

The intended category allowlist is:
`AD`, `ADC`, `GMC`, `PARKING`, `DOCKING`, `SID`, `INITIAL_CLIMB`, `STAR`, `IAC`, `TRAN`, `IFR_TRANSITION`.

Excluded:
`VAC`, general `ENROUTE`, and `ATC`.

A chart's category may be named differently by different publishers. Adapter logic must map publisher-specific labels to the allowlist without guessing. IFR transition procedures are included when associated with instrument arrivals/departures, even if a publisher files them under another heading.

## Data locations

- `charts/` — curated chart library (currently empty)
- `downloads/inbox/` — captured browser downloads
- `browser_profile/` — persistent dedicated browser session
- `data/agent.sqlite3` — local download/activity database
- `logs/` — reserved for application logs

## Security

- The web server binds only to `127.0.0.1`.
- Do not expose port 8765 to your LAN or the internet.
- Use only trusted official AIP sites.
- Review downloads before moving them into the chart library.
- Keep the dedicated browser profile private.
- The AI model is advisory; deterministic code and explicit source rules should control downloads.

## Troubleshooting

**Ollama offline:** Start Ollama from the Windows Start menu, then refresh the app.

**Model missing:** Run `ollama pull qwen3:14b`.

**Browser will not start:** Close other Chromium processes using the same `browser_profile`, then restart the application.

**PDF marked invalid:** Some publisher downloads are HTML login/error pages saved with a `.pdf` extension. Check the file manually; do not treat it as a valid chart.

## Adding a source from a link

Paste the address of an official AIP website into the agent chat. The agent reads the publisher's pages, finds the aerodromes, works out the country, and tries one airport. It then shows what it found, with any terms of use it came across. Tick the confirmation and click **Add this source** to start using it for that country's airports.

- You confirm that the publisher's terms allow automatic downloads. The agent never decides that for you.
- It works on public sites whose documents are named after their `AD 2 <ICAO>` section, as web pages or as PDFs with links.
- When a site asks for a bot check, the agent opens it in the dedicated browser and waits. Pass the check yourself, then click **Continue**. The agent reads the site and downloads its charts through that browser window, slowly, and stops if the check comes back.
- It stops, and says so, when a site needs a sign-in, disallows reading in `robots.txt`, or builds its menu with scripts it cannot follow. Those sites need their own adapter or the publisher's permission.
- Linked PDFs without a recognizable chart title are counted and left out, never guessed.
- Added sources are saved in `config/aip_sources.local.json`, which Git ignores. Remove one under **Configured AIP sources**.

## Source adapter limits

The agent does not automate EAD credentials or bypass its login. ENAIRE downloads are limited to direct PDFs exposed by the official index; if its structure changes, scan results report that and open the official source instead of guessing URLs. Check every chart's printed effective date when using the collection.

### DFS Germany

ED and ET airports use the DFS AIP IFR at https://aip.dfs.de/basicAIP/ instead of EAD Basic. No sign-in is needed. Each scan resolves the currently effective issue, opens the requested aerodrome, and collects its aerodrome, ground movement, parking, SID, STAR, transition and approach charts, including the published route description pages. Those route tables are in the combined PDF without a bookmark; only charts are bookmarked. Obstacle, terrain and vectoring charts, waypoint lists and FMS coding tables are left out. Aerodromes with only visual procedures are not in the AIP IFR.

The DFS terms of use prohibit automated access without prior written approval from DFS. Use this source only if you hold that approval.

### ENAV Italy

LI airports use the ENAV AIP Italia instead of EAD Basic. When ENAV asks for a sign-in, log in yourself in the dedicated agent browser with your ENAV Online Services account. The scan resumes when the sign-in is detected. The agent never sees or stores your password. Keep the browser window open until the downloads finish.

### Croatia Control

LD airports use Croatia Control eAIP. Search an LD ICAO code in the airport collection panel. If sign-in is required, log in manually in the dedicated agent browser using an account with eAIP access. The scan resumes when sign-in is detected. A login in your regular browser does not automatically carry over to the dedicated browser.

Each scan reads the publisher's Currently Effective Issue listing, opens the requested AD 2 aerodrome page, and collects recognized chart PDFs from AD 2.24. Keep the dedicated browser open until downloads finish.
