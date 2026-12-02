# All Star Tower Defense (OG) — Index & Checklist

> [!NOTE]
> **Disclaimer:** Yes, this project is vibe-coded! It's just a quick personal tool made strictly for my own use—this repo is only public because GitHub Pages requires it on a free account.

A lightweight, 100% client-side web app to track your unit collection in **All Star Tower Defense (OG)**, powered by a Python scraper pulling data from the Fandom wiki (`allstartd.fandom.com`).

## Project Structure

```text
astd_og_index/
├── scraper.py           # Python scraper (Fandom MediaWiki API -> data/units.json)
├── requirements.txt     # Python dependencies
├── data/
│   └── units.json       # Generated dataset (1,146 units, evolution lineages)
├── index.html           # Main Index / Checklist page
├── css/
│   └── styles.css       # Compact, responsive dark theme
├── js/
│   └── app.js           # Client-side logic (filters, lineages, localStorage, import/export)
└── README.md
```

## 1. Run the Scraper (Python)

Install dependencies:

```bash
pip install -r requirements.txt
```

Generate or update `data/units.json` (uses a local `.cache/wiki` folder to avoid spamming the API):

```bash
python scraper.py
```

Useful flags:
- `python scraper.py --refresh` — Ignore the local cache and re-fetch all pages from Fandom.
- `python scraper.py --delay 0.3` — Increase the delay between API requests (default: `0.2`s).

## 2. Test Locally

The app loads `data/units.json` via `fetch()`, so it must be served through a local HTTP server (not opened directly via `file://`):

```bash
python -m http.server 8000
```

Then open `http://localhost:8000` in your browser.

## 3. Deploy to GitHub Pages

1. Push all files (including `data/units.json`, `index.html`, `css/`, and `js/`) to a GitHub repository.
2. Go to **Settings → Pages**, and select the `main` branch and `/ (root)` folder.
3. The site works out of the box with no build step required.
