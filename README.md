# India Jobs Scraper & Analytics Dashboard

This project collects India job postings from **Accenture**, **Wipro**, **Infosys**, and **Zoho**, then stores deduplicated results in a unified CSV and SQLite database. A Streamlit dashboard reads that data for date, company, role, location, experience, and skills analysis.

---

## Project Files

| File / Path | Purpose |
| :--- | :--- |
| `jobs_scraper.py` | Scraper CLI, collection logic, deduplication, and CSV/SQLite repair and sync |
| `app.py` | Streamlit job-market dashboard; also provides scraper controls |
| `config.json` | Date window, target roles, company toggles, browser limits, and output paths |
| `output/india_jobs_all.csv` | Unified job dataset in CSV format |
| `output/india_jobs_all.db` | Unified SQLite database with `jobs` and `meta` tables |
| `output/infosys_diagnostics/` | Infosys request logs and page captures when diagnostics are needed |

## Processing Workflow

```mermaid
flowchart TD
  A[config.json and CLI options] --> B[Resolve posting-date window and role rules]
  B --> C[Repair and synchronize existing CSV and SQLite stores]
  C --> R{Repair only?}
  R -- Yes --> S[Exit after store synchronization]
  R -- No --> D[Load known Job_URL values]
  D --> E[Run each enabled company scraper]
  E --> F[Skip known URLs and filter by country, date, and role]
  F --> G[Normalize IDs, descriptions, experience, and locations]
  G --> H[Insert unique Job_URL rows into SQLite]
  H --> I[Append new rows to the unified CSV]
  I --> J[Streamlit dashboard reads SQLite or CSV]
```

At startup, `jobs_scraper.py` repairs the primary stores and merges a legacy Infosys store if one exists. It then collects postings from enabled sources, normalizes each record to the shared schema, and saves only unseen job URLs. The four source collectors are Accenture, Wipro, Infosys, and Zoho.

---

## Prerequisites & Installation

- **Python** 3.10+ (tested on Python 3.14)
- **Packages**: `pandas`, `playwright`, `streamlit`, `plotly`, and optionally `dateparser` (a regex fallback is used without `dateparser`)

Install dependencies and the Chromium browser for Playwright:

```powershell
pip install pandas playwright streamlit plotly dateparser
playwright install chromium
```

> **Windows Note:** If `python` triggers a Windows Store alias error (`The file cannot be accessed by the system`), call your installed Python binary directly, for example:
> ```powershell
> & "C:\Users\acer\AppData\Local\Python\bin\python.exe" "c:\Users\acer\Documents\data analyst tasks\Project\jobs_scraper.py"
> ```

---

## Configuration (`config.json`)

Edit `config.json` in the project directory before running (if deleted, the script recreates a default `config.json` automatically):

```json
{
  "date_filter": {
    "last_n_days": 7,
    "start_date": "",
    "end_date": ""
  },
  "roles": [
    "Cloud Engineer",
    "Software Engineer",
    "Data Analyst",
    "Data Engineer",
    "AI Engineer",
    "Business Analyst"
  ],
  "save_all_roles": false,
  "country": "India",
  "include_undated_jobs": false,
  "companies": {
    "accenture": true,
    "wipro": true,
    "infosys": true,
    "zoho": true
  },
  "limits": {
    "accenture_page_size": 500,
    "max_wipro_pages": 5,
    "max_infosys_pages": 5,
    "headless": true,
    "infosys_headless": false
  },
  "output": {
    "dir": "output",
    "csv_file": "india_jobs_all.csv",
    "db_file": "india_jobs_all.db",
    "infosys_diagnostics_dir": "output/infosys_diagnostics"
  }
}
```

### Configuration Options Explained

- **`date_filter`**:
  - `last_n_days`: Number of days back from today to extract (e.g. `7` for the last 7 days, `30` for the last 30 days, `60` for the last 60 days, `0` for today only).
  - `start_date` / `end_date`: Optional exact ISO dates (`"YYYY-MM-DD"`). When provided, they override `last_n_days`. Leave empty `""` to use `last_n_days`.
- **`roles`**: List of plain role names. Title regexes are built automatically:
  - `Software Engineer` matches `Software Engineer`, `Software Developer`, `Software Development Engineer`, `SDE`, etc., while excluding unrelated titles like `Software Test Engineer`.
  - `Cloud Engineer`, `Data Engineer`, `AI Engineer`, `Data Analyst`, `Business Analyst` match title variations (e.g., `Senior Data Analyst`, `AI / ML Engineer`, `GCP Data Engineer`).
- **`save_all_roles`**:
  - `false` (default): Keep only jobs matching `roles`.
  - `true`: Save every India job within the date window regardless of title.
- **`country`**: Target country filter (`"India"`).
- **`include_undated_jobs`**:
  - `false` (default): Skips listings whose publication date cannot be determined (primarily affects Zoho listings missing from RSS/page dates).
  - `true`: Keeps undated active Zoho listings.
- **`companies`**: Enable or disable individual scrapers (`accenture`, `wipro`, `infosys`, `zoho`).
- **`limits`**:
  - `accenture_page_size`: Results per Accenture API request (default `500`).
  - `max_wipro_pages`: Maximum search pages per role on Wipro (default `5`).
  - `max_infosys_pages`: Maximum listing pages visited per query on Infosys (default `5`).
  - `headless`: `true` runs Chromium silently in the background for Accenture, Wipro, and Zoho; set to `false` to see the browser window.
  - `infosys_headless`: `false` by default because Infosys (`career.infosys.com`) is protected by Akamai and returns `403 Access Denied` to headless browsers.
- **`output`**: Directory and filenames for the unified CSV, SQLite DB, and Infosys diagnostics.

---

## Run the Dashboard

From the project directory, start the dashboard with:

```powershell
streamlit run app.py
```

The app reads `output/india_jobs_all.db` by default and falls back to `output/india_jobs_all.csv`. To use another CSV or SQLite database, set `JOBS_DB` before starting Streamlit:

```powershell
$env:JOBS_DB = "C:\data\india_jobs.csv"
streamlit run app.py
```

The sidebar includes controls to run `jobs_scraper.py` or repair and synchronize the CSV and SQLite stores.

### Dashboard Image

![Job Market Analytics dashboard](docs/dashboard.png)

The screenshot is an example view; counts and charts update from the currently selected database and filters.

### Dashboard Features

- **Date window:** Select independent `From` and `To` dates with the calendar controls. The range is inclusive; set both dates to the same day to view one day.
- **Sidebar filters:** Search job titles, companies, locations, and descriptions by keyword; narrow by country. Toggle deduplication by `Job_URL`.
- **Main filters:** Combine company, role family, experience band, and location selections with the date window and sidebar filters.
- **Market Overview:** Review posting trends, hiring locations, company counts, role families, experience bands, and states. Click supported chart marks to apply filters; clicking a posting date sets a one-day window.
- **Job Listings Explorer:** Search, sort, inspect a full job description, open the career URL, and export the filtered rows as CSV.
- **Skills & JD Intelligence:** Compare tracked skill mentions, find matching descriptions, switch between any/all selected skills, and view company-skill co-occurrence.
- **Company & Data Health:** Compare companies and inspect column completeness for the current filtered result.
- **Scraper controls:** Run a configured scrape or use **Sync DB** to repair and synchronize existing stores without scraping.

---

## How to Run

### 1. Standard Run (Uses `config.json`)

```powershell
cd "c:\Users\acer\Documents\data analyst tasks\Project"
python jobs_scraper.py
```

### 2. Override Date Window from CLI

```powershell
# Extract last 7 days
python jobs_scraper.py --days 7

# Extract last 30 days
python jobs_scraper.py --days 30

# Extract an explicit date range
python jobs_scraper.py --start-date 2026-11-01 --end-date 2026-11-27
```

### 3. Override Target Roles from CLI

```powershell
# Specific roles only
python jobs_scraper.py --days 14 --roles "Data Analyst" "Data Engineer" "AI Engineer"

# Extract ALL India roles posted in the last 7 days
python jobs_scraper.py --days 7 --all-roles
```

### 4. Run Specific Companies Only

```powershell
# Only Zoho and Infosys
python jobs_scraper.py --companies zoho infosys

# Only Accenture and Wipro with visible browser
python jobs_scraper.py --companies accenture wipro --no-headless
```

### 5. Repair & Sync Existing CSV and SQLite Files (No Scraping)

Rebuilds missing columns, aligns column order between CSV and SQLite, backfills `Job_ID`, `Experience_Required`, `Location`, `City`/`State`, and merges any legacy `infosys_jobs_data.csv`/`.db` rows:

```powershell
python jobs_scraper.py --repair-only
```

### All CLI Options

| Flag | Description |
| :--- | :--- |
| `--config PATH` | Use a custom JSON config file (default: `config.json`) |
| `--days N` | Override `date_filter.last_n_days` (e.g., `7`, `30`) |
| `--start-date YYYY-MM-DD` | Override start date |
| `--end-date YYYY-MM-DD` | Override end date |
| `--roles ROLE [ROLE ...]` | Override `roles` list |
| `--all-roles` | Disable role filtering and collect all India jobs in the date window |
| `--companies NAME [...]` | Subset of `accenture`, `wipro`, `infosys`, and `zoho` |
| `--headless` / `--no-headless` | Force headless or visible Chromium window |
| `--repair-only` | Repair and sync existing CSV/SQLite stores without opening a browser |
| `-h`, `--help` | Show CLI help message |

---

## Unified Output Schema

Both `output/india_jobs_all.csv` (UTF-8 with BOM `utf-8-sig`) and `output/india_jobs_all.db` (`jobs` table) use the same 11 columns in identical order:

| Column | Description |
| :--- | :--- |
| `Company` | `Accenture`, `Wipro`, `Infosys`, or `Zoho` |
| `Job_Title` | Cleaned job title |
| `Job_ID` | Company job/requisition identifier (e.g. `ATCI-..._en`, Wipro req ID, `INFSYS-EXTERNAL-...`, Zoho job ID) |
| `Country` | Normalized country (`India`) |
| `State` | Indian state(s) mapped from posting or city (e.g. `Karnataka`, `Tamil Nadu`) |
| `City` | Normalized city name(s) (e.g. `BANGALORE` / `Bangalore` normalized to `Bengaluru`) |
| `Location` | Formatted `City, State` pairs (multi-location entries separated by `; `) |
| `Posting_Date` | ISO date `YYYY-MM-DD` |
| `Experience_Required` | Extracted experience range/minimum (e.g. `5+ years`, `3-5 years`), ignoring education-duration strings like `"15 years full time education"` |
| `Job_Description` | Cleaned plain-text description (HTML stripped; Wipro header prefix removed) |
| `Job_URL` | Canonical posting URL (`UNIQUE` key in SQLite and deduplication key in CSV) |

### How Deduplication & Storage Work

1. On startup, `jobs_scraper.py` synchronizes the CSV and SQLite `jobs` table, ensuring both have the same columns and no drifted rows.
2. All existing `Job_URL` values are loaded into `known_urls` **before** scraping detail pages, so previously stored jobs are skipped immediately on repeat runs.
3. Newly scraped rows are inserted via `INSERT OR IGNORE INTO jobs` and appended only if new to `output/india_jobs_all.csv`.
4. If `output/india_jobs_all.csv` is locked (for example, open in Excel), new rows are saved to `output/india_jobs_all_pending.csv` so no scraped jobs are lost.

---

## Troubleshooting

- **Infosys returns 0 jobs in headless mode:** Try `--companies infosys --no-headless` (or set `"headless": false` in `config.json`). Inspect `output/infosys_diagnostics/` for captured XHR endpoints and page screenshots.
- **Zoho jobs skipped as undated:** Zoho's careers cards do not always publish dates outside the RSS feed. Set `"include_undated_jobs": true` in `config.json` if you want to retain undated Zoho openings.
- **CSV locked in Excel:** Close the CSV file or collect rows from `output/india_jobs_all_pending.csv` and run `python jobs_scraper.py --repair-only` afterwards.
- **One company site fails or times out:** Each company scraper runs in an isolated `try/except` block; if one fails, the remaining companies still complete and save.
