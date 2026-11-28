"""Scrape India job postings from Accenture, Wipro, Infosys, and Zoho.

Settings come from config.json with optional CLI overrides. Results are
deduplicated by Job_URL and synchronized between CSV and SQLite stores.
"""

from __future__ import annotations

import argparse
from collections import Counter
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import html
import json
from pathlib import Path
import re
import sqlite3
import sys
import time
from urllib.parse import parse_qs, quote_plus, urljoin, urlparse
from xml.etree import ElementTree

import pandas as pd
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

try:
    from dateparser.search import search_dates as _dateparser_search_dates
except ImportError:
    _dateparser_search_dates = None


# ------------------------------------------------------------------ PATHS ---
BASE_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATH = BASE_DIR / "config.json"

COLUMNS = [
    "Company",
    "Job_Title",
    "Job_ID",
    "Country",
    "State",
    "City",
    "Location",
    "Posting_Date",
    "Experience_Required",
    "Job_Description",
    "Job_URL",
]

DEFAULT_CONFIG = {
    "date_filter": {
        "last_n_days": 30,
        "start_date": "",
        "end_date": "",
    },
    "roles": [
        "Cloud Engineer",
        "Software Engineer",
        "Data Analyst",
        "Data Engineer",
        "AI Engineer",
        "Business Analyst",
    ],
    "save_all_roles": False,
    "country": "India",
    "include_undated_jobs": False,
    "companies": {
        "accenture": True,
        "wipro": True,
        "infosys": True,
        "zoho": True,
    },
    "limits": {
        "accenture_page_size": 500,
        "max_wipro_pages": 5,
        "max_infosys_pages": 5,
        "headless": True,
        "infosys_headless": False,
    },
    "output": {
        "dir": "output",
        "csv_file": "india_jobs_all.csv",
        "db_file": "india_jobs_all.db",
        "infosys_diagnostics_dir": "output/infosys_diagnostics",
    },
}


# ---------------------------------------------------------- SITE CONSTANTS --
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# Accenture
ACCENTURE_JOBS_URL = "https://www.accenture.com/in-en/careers/jobsearch"
ACCENTURE_API_URL = "https://www.accenture.com/api/accenture/elastic/findjobs"

# Wipro
WIPRO_BASE_URL = "https://careers.wipro.com"

# Infosys
INFOSYS_BASE_URL = "https://career.infosys.com"
INFOSYS_LIST_URLS = [
    "https://career.infosys.com/joblist?companyhiringtype=IL&countrycode=IN",
    "https://career.infosys.com/joblist?companyhiringtype=IL&countrycode=IN%2F1000",
    "https://career.infosys.com/joblist",
]
INFOSYS_DETAIL_URL = "https://career.infosys.com/jobdesc?jobReferenceCode={ref}"

# Zoho
ZOHO_CAREERS_URL = "https://www.zoho.com/careers/"
ZOHO_RSS_URL = "https://careers.zohocorp.com/jobs/Careers/rss"


# ------------------------------------------------------ LOCATION & MAPPINGS ---
CITY_ALIASES = {
    "bangalore": "Bengaluru",
    "bengaluru": "Bengaluru",
    "gurgaon": "Gurugram",
    "gurugram": "Gurugram",
    "trivandrum": "Thiruvananthapuram",
    "thiruvananthapuram": "Thiruvananthapuram",
    "mysore": "Mysuru",
    "mysuru": "Mysuru",
    "mangalore": "Mangaluru",
    "mangaluru": "Mangaluru",
    "hubli": "Hubballi",
    "hubballi": "Hubballi",
    "vizag": "Visakhapatnam",
    "vishakapatnam": "Visakhapatnam",
    "visakhapatnam": "Visakhapatnam",
    "bhubaneshwar": "Bhubaneswar",
    "bhubaneswar": "Bhubaneswar",
    "navi mumbai": "Navi Mumbai",
    "new delhi": "New Delhi",
    "greater noida": "Greater Noida",
}

CITY_TO_STATE = {
    "bengaluru": "Karnataka",
    "mysuru": "Karnataka",
    "mangaluru": "Karnataka",
    "hubballi": "Karnataka",
    "hyderabad": "Telangana",
    "pune": "Maharashtra",
    "mumbai": "Maharashtra",
    "navi mumbai": "Maharashtra",
    "thane": "Maharashtra",
    "nagpur": "Maharashtra",
    "chennai": "Tamil Nadu",
    "coimbatore": "Tamil Nadu",
    "tenkasi": "Tamil Nadu",
    "salem": "Tamil Nadu",
    "tirunelveli": "Tamil Nadu",
    "madurai": "Tamil Nadu",
    "nagercoil": "Tamil Nadu",
    "chandigarh": "Chandigarh",
    "mohali": "Punjab",
    "bhubaneswar": "Odisha",
    "thiruvananthapuram": "Kerala",
    "kochi": "Kerala",
    "kolkata": "West Bengal",
    "gurugram": "Haryana",
    "faridabad": "Haryana",
    "noida": "Uttar Pradesh",
    "greater noida": "Uttar Pradesh",
    "ghaziabad": "Uttar Pradesh",
    "lucknow": "Uttar Pradesh",
    "kanpur": "Uttar Pradesh",
    "delhi": "Delhi",
    "new delhi": "Delhi",
    "jaipur": "Rajasthan",
    "visakhapatnam": "Andhra Pradesh",
    "vijayawada": "Andhra Pradesh",
    "ahmedabad": "Gujarat",
    "vadodara": "Gujarat",
    "surat": "Gujarat",
    "gandhinagar": "Gujarat",
    "indore": "Madhya Pradesh",
    "bhopal": "Madhya Pradesh",
}

INDIA_STATES = set(CITY_TO_STATE.values()) | {
    "Andhra Pradesh",
    "Assam",
    "Bihar",
    "Chandigarh",
    "Chhattisgarh",
    "Delhi",
    "Goa",
    "Gujarat",
    "Haryana",
    "Himachal Pradesh",
    "Jammu and Kashmir",
    "Jharkhand",
    "Karnataka",
    "Kerala",
    "Madhya Pradesh",
    "Maharashtra",
    "Odisha",
    "Puducherry",
    "Punjab",
    "Rajasthan",
    "Tamil Nadu",
    "Telangana",
    "Uttar Pradesh",
    "Uttarakhand",
    "West Bengal",
}
INDIA_STATES_LOWER = {s.lower(): s for s in INDIA_STATES}

ZOHO_CITY_PATTERNS = [
    re.compile(rf"\b{re.escape(city)}\b", re.I)
    for city in sorted(
        list(CITY_TO_STATE.keys()) + list(CITY_ALIASES.keys()),
        key=len,
        reverse=True,
    )
]


# ---------------------------------------------------- AUTOMATIC ROLE MATCH --
_ENGINEER_FAMILY = r"(?:engineer(?:s|ing)?|developer(?:s)?)"
_ENGINEER_WORDS = {"engineer", "engineers", "engineering", "developer", "developers"}
_STRICT_DOMAINS = {"software"}
_ABBREVIATIONS = {
    "software engineer": r"\bsde\b",
    "software developer": r"\bsde\b",
}


def build_role_pattern(role: str) -> re.Pattern[str]:
    """Turn a plain role name into a case-insensitive title regex."""
    words = role.strip().lower().split()
    if not words:
        raise ValueError("ROLES contains an empty role name.")

    last = words[-1]
    domain = words[:-1]
    title_re = _ENGINEER_FAMILY if last in _ENGINEER_WORDS else re.escape(last) + "s?"

    if not domain:
        pattern = rf"\b{title_re}\b"
    else:
        domain_re = r"[\s\-]+".join(re.escape(word) for word in domain)
        if len(domain) == 1 and domain[0] in _STRICT_DOMAINS:
            pattern = rf"\b{domain_re}[\s\-]+(?:development[\s\-]+)?{title_re}\b"
        else:
            pattern = (
                rf"\b{domain_re}\b.{{0,40}}\b{title_re}\b"
                rf"|\b{title_re}\b.{{0,40}}\b{domain_re}\b"
            )

    extra = _ABBREVIATIONS.get(" ".join(words))
    if extra:
        pattern += "|" + extra
    return re.compile(pattern, re.I)


def compile_role_patterns(roles: list[str]) -> dict[str, re.Pattern[str]]:
    return {role: build_role_pattern(role) for role in roles if str(role).strip()}


def matches_target_role(
    title: str,
    role_patterns: dict[str, re.Pattern[str]],
    save_all_roles: bool = False,
) -> bool:
    if save_all_roles:
        return True
    if not title or not role_patterns:
        return False
    return any(pattern.search(title) for pattern in role_patterns.values())


# --------------------------------------------------------------- CONFIG IO --
def _deep_merge(base: dict, override: dict) -> dict:
    merged = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = _deep_merge(merged[k], v)
        else:
            merged[k] = v
    return merged


def load_config(config_path: Path) -> dict:
    """Load config.json, creating it from defaults if it does not exist."""
    if not config_path.exists():
        config_path.write_text(
            json.dumps(DEFAULT_CONFIG, indent=2) + "\n", encoding="utf-8"
        )
        print(f"Created default config file at: {config_path}")
        return json.loads(json.dumps(DEFAULT_CONFIG))

    raw = json.loads(config_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Config file {config_path} must contain a JSON object.")
    return _deep_merge(DEFAULT_CONFIG, raw)


def resolve_path(path_str: str) -> Path:
    p = Path(path_str)
    return p if p.is_absolute() else (BASE_DIR / p)


def parse_iso_date(value: str) -> date | None:
    text = str(value or "").strip()
    if not text:
        return None
    return date.fromisoformat(text[:10])


def resolve_date_window(config: dict) -> tuple[date, date]:
    df_cfg = config.get("date_filter", {})
    end_dt = parse_iso_date(df_cfg.get("end_date", "")) or date.today()
    start_dt = parse_iso_date(df_cfg.get("start_date", ""))
    if start_dt is None:
        days = int(df_cfg.get("last_n_days", 30))
        if days < 0:
            raise ValueError("last_n_days must be >= 0.")
        start_dt = end_dt - timedelta(days=days)
    if start_dt > end_dt:
        raise ValueError(f"start_date ({start_dt}) cannot be after end_date ({end_dt}).")
    return start_dt, end_dt


# ---------------------------------------------------- NORMALIZATION HELPERS --
def flatten(value) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple, set)):
        return ", ".join(part for part in (flatten(v) for v in value) if part)
    if isinstance(value, dict):
        return ", ".join(
            str(v).strip() for v in value.values() if isinstance(v, str) and v.strip()
        )
    return str(value).strip()


def clean_text(value) -> str:
    text = html.unescape(flatten(value))
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def normalize_city(raw_city: str) -> str:
    token = clean_text(raw_city)
    if not token:
        return ""
    low = token.lower()
    if low in CITY_ALIASES:
        return CITY_ALIASES[low]
    if token.isupper() or token.islower():
        return token.title()
    return token


def normalize_state(raw_state: str) -> str:
    token = clean_text(raw_state)
    if not token:
        return ""
    return INDIA_STATES_LOWER.get(token.lower(), token.title() if token.isupper() else token)


def normalize_location_fields(
    city: str = "",
    state: str = "",
    location: str = "",
    country: str = "",
) -> tuple[str, str, str, str]:
    """Return normalized (country, state, city, location)."""
    city = clean_text(city)
    state = clean_text(state)
    location = clean_text(location)
    country = clean_text(country)

    city_list: list[str] = []
    state_list: list[str] = []
    pairs: list[tuple[str, str]] = []

    def add_pair(c_raw: str, s_raw: str = "") -> None:
        c = normalize_city(c_raw)
        s = normalize_state(s_raw)
        if not s and c:
            s = CITY_TO_STATE.get(c.lower(), "")
        if c and c not in city_list:
            city_list.append(c)
        if s and s not in state_list:
            state_list.append(s)
        if c or s:
            pair = (c, s)
            if pair not in pairs:
                pairs.append(pair)

    # Parse structured location segments (e.g. "Bengaluru, Karnataka; Hyderabad, Telangana")
    if city:
        raw_cities = [p.strip() for p in re.split(r"[;/|]", city) if p.strip()]
        if len(raw_cities) == 1 and "," in raw_cities[0]:
            raw_cities = [p.strip() for p in raw_cities[0].split(",") if p.strip()]
        raw_states = [p.strip() for p in re.split(r"[,;/|]", state) if p.strip()] if state else []
        for idx, c_tok in enumerate(raw_cities):
            s_tok = raw_states[idx] if idx < len(raw_states) else (raw_states[0] if len(raw_states) == 1 else "")
            add_pair(c_tok, s_tok)
    elif location:
        # Handle ";" separated location pairs first
        segments = [seg.strip() for seg in re.split(r"[;|]", location) if seg.strip()]
        if len(segments) > 1:
            for seg in segments:
                parts = [p.strip() for p in seg.split(",") if p.strip()]
                parts = [p for p in parts if p.lower() not in ("india", "in", "ind")]
                if not parts:
                    continue
                if len(parts) == 1:
                    if parts[0].lower() in INDIA_STATES_LOWER:
                        add_pair("", parts[0])
                    else:
                        add_pair(parts[0], "")
                else:
                    add_pair(parts[0], parts[1])
        else:
            parts = [p.strip() for p in re.split(r"[,/]", location) if p.strip()]
            parts = [p for p in parts if p.lower() not in ("india", "in", "ind")]
            if len(parts) == 2 and parts[1].lower() in INDIA_STATES_LOWER:
                add_pair(parts[0], parts[1])
            else:
                for tok in parts:
                    if tok.lower() in INDIA_STATES_LOWER:
                        if not state_list:
                            state_list.append(INDIA_STATES_LOWER[tok.lower()])
                    else:
                        add_pair(tok, "")
    elif state:
        for s_tok in re.split(r"[,;/|]", state):
            s = normalize_state(s_tok)
            if s and s not in state_list:
                state_list.append(s)

    if not pairs and (city_list or state_list):
        pairs = [(city_list[0] if city_list else "", state_list[0] if state_list else "")]

    final_city = ", ".join(city_list)
    final_state = ", ".join(state_list)
    final_location = "; ".join(
        f"{c}, {s}" if c and s else (c or s) for c, s in pairs
    )

    is_india = (
        country.lower() in ("in", "ind", "india")
        or "india" in country.lower()
        or "india" in location.lower()
        or any(c.lower() in CITY_TO_STATE for c in city_list)
        or any(s in INDIA_STATES for s in state_list)
    )
    if country and country.lower() not in ("in", "ind") and "india" not in country.lower():
        is_india = False

    final_country = "India" if is_india else country
    return final_country, final_state, final_city, final_location


def extract_job_id(company: str, url: str, raw_id: str = "") -> str:
    raw = clean_text(raw_id)
    if raw:
        return raw
    if not url:
        return ""

    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    comp = company.strip().lower()

    if comp == "accenture":
        if qs.get("id"):
            return qs["id"][0].strip()
    elif comp == "wipro":
        m = re.search(r"/(\d+)(?:-[a-z]{2}_[A-Z]{2})?/?$", parsed.path)
        if m:
            return m.group(1)
        m2 = re.search(r"/([^/]+?)(?:-en_US)?/?$", parsed.path)
        if m2:
            return m2.group(1)
    elif comp == "infosys":
        if qs.get("jobReferenceCode"):
            return qs["jobReferenceCode"][0].strip()
    elif comp == "zoho":
        for key in ("jobId", "postingId", "id"):
            if qs.get(key):
                return qs[key][0].strip()
        m = re.search(r"/jobs/[^/]+/(\d+)(?:/|$)", parsed.path, re.I)
        if m:
            return m.group(1)
        parts = [p for p in parsed.path.split("/") if p]
        if parts:
            return parts[-1]

    # Generic fallback
    for key in ("id", "jobId", "jobReferenceCode"):
        if qs.get(key):
            return qs[key][0].strip()
    return ""


def _normalize_exp_string(raw: str) -> str:
    text = re.sub(r"\s+", " ", raw).strip()
    text = re.sub(
        r"^(?:(?:Years?\s+of|Work|Total|Relevant|Min(?:imum)?)\s+)?Experience(?:\s+Required|\s+Level)?\s*[:\-–]+\s*",
        "",
        text,
        flags=re.I,
    )
    text = re.sub(r"\s+to\s+", "-", text, flags=re.I)
    text = re.sub(r"\s*[–—-]\s*", "-", text)
    text = re.sub(r"\byears?\s*-\s*", "-", text, flags=re.I)
    text = re.sub(r"\b(?:years?|yrs?)\b", "years", text, flags=re.I)
    text = re.sub(r"\s+experience$", "", text, flags=re.I).strip()
    if re.fullmatch(r"\d+(?:\.\d+)?(?:\+|-\d+(?:\.\d+)?)?", text):
        text = f"{text} years"
    return text


def extract_experience(description: str, title: str = "") -> str:
    combined = f"{title or ''} {description or ''}".strip()
    if not combined:
        return ""

    # Accenture standard wording
    m = re.search(
        r"Minimum\s+([\d.]+)\s*year\(s\)\s+of\s+experience\s+is\s+required",
        combined,
        re.I,
    )
    if m:
        val = m.group(1).rstrip(".")
        return f"{val}+ years"

    # Strip education years so "15 years full time education" is never treated as experience
    masked = re.sub(
        r"(?:Min(?:imum)?\s*)?\d+\s+years?\s+(?:of\s+)?(?:full[\s-]?time\s+)?education",
        " ",
        combined,
        flags=re.I,
    )

    patterns = (
        r"(?:Years?\s+of\s+|Work\s+|Total\s+|Relevant\s+|Min(?:imum)?\s+)?Experience(?:\s+Required|\s+Level)?\s*[:\-–]+\s*"
        r"(\d+(?:\.\d+)?\s*(?:year(?:s)?\s*)?(?:to|[-–—])\s*\d+(?:\.\d+)?(?:\s*(?:years?|yrs?))?|\d+(?:\.\d+)?\+?(?:\s*(?:years?|yrs?))?)",
        r"\bA\s+minimum\s+of\s+(\d+(?:\.\d+)?)\s*(?:years?\s+)?of\s+experience\b",
        r"\((\d+(?:\.\d+)?\s*(?:to|[-–—])\s*\d+(?:\.\d+)?\s*(?:years?|yrs?)|\d+(?:\.\d+)?\+?\s*(?:years?|yrs?))\s*(?:of\s+)?(?:Experience)?\)",
        r"\b(\d+(?:\.\d+)?\s*(?:to|[-–—])\s*\d+(?:\.\d+)?\s*(?:years?|yrs?)|\d+(?:\.\d+)?\+\s*(?:years?|yrs?))\s+(?:of\s+)?(?:relevant\s+|hands[\s-]?on\s+|work\s+|total\s+|software\s+|industry\s+|professional\s+)?experience\b",
        r"experience\s*(?:\(|of|:)\s*(\d+(?:\.\d+)?\s*(?:to|[-–—])\s*\d+(?:\.\d+)?\s*(?:years?|yrs?)|\d+(?:\.\d+)?\+?\s*(?:years?|yrs?))",
        r"\b(\d+(?:\.\d+)?\s*(?:to|[-–—])\s*\d+(?:\.\d+)?\s*(?:years?|yrs?))\b",
    )

    for idx, pat in enumerate(patterns):
        m = re.search(pat, masked, re.I)
        if m:
            raw_val = m.group(1).strip()
            if idx == 1:
                return f"{raw_val}+ years"
            return _normalize_exp_string(raw_val)
    return ""


def normalize_job_type(raw: str) -> str:
    val = clean_text(raw).lower().replace("_", " ").replace("-", " ")
    if not val:
        return ""
    if "full" in val and "time" in val:
        return "Full-time"
    if "part" in val and "time" in val:
        return "Part-time"
    if "intern" in val:
        return "Internship"
    if "contract" in val:
        return "Contract"
    if "temp" in val:
        return "Temporary"
    if "permanent" in val:
        return "Permanent"
    return clean_text(raw)


def extract_job_type(description: str, raw_value: str = "", title: str = "") -> str:
    if raw_value:
        normalized = normalize_job_type(raw_value)
        if normalized:
            return normalized

    if title:
        m_title = re.search(
            r"\b(Full[\s-]?Time|Part[\s-]?Time|Contract(?:or)?|Intern(?:ship)?|Temporary|Permanent)\b",
            title,
            re.I,
        )
        if m_title:
            return normalize_job_type(m_title.group(1))

    if not description:
        return ""

    # Exclude "15 years full time education" or similar education phrasing
    masked = re.sub(
        r"(?:full|part)[\s-]*(?:time\s+)?(?:of\s+)?education",
        " ",
        description,
        flags=re.I,
    )
    patterns = (
        r"(?:Job|Employment|Work(?:er)?|Position)\s*Type\s*[:\-–]\s*"
        r"(Full[\s-]?Time|Part[\s-]?Time|Contract(?:or|ual)?|Permanent|Intern(?:ship)?|Temporary)",
        r"\b(Full[\s-]?Time|Part[\s-]?Time)\s+(?:role|position|opportunity|employment|employee|job|basis|hire)\b",
        r"\b(Contract)\s+(?:role|position|basis|hire|engagement)\b",
        r"\b(Internship)\s+(?:role|position|opportunity|program)\b",
    )
    for pat in patterns:
        m = re.search(pat, masked, re.I)
        if m:
            return normalize_job_type(m.group(1))
    return ""


def clean_job_description(company: str, description: str) -> str:
    text = clean_text(description)
    if company.strip().lower() == "wipro" and text:
        text = re.sub(
            r"^Apply now\s+Job Title:.*?Posting Start Date:\s*\S+\s*",
            "",
            text,
            flags=re.I,
        ).strip()
    return text


def extract_json_ld(page) -> dict:
    """Read schema.org JobPosting JSON-LD block if present on a detail page."""
    try:
        scripts = page.locator('script[type="application/ld+json"]')
        for idx in range(scripts.count()):
            raw = scripts.nth(idx).inner_text(timeout=2000)
            if not raw:
                continue
            data = json.loads(raw)
            items = data if isinstance(data, list) else [data]
            for item in items:
                if isinstance(item, dict) and str(item.get("@type", "")).lower() == "jobposting":
                    return item
                if isinstance(item, dict) and isinstance(item.get("@graph"), list):
                    for node in item["@graph"]:
                        if isinstance(node, dict) and str(node.get("@type", "")).lower() == "jobposting":
                            return node
    except Exception:
        pass
    return {}


# --------------------------------------------------------------- STORAGE ----
@contextmanager
def open_db(db_path: Path):
    """Open SQLite connection, commit on success, and always close the handle."""
    conn = sqlite3.connect(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _table_columns(conn: sqlite3.Connection, table_name: str = "jobs") -> list[str]:
    rows = conn.execute(f'PRAGMA table_info("{table_name}")').fetchall()
    return [r[1] for r in rows]


def init_db(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with open_db(db_path) as conn:
        existing_cols = _table_columns(conn, "jobs")
        if not existing_cols:
            col_defs = ", ".join(
                f'"{c}" TEXT UNIQUE' if c == "Job_URL" else f'"{c}" TEXT'
                for c in COLUMNS
            )
            conn.execute(f"CREATE TABLE IF NOT EXISTS jobs ({col_defs})")
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_jobs_job_url ON jobs (Job_URL)"
            )
        elif existing_cols != COLUMNS:
            # Rebuild table so missing columns are added and column order matches COLUMNS
            select_exprs = ", ".join(
                f'"{c}"' if c in existing_cols else f'"" AS "{c}"'
                for c in COLUMNS
            )
            col_defs = ", ".join(
                f'"{c}" TEXT UNIQUE' if c == "Job_URL" else f'"{c}" TEXT'
                for c in COLUMNS
            )
            conn.execute("DROP TABLE IF EXISTS jobs_rebuilt")
            conn.execute(f"CREATE TABLE jobs_rebuilt ({col_defs})")
            conn.execute(
                f'INSERT OR IGNORE INTO jobs_rebuilt ({", ".join(f"{chr(34)}{c}{chr(34)}" for c in COLUMNS)}) '
                f"SELECT {select_exprs} FROM jobs WHERE Job_URL IS NOT NULL AND TRIM(Job_URL) != ''"
            )
            conn.execute("DROP TABLE jobs")
            conn.execute("ALTER TABLE jobs_rebuilt RENAME TO jobs")
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_jobs_job_url ON jobs (Job_URL)"
            )

        conn.execute(
            "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)"
        )


def _normalize_row(row: dict) -> dict:
    company = clean_text(row.get("Company", ""))
    title = clean_text(row.get("Job_Title", ""))
    url = clean_text(row.get("Job_URL", ""))
    desc = clean_job_description(company, row.get("Job_Description", ""))
    country, state, city, location = normalize_location_fields(
        city=row.get("City", ""),
        state=row.get("State", ""),
        location=row.get("Location", ""),
        country=row.get("Country", ""),
    )
    job_id = extract_job_id(company, url, row.get("Job_ID", ""))
    exp = clean_text(row.get("Experience_Required", ""))
    exp = _normalize_exp_string(exp) if exp else extract_experience(desc, title)
    posting_date = clean_text(row.get("Posting_Date", ""))

    return {
        "Company": company,
        "Job_Title": title,
        "Job_ID": job_id,
        "Country": country,
        "State": state,
        "City": city,
        "Location": location,
        "Posting_Date": posting_date,
        "Experience_Required": exp,
        "Job_Description": desc,
        "Job_URL": url,
    }


def _read_csv_flexible(csv_path: Path) -> list[dict]:
    if not csv_path.exists() or csv_path.stat().st_size == 0:
        return []
    df = pd.read_csv(csv_path, encoding="utf-8-sig", dtype=str).fillna("")
    # Support legacy Zoho column names if encountered
    rename_map = {
        "Job Title": "Job_Title",
        "Job Description": "Job_Description",
        "Posted Date": "Posting_Date",
        "Job URL": "Job_URL",
    }
    df = df.rename(columns=rename_map)
    for col in COLUMNS:
        if col not in df.columns:
            df[col] = ""
    return df[COLUMNS].to_dict("records")


def _read_db_rows(db_path: Path) -> list[dict]:
    if not db_path.exists():
        return []
    with open_db(db_path) as conn:
        cols = _table_columns(conn, "jobs")
        if not cols:
            return []
        select_cols = [c for c in COLUMNS if c in cols]
        rows = conn.execute(
            f'SELECT {", ".join(f"{chr(34)}{c}{chr(34)}" for c in select_cols)} FROM jobs'
        ).fetchall()
    out = []
    for rec in rows:
        item = {c: "" for c in COLUMNS}
        for c, val in zip(select_cols, rec):
            item[c] = "" if val is None else str(val)
        out.append(item)
    return out


def _merge_record_pair(base: dict, incoming: dict) -> dict:
    merged = dict(base)
    for col in COLUMNS:
        if not str(merged.get(col, "")).strip() and str(incoming.get(col, "")).strip():
            merged[col] = incoming[col]
    return merged


def write_full_store(rows: list[dict], csv_path: Path, db_path: Path) -> Path:
    """Atomically write synchronized rows to SQLite and CSV using exact COLUMNS order."""
    df = pd.DataFrame(rows, columns=COLUMNS) if rows else pd.DataFrame(columns=COLUMNS)
    if not df.empty:
        df = df.drop_duplicates(subset=["Job_URL"], keep="first")
        df = df.sort_values(
            by=["Posting_Date", "Company", "Job_Title"],
            ascending=[False, True, True],
        )

    init_db(db_path)
    with open_db(db_path) as conn:
        conn.execute("DELETE FROM jobs")
        col_list = ", ".join(f'"{c}"' for c in COLUMNS)
        placeholders = ", ".join("?" for _ in COLUMNS)
        sql = f"INSERT OR IGNORE INTO jobs ({col_list}) VALUES ({placeholders})"
        if not df.empty:
            conn.executemany(sql, df[COLUMNS].itertuples(index=False, name=None))
        now_ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        conn.execute(
            "INSERT OR REPLACE INTO meta (key, value) VALUES ('schema_synced', ?)",
            (now_ts,),
        )

    csv_path.parent.mkdir(parents=True, exist_ok=True)
    target = csv_path
    try:
        df[COLUMNS].to_csv(target, index=False, encoding="utf-8-sig")
    except PermissionError:
        target = csv_path.with_name(f"{csv_path.stem}_pending.csv")
        df[COLUMNS].to_csv(target, index=False, encoding="utf-8-sig")
        print(f"CSV is locked; wrote repaired data to {target} instead.")
    return target


def repair_and_sync_stores(
    csv_path: Path,
    db_path: Path,
    extra_csv_paths: list[Path] | None = None,
    fix_extra_stores: bool = True,
) -> tuple[int, Path]:
    """
    Repair missing columns/values and synchronize CSV <-> SQLite.
    Also repairs standalone legacy stores (e.g. infosys_jobs_data.csv/.db) in place
    and merges their rows into the primary store.
    """
    now_ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    by_url: dict[str, dict] = {}

    def ingest_rows(raw_rows: list[dict]) -> None:
        for r in raw_rows:
            norm = _normalize_row(r)
            url = norm["Job_URL"]
            if not url:
                continue
            if url in by_url:
                by_url[url] = _normalize_row(_merge_record_pair(by_url[url], norm))
            else:
                by_url[url] = norm

    # 1. Primary DB & CSV
    init_db(db_path)
    ingest_rows(_read_db_rows(db_path))
    ingest_rows(_read_csv_flexible(csv_path))

    # 2. Extra legacy stores (e.g. infosys_jobs_data.csv/.db)
    for extra_csv in extra_csv_paths or []:
        extra_db = extra_csv.with_suffix(".db")
        extra_map: dict[str, dict] = {}
        for r in _read_db_rows(extra_db) + _read_csv_flexible(extra_csv):
            norm = _normalize_row(r)
            url = norm["Job_URL"]
            if not url:
                continue
            extra_map[url] = (
                _normalize_row(_merge_record_pair(extra_map[url], norm))
                if url in extra_map
                else norm
            )
        if extra_map:
            if fix_extra_stores and (extra_csv.exists() or extra_db.exists()):
                write_full_store(list(extra_map.values()), extra_csv, extra_db)
                print(
                    f"Fixed legacy store schema & values: {extra_csv.name} / {extra_db.name} "
                    f"({len(extra_map)} rows)"
                )
            ingest_rows(list(extra_map.values()))

    written_csv = write_full_store(list(by_url.values()), csv_path, db_path)
    return len(by_url), written_csv


def load_known_urls(csv_path: Path, db_path: Path) -> set[str]:
    known: set[str] = set()
    if db_path.exists():
        with open_db(db_path) as conn:
            if _table_columns(conn, "jobs"):
                known.update(
                    row[0]
                    for row in conn.execute("SELECT Job_URL FROM jobs")
                    if row and row[0]
                )
    if csv_path.exists():
        for row in _read_csv_flexible(csv_path):
            if row["Job_URL"]:
                known.add(row["Job_URL"])
    return known


def insert_rows(conn: sqlite3.Connection, rows: list[dict]) -> list[dict]:
    inserted = []
    col_list = ", ".join(f'"{c}"' for c in COLUMNS)
    placeholders = ", ".join("?" for _ in COLUMNS)
    sql = f"INSERT OR IGNORE INTO jobs ({col_list}) VALUES ({placeholders})"
    for row in rows:
        cursor = conn.execute(sql, [row.get(col, "") for col in COLUMNS])
        if cursor.rowcount == 1:
            inserted.append(row)
    return inserted


def append_to_csv(rows: list[dict], csv_path: Path) -> Path:
    if not rows:
        return csv_path
    df = pd.DataFrame(rows, columns=COLUMNS)
    target = csv_path
    try:
        write_header = not target.exists() or target.stat().st_size == 0
        df[COLUMNS].to_csv(
            target, mode="a", header=write_header, index=False, encoding="utf-8-sig"
        )
    except PermissionError:
        target = csv_path.with_name(f"{csv_path.stem}_pending.csv")
        write_header = not target.exists() or target.stat().st_size == 0
        df[COLUMNS].to_csv(
            target, mode="a", header=write_header, index=False, encoding="utf-8-sig"
        )
        print(f"CSV is locked; new rows appended to {target} instead.")
    return target


def save_new_jobs(rows: list[dict], csv_path: Path, db_path: Path) -> tuple[list[dict], Path]:
    now_ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    unique: dict[str, dict] = {}
    for row in rows:
        norm = _normalize_row(row)
        if norm["Job_URL"]:
            unique.setdefault(norm["Job_URL"], norm)

    with open_db(db_path) as conn:
        new_rows = insert_rows(conn, list(unique.values()))

    csv_target = append_to_csv(new_rows, csv_path)
    return new_rows, csv_target


# -------------------------------------------------------------- ACCENTURE ---
def accenture_fetch_page(page, keyword: str, start_index: int, page_size: int, sort_by: str = "1") -> dict:
    payload = {
        "startIndex": str(start_index),
        "maxResultSize": str(page_size),
        "jobKeyword": keyword,
        "jobCountry": "India",
        "jobLanguage": "en",
        "countrySite": "in-en",
        "sortBy": sort_by,
        "searchType": "vectorSearch",
        "enableQueryBoost": "true",
        "minScore": "0.6",
        "getFeedbackJudgmentEnabled": "true",
        "useCleanEmbedding": "true",
        "score": "true",
        "totalHits": "true",
        "debugQuery": "false",
        "jobFilters": "[]",
    }
    result = page.evaluate(
        """async ({url, payload}) => {
            const form = new FormData();
            for (const [key, value] of Object.entries(payload)) {
                form.append(key, value);
            }
            const response = await fetch(url, {method: "POST", body: form});
            if (!response.ok) {
                throw new Error(`Accenture search returned HTTP ${response.status}`);
            }
            return await response.json();
        }""",
        {"url": ACCENTURE_API_URL, "payload": payload},
    )
    if not isinstance(result, dict) or not isinstance(result.get("data"), list):
        raise RuntimeError("Accenture search returned an unexpected response.")
    return result


def accenture_parse_datetime(value) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def accenture_detail_url(value) -> str:
    if not value:
        return ""
    return urljoin(ACCENTURE_JOBS_URL, str(value).replace("{0}", "in-en"))


def accenture_description_from_page(detail_page, url: str) -> tuple[str, dict]:
    detail_page.goto(url, wait_until="domcontentloaded", timeout=60000)
    detail_page.locator("main").wait_for(state="visible", timeout=30000)
    ld = extract_json_ld(detail_page)
    text = detail_page.locator("main").inner_text()
    match = re.search(
        r"Job Description\s*(.*?)(?=\n(?:Qualification|Locations|Additional Information|About Accenture|Similar jobs)\b)",
        text,
        flags=re.I | re.S,
    )
    return (match.group(1) if match else "").strip(), ld


def scrape_accenture(
    browser,
    start_date: date,
    end_date: date,
    known_urls: set[str],
    role_patterns: dict[str, re.Pattern[str]],
    save_all_roles: bool,
    page_size: int,
) -> list[dict]:
    page = browser.new_page()
    detail_page = browser.new_page()
    jobs_by_url: dict[str, dict] = {}
    now_ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def add_matching(records: list[dict]) -> None:
        for record in records:
            title = clean_text(record.get("title"))
            posted_dt = accenture_parse_datetime(record.get("updateDate") or record.get("postedDate"))
            if posted_dt is None:
                continue
            posted_day = posted_dt.date()
            if posted_day < start_date or posted_day > end_date:
                continue
            if not matches_target_role(title, role_patterns, save_all_roles):
                continue

            raw_country = clean_text(record.get("country"))
            if raw_country and raw_country.casefold() != "india":
                continue

            raw_locs = record.get("location") or record.get("feedCity") or []
            raw_loc_str = "; ".join(str(x).strip() for x in raw_locs if x) if isinstance(raw_locs, list) else str(raw_locs)
            country, state, city, location = normalize_location_fields(
                city="", state=clean_text(record.get("state")), location=raw_loc_str, country=raw_country or "India"
            )
            if country != "India" or not location:
                continue

            url = accenture_detail_url(record.get("jobDetailUrl"))
            if not url or url in jobs_by_url or url in known_urls:
                continue

            description = clean_text(
                record.get("jobDescriptionClean") or record.get("jobDescription") or ""
            )
            ld = {}
            if not description:
                try:
                    description, ld = accenture_description_from_page(detail_page, url)
                    description = clean_text(description)
                except Exception as error:
                    print(f"  Could not load description for {title}: {error}")
                    continue

            raw_id = clean_text(
                record.get("jobId")
                or record.get("reqId")
                or record.get("requisitionId")
                or record.get("id")
            )
            raw_exp = clean_text(
                record.get("experience")
                or record.get("experienceRequired")
                or record.get("yearsOfExperience")
            )
            raw_type = clean_text(
                record.get("jobType")
                or record.get("employmentType")
                or record.get("workerType")
                or ld.get("employmentType")
            )

            jobs_by_url[url] = _normalize_row(
                {
                    "Company": "Accenture",
                    "Job_Title": title,
                    "Job_ID": raw_id,
                    "Country": "India",
                    "State": state,
                    "City": city,
                    "Location": location,
                    "Posting_Date": posted_day.isoformat(),
                    "Experience_Required": raw_exp or extract_experience(description, title),
                    "Job_Description": description,
                    "Job_URL": url,
                }
            )

    try:
        print("\n[Accenture] Opening careers page...")
        page.goto(ACCENTURE_JOBS_URL, wait_until="domcontentloaded", timeout=60000)
        page.locator("main").wait_for(state="visible", timeout=30000)
        try:
            page.locator(".rad-filters-vertical__job-card").first.wait_for(
                state="attached", timeout=20000
            )
        except PlaywrightTimeoutError:
            print("[Accenture] Cards not rendered; using the search endpoint directly.")

        # 1) Walk newest India listings until past start_date
        start_index = 0
        print("[Accenture] Fetching newest India listings...")
        while True:
            response = accenture_fetch_page(page, "", start_index, page_size)
            records = response["data"]
            if not records:
                break

            print(f"  Retrieved results {start_index + 1}-{start_index + len(records)}")
            dates = [accenture_parse_datetime(r.get("updateDate")) for r in records]
            all_older = bool(dates) and all(d is not None and d.date() < start_date for d in dates)
            add_matching(records)

            if all_older:
                print("  Reached results older than the date window.")
                break

            start_index += len(records)
            total_hits = response.get("totalHits", {})
            total = total_hits.get("total") if isinstance(total_hits, dict) else None
            if total and start_index >= total:
                break
            time.sleep(0.15)

        # 2) Targeted keyword searches per role
        if not save_all_roles:
            for role in role_patterns:
                print(f"[Accenture] Searching for: {role}")
                response = accenture_fetch_page(page, role, 0, page_size, sort_by="0")
                add_matching(response["data"])
    finally:
        detail_page.close()
        page.close()

    return list(jobs_by_url.values())


# ------------------------------------------------------------------ WIPRO ---
def wipro_collect_links(browser, query: str, max_pages: int) -> set[str]:
    page = browser.new_page()
    urls: set[str] = set()

    for page_number in range(max_pages):
        search_url = (
            f"{WIPRO_BASE_URL}/search/?q={quote_plus(query)}"
            "&locationsearch=India&searchResultView=LIST"
        )
        if page_number:
            search_url += f"&pageNumber={page_number}"

        label = query or "ALL"
        print(f"[Wipro] Searching: {label} | Page {page_number + 1}")

        loaded = False
        for attempt in range(1, 4):
            try:
                page.goto(search_url, wait_until="domcontentloaded", timeout=60000)
                loaded = True
                break
            except Exception as error:
                print(f"  Search attempt {attempt}/3 failed: {error}")
                if attempt < 3:
                    page.wait_for_timeout(2000 * attempt)
        if not loaded:
            break

        try:
            try:
                page.locator('a[href*="/job/"]').first.wait_for(
                    state="attached", timeout=30000
                )
            except Exception:
                page.wait_for_timeout(5000)

            before = len(urls)
            for anchor in page.locator("a").all():
                href = anchor.get_attribute("href")
                if href and "/job/" in href:
                    urls.add(urljoin(WIPRO_BASE_URL, href))

            print(f"  Links collected so far: {len(urls)}")
            if len(urls) == before:
                print("  No new links; stopping pagination.")
                break
        except Exception as error:
            print("  Could not read search results:", error)
            break

    page.close()
    return urls


def wipro_parse_date(value: str) -> date | None:
    if not value:
        return None
    for fmt in ("%m/%d/%y", "%m/%d/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(value.strip(), fmt).date()
        except ValueError:
            continue
    return None


def wipro_extract_description(text: str) -> str:
    match = re.search(
        r"\bJob Description\b\s*(.*?)(?=\s+Reinvent your world\b|\s+Wipro\.com\s+Explore All Jobs|$)",
        text,
        re.I,
    )
    if not match:
        return ""
    description = match.group(1).strip()
    overview = re.search(r"\b(?:Role Overview|Role Purpose)\s*:?", description, re.I)
    if overview:
        description = description[overview.start():].strip()
    return clean_job_description("Wipro", description)


def wipro_extract_job(
    page,
    url: str,
    start_date: date,
    end_date: date,
    role_patterns: dict[str, re.Pattern[str]],
    save_all_roles: bool,
    now_ts: str,
) -> dict | None:
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(3000)

        ld = extract_json_ld(page)
        text = re.sub(r"\s+", " ", page.locator("body").inner_text())

        try:
            title = page.locator("h1").first.inner_text().strip()
            title = re.sub(r"^Job\s*Title\s*:\s*", "", title, flags=re.I)
        except Exception:
            title = ""
        if not title:
            m = re.search(
                r"(?:^|\s)Job Title\s*:\s*([^\r\n]+?)(?=\s+(?:City|State/Province|Job Family|Role Overview)|$)",
                text,
                re.I,
            )
            title = m.group(1).strip() if m else ""

        city_m = re.search(r"City:\s*(.*?)\s+State/Province:", text, re.I)
        state_m = re.search(r"State/Province:\s*(.*?)\s+Posting Start Date:", text, re.I)
        date_m = re.search(r"Posting Start Date:\s*([\d/-]+)", text, re.I)

        raw_city = city_m.group(1).strip() if city_m else ""
        raw_state = state_m.group(1).strip() if state_m else ""
        posted = wipro_parse_date(date_m.group(1) if date_m else "")
        if posted is None and ld.get("datePosted"):
            posted = parse_posting_date(ld.get("datePosted"))

        if posted is None:
            print("  Posting date missing or invalid:", url)
            return None
        if posted < start_date or posted > end_date:
            return None

        country, state, city, location = normalize_location_fields(
            city=raw_city, state=raw_state, country="India"
        )
        states_found = [s.strip() for s in state.split(",") if s.strip()]
        cities_found = [c.strip().lower() for c in city.split(",") if c.strip()]
        if not (
            any(s in INDIA_STATES for s in states_found)
            or any(c in CITY_TO_STATE for c in cities_found)
        ):
            print("  Non-India location:", raw_city, raw_state)
            return None
        if not matches_target_role(title, role_patterns, save_all_roles):
            return None

        description = wipro_extract_description(text)
        if not description and ld.get("description"):
            description = clean_job_description("Wipro", ld.get("description"))
        if not description:
            print("  Job description missing:", url)

        return _normalize_row(
            {
                "Company": "Wipro",
                "Job_Title": title,
                "Job_ID": extract_job_id("Wipro", url),
                "Country": "India",
                "State": state,
                "City": city,
                "Location": location,
                "Posting_Date": posted.isoformat(),
                "Experience_Required": extract_experience(description, title),
                "Job_Description": description,
                "Job_URL": url,
            }
        )
    except Exception as error:
        print("  Job error:", url, error)
        return None


def scrape_wipro(
    browser,
    start_date: date,
    end_date: date,
    known_urls: set[str],
    role_patterns: dict[str, re.Pattern[str]],
    save_all_roles: bool,
    max_pages: int,
) -> list[dict]:
    job_urls: set[str] = set()
    queries = [""] if save_all_roles else list(role_patterns.keys())
    for query in queries:
        job_urls.update(wipro_collect_links(browser, query, max_pages))

    new_urls = sorted(job_urls - known_urls)
    print(
        f"[Wipro] {len(job_urls)} links found, "
        f"{len(job_urls) - len(new_urls)} already stored, "
        f"{len(new_urls)} to inspect."
    )

    jobs: list[dict] = []
    now_ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    job_page = browser.new_page()
    try:
        for url in new_urls:
            print("[Wipro] Opening:", url)
            job = wipro_extract_job(
                job_page, url, start_date, end_date, role_patterns, save_all_roles, now_ts
            )
            if job:
                jobs.append(job)
                print("  Collected:", job["Job_Title"], "|", job["Location"])
    finally:
        job_page.close()
    return jobs


# ----------------------------------------------------------------- INFOSYS --
INFOSYS_TITLE_KEYS = ["jobTitle", "title", "jobName", "designation", "postingTitle", "name"]
INFOSYS_REF_KEYS = ["jobReferenceCode", "referenceCode", "jobReqId", "requisitionId", "jobId", "id"]
INFOSYS_LOCATION_KEYS = ["location", "locations", "jobLocation", "city", "cities", "place"]
INFOSYS_CITY_KEYS = ["city", "cityName", "jobCity"]
INFOSYS_STATE_KEYS = ["state", "stateName", "province", "stateProvince"]
INFOSYS_COUNTRY_KEYS = ["country", "countryName", "jobCountry"]
INFOSYS_DATE_KEYS = [
    "createdOn", "postedDate", "postingDate", "datePosted", "postedOn", "publishedDate",
    "createdDate", "creationDate", "startDate", "updatedDate", "jobPostedDate",
]
INFOSYS_DESC_KEYS = [
    "postingDescription", "jobDescription", "description", "roleDescription",
    "jobDesc", "responsibilities",
]
INFOSYS_EXPERIENCE_KEYS = [
    "experience", "experienceRequired", "workExperience", "experienceLevel",
    "yearsOfExperience", "minExperience", "exp",
]
INFOSYS_JOB_TYPE_KEYS = [
    "jobType", "employmentType", "employeeType", "workerType", "contractType", "jobNature"
]
INFOSYS_DATE_HINTS = ("date", "post", "creat", "publish", "updat", "open", "start")

DATE_TEXT_RE = re.compile(
    r"\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{2,4}|\d{1,2}[-\s][A-Za-z]{3,9}[-\s,]+\d{4}"
    r"|[A-Za-z]{3,9}\s+\d{1,2},\s*\d{4}"
)


def _pick(record: dict, keys: list[str]):
    lowered = {str(k).lower(): v for k, v in record.items()}
    for key in keys:
        value = lowered.get(key.lower())
        if value not in (None, "", [], {}):
            return value
    return None


def parse_posting_date(value) -> date | None:
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)) or (isinstance(value, str) and value.strip().isdigit()):
        number = float(value)
        if number > 1e11:
            number /= 1000
        try:
            return datetime.fromtimestamp(number, tz=timezone.utc).date()
        except (OverflowError, OSError, ValueError):
            return None

    text = str(value).strip()
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    except ValueError:
        pass
    for fmt in (
        "%Y-%m-%d", "%d-%b-%Y", "%d-%m-%Y", "%d/%m/%Y", "%d %b %Y", "%d %B %Y",
        "%b %d, %Y", "%B %d, %Y", "%m/%d/%y", "%m/%d/%Y",
    ):
        try:
            return datetime.strptime(text[:20].strip(), fmt).date()
        except ValueError:
            continue
    return None


def _walk_scalars(node, key: str = ""):
    if isinstance(node, dict):
        for k, v in node.items():
            yield from _walk_scalars(v, str(k))
    elif isinstance(node, list):
        for v in node[:5]:
            yield from _walk_scalars(v, key)
    else:
        yield key, node


def _auto_date(record: dict) -> date | None:
    for key, value in _walk_scalars(record):
        lowered = key.lower()
        if any(bad in lowered for bad in ("expir", "close", "end", "valid", "deadline")):
            continue
        if not any(hint in lowered for hint in INFOSYS_DATE_HINTS):
            continue
        parsed = parse_posting_date(value)
        if parsed and 2015 <= parsed.year <= date.today().year + 1:
            return parsed
    return None


def infosys_parse_detail_text(text: str) -> dict:
    out: dict = {}
    m = re.search(
        r"(?:Posted(?:\s+On|\s+Date)?|Posting\s+(?:Start\s+)?Date|Date\s+Posted)\s*[:\-]?\s*(.{0,30})",
        text,
        re.I,
    )
    if m:
        found = DATE_TEXT_RE.search(m.group(1))
        out["date"] = parse_posting_date(found.group(0)) if found else None

    m = re.search(
        r"Locations?\s*[:\-]?\s*(.*?)(?=\s+(?:Job|Posted|Experience|Skills|Role|Education|Apply|Employment)\b|$)",
        text,
        re.I,
    )
    if m:
        out["location"] = m.group(1).strip()

    exp = extract_experience(text)
    if exp:
        out["experience"] = exp

    jt = extract_job_type(text)
    if jt:
        out["job_type"] = jt

    m = re.search(
        r"\bJob Description\b\s*:?\s*(.*?)(?=\s+(?:Apply Now|Similar Jobs|Recruitment fraud)\b|$)",
        text,
        re.I,
    )
    if m:
        out["description"] = m.group(1).strip()
    return out


def infosys_find_job_records(node, found: list[dict]) -> None:
    if isinstance(node, list):
        dicts = [item for item in node if isinstance(item, dict)]
        if dicts and any(
            _pick(item, INFOSYS_TITLE_KEYS) and _pick(item, INFOSYS_REF_KEYS)
            for item in dicts[:5]
        ):
            found.extend(dicts)
            return
        for item in node:
            infosys_find_job_records(item, found)
    elif isinstance(node, dict):
        for value in node.values():
            infosys_find_job_records(value, found)


def infosys_record_to_prefill(record: dict) -> dict | None:
    title = clean_text(_pick(record, INFOSYS_TITLE_KEYS))
    ref = flatten(_pick(record, INFOSYS_REF_KEYS))
    if not title or not ref:
        return None

    country, state, city, location = normalize_location_fields(
        city=clean_text(_pick(record, INFOSYS_CITY_KEYS)),
        state=clean_text(_pick(record, INFOSYS_STATE_KEYS)),
        location=clean_text(_pick(record, INFOSYS_LOCATION_KEYS)),
        country=clean_text(_pick(record, INFOSYS_COUNTRY_KEYS)),
    )

    experience = clean_text(_pick(record, INFOSYS_EXPERIENCE_KEYS))
    if not experience:
        low = _pick(record, ["minExperienceLevel", "minExperience"])
        high = _pick(record, ["maxExperienceLevel", "maxExperience"])
        if low is not None or high is not None:
            experience = f"{low if low is not None else 0}-{high if high is not None else ''} years".replace(
                "- years", "+ years"
            )

    description = clean_text(_pick(record, INFOSYS_DESC_KEYS))
    if not description:
        parts = []
        for label, key in (
            ("Role & Responsibilities", "rolesResponsibilities"),
            ("Additional Responsibility", "additionalResponsibility"),
            ("Technical Requirement", "technicalRequirement"),
            ("Preferred Skills", "preferredSkills"),
            ("Educational Requirement", "educationalRequirement"),
        ):
            text = clean_text(record.get(key))
            if text:
                parts.append(f"{label}: {text}")
        description = " | ".join(parts)

    role_text = " ".join(filter(None, [title, clean_text(record.get("roleDesignation"))]))
    posted = parse_posting_date(_pick(record, INFOSYS_DATE_KEYS)) or _auto_date(record)
    return {
        "Company": "Infosys",
        "Job_Title": title,
        "Job_ID": ref,
        "Country": country,
        "State": state,
        "City": city,
        "Location": location,
        "Posting_Date": posted,
        "Experience_Required": experience or extract_experience(description, title),
        "Job_Type": extract_job_type(description, clean_text(_pick(record, INFOSYS_JOB_TYPE_KEYS))),
        "Job_Description": description,
        "Job_URL": INFOSYS_DETAIL_URL.format(ref=quote_plus(ref)),
        "_Role_Text": role_text,
    }


def _infosys_load_more(page) -> bool:
    page.mouse.wheel(0, 20000)
    controls = page.locator(
        "button:has-text('Load more'), button:has-text('Show more'), "
        "button:has-text('Next'), a:has-text('Next'), "
        "[aria-label*='next' i], [aria-label*='load more' i]"
    )
    try:
        for index in range(controls.count()):
            control = controls.nth(index)
            if control.is_visible() and control.is_enabled():
                control.click(timeout=3000)
                return True
    except Exception:
        pass
    return False


def _infosys_dom_links(page) -> set[str]:
    links: set[str] = set()
    for anchor in page.locator("a").all():
        try:
            href = anchor.get_attribute("href")
        except Exception:
            continue
        if href and ("jobdesc" in href or "jobReferenceCode" in href):
            links.add(urljoin(INFOSYS_BASE_URL, href))
    return links


def _infosys_run_attempt(browser, list_url: str, query: str, use_box: bool, max_pages: int):
    context = browser.new_context(
        user_agent=(
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        ),
        locale="en-IN",
        viewport={"width": 1366, "height": 900},
    )
    context.add_init_script(
        "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
    )
    page = context.new_page()
    captured: list = []
    all_responses: list = []

    def on_response(response):
        try:
            kind = response.request.resource_type
            all_responses.append((response.status, kind, response.url))
            if kind in ("xhr", "fetch"):
                captured.append((response.url, response.status, response.json()))
        except Exception:
            pass

    page.on("response", on_response)

    loaded = False
    for attempt in range(1, 4):
        try:
            page.goto(list_url, wait_until="domcontentloaded", timeout=60000)
            loaded = True
            break
        except Exception as error:
            print(f"[Infosys] Attempt {attempt}/3 failed: {error}")
            if attempt < 3:
                page.wait_for_timeout(2000 * attempt)
    if not loaded:
        return [], set(), captured, all_responses, context, page, ""

    # Check immediately if WAF / Akamai returned 403 Access Denied
    doc_statuses = [s for s, k, _ in all_responses if k == "document"]
    try:
        page_title = page.title()
    except Exception:
        page_title = ""
    if (doc_statuses and doc_statuses[0] == 403) or "access denied" in page_title.lower():
        print(f"[Infosys] Blocked (HTTP {doc_statuses[0] if doc_statuses else '403'} Access Denied) on {list_url}")
        return [], set(), captured, all_responses, context, page, "blocked"

    try:
        page.wait_for_load_state("networkidle", timeout=30000)
    except PlaywrightTimeoutError:
        page.wait_for_timeout(5000)
    page.wait_for_timeout(5000)

    if use_box and query:
        box = page.locator(
            "input[type='search'], input[placeholder*='search' i], "
            "input[aria-label*='search' i], input[type='text']"
        )
        try:
            box.first.wait_for(state="visible", timeout=5000)
            box.first.fill(query)
            box.first.press("Enter")
            page.wait_for_timeout(4000)
        except Exception as error:
            print(f"[Infosys] Search box not available ({error}); using default list.")
            return [], set(), captured, all_responses, context, page, "no_box"

    records: list[dict] = []
    links: set[str] = set()
    seen_responses = 0
    for page_number in range(max_pages):
        print(f"[Infosys] Reading: {query or 'ALL'} | Page {page_number + 1}")
        for _, _, payload in captured[seen_responses:]:
            infosys_find_job_records(payload, records)
        seen_responses = len(captured)

        before_links = len(links)
        links |= _infosys_dom_links(page)
        print(f"  Records so far: {len(records)} | Links so far: {len(links)}")

        if page_number + 1 >= max_pages or not _infosys_load_more(page):
            break
        page.wait_for_timeout(2500)
        if len(captured) == seen_responses and len(_infosys_dom_links(page) | links) == before_links:
            break

    for _, _, payload in captured[seen_responses:]:
        infosys_find_job_records(payload, records)
    return records, links, captured, all_responses, context, page, ""


def _infosys_write_diagnostics(diag_dir: Path, page, captured: list, all_responses: list, label: str) -> None:
    diag_dir.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"\W+", "_", label or "all")
    endpoints = []
    for url, status, payload in captured:
        keys = list(payload.keys())[:15] if isinstance(payload, dict) else type(payload).__name__
        endpoints.append({
            "url": url,
            "status": status,
            "top_level": keys,
            "size": len(json.dumps(payload, default=str)),
            "sample": json.dumps(payload, default=str)[:1500],
        })
    (diag_dir / f"{safe}_endpoints.json").write_text(json.dumps(endpoints, indent=2), encoding="utf-8")
    (diag_dir / f"{safe}_all_requests.txt").write_text(
        "\n".join(f"{s}\t{k}\t{u}" for s, k, u in all_responses), encoding="utf-8"
    )
    try:
        page.screenshot(path=str(diag_dir / f"{safe}_page.png"), full_page=True)
        (diag_dir / f"{safe}_page.html").write_text(page.content(), encoding="utf-8")
    except Exception:
        pass


def infosys_extract_job(
    page,
    url: str,
    start_date: date,
    end_date: date,
    role_patterns: dict[str, re.Pattern[str]],
    save_all_roles: bool,
    now_ts: str,
    prefill: dict | None = None,
) -> dict | None:
    job = dict(prefill or {})
    try:
        needs_page = (
            not job.get("Posting_Date")
            or not job.get("Job_Description")
            or not job.get("Job_Title")
            or not job.get("City")
        )
        if needs_page:
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(3000)
            ld = extract_json_ld(page)
            text = re.sub(r"\s+", " ", page.locator("body").inner_text())
            parsed = infosys_parse_detail_text(text)

            if not job.get("Job_Title"):
                try:
                    title = page.locator("h1").first.inner_text().strip()
                    job["Job_Title"] = re.sub(r"^Job\s*Title\s*:\s*", "", title, flags=re.I)
                except Exception:
                    job["Job_Title"] = ""

            if not job.get("Posting_Date"):
                job["Posting_Date"] = parsed.get("date") or parse_posting_date(ld.get("datePosted"))
            if not job.get("City"):
                c_country, c_state, c_city, c_loc = normalize_location_fields(
                    city="",
                    state=job.get("State", ""),
                    location=parsed.get("location", ""),
                    country=job.get("Country", ""),
                )
                job["Country"] = c_country
                job["State"] = c_state or job.get("State", "")
                job["City"] = c_city
                job["Location"] = c_loc
            if not job.get("Experience_Required"):
                job["Experience_Required"] = parsed.get("experience", "")
            if not job.get("Job_Type"):
                job["Job_Type"] = parsed.get("job_type", "") or normalize_job_type(
                    clean_text(ld.get("employmentType"))
                )
            if not job.get("Job_Description"):
                job["Job_Description"] = parsed.get("description", "") or clean_text(
                    ld.get("description")
                )

        if not job.get("Job_ID"):
            job["Job_ID"] = extract_job_id("Infosys", url)

        posted = job.get("Posting_Date")
        if posted is None:
            print("  [Infosys] Posting date missing or invalid:", url)
            return None
        if posted < start_date or posted > end_date:
            return None
        if job.get("Country") not in ("India", ""):
            return None

        role_text = job.get("_Role_Text") or job.get("Job_Title", "")
        if not job.get("Job_Title") or not (
            matches_target_role(job["Job_Title"], role_patterns, save_all_roles)
            or matches_target_role(role_text, role_patterns, save_all_roles)
        ):
            return None

        return _normalize_row(
            {
                "Company": "Infosys",
                "Job_Title": job["Job_Title"],
                "Job_ID": job.get("Job_ID", ""),
                "Country": "India",
                "State": job.get("State", ""),
                "City": job.get("City", ""),
                "Location": job.get("Location", ""),
                "Posting_Date": posted.isoformat(),
                "Experience_Required": job.get("Experience_Required", ""),
                "Job_Description": job.get("Job_Description", ""),
                "Job_URL": url,
            }
        )
    except Exception as error:
        print("  [Infosys] Job error:", url, error)
        return None


def scrape_infosys(
    browser,
    start_date: date,
    end_date: date,
    known_urls: set[str],
    role_patterns: dict[str, re.Pattern[str]],
    save_all_roles: bool,
    max_pages: int,
    diag_dir: Path,
) -> list[dict]:
    all_records: list[dict] = []
    all_links: set[str] = set()
    now_ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # First read the India default list once (contains all recent India jobs),
    # then targeted searches if a search box is available.
    queries = [""] if save_all_roles else ([""] + list(role_patterns.keys()))
    succeeded_any = False

    for query in queries:
        attempts = (
            [(u, False) for u in INFOSYS_LIST_URLS]
            if not query
            else [(INFOSYS_LIST_URLS[0], True)]
        )
        last_ctx = None
        last_page = None
        last_captured: list = []
        last_responses: list = []
        found_this_query = False
        was_blocked = False
        no_box = False

        for list_url, use_box in attempts:
            records, links, captured, responses, ctx, page, status_flag = _infosys_run_attempt(
                browser, list_url, query, use_box, max_pages
            )
            if status_flag == "blocked":
                was_blocked = True
                if last_ctx is not None:
                    last_ctx.close()
                last_ctx, last_page, last_captured, last_responses = ctx, page, captured, responses
                break
            if status_flag == "no_box":
                no_box = True
                ctx.close()
                break
            if records or links:
                all_records.extend(records)
                all_links |= links
                succeeded_any = True
                found_this_query = True
                ctx.close()
                break
            if last_ctx is not None:
                last_ctx.close()
            last_ctx, last_page, last_captured, last_responses = ctx, page, captured, responses

        # Infosys search box returns the full catalog (~1,900+ records) on a single query;
        # avoid repeating identical browser loads for remaining roles.
        if query and found_this_query and len(records) >= 500:
            break
        if no_box and succeeded_any:
            break
        if not found_this_query and last_ctx is not None:
            if not succeeded_any:
                _infosys_write_diagnostics(diag_dir, last_page, last_captured, last_responses, query)
            last_ctx.close()
            if was_blocked and not query:
                print(
                    "[Infosys] Site blocked this browser session (403 Access Denied). "
                    "Ensure limits.infosys_headless is false (or try --no-headless)."
                )
                return []

    if not succeeded_any:
        print(f"[Infosys] No job data returned; diagnostics saved to {diag_dir}")
        return []

    pending: dict[str, dict] = {}
    seen_record_urls: set[str] = set()
    skipped = Counter()
    in_window_count = 0
    for record in all_records:
        prefill = infosys_record_to_prefill(record)
        if not prefill:
            continue
        url = prefill["Job_URL"]
        if url in seen_record_urls:
            continue
        seen_record_urls.add(url)
        posted = prefill["Posting_Date"]

        if posted and start_date <= posted <= end_date and prefill["Country"] in ("India", ""):
            in_window_count += 1

        if url in known_urls:
            skipped["known"] += 1
            continue
        if posted and not (start_date <= posted <= end_date):
            skipped["old"] += 1
            continue
        if prefill["Country"] not in ("India", ""):
            skipped["country"] += 1
            continue
        if not (
            matches_target_role(prefill["Job_Title"], role_patterns, save_all_roles)
            or matches_target_role(prefill.get("_Role_Text", ""), role_patterns, save_all_roles)
        ):
            skipped["title"] += 1
            continue
        pending[url] = prefill

    for link in all_links:
        if link not in known_urls:
            pending.setdefault(link, {})

    print(
        f"[Infosys] Records captured: {len(all_records)} | In window (India): {in_window_count} "
        f"| Skipped: {dict(skipped)} | To inspect: {len(pending)}"
    )

    jobs: dict[str, dict] = {}
    job_page = browser.new_page()
    try:
        for url in sorted(pending):
            print("[Infosys] Checking:", url)
            extracted = infosys_extract_job(
                job_page,
                url,
                start_date,
                end_date,
                role_patterns,
                save_all_roles,
                now_ts,
                pending[url],
            )
            if extracted:
                jobs[url] = extracted
                print("  Collected:", extracted["Job_Title"], "|", extracted["Location"])
    finally:
        job_page.close()

    return list(jobs.values())


# -------------------------------------------------------------------- ZOHO --
def zoho_extract_posted_date(text: str) -> date | None:
    if not text:
        return None
    if _dateparser_search_dates is not None:
        settings = {
            "RELATIVE_BASE": datetime.now(),
            "PREFER_DATES_FROM": "past",
            "DATE_ORDER": "DMY",
            "RETURN_AS_TIMEZONE_AWARE": False,
        }
        try:
            matches = _dateparser_search_dates(text, settings=settings, languages=["en"])
            if matches:
                for matched_text, parsed_date in matches:
                    matched_text = matched_text.strip()
                    if (
                        re.search(r"\d{1,2}[/\-]\d{1,2}[/\-]\d{2,4}", matched_text)
                        or re.search(
                            r"\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)",
                            matched_text,
                            re.I,
                        )
                        or re.search(
                            r"\b(?:today|yesterday|\d+\s+days?\s+ago)\b",
                            matched_text,
                            re.I,
                        )
                    ):
                        return parsed_date.date()
        except Exception:
            pass

    found = DATE_TEXT_RE.search(text)
    return parse_posting_date(found.group(0)) if found else None


def zoho_extract_city(text: str) -> str:
    if not text:
        return ""
    found: list[str] = []
    for pat in ZOHO_CITY_PATTERNS:
        for match in pat.findall(text):
            city = normalize_city(match)
            if city and city not in found:
                found.append(city)
    return ", ".join(found[:5])


def zoho_collect_job_links(page) -> list[dict]:
    page.goto(ZOHO_CAREERS_URL, wait_until="networkidle", timeout=90000)
    page.locator("#jobs").wait_for(state="visible", timeout=30000)
    cards = page.locator("#jobs #rec_job_listing_div li.rec-job-info")
    candidates: list[dict] = []

    for i in range(cards.count()):
        card = cards.nth(i)
        link = card.locator("a.rec-inner-links")
        title_el = card.locator(".rec-job-title")
        preview_el = card.locator(".zrsite_Job_Description")
        country_el = card.locator(".jbcountry")
        try:
            title = clean_text(title_el.inner_text(timeout=3000))
            href = link.get_attribute("href")
            preview = clean_text(preview_el.inner_text(timeout=3000)) if preview_el.count() else ""
            country = (
                clean_text(country_el.get_attribute("data-attr") or country_el.inner_text(timeout=3000))
                if country_el.count()
                else ""
            )
            if not title or not href:
                continue
            full_url = urljoin(ZOHO_CAREERS_URL, href)
            if not full_url.startswith("https://"):
                continue
            candidates.append({
                "title": title,
                "url": full_url,
                "country": country,
                "description_preview": preview,
            })
        except Exception as error:
            print(f"[Zoho] Could not read job card {i + 1}: {error}")

    unique = {job["url"]: job for job in candidates}
    return list(unique.values())


def zoho_get_rss_feed(page) -> tuple[dict[str, date], list[dict]]:
    response = page.request.get(ZOHO_RSS_URL, timeout=30000)
    if not response.ok:
        print(f"[Zoho] RSS request returned HTTP {response.status}; falling back to page dates.")
        return {}, []

    root = ElementTree.fromstring(response.body())
    posted_dates: dict[str, date] = {}
    rss_jobs: list[dict] = []
    for item in root.findall("./channel/item"):
        raw_url = item.findtext("link", "").strip()
        url = raw_url.split("?", 1)[0].rstrip("/")
        published = item.findtext("pubDate", "").strip()
        title = clean_text(item.findtext("title", ""))
        desc = clean_text(item.findtext("description", ""))
        if not url:
            continue
        if published:
            try:
                posted_dates[url] = parsedate_to_datetime(published).date()
            except (TypeError, ValueError):
                pass
        if title and raw_url.startswith("https://"):
            rss_jobs.append({
                "title": title,
                "url": raw_url,
                "country": "",
                "description_preview": desc,
            })
    print(f"[Zoho] Published dates in RSS feed: {len(posted_dates)}")
    return posted_dates, rss_jobs


def scrape_zoho(
    browser,
    start_date: date,
    end_date: date,
    known_urls: set[str],
    role_patterns: dict[str, re.Pattern[str]],
    save_all_roles: bool,
    include_undated_jobs: bool,
) -> list[dict]:
    page = browser.new_page(user_agent=USER_AGENT)
    results: list[dict] = []
    now_ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    skipped = Counter()

    try:
        print("\n[Zoho] Opening careers page...")
        card_jobs = zoho_collect_job_links(page)
        rss_dates, rss_jobs = zoho_get_rss_feed(page)

        by_norm_url = {}
        for job in card_jobs + rss_jobs:
            norm = job["url"].split("?", 1)[0].rstrip("/")
            if norm not in by_norm_url:
                by_norm_url[norm] = job
            elif not by_norm_url[norm].get("country") and job.get("country"):
                by_norm_url[norm]["country"] = job["country"]
        jobs = list(by_norm_url.values())
        print(f"[Zoho] Current openings (careers page={len(card_jobs)}, combined unique={len(jobs)})")

        for index, job in enumerate(jobs, start=1):
            title = job["title"]
            url = job["url"]
            card_country = job["country"]
            preview = job["description_preview"]

            if url in known_urls:
                skipped["known"] += 1
                continue
            if not matches_target_role(title, role_patterns, save_all_roles):
                skipped["role"] += 1
                continue

            # Pre-check country if explicitly specified on card
            if card_country and "india" not in card_country.lower():
                skipped["country"] += 1
                continue

            norm_url = url.split("?", 1)[0].rstrip("/")
            posted_date = rss_dates.get(norm_url) or zoho_extract_posted_date(preview)

            # Skip detail page immediately if known date is outside window
            if posted_date is not None and (posted_date < start_date or posted_date > end_date):
                skipped["date"] += 1
                continue

            print(f"[Zoho {index}/{len(jobs)}] Opening: {title}")
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=45000)
                page.wait_for_timeout(1500)
                ld = extract_json_ld(page)

                desc_el = page.locator("#cw-rich-description")
                description = (
                    clean_text(desc_el.inner_text(timeout=5000))
                    if desc_el.count()
                    else clean_text(ld.get("description") or preview)
                )
                body_text = clean_text(page.locator("body").inner_text(timeout=5000))

                if posted_date is None:
                    posted_date = (
                        parse_posting_date(ld.get("datePosted"))
                        or zoho_extract_posted_date(body_text)
                    )

                if posted_date is None:
                    if not include_undated_jobs:
                        skipped["undated"] += 1
                        continue
                elif posted_date < start_date or posted_date > end_date:
                    skipped["date"] += 1
                    continue

                raw_city = zoho_extract_city(description) or zoho_extract_city(preview) or zoho_extract_city(body_text)
                country, state, city, location = normalize_location_fields(
                    city=raw_city,
                    state="",
                    location=raw_city,
                    country=card_country or ("India" if raw_city else ""),
                )
                if country != "India":
                    skipped["country"] += 1
                    continue

                results.append(
                    _normalize_row(
                        {
                            "Company": "Zoho",
                            "Job_Title": title,
                            "Job_ID": extract_job_id("Zoho", url),
                            "Country": "India",
                            "State": state,
                            "City": city,
                            "Location": location,
                            "Posting_Date": posted_date.isoformat() if posted_date else "",
                            "Experience_Required": extract_experience(description or body_text, title),
                            "Job_Description": description,
                            "Job_URL": url,
                        }
                    )
                )
                print("  Collected:", title, "|", location or "India")
            except Exception as error:
                print(f"  [Zoho] Failed to open {url}: {error}")
        if skipped:
            print(f"[Zoho] Skipped summary: {dict(skipped)}")
    finally:
        page.close()

    return results


# --------------------------------------------------------------------- CLI --
def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Scrape India jobs from Accenture, Wipro, Infosys, and Zoho; sync CSV and SQLite stores."
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_CONFIG_PATH,
        help="Path to JSON configuration file (default: config.json).",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=None,
        help="Override date_filter.last_n_days (e.g. 7 or 30).",
    )
    parser.add_argument(
        "--start-date",
        type=str,
        default=None,
        help="Override start date (YYYY-MM-DD).",
    )
    parser.add_argument(
        "--end-date",
        type=str,
        default=None,
        help="Override end date (YYYY-MM-DD).",
    )
    parser.add_argument(
        "--roles",
        nargs="+",
        default=None,
        help="Override target roles list.",
    )
    parser.add_argument(
        "--all-roles",
        action="store_true",
        help="Save all India jobs in the date window regardless of role filter.",
    )
    parser.add_argument(
        "--companies",
        nargs="+",
        choices=["accenture", "wipro", "infosys", "zoho"],
        default=None,
        help="Run only the selected company scrapers.",
    )
    parser.add_argument(
        "--headless",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Run Chromium headless (--headless) or visible (--no-headless).",
    )
    parser.add_argument(
        "--repair-only",
        action="store_true",
        help="Only repair/sync existing CSV and SQLite files without scraping.",
    )
    return parser


def apply_cli_overrides(config: dict, args: argparse.Namespace) -> dict:
    if args.days is not None:
        config["date_filter"]["last_n_days"] = args.days
        config["date_filter"]["start_date"] = ""
        config["date_filter"]["end_date"] = ""
    if args.start_date is not None:
        config["date_filter"]["start_date"] = args.start_date
    if args.end_date is not None:
        config["date_filter"]["end_date"] = args.end_date
    if args.roles is not None:
        config["roles"] = args.roles
    if args.all_roles:
        config["save_all_roles"] = True
    if args.companies is not None:
        selected = set(args.companies)
        for name in config["companies"]:
            config["companies"][name] = name in selected
    if args.headless is not None:
        config["limits"]["headless"] = args.headless
        config["limits"]["infosys_headless"] = args.headless
    return config


def main() -> None:
    parser = build_arg_parser()
    args = parser.parse_args()
    config = apply_cli_overrides(load_config(args.config), args)

    start_date, end_date = resolve_date_window(config)
    save_all_roles = bool(config.get("save_all_roles", False))
    role_patterns = compile_role_patterns(config.get("roles", []))
    include_undated_jobs = bool(config.get("include_undated_jobs", False))
    companies_cfg = config.get("companies", {})
    limits_cfg = config.get("limits", {})
    output_cfg = config.get("output", {})

    output_dir = resolve_path(output_cfg.get("dir", "output"))
    csv_path = output_dir / output_cfg.get("csv_file", "india_jobs_all.csv")
    db_path = output_dir / output_cfg.get("db_file", "india_jobs_all.db")
    diag_dir = resolve_path(output_cfg.get("infosys_diagnostics_dir", "output/infosys_diagnostics"))

    legacy_infosys_csv = output_dir / "infosys_jobs_data.csv"
    total_repaired, repaired_csv = repair_and_sync_stores(
        csv_path,
        db_path,
        extra_csv_paths=[legacy_infosys_csv],
        fix_extra_stores=True,
    )
    print(f"Synced & verified store: {total_repaired} existing jobs in {db_path.name} / {repaired_csv.name}")

    if args.repair_only:
        return

    known_urls = load_known_urls(csv_path, db_path)
    print(f"Posting window : {start_date.isoformat()} -> {end_date.isoformat()}")
    print(f"Roles          : {'ALL ROLES' if save_all_roles else ', '.join(role_patterns.keys())}")
    print(f"Already stored : {len(known_urls)} jobs")

    collected: list[dict] = []
    headless = bool(limits_cfg.get("headless", True))
    infosys_headless = bool(limits_cfg.get("infosys_headless", False))
    accenture_page_size = int(limits_cfg.get("accenture_page_size", 500))
    max_wipro_pages = int(limits_cfg.get("max_wipro_pages", 5))
    max_infosys_pages = int(limits_cfg.get("max_infosys_pages", 5))

    def _run_infosys_session(playwright_instance) -> list[dict]:
        # Infosys (Akamai WAF) frequently blocks HeadlessChrome with 403; use
        # infosys_headless (default False) and fall back to visible browser if needed.
        attempts_cfg = [(infosys_headless, None)]
        if infosys_headless:
            attempts_cfg.append((False, None))
        for hl, ch in attempts_cfg:
            launch_kwargs = {
                "headless": hl,
                "args": ["--disable-blink-features=AutomationControlled"],
            }
            if ch:
                launch_kwargs["channel"] = ch
            inf_browser = playwright_instance.chromium.launch(**launch_kwargs)
            try:
                rows = scrape_infosys(
                    inf_browser,
                    start_date,
                    end_date,
                    known_urls,
                    role_patterns,
                    save_all_roles,
                    max_infosys_pages,
                    diag_dir,
                )
                if rows or not hl:
                    return rows
            finally:
                inf_browser.close()
        return []

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            headless=headless,
            args=["--disable-blink-features=AutomationControlled"],
        )
        try:
            runners = []
            if companies_cfg.get("accenture", True):
                runners.append(
                    (
                        "Accenture",
                        lambda: scrape_accenture(
                            browser,
                            start_date,
                            end_date,
                            known_urls,
                            role_patterns,
                            save_all_roles,
                            accenture_page_size,
                        ),
                    )
                )
            if companies_cfg.get("wipro", True):
                runners.append(
                    (
                        "Wipro",
                        lambda: scrape_wipro(
                            browser,
                            start_date,
                            end_date,
                            known_urls,
                            role_patterns,
                            save_all_roles,
                            max_wipro_pages,
                        ),
                    )
                )
            if companies_cfg.get("zoho", True):
                runners.append(
                    (
                        "Zoho",
                        lambda: scrape_zoho(
                            browser,
                            start_date,
                            end_date,
                            known_urls,
                            role_patterns,
                            save_all_roles,
                            include_undated_jobs,
                        ),
                    )
                )

            for name, runner in runners:
                try:
                    rows = runner()
                    print(f"[{name}] new jobs scraped: {len(rows)}")
                    collected.extend(rows)
                    known_urls.update(r["Job_URL"] for r in rows if r.get("Job_URL"))
                except Exception as error:
                    print(f"[{name}] FAILED: {error}")
        finally:
            browser.close()

        if companies_cfg.get("infosys", True):
            try:
                rows = _run_infosys_session(playwright)
                print(f"[Infosys] new jobs scraped: {len(rows)}")
                collected.extend(rows)
                known_urls.update(r["Job_URL"] for r in rows if r.get("Job_URL"))
            except Exception as error:
                print(f"[Infosys] FAILED: {error}")

    new_rows, csv_target = save_new_jobs(collected, csv_path, db_path)

    with open_db(db_path) as conn:
        total = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
        by_company = conn.execute(
            "SELECT Company, COUNT(*) FROM jobs GROUP BY Company ORDER BY COUNT(*) DESC"
        ).fetchall()

    print("\n-----------------------------")
    print(f"New jobs added : {len(new_rows)}")
    print(f"Total in DB    : {total} {dict(by_company)}")
    print(f"CSV            : {csv_target}")
    print(f"SQLite         : {db_path}")
    if new_rows:
        preview = pd.DataFrame(new_rows)[
            ["Company", "Job_Title", "Location", "Posting_Date", "Experience_Required"]
        ]
        print(preview.head(20).to_string(index=False))
        if len(new_rows) > 20:
            print(f"... showing 20 of {len(new_rows)} new jobs")
    print("-----------------------------")


if __name__ == "__main__":
    main()
