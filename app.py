
"""📊 Job Market Analytics — Streamlit dashboard for output/india_jobs_all.db.

Run with: streamlit run app.py
Optional: set JOBS_DB=/path/to/india_jobs_all.db (or .csv) to read a different file.
"""
from __future__ import annotations

import html
import os
import re
import sqlite3
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

HERE = Path(__file__).resolve().parent
DEFAULT_DB = HERE / "output" / "india_jobs_all.db"
SCRAPER_CANDIDATES = [
    HERE / "jobs_scraper.py",
]
PALETTE = ["#FF4B4B", "#0068C9", "#29B09D", "#FFAB00", "#6C5CE7", "#00B8D9", "#F97316", "#94A3B8"]
ALL_COUNTRIES = "All Countries"

EXPERIENCE_BANDS = [
    "0-2 yrs",
    "2-5 yrs",
    "5-10 yrs",
    "10+ yrs",
    "Not Specified",
]

# ------------------------------------------------------------ skills & cleanup ----
SKILLS = {  # name -> regex matched (case-insensitive) on Job_Title + Job_Description
    "Python": r"\bpython\b",
    "SQL": r"\bsql\b",
    "Java": r"\bjava\b",
    "Spark / PySpark": r"\b(?:py)?spark\b",
    "GenAI": r"\b(?:gen ?ai|generative ai)\b",
    "LLMs": r"\bllms?\b",
    "RAG": r"\brag\b",
    "Agentic AI": r"\bagentic\b",
    "Machine Learning": r"\bmachine learning\b",
    "Deep Learning": r"\bdeep learning\b",
    "NLP": r"\bnlp\b",
    "MLOps": r"\bmlops\b",
    "Databricks": r"\bdatabricks\b",
    "Snowflake": r"\bsnowflake\b",
    "Kafka": r"\bkafka\b",
    "ETL": r"\betl\b",
    "Power BI": r"\bpower\s*bi\b",
    "Tableau": r"\btableau\b",
    "Azure": r"\bazure\b",
    "AWS": r"\baws\b",
    "GCP": r"\bgcp\b",
    "Kubernetes": r"\bkubernetes\b",
    "Docker": r"\bdocker\b",
    "Terraform": r"\bterraform\b",
    "Spring Boot": r"\bspring\s*boot\b",
    "React / Angular": r"\b(?:react|angular)\b",
    "TensorFlow": r"\btensorflow\b",
    "PyTorch": r"\bpytorch\b",
}

_STATES = {
    "andhra pradesh", "assam", "bihar", "chandigarh", "chhattisgarh", "delhi", "goa",
    "gujarat", "haryana", "himachal pradesh", "jammu and kashmir", "jharkhand",
    "karnataka", "kerala", "madhya pradesh", "maharashtra", "odisha", "puducherry",
    "punjab", "rajasthan", "tamil nadu", "telangana", "uttar pradesh",
    "uttarakhand", "west bengal", "india",
}
_ALIASES = {
    "bangalore": "Bengaluru",
    "bengaluru": "Bengaluru",
    "gurgaon": "Gurugram",
    "gurugram": "Gurugram",
    "trivandrum": "Thiruvananthapuram",
    "mysore": "Mysuru",
    "mangalore": "Mangaluru",
    "hubli": "Hubballi",
    "vizag": "Visakhapatnam",
    "vishakapatnam": "Visakhapatnam",
    "bhubaneshwar": "Bhubaneswar",
}


def find_scraper_script() -> Path | None:
    for cand in SCRAPER_CANDIDATES:
        if cand.is_file():
            return cand
    return None


def clean_location(raw_location, raw_city="") -> str:
    """Normalize 'Hyderabad, Telangana; Pune, Maharashtra' -> 'Hyderabad / Pune'."""
    source = str(raw_city or "").strip() or str(raw_location or "").strip()
    cities: list[str] = []
    for part in re.split(r"[,;/|]", source):
        p = part.strip()
        if not p or p.lower() in _STATES:
            continue
        p = _ALIASES.get(p.lower(), p.title() if p.isupper() or p.islower() else p)
        if p not in cities:
            cities.append(p)
    return " / ".join(cities) if cities else "Unknown"


def classify_role_family(title) -> str:
    t = str(title or "").lower()
    if any(k in t for k in ("ai / ml", "ai/ml", "machine learning", "mlops", "ml engineer")):
        return "AI / ML Engineer"
    if any(k in t for k in ("gen ai", "genai", "ai native", "responsible ai", "physical ai", "ai engineer", "- ai", "llm", "agentic", "rag")):
        return "AI / GenAI Engineer"
    if "data" in t and ("engineer" in t or "platform" in t or "migration" in t or "integration" in t or "etl" in t or "ingestion" in t):
        return "Data Engineer"
    if "business" in t and "analyst" in t:
        return "Business Analyst"
    if "data" in t and "analyst" in t:
        return "Data Analyst"
    if "analyst" in t:
        return "Other Analyst"
    if any(k in t for k in ("cloud", "devops", "sre", "site reliability", "platform engineer", "infrastructure")):
        return "Cloud / DevOps Engineer"
    if any(k in t for k in ("software", "developer", "full stack", "fullstack", "backend", "frontend", ".net", "java", "sde")):
        return "Software Engineer"
    return "Other"


def parse_experience_band(raw) -> str:
    text = str(raw or "").strip()
    if not text:
        return "Not Specified"
    m = re.search(r"(\d+(?:\.\d+)?)", text)
    if not m:
        return "Not Specified"
    years = float(m.group(1))
    if years < 2:
        return "0-2 yrs"
    if years < 5:
        return "2-5 yrs"
    if years < 10:
        return "5-10 yrs"
    return "10+ yrs"


def highlight(text: str, skills: list[str]) -> str:
    safe = html.escape(text or "")
    for s in skills:
        safe = re.sub(
            f"({SKILLS[s]})",
            r'<mark style="background:#FDE68A;padding:0 3px;border-radius:4px">\1</mark>',
            safe,
            flags=re.I,
        )
    return safe


def skill_snippet(text: str, skill: str | None, width: int = 110) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    m = re.search(SKILLS[skill], text, flags=re.I) if skill else None
    if not m:
        return text[: width * 2] + ("…" if len(text) > width * 2 else "")
    a, b = max(0, m.start() - width), min(len(text), m.end() + width)
    return ("…" if a else "") + text[a:b] + ("…" if b < len(text) else "")


# ---------------------------------------------------------------- data loading ----
def find_source() -> tuple[Path | None, list[Path]]:
    env = os.environ.get("JOBS_DB")
    cands = [Path(env).expanduser()] if env else [DEFAULT_DB]
    if not env:
        cands += [
            HERE / "output" / "india_jobs_all.csv",
            HERE / "output" / "all_companies_jobs.db",
            HERE / "output" / "all_companies_jobs.csv",
        ]
    for c in cands:
        if c.is_file():
            return c.resolve(), cands
    return None, cands


@st.cache_data(show_spinner="Reading jobs…")
def load_jobs(path: str, mtime: float) -> pd.DataFrame:  # mtime busts cache on file change
    if path.lower().endswith(".csv"):
        df = pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8-sig")
    else:
        with sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True) as con:
            df = pd.read_sql('SELECT * FROM "jobs"', con)

    for col in ("Company", "Job_Title", "Job_ID", "Country", "State", "City", "Location", "Posting_Date", "Experience_Required", "Job_Description", "Job_URL"):
        if col not in df:
            df[col] = ""

    df["Posting_Date"] = pd.to_datetime(df["Posting_Date"], errors="coerce")
    df["Location_Clean"] = [
        clean_location(loc, city) for loc, city in zip(df["Location"], df["City"])
    ]
    df["Role_Family"] = df["Job_Title"].map(classify_role_family)
    df["Experience_Band"] = df["Experience_Required"].map(parse_experience_band)
    hay = df["Job_Title"].fillna("") + " " + df["Job_Description"].fillna("")
    for name, pat in SKILLS.items():
        df[f"sk_{name}"] = hay.str.contains(pat, case=False, regex=True)
    return df


def table_schema(path: Path) -> str:
    if path.suffix.lower() == ".csv":
        cols = pd.read_csv(path, nrows=0, encoding="utf-8-sig").columns
        return "-- CSV columns\n" + "\n".join(f"  {c}" for c in cols)
    with sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True) as con:
        row = con.execute("SELECT sql FROM sqlite_master WHERE name = 'jobs'").fetchone()
    return row[0] if row else "-- table not found"


def run_scraper(repair_only: bool = False) -> None:
    """Run the scraper, keep its log, and clear cached dashboard data."""
    script = find_scraper_script()
    if script is None:
        st.session_state["scrape_log"] = "No scraper script found next to app.py."
        st.session_state["scrape_ok"] = False
        return

    s = st.session_state
    cmd = [sys.executable, str(script)]
    if repair_only:
        cmd.append("--repair-only")
    else:
        days = int(s.get("run_days", 7))
        cmd.extend(["--days", str(days)])
        comps = s.get("run_companies") or []
        if comps and len(comps) < 4:
            cmd.append("--companies")
            cmd.extend(comps)
    try:
        r = subprocess.run(cmd, cwd=HERE, capture_output=True, text=True, timeout=900)
        s["scrape_log"] = (r.stdout + ("\n" + r.stderr if r.stderr else "")).strip()
        s["scrape_ok"] = r.returncode == 0
    except Exception as exc:  # noqa: BLE001
        s["scrape_log"], s["scrape_ok"] = f"Could not run {script.name}: {exc}", False
    st.cache_data.clear()


def run_controls() -> None:
    """Sidebar controls for running the merged scraper."""
    script = find_scraper_script()
    if script is None:
        st.caption("No scraper script found next to app.py — showing existing output only.")
        return

    with st.expander(f"Run Scraper ({script.name})", expanded=False):
        st.number_input("Lookback Days (--days)", min_value=1, max_value=90, value=7, key="run_days")
        st.multiselect(
            "Companies",
            ["accenture", "wipro", "infosys", "zoho"],
            default=["accenture", "wipro", "infosys", "zoho"],
            key="run_companies",
        )
        b1, b2 = st.columns(2)
        b1.button(
            "▶ Scrape",
            on_click=run_scraper,
            kwargs={"repair_only": False},
            use_container_width=True,
            type="primary",
            help=f"Runs {script.name} --days N",
        )
        b2.button(
            "🛠 Sync DB",
            on_click=run_scraper,
            kwargs={"repair_only": True},
            use_container_width=True,
            help="Runs --repair-only to sync CSV and SQLite",
        )
        if st.session_state.get("scrape_log"):
            ok = st.session_state.get("scrape_ok")
            (st.success if ok else st.error)(f"{script.name} finished" if ok else f"{script.name} failed")
            st.code(st.session_state["scrape_log"][-4000:])


# ----------------------------------------------------------------- page + style ----
st.set_page_config(page_title="Job Market Analytics · Streamlit", page_icon="📊", layout="wide")
st.markdown(
    """
<style>
:root{--ink:#17191C;--muted:#69707D;--line:#E5E8EC;--canvas:#F4F6F8;--red:#D94848;--blue:#1769AA;}
html,body,[class*="css"]{font-family:"Segoe UI",Aptos,system-ui,sans-serif;color:var(--ink);}
.stApp{background:var(--canvas);}
header[data-testid="stHeader"],#MainMenu,[data-testid="stToolbar"]{display:none!important;}
section[data-testid="stSidebar"]{background:#F9FAFB;border-right:1px solid var(--line);width:290px!important;}
section[data-testid="stSidebar"]>div{padding-top:1.1rem!important;}
[data-testid="stAppViewContainer"]>.main{padding-top:1.15rem!important;}
.block-container{max-width:1440px;padding:1.1rem 2rem 3rem!important;}
[data-testid="stMetric"]{background:#fff;border:1px solid var(--line);border-radius:8px;padding:12px 14px;min-height:112px;box-shadow:0 1px 2px rgba(20,29,38,.025);}
[data-testid="stMetricLabel"]{font-size:.78rem;color:var(--muted);font-weight:650;}
[data-testid="stMetricValue"]{font-size:1.75rem;font-weight:750;color:var(--ink);}
[data-testid="stMetricDelta"]{font-size:.72rem;}
[data-testid="stVerticalBlockBorderWrapper"]{background:#fff;border:1px solid var(--line)!important;border-radius:8px!important;box-shadow:0 1px 2px rgba(20,29,38,.025);padding:12px 12px 8px!important;}
[data-testid="stDataFrame"]{border:1px solid var(--line);border-radius:6px;overflow:hidden;}
[data-testid="stTable"]{border-radius:6px;}
[data-testid="stTabs"]{margin-top:.25rem;}
[data-testid="stTabs"] [role="tablist"]{border-bottom:1px solid var(--line);gap:.25rem;}
[data-testid="stTabs"] [role="tab"]{height:42px;font-weight:650;color:var(--muted);border-radius:6px 6px 0 0;padding:0 14px;}
[data-testid="stTabs"] [aria-selected="true"]{color:var(--red);border-bottom:3px solid var(--red);}
section[data-testid="stSidebar"] [data-testid="stVerticalBlockBorderWrapper"]{background:#fff;padding:10px!important;}
.chart-title{font-size:.92rem;font-weight:700;margin:0;letter-spacing:0;}
.chart-sub{font-size:.74rem;color:var(--muted);margin:.15rem 0 .25rem 0;}
.chip{display:inline-block;font-size:.72rem;font-weight:650;padding:2px 8px;border-radius:5px;background:#FFF1F1;color:#B83232;border:1px solid #FFD9D9;margin:0 4px 4px 0;}
.chip-blue{background:#EEF5FF;color:#1769AA;border-color:#D6E6FA;border-radius:999px;}
.chip-gray{background:#F1F5F9;color:#334155;border-color:#CBD5E1;}
.mono{font-family:"Cascadia Mono",ui-monospace,monospace;}
button[kind="primary"]{background:var(--red)!important;border-color:var(--red)!important;border-radius:6px!important;}
[data-testid="stPills"] button{border-radius:6px!important;}
@media(max-width:768px){.block-container{padding:1rem!important;}section[data-testid="stSidebar"]{width:17rem!important;} [data-testid="stMetric"]{min-height:96px;}}
</style>
""",
    unsafe_allow_html=True,
)


def chart_header(title: str, sub: str) -> None:
    st.markdown(f'<p class="chart-title">{title}</p><p class="chart-sub">{sub}</p>', unsafe_allow_html=True)


def style_fig(fig: go.Figure, height: int = 300) -> go.Figure:
    fig.update_layout(
        height=height,
        margin=dict(l=8, r=8, t=8, b=8),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        showlegend=False,
        font=dict(family="Inter, system-ui, sans-serif", size=12, color="#0E1117"),
    )
    fig.update_xaxes(gridcolor="#E6EAF1", zeroline=False)
    fig.update_yaxes(gridcolor="#E6EAF1", zeroline=False)
    return fig


NOBAR = {"displayModeBar": False}

# ------------------------------------------------------------------- load data ----
DB_PATH, _searched = find_source()
if DB_PATH is None:
    with st.sidebar:
        run_controls()
    st.title("📊 Job Market Analytics")
    st.info("No jobs database found. Expected `output/india_jobs_all.db`, or set `JOBS_DB`.")
    st.markdown("Looked in:\n" + "\n".join(f"- `{p}`" for p in _searched))
    st.stop()

raw = load_jobs(str(DB_PATH), DB_PATH.stat().st_mtime)
if raw.empty:
    with st.sidebar:
        run_controls()
    st.title("📊 Job Market Analytics")
    st.warning("The database currently has 0 jobs. Use the sidebar **Scrape** control to collect postings.")
    st.stop()

all_companies = sorted(c for c in raw["Company"].dropna().unique() if str(c).strip())
countries = [ALL_COUNTRIES] + sorted(c for c in raw["Country"].dropna().unique() if str(c).strip())
loc_order = raw["Location_Clean"].value_counts().index.tolist()
role_order = raw["Role_Family"].value_counts().index.tolist()
exp_order = [b for b in EXPERIENCE_BANDS if b in set(raw["Experience_Band"])]
valid_posting_dates = raw["Posting_Date"].dropna()
date_min = valid_posting_dates.min().date() if not valid_posting_dates.empty else None
date_max = valid_posting_dates.max().date() if not valid_posting_dates.empty else None


def clamp_date(value: object) -> date | None:
    if date_min is None or date_max is None:
        return None
    if isinstance(value, datetime):
        value = value.date()
    if not isinstance(value, date):
        return None
    return min(max(value, date_min), date_max)


# ---------------------------------------------------------------- session state ----
ss = st.session_state
ss.setdefault("f_dedup", True)
ss.setdefault("f_kw", "")
ss.setdefault("f_country", ALL_COUNTRIES)
ss.setdefault("f_comp", [])
ss.setdefault("f_locs", [])
ss.setdefault("f_roles", [])
ss.setdefault("f_exp", [])
ss.setdefault("skill_pills", [])
ss.setdefault("skill_mode", "Any (OR)")
ss.setdefault("table_q", "")
ss.setdefault("jd_open", None)
ss.setdefault("trend_by_company", False)
previous_calendar_range = ss.get("f_calendar_range")
calendar_default_start = (
    previous_calendar_range[0]
    if isinstance(previous_calendar_range, (tuple, list)) and len(previous_calendar_range) == 2
    else date_min
)
calendar_default_end = (
    previous_calendar_range[1]
    if isinstance(previous_calendar_range, (tuple, list)) and len(previous_calendar_range) == 2
    else date_max
)
ss.setdefault("f_start_date", calendar_default_start or date_min)
ss.setdefault("f_end_date", calendar_default_end or date_max)

# Keep saved filter selections valid if DB refreshes
ss["f_comp"] = [c for c in ss["f_comp"] if c in all_companies]
ss["f_locs"] = [x for x in ss["f_locs"] if x in loc_order]
ss["f_roles"] = [r for r in ss["f_roles"] if r in role_order]
ss["f_exp"] = [e for e in ss["f_exp"] if e in exp_order]
if ss["f_country"] not in countries:
    ss["f_country"] = ALL_COUNTRIES
if date_min is not None and date_max is not None:
    ss["f_start_date"] = clamp_date(ss.get("f_start_date")) or date_min
    ss["f_end_date"] = clamp_date(ss.get("f_end_date")) or date_max
else:
    ss["f_start_date"] = None
    ss["f_end_date"] = None


def reset_filters() -> None:
    ss.update(
        f_dedup=True,
        f_kw="",
        f_country=ALL_COUNTRIES,
        f_comp=[],
        f_locs=[],
        f_roles=[],
        f_exp=[],
        skill_pills=[],
        table_q="",
        f_start_date=date_min,
        f_end_date=date_max,
    )


def _toggle_list_item(state_key: str, value: str) -> None:
    cur = list(ss.get(state_key, []))
    if value in cur:
        cur.remove(value)
    else:
        cur.append(value)
    ss[state_key] = cur


def on_timeline_click() -> None:
    pts = (ss.get("chart_timeline") or {}).get("selection", {}).get("points", [])
    if pts:
        raw_x = str(pts[0].get("x", ""))[:10]
        try:
            picked = date.fromisoformat(raw_x)
        except ValueError:
            return
        clamped = clamp_date(picked)
        if clamped is not None:
            ss["f_start_date"] = clamped
            ss["f_end_date"] = clamped


def on_city_click() -> None:
    for p in (ss.get("chart_city") or {}).get("selection", {}).get("points", []):
        city = p.get("y")
        if city in loc_order:
            _toggle_list_item("f_locs", city)


def on_company_click() -> None:
    for p in (ss.get("chart_company") or {}).get("selection", {}).get("points", []):
        comp = p.get("y")
        if comp in all_companies:
            _toggle_list_item("f_comp", comp)


def on_role_click() -> None:
    for p in (ss.get("chart_role") or {}).get("selection", {}).get("points", []):
        role = p.get("label") or p.get("y")
        if role in role_order:
            _toggle_list_item("f_roles", role)


def on_exp_click() -> None:
    for p in (ss.get("chart_exp") or {}).get("selection", {}).get("points", []):
        band = p.get("y")
        if band in exp_order:
            _toggle_list_item("f_exp", band)


def on_skill_click() -> None:
    pts = (ss.get("chart_skill") or {}).get("selection", {}).get("points", [])
    if pts and pts[0].get("y") in SKILLS:
        _toggle_list_item("skill_pills", pts[0]["y"])


def resolve_active_date_bounds() -> tuple[date | None, date | None, str]:
    """Compute inclusive (start_date, end_date, human_label) from the date filter state."""
    if date_min is None or date_max is None:
        return None, None, "No valid posting dates"

    start_date = clamp_date(ss.get("f_start_date"))
    end_date = clamp_date(ss.get("f_end_date"))
    if start_date is None or end_date is None:
        return None, None, "Select a start and end date"
    if start_date > end_date:
        start_date, end_date = end_date, start_date
    if start_date == date_min and end_date == date_max:
        return None, None, f"All dates ({date_min.isoformat()} → {date_max.isoformat()})"
    label = (
        f"Single date: {start_date.isoformat()}"
        if start_date == end_date
        else f"{start_date.isoformat()} → {end_date.isoformat()}"
    )
    return start_date, end_date, label


# --------------------------------------------------------------------- sidebar ----
with st.sidebar:
    with st.container(border=True):
        st.caption("DATA SOURCE · 🟢 Active")
        st.code(f"🗄️ {DB_PATH.name}" + ("" if DB_PATH.suffix == ".csv" else " → jobs"), language=None)
        st.toggle("Deduplicate by `Job_URL`", key="f_dedup")
        c1, c2 = st.columns(2)
        c1.button("↻ Refresh DB", on_click=st.cache_data.clear, use_container_width=True)
        c2.button("Reset Filters", on_click=reset_filters, use_container_width=True, key="sb_reset")
        run_controls()

    st.text_input("Keyword / Skill Search", key="f_kw", placeholder="e.g. GenAI, Python, RAG, Accenture...")
    st.selectbox("Country (`Country`)", countries, key="f_country")
    with st.expander("View `jobs` Table Schema"):
        st.code(table_schema(DB_PATH), language="sql")


# --------------------------------------------------------------------- header ----
active_filters_count = sum([
    ss["f_start_date"] != date_min or ss["f_end_date"] != date_max,
    bool(ss["f_kw"].strip()),
    ss["f_country"] != ALL_COUNTRIES,
    bool(ss["f_comp"]),
    bool(ss["f_locs"]),
    bool(ss["f_roles"]),
    bool(ss["f_exp"]),
    bool(ss["skill_pills"]),
])

t1, t2 = st.columns([5, 1])
with t1:
    st.markdown(
        "<div style='font-size:.72rem;font-weight:750;letter-spacing:.08em;text-transform:uppercase;color:#D94848;margin:.15rem 0 .35rem'>India Hiring Intelligence</div>",
        unsafe_allow_html=True,
    )
    st.markdown("<h1 style='font-size:2rem;line-height:1.15;margin:0 0 .35rem;font-weight:780'>Job Market Analytics</h1>", unsafe_allow_html=True)
    st.caption(f"Live market intelligence from `{DB_PATH.name}` · {len(raw):,} total stored postings")
with t2:
    if active_filters_count:
        st.markdown(
            f"<div style='text-align:right;padding-top:2rem'>🟡 <b>{active_filters_count} Filter(s) Active</b></div>",
            unsafe_allow_html=True,
        )
    else:
        st.markdown(
            "<div style='text-align:right;padding-top:2rem'>🟢 <b>All Data</b></div>",
            unsafe_allow_html=True,
        )


# ------------------------------------------------------ Redesigned Filter Bar ----
with st.container(border=True):
    d_head_l, d_head_r = st.columns([3, 2])
    d_head_l.markdown("**Filter Jobs by Posting Date**")
    if date_min is not None and date_max is not None:
        rc1, rc2, rc3 = st.columns([1.5, 1.5, 2])
        rc1.date_input(
            "From",
            min_value=date_min,
            max_value=date_max,
            key="f_start_date",
        )
        rc2.date_input(
            "To",
            min_value=date_min,
            max_value=date_max,
            key="f_end_date",
        )
        rc3.markdown("<div style='height:1.85rem'></div>", unsafe_allow_html=True)
        rc3.caption("Choose the same date in both calendars for a single day.")
    else:
        st.caption("Date filter unavailable: no valid posting dates were found.")

    filter_start, filter_end, date_summary = resolve_active_date_bounds()
    d_head_r.markdown(
        f"<div style='text-align:right;font-size:.8rem;color:#69707D'>📅 {date_summary}</div>",
        unsafe_allow_html=True,
    )
    if date_min is not None and date_max is not None and (filter_start is None) != (filter_end is None):
        st.info("Select both a start date and an end date in the calendar.")
        st.stop()

    st.divider()
    fc1, fc2, fc3, fc4, fc5 = st.columns([1.6, 1.6, 1.4, 1.8, 1])
    fc1.multiselect("Company", all_companies, key="f_comp", placeholder="All Companies")
    fc2.multiselect("Role Family", role_order, key="f_roles", placeholder="All Roles")
    fc3.multiselect("Experience", exp_order, key="f_exp", placeholder="All Levels")
    fc4.multiselect("Location", loc_order, key="f_locs", placeholder="All Places")
    fc5.markdown("<div style='height:1.65rem'></div>", unsafe_allow_html=True)
    fc5.button("Reset All", on_click=reset_filters, use_container_width=True, key="main_reset")


# ------------------------------------------------------------------- filtering ----
base = raw.drop_duplicates("Job_URL") if ss["f_dedup"] else raw


def apply_filters(
    df: pd.DataFrame,
    with_locations: bool = True,
    with_companies: bool = True,
    with_roles: bool = True,
    with_exp: bool = True,
) -> pd.DataFrame:
    if filter_start is not None and filter_end is not None:
        posting_dates = df["Posting_Date"].dt.date
        df = df[posting_dates.notna() & (posting_dates >= filter_start) & (posting_dates <= filter_end)]
    if ss["f_country"] != ALL_COUNTRIES:
        df = df[df["Country"] == ss["f_country"]]
    if with_companies and ss["f_comp"]:
        df = df[df["Company"].isin(ss["f_comp"])]
    if with_roles and ss["f_roles"]:
        df = df[df["Role_Family"].isin(ss["f_roles"])]
    if with_exp and ss["f_exp"]:
        df = df[df["Experience_Band"].isin(ss["f_exp"])]
    if with_locations and ss["f_locs"]:
        df = df[df["Location_Clean"].isin(ss["f_locs"])]
    kw = ss["f_kw"].strip().lower()
    if kw:
        hay = (
            df["Job_Title"] + " " + df["Company"] + " " + df["Location"] + " " + df["Job_Description"]
        ).str.lower()
        df = df[hay.str.contains(kw, regex=False)]
    return df


filtered = apply_filters(base)
filtered_any_loc = apply_filters(base, with_locations=False)

if filtered.empty:
    st.warning("No jobs match the current filters. Try another posting date or clear a filter.")
    st.button("↺ Reset All Filters", on_click=reset_filters, type="primary")
    st.stop()

# ------------------------------------------------------------------------ KPIs ----
n, n_comp = len(filtered), filtered["Company"].nunique()
hubs = filtered["Location_Clean"].value_counts()
latest = filtered["Posting_Date"].max()
latest_n = int((filtered["Posting_Date"] == latest).sum()) if pd.notna(latest) else 0
dups_hidden = len(raw) - len(base)
top_role = filtered["Role_Family"].value_counts()

k1, k2, k3, k4 = st.columns(4)
k1.metric(
    "Total Unique Jobs" if ss["f_dedup"] else "Total Jobs",
    f"{n:,}",
    f"{n / max(len(base), 1):.0%} of {'unique' if ss['f_dedup'] else 'raw'} ({len(base):,})",
    delta_color="off",
    help=f"Deduplicated on Job_URL ({dups_hidden} dupes hidden)" if ss["f_dedup"] else "Raw rows",
)
k2.metric("Active Companies", n_comp, f"{n / max(n_comp, 1):.1f} jobs/co · top role: {top_role.index[0]}", delta_color="off")
k3.metric("Top Hiring Hub", hubs.index[0], f"{hubs.iloc[0] / n:.0%} ({hubs.iloc[0]:,})", delta_color="off")
k4.metric(
    "Latest Posting Date",
    latest.strftime("%Y-%m-%d") if pd.notna(latest) else "—",
    f"{latest_n:,} posted on that day",
    delta_color="off",
)

st.write("")
tab_overview, tab_skills, tab_compare = st.tabs([
    "📊 Market Overview",
    "🧠 Skills & JD Intelligence",
    "🏢 Company & Data Health",
])


# ---------------------------------------------------------- JD popup (st.dialog) ----
@st.dialog("Job Description", width="large")
def show_jd(job: pd.Series) -> None:
    date_txt = job["Posting_Date"].strftime("%Y-%m-%d") if pd.notna(job["Posting_Date"]) else "—"
    exp_txt = str(job.get("Experience_Required") or "").strip() or "Not Specified"
    id_txt = str(job.get("Job_ID") or "").strip() or "—"
    st.markdown(
        f'<span class="chip">{html.escape(str(job["Company"]).upper())}</span>'
        f'<span class="chip chip-gray">ID: {html.escape(id_txt)}</span>'
        f'<span class="chip chip-gray">Exp: {html.escape(exp_txt)}</span>'
        f'<span class="mono" style="font-size:.75rem;color:#555867">Posted: {date_txt}</span>',
        unsafe_allow_html=True,
    )
    st.subheader(job["Job_Title"])
    st.caption(f"📍 {job['Location']}, {job['Country']}")
    stack = [s for s in SKILLS if job[f"sk_{s}"]]
    st.markdown("**Detected Tech Stack**")
    st.markdown(
        "".join(f'<span class="chip chip-blue">{s}</span>' for s in stack) or "_No tracked skills matched_",
        unsafe_allow_html=True,
    )
    st.markdown("**Full Job_Description**")
    st.markdown(
        f'<div style="white-space:pre-line;max-height:360px;overflow:auto;background:#F8F9FB;'
        f'border:1px solid #E6EAF1;border-radius:12px;padding:14px;font-size:.88rem;line-height:1.55">'
        f'{highlight(job["Job_Description"], stack)}</div>',
        unsafe_allow_html=True,
    )
    if job["Job_URL"]:
        st.link_button("Open Career URL ↗", job["Job_URL"], type="primary")


# ============================================================= TAB 1: OVERVIEW ====
with tab_overview:
    r1a, r1b = st.columns(2)

    with r1a, st.container(border=True):
        th1, th2 = st.columns([3, 1.3])
        with th1:
            chart_header("Job Postings Over Time", "Click any date point to inspect that single day")
        with th2:
            st.toggle("By Company", key="trend_by_company")

        d = filtered.dropna(subset=["Posting_Date"]).copy()
        d["Day"] = d["Posting_Date"].dt.date.astype(str)
        fig = go.Figure()
        if ss["trend_by_company"]:
            for idx, comp_name in enumerate(filtered["Company"].value_counts().index.tolist()):
                sub = d[d["Company"] == comp_name].groupby("Day").size().reset_index(name="Jobs").sort_values("Day")
                fig.add_trace(
                    go.Scatter(
                        x=sub["Day"],
                        y=sub["Jobs"],
                        mode="lines+markers",
                        name=comp_name,
                        line=dict(color=PALETTE[idx % len(PALETTE)], width=2.5),
                        marker=dict(size=7),
                        hovertemplate=f"{comp_name} · %{{x}}<br>%{{y}} jobs<extra></extra>",
                    )
                )
            fig = style_fig(fig).update_layout(showlegend=True, legend=dict(orientation="h", y=1.12))
        else:
            daily = d.groupby("Day").size().reset_index(name="Jobs").sort_values("Day")
            fig.add_trace(
                go.Scatter(
                    x=daily["Day"],
                    y=daily["Jobs"],
                    mode="lines+markers",
                    line=dict(color="#FF4B4B", width=3),
                    marker=dict(size=9),
                    fill="tozeroy",
                    fillcolor="rgba(255,75,75,0.10)",
                    hovertemplate="%{x}<br>%{y} jobs<extra></extra>",
                )
            )
            fig = style_fig(fig)
        fig.update_xaxes(type="category")
        st.plotly_chart(
            fig,
            use_container_width=True,
            key="chart_timeline",
            on_select=on_timeline_click,
            selection_mode="points",
            config=NOBAR,
        )

    with r1b, st.container(border=True):
        chart_header("Top Hiring Locations", "Click a bar to toggle that location filter")
        city = filtered_any_loc["Location_Clean"].value_counts().head(10).iloc[::-1]
        colors = ["#FF4B4B" if c in ss["f_locs"] else "#0068C9" for c in city.index]
        fig = go.Figure(
            go.Bar(
                x=city.values,
                y=city.index,
                orientation="h",
                marker_color=colors,
                hovertemplate="%{y}: %{x} jobs<extra></extra>",
            )
        )
        fig.update_traces(selected=dict(marker=dict(opacity=1)), unselected=dict(marker=dict(opacity=1)))
        st.plotly_chart(
            style_fig(fig),
            use_container_width=True,
            key="chart_city",
            on_select=on_city_click,
            selection_mode="points",
            config=NOBAR,
        )

    r2a, r2b = st.columns(2)

    with r2a, st.container(border=True):
        chart_header("Jobs by Company", "Click a bar to toggle company filter")
        comp = filtered["Company"].value_counts().iloc[::-1]
        comp_colors = ["#FF4B4B" if c in ss["f_comp"] else "#29B09D" for c in comp.index]
        fig = go.Figure(
            go.Bar(
                x=comp.values,
                y=comp.index,
                orientation="h",
                marker_color=comp_colors,
                hovertemplate="%{y}: %{x} jobs<extra></extra>",
            )
        )
        fig.update_traces(selected=dict(marker=dict(opacity=1)), unselected=dict(marker=dict(opacity=1)))
        st.plotly_chart(
            style_fig(fig),
            use_container_width=True,
            key="chart_company",
            on_select=on_company_click,
            selection_mode="points",
            config=NOBAR,
        )

    with r2b, st.container(border=True):
        chart_header("Role Family Distribution", "Click a slice to toggle role family filter")
        fam = filtered["Role_Family"].value_counts()
        fig = go.Figure(
            go.Pie(
                labels=fam.index,
                values=fam.values,
                hole=0.6,
                sort=False,
                textinfo="percent",
                marker=dict(colors=PALETTE, line=dict(color="#fff", width=2)),
            )
        )
        st.plotly_chart(
            style_fig(fig).update_layout(showlegend=True),
            use_container_width=True,
            key="chart_role",
            on_select=on_role_click,
            selection_mode="points",
            config=NOBAR,
        )

    r3a, r3b = st.columns(2)

    with r3a, st.container(border=True):
        chart_header("Experience Required Distribution", "Click a band to toggle experience filter")
        exp_counts = (
            filtered["Experience_Band"]
            .value_counts()
            .reindex([b for b in EXPERIENCE_BANDS if b in set(filtered["Experience_Band"])])
            .dropna()
            .iloc[::-1]
        )
        exp_colors = ["#FF4B4B" if b in ss["f_exp"] else "#6C5CE7" for b in exp_counts.index]
        fig = go.Figure(
            go.Bar(
                x=exp_counts.values,
                y=exp_counts.index,
                orientation="h",
                marker_color=exp_colors,
                hovertemplate="%{y}: %{x} jobs<extra></extra>",
            )
        )
        fig.update_traces(selected=dict(marker=dict(opacity=1)), unselected=dict(marker=dict(opacity=1)))
        st.plotly_chart(
            style_fig(fig, height=250),
            use_container_width=True,
            key="chart_exp",
            on_select=on_exp_click,
            selection_mode="points",
            config=NOBAR,
        )

    with r3b, st.container(border=True):
        chart_header("Top States", "Job distribution across Indian states")
        state_series = (
            filtered["State"]
            .fillna("")
            .str.split(",")
            .explode()
            .str.strip()
        )
        state_counts = state_series[state_series != ""].value_counts().head(8).iloc[::-1]
        fig = go.Figure(
            go.Bar(
                x=state_counts.values,
                y=state_counts.index,
                orientation="h",
                marker_color="#FFAB00",
                hovertemplate="%{y}: %{x} jobs<extra></extra>",
            )
        )
        st.plotly_chart(style_fig(fig, height=250), use_container_width=True, config=NOBAR)

    # ---- Job Listings Explorer ----
    with st.container(border=True):
        explorer = filtered
        q = ss["table_q"].strip().lower()
        if q:
            m = (
                explorer["Job_Title"]
                + " "
                + explorer["Company"]
                + " "
                + explorer["Job_ID"]
                + " "
                + explorer["Location_Clean"]
                + " "
                + explorer["Experience_Required"]
                + " "
                + explorer["Posting_Date"].dt.strftime("%Y-%m-%d").fillna("")
            ).str.lower()
            explorer = explorer[m.str.contains(q, regex=False)]
        explorer = explorer.sort_values(["Posting_Date", "Company", "Job_Title"], ascending=[False, True, True]).reset_index(drop=True)

        e1, e2, e3 = st.columns([2.6, 1.3, 0.9])
        e1.markdown(f"**Job Listings Explorer** &nbsp; `{len(explorer):,} rows`")
        e1.caption("Click column headers to sort · select a row to open its full Job_Description")
        e2.text_input(
            "Filter table rows",
            key="table_q",
            placeholder="Filter title, ID, company, city...",
            label_visibility="collapsed",
        )
        export_df = explorer[
            ["Company", "Job_Title", "Job_ID", "Country", "State", "City", "Location", "Posting_Date", "Experience_Required", "Job_Description", "Job_URL"]
        ].copy()
        export_df["Posting_Date"] = export_df["Posting_Date"].dt.strftime("%Y-%m-%d").fillna("")
        e3.download_button(
            "⬇ Export CSV",
            data=export_df.to_csv(index=False, encoding="utf-8-sig").encode("utf-8-sig"),
            file_name=f"filtered_jobs_{date.today().isoformat()}.csv",
            mime="text/csv",
            use_container_width=True,
        )

        view = explorer[
            ["Job_Title", "Company", "Job_ID", "Location_Clean", "Experience_Required", "Posting_Date", "Job_URL"]
        ].rename(columns={"Location_Clean": "Location"})
        view["Posting_Date"] = view["Posting_Date"].dt.strftime("%Y-%m-%d")
        sel = st.dataframe(
            view,
            use_container_width=True,
            hide_index=True,
            height=420,
            on_select="rerun",
            selection_mode="single-row",
            key="explorer_tbl",
            column_config={
                "Job_URL": st.column_config.LinkColumn("Job_URL", display_text="Apply / URL ↗")
            },
        )

    rows = sel.selection.rows if sel and sel.selection else []
    if rows and rows[0] < len(explorer):
        job = explorer.iloc[rows[0]]
        if ss["jd_open"] != job["Job_URL"]:
            ss["jd_open"] = job["Job_URL"]
            show_jd(job)
    else:
        ss["jd_open"] = None


# ========================================================= TAB 2: SKILLS & JDs ====
with tab_skills:
    skill_counts = pd.Series({s: int(filtered[f"sk_{s}"].sum()) for s in SKILLS})
    skill_counts = skill_counts[skill_counts > 0].sort_values(ascending=False)
    ss["skill_pills"] = [s for s in ss["skill_pills"] if s in skill_counts.index]

    s1, s2 = st.columns(2)

    with s1, st.container(border=True):
        chart_header(
            "Top In-Demand Skills Extracted from JDs",
            "Keyword frequency across Job_Description · click bars to filter",
        )
        top = skill_counts.head(15).iloc[::-1]
        colors = ["#FF4B4B" if s in ss["skill_pills"] else "#0068C9" for s in top.index]
        fig = go.Figure(
            go.Bar(
                x=top.values,
                y=top.index,
                orientation="h",
                marker_color=colors,
                hovertemplate="%{y}: %{x} jobs<extra></extra>",
            )
        )
        fig.update_traces(selected=dict(marker=dict(opacity=1)), unselected=dict(marker=dict(opacity=1)))
        st.plotly_chart(
            style_fig(fig, height=440),
            use_container_width=True,
            key="chart_skill",
            on_select=on_skill_click,
            selection_mode="points",
            config=NOBAR,
        )

    with s2, st.container(border=True):
        sh1, sh2 = st.columns([2.2, 1.2])
        with sh1:
            chart_header("Skill-Matched Job Descriptions", "Select one or more skills to highlight keywords")
        with sh2:
            st.segmented_control(
                "Match",
                ["Any (OR)", "All (AND)"],
                key="skill_mode",
                label_visibility="collapsed",
            )
        st.pills(
            "Skills",
            list(skill_counts.index),
            selection_mode="multi",
            key="skill_pills",
            label_visibility="collapsed",
            format_func=lambda s: f"{s} ({skill_counts[s]})",
        )
        chosen_skills = list(ss["skill_pills"])
        if chosen_skills:
            mask = pd.Series(ss["skill_mode"] == "All (AND)", index=filtered.index)
            for sk in chosen_skills:
                mask = (mask & filtered[f"sk_{sk}"]) if ss["skill_mode"] == "All (AND)" else (mask | filtered[f"sk_{sk}"])
            matched = filtered[mask]
        else:
            matched = filtered

        with st.container(height=320, border=False):
            st.caption(
                f"{len(matched):,} jobs"
                + (f" matching {', '.join(chosen_skills)} ({ss['skill_mode']})" if chosen_skills else "")
                + " — showing first 25"
            )
            primary_skill = chosen_skills[0] if chosen_skills else None
            for _, r in matched.head(25).iterrows():
                snip = html.escape(skill_snippet(r["Job_Description"], primary_skill))
                for sk in chosen_skills:
                    snip = re.sub(f"({SKILLS[sk]})", r'<mark style="background:#FDE68A">\1</mark>', snip, flags=re.I)
                d_str = r["Posting_Date"].strftime("%Y-%m-%d") if pd.notna(r["Posting_Date"]) else "—"
                exp_str = str(r.get("Experience_Required") or "").strip()
                meta_tail = f" · {exp_str}" if exp_str else ""
                with st.container(border=True):
                    st.markdown(f"**{r['Job_Title']}** · {r['Company']} · {r['Location_Clean']} · `{d_str}`{meta_tail}")
                    st.markdown(f'<span style="font-size:.8rem;color:#555867">{snip}</span>', unsafe_allow_html=True)
                    if r["Job_URL"]:
                        st.link_button("Open ↗", r["Job_URL"])

    with st.container(border=True):
        chart_header(
            "Company Tech Stack Co-Occurrence Matrix",
            "Cell text = job count · colour = share of that company's jobs",
        )
        top_sk = list(skill_counts.head(12).index)
        comps = filtered["Company"].value_counts().index.tolist()
        counts = pd.DataFrame(
            {s: [int(filtered.loc[filtered["Company"] == c, f"sk_{s}"].sum()) for c in comps] for s in top_sk},
            index=comps,
        )
        sizes = filtered["Company"].value_counts().reindex(comps)
        share = counts.div(sizes, axis=0)
        fig = go.Figure(
            go.Heatmap(
                z=share.values,
                x=top_sk,
                y=[f"{c} ({sizes[c]:,})" for c in comps],
                text=counts.values,
                texttemplate="%{text}",
                colorscale=[[0, "#FFF5F5"], [1, "#FF4B4B"]],
                zmin=0,
                zmax=1,
                showscale=False,
                xgap=3,
                ygap=3,
                hovertemplate="%{y}<br>%{x}: %{text} jobs (%{z:.0%})<extra></extra>",
            )
        )
        fig.update_yaxes(autorange="reversed")
        st.plotly_chart(
            style_fig(fig, height=max(180, 60 * len(comps) + 70)),
            use_container_width=True,
            config=NOBAR,
        )


# ============================================== TAB 3: COMPANY & DATA HEALTH ====
with tab_compare:
    with st.container(border=True):
        chart_header("Company Hiring Summary", "Side-by-side comparison across filtered companies")
        summary_rows = []
        for comp_name, sub in filtered.groupby("Company"):
            d_valid = sub["Posting_Date"].dropna()
            sk_top = sorted(
                ((s, int(sub[f"sk_{s}"].sum())) for s in SKILLS),
                key=lambda x: x[1],
                reverse=True,
            )
            top3 = ", ".join(f"{name} ({cnt})" for name, cnt in sk_top[:3] if cnt > 0) or "—"
            summary_rows.append({
                "Company": comp_name,
                "Jobs": len(sub),
                "Share": f"{len(sub) / n:.1%}",
                "Cities": sub["Location_Clean"].nunique(),
                "Top_Role": sub["Role_Family"].value_counts().index[0],
                "Top_Experience": sub["Experience_Band"].value_counts().index[0],
                "Earliest_Date": d_valid.min().strftime("%Y-%m-%d") if not d_valid.empty else "—",
                "Latest_Date": d_valid.max().strftime("%Y-%m-%d") if not d_valid.empty else "—",
                "Top_Skills": top3,
            })
        summary_df = pd.DataFrame(summary_rows).sort_values("Jobs", ascending=False)
        st.dataframe(summary_df, use_container_width=True, hide_index=True)

    with st.container(border=True):
        chart_header("Dataset Completeness (Filtered View)", "Non-empty fill rate across the 11 stored columns")
        check_cols = ["Company", "Job_Title", "Job_ID", "Country", "State", "City", "Location", "Posting_Date", "Experience_Required", "Job_Description", "Job_URL"]
        health_rows = []
        for col in check_cols:
            if col == "Posting_Date":
                filled = int(filtered[col].notna().sum())
            else:
                filled = int((filtered[col].astype(str).str.strip() != "").sum())
            health_rows.append({
                "Column": col,
                "Populated": filled,
                "Missing": len(filtered) - filled,
                "Fill_Rate": f"{filled / max(len(filtered), 1):.1%}",
            })
        st.dataframe(pd.DataFrame(health_rows), use_container_width=True, hide_index=True)
