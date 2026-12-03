import json
import hashlib
import re
from datetime import datetime
from pathlib import Path
from typing import List, Dict, Any, Optional
import pandas as pd

from tailor import score_and_classify_job

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
JOBS_DB_PATH = DATA_DIR / "jobs_db.json"

DEFAULT_SEARCH_QUERIES = [
    {"search_term": "Working Student Project Management", "location": "Berlin, Germany"},
    {"search_term": "Working Student Product Management", "location": "Berlin, Germany"},
    {"search_term": "Working Student Project Manager", "location": "Berlin, Germany"},
    {"search_term": "Working Student PMO", "location": "Berlin, Germany"},
    {"search_term": "Working Student Operations", "location": "Berlin, Germany"},
    {"search_term": "Working Student Product Operations", "location": "Berlin, Germany"},
    {"search_term": "Working Student Strategy Operations", "location": "Berlin, Germany"},
    {"search_term": "Working Student Business Operations", "location": "Berlin, Germany"},
    {"search_term": "Working Student Project Management Remote", "location": "Germany"},
]


def load_jobs_db() -> List[Dict[str, Any]]:
    if not JOBS_DB_PATH.exists():
        return []
    try:
        with open(JOBS_DB_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return []


def save_jobs_db(jobs: List[Dict[str, Any]]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with open(JOBS_DB_PATH, "w", encoding="utf-8") as f:
        json.dump(jobs, f, indent=2, ensure_ascii=False)


def make_job_id(company: str, title: str, url: str) -> str:
    raw = f"{company.strip().lower()}|{title.strip().lower()}|{url.strip()}"
    return hashlib.md5(raw.encode("utf-8")).hexdigest()[:10]


def clean_val(val: Any, default: str = "") -> str:
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return default
    s = str(val).strip()
    return default if s.lower() in ("nan", "none", "null") else s


def run_job_scrape(
    search_terms: Optional[List[str]] = None,
    location: str = "Berlin, Germany",
    results_wanted: int = 15,
    hours_old: int = 168,
    sites: Optional[List[str]] = None,
) -> Dict[str, Any]:
    from jobspy import scrape_jobs

    if not sites:
        sites = ["linkedin", "indeed"]

    queries = (
        [{"search_term": q, "location": location} for q in search_terms]
        if search_terms
        else DEFAULT_SEARCH_QUERIES[:3]
    )

    existing_jobs = load_jobs_db()
    existing_ids = {j["id"] for j in existing_jobs}
    existing_keys = {f"{j.get('company','').lower()}|{j.get('title','').lower()}" for j in existing_jobs}

    newly_added = []
    errors = []

    for q in queries:
        try:
            df = scrape_jobs(
                site_name=sites,
                search_term=q["search_term"],
                location=q["location"],
                results_wanted=results_wanted,
                hours_old=hours_old,
                country_indeed="Germany",
                linkedin_fetch_description=False,
            )
            if df is None or df.empty:
                continue

            for _, row in df.iterrows():
                title = clean_val(row.get("title"), "Working Student Role")
                company = clean_val(row.get("company"), "Unknown Company")
                job_url = clean_val(row.get("job_url_direct")) or clean_val(row.get("job_url"))
                # Require direct apply link - discard if missing or nan
                if not job_url or job_url.lower() in ["nan", "none", "null", ""] or not (job_url.startswith("http://") or job_url.startswith("https://")) or "google.com/search" in job_url:
                    continue
                loc = clean_val(row.get("location"), q["location"])
                desc = clean_val(row.get("description"), "")
                site = clean_val(row.get("site"), "linkedin")
                date_posted = clean_val(row.get("date_posted"), datetime.now().strftime("%Y-%m-%d"))

                # Skip senior/director roles immediately
                t_low = title.lower()
                if any(bad in t_low for bad in ["senior", "head of", "director", "vp ", "principal", "team lead", "teamleiter"]):
                    continue

                # Skip Potsdam-only roles (user wants Berlin or 100% Remote, no Potsdam commutes)
                loc_low = loc.lower()
                if (re.search(r"\bpotsdam\b", loc_low) or re.search(r"\bpotsdam\b", t_low)) and "berlin" not in loc_low and "remote" not in t_low:
                    continue

                # Skip pure full-time internships (user wants part-time Working Student / Werkstudent roles only)
                is_working_student_or_pt = any(
                    ws in t_low for ws in ["werkstudent", "working student", "studentische", "student assistant", "teilzeit", "part-time", "part time"]
                )
                is_pure_internship = (
                    bool(re.search(r"\b(intern|internship|praktikant|praktikantin|praktikum|ixp|trainee)\b", t_low))
                    or "praktikant" in t_low
                    or "praktikum" in t_low
                )
                if is_pure_internship and not is_working_student_or_pt:
                    continue

                # Exclude pure IT, software developer, infrastructure, hardware, and tech support jobs
                # (Guillermo is looking for Project Manager, PMO, Product Manager & Business Operations roles)
                it_exclusions = [
                    "software engineer", "softwareentwickler", "software developer", "developer", "frontend", "backend",
                    "full stack", "fullstack", "devops", "cloud engineer", "cloud infrastructure", "infrastructure",
                    "sap hana", "systemadministrator", "sysadmin", "system engineer", "network engineer",
                    "first level support", "1st level", "2nd level", "helpdesk", "service desk", "it-support", "it support",
                    "it operations", "it-administration", "ai research", "deep learning", "machine learning engineer",
                    "ml engineer", "hardware engineer", "factory design", "gtm engineer", "engineering manager",
                    "data engineer", "data warehouse", "embedded", "qa tester", "test engineer"
                ]
                if any(bad in t_low for bad in it_exclusions):
                    # Keep only if it explicitly involves project/product management (e.g. IT Project Manager is OK, but IT Support / Dev is NOT)
                    if not any(pm in t_low for pm in ["project", "projekt", "product", "produkt", "pmo", "coordinator", "koordinator"]):
                        continue

                dedup_key = f"{company.lower()}|{title.lower()}"
                jid = make_job_id(company, title, job_url)
                if jid in existing_ids or dedup_key in existing_keys:
                    continue

                # Format salary if present in JobSpy columns
                min_amt = clean_val(row.get("min_amount"))
                max_amt = clean_val(row.get("max_amount"))
                currency = clean_val(row.get("currency"), "EUR")
                interval = clean_val(row.get("interval"), "")
                salary_str = ""
                if min_amt or max_amt:
                    salary_str = f"{min_amt}-{max_amt} {currency} ({interval})".strip(" -()")

                job_obj = {
                    "id": jid,
                    "title": title,
                    "company": company,
                    "location": loc,
                    "job_url": job_url,
                    "source": site.capitalize(),
                    "date_posted": date_posted,
                    "date_found": datetime.now().strftime("%Y-%m-%d %H:%M"),
                    "salary": salary_str,
                    "description": desc,
                    "status": "New",
                    "cv_pdf": "",
                    "cover_letter_pdf": "",
                    "cv_url": "",
                    "cover_letter_url": "",
                    "notes": "",
                    "synced_to_sheets": False,
                }

                analysis = score_and_classify_job(job_obj)
                job_obj.update(analysis)

                existing_jobs.append(job_obj)
                existing_ids.add(jid)
                existing_keys.add(dedup_key)
                newly_added.append(job_obj)

        except Exception as e:
            errors.append(f"{q['search_term']}: {str(e)}")

    from metadata_enricher import enrich_jobs_metadata
    enrich_jobs_metadata(existing_jobs)

    # Sort all jobs by match_score descending
    existing_jobs.sort(key=lambda x: x.get("match_score", 0), reverse=True)
    save_jobs_db(existing_jobs)

    return {
        "added_count": len(newly_added),
        "total_count": len(existing_jobs),
        "newly_added": newly_added,
        "errors": errors,
    }
