"""
Synthetic data generator for the snapshot pipeline
--------------------------------------------------
Generates a realistic sequence of weekly application exports that mimic the
shape and dynamics of a real study abroad office's Via TRM export - without
using any real data. The generated files can be dropped into raw_exports/
and ingested end-to-end.

What makes the data realistic:
  - Application IDs persist across weeks (the same student is the same ID)
  - Applications move through statuses probabilistically each week
    (Submitted -> In Review -> Approved -> Committed, with some Withdrawn)
  - New applications arrive at a plausible weekly rate
  - The mix of program categories matches a typical office
    (a majority Affiliated Provider, plus Institutional Direct,
    Faculty-Led, Exchange, Student-Proposed, Other Internal)
  - Historical Withdrawn applications accumulate over time (the same drag
    on the "current inventory" view that real data has)

Usage:
    python generate_synthetic_data.py

Generates six weekly snapshot files into raw_exports/, then prints a summary.
Adjust N_WEEKS, START_DATE, or the mix constants to change the shape.
"""

from __future__ import annotations
import random
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
RAW_DIR = Path(__file__).parent / "raw_exports"
RAW_DIR.mkdir(exist_ok=True)

SEED = 42  # for reproducibility
N_WEEKS = 6
START_DATE = date(2026, 6, 3)  # first Wednesday
INITIAL_APPLICATIONS = 3800  # size of week 1
NEW_PER_WEEK_MEAN = 40
NEW_PER_WEEK_STDDEV = 12

# Status transition probabilities per week (from -> {to: probability})
# Anything not listed stays in the same status.
TRANSITIONS = {
    "Submitted":      {"In Review": 0.15, "Withdrawn": 0.03, "Not Accepted": 0.02},
    "In Review":      {"Nominated": 0.20, "Approved": 0.15, "Waitlisted": 0.05,
                       "Not Accepted": 0.05, "Withdrawn": 0.02},
    "Nominated":      {"Accepted": 0.30, "Withdrawn": 0.03},
    "Approved":       {"Committed": 0.35, "Withdrawn": 0.04},
    "Accepted":       {"Committed": 0.50, "Withdrawn": 0.05},
    "Committed":      {"Withdrawn": 0.02, "Transferred": 0.005},
    "Waitlisted":     {"Approved": 0.10, "Not Accepted": 0.10, "Withdrawn": 0.05},
    "Conditionally Approved": {"Approved": 0.30, "Withdrawn": 0.05},
    "Incomplete":     {"Submitted": 0.20, "Withdrawn": 0.10},
    # Terminal states: Withdrawn, Not Accepted, Transferred, Deferred - no transitions
}

# Initial status distribution for week 1 (mimics a mid-cycle inventory)
INITIAL_STATUS_MIX = {
    "Withdrawn":  0.55,   # historical drag
    "Committed":  0.28,
    "Transferred": 0.04,
    "Approved":   0.03,
    "Submitted":  0.02,
    "Not Accepted": 0.015,
    "Incomplete": 0.015,
    "Waitlisted": 0.006,
    "Accepted":   0.005,
    "Nominated":  0.004,
    "Deferred":   0.003,
    "Conditionally Approved": 0.001,
    "In Review":  0.001,
}

# New arrivals mostly Submitted, some Incomplete
NEW_STATUS_MIX = {"Submitted": 0.85, "Incomplete": 0.15}

# Program catalog - names and shapes chosen to mimic a real office
# without matching any specific institution's actual programs.
PROGRAMS = [
    # (program_name, program_type, internal_authorized, organization, country, category_hint)
    # Institutional Direct programs (custom institutional tracks)
    ("*Institutional Direct: Semester in Barcelona - Universitat de Barcelona",
     "Study Abroad", "Internal", "University Direct Program", "Spain", "id"),
    ("*Institutional Direct: Semester in Dublin - Trinity College",
     "Study Abroad", "Internal", "University Direct Program", "Ireland", "id"),
    ("*Institutional Direct: Summer in Rome - John Cabot University",
     "Study Abroad", "Internal", "University Direct Program", "Italy", "id"),
    ("*Institutional Direct: Academic Year in Tokyo - Waseda University",
     "Study Abroad", "Internal", "University Direct Program", "Japan", "id"),
    # Affiliated Provider programs (third-party providers)
    ("CIEE Study Center Prague, Czech Republic",
     "Study Abroad", "Authorized", "CIEE", "Czech Republic", "affiliated"),
    ("CIEE Study Center Buenos Aires, Argentina",
     "Study Abroad", "Authorized", "CIEE", "Argentina", "affiliated"),
    ("CIEE Study Center Cape Town, South Africa",
     "Study Abroad", "Authorized", "CIEE", "South Africa", "affiliated"),
    ("SIT Study Abroad: Chile: Cultural Identity, Social Justice",
     "Study Abroad", "Authorized", "SIT Study Abroad", "Chile", "affiliated"),
    ("SIT Study Abroad: Iceland: Renewable Energy, Technology, and Resource Economics",
     "Study Abroad", "Authorized", "SIT Study Abroad", "Iceland", "affiliated"),
    ("IES Abroad Vienna - European Society and Culture",
     "Study Abroad", "Authorized", "IES Abroad", "Austria", "affiliated"),
    ("IES Abroad Amsterdam - Society, Business, and Culture",
     "Study Abroad", "Authorized", "IES Abroad", "Netherlands", "affiliated"),
    ("API Semester in Seville",
     "Study Abroad", "Authorized", "API - Academic Programs International", "Spain", "affiliated"),
    ("USAC Semester in Alicante",
     "Study Abroad", "Authorized", "USAC", "Spain", "affiliated"),
    ("DIS Copenhagen - Semester",
     "Study Abroad", "Authorized", "DIS - Study Abroad in Scandinavia", "Denmark", "affiliated"),
    # Faculty-Led programs
    ("Costa Rica: Tropical Marine Biodiversity",
     "Faculty/Teacher Led", "Internal", "Faculty-Led Program", "Costa Rica", "fl"),
    ("Ireland: Exploring Public Health & Heritage",
     "Faculty/Teacher Led", "Internal", "Faculty-Led Program", "Ireland", "fl"),
    ("Italy: Sustainable Agriculture in Tuscany",
     "Faculty/Teacher Led", "Internal", "Faculty-Led Program", "Italy", "fl"),
    ("Peru: Andean Ecology and Community Health",
     "Faculty/Teacher Led", "Internal", "Faculty-Led Program", "Peru", "fl"),
    # Exchange programs
    ("Technical University of Braunschweig Exchange",
     "Exchange,Study Abroad", "Internal", "Exchange Partner", "Germany", "exchange"),
    ("University of Cantabria Exchange",
     "Exchange,Study Abroad", "Internal", "Exchange Partner", "Spain", "exchange"),
    ("Sophia University Exchange",
     "Exchange,Study Abroad", "Internal", "Exchange Partner", "Japan", "exchange"),
    # Student-Proposed / Unlisted
    ("Student-Proposed Program",
     "Study Abroad", "Internal", "Student Petition", "Various", "student_proposed"),
    ("Unlisted Provider Program",
     "Study Abroad", "Internal", "Unlisted Provider", "Various", "student_proposed"),
    # Other Internal
    ("Domestic Off-Campus Study",
     "Study Abroad", "Internal", "Domestic Exchange Network", "United States", "other"),
]

# Mix of category weights for new applications - determines what a typical
# week of arrivals looks like. Reflects a real office where affiliated
# providers dominate volume but institutional programs matter strategically.
NEW_APPLICATION_MIX = {
    "affiliated": 0.45,
    "id": 0.25,
    "fl": 0.15,
    "exchange": 0.08,
    "student_proposed": 0.04,
    "other": 0.03,
}

# Terms and their standard names
TERMS = [
    ("Fall 2026", date(2026, 8, 25), date(2026, 12, 15)),
    ("Spring 2027", date(2027, 1, 12), date(2027, 5, 5)),
    ("Winter 2027", date(2027, 1, 3), date(2027, 1, 22)),
    ("Summer 2027", date(2027, 5, 20), date(2027, 8, 10)),
    ("Academic Year 2026-2027", date(2026, 8, 25), date(2027, 5, 5)),
]

# Some terms in the source system use custom names (Institutional Direct
# tracks, Open Campus blocks, etc.) that get standardized on ingest.
CUSTOM_TERM_VARIANTS = {
    "Fall 2026": [
        "Fall 2026",
        "Fall 2026: Open Campus Block - Block 1",
        "Institutional Direct: Fall 2026, Early Start",
    ],
    "Spring 2027": [
        "Spring 2027",
        "Institutional Direct: Spring 2027, Early Start + Community Engagement",
    ],
}

COLLEGES = [
    "College of Arts and Sciences",
    "College of Business",
    "College of Engineering",
    "College of Health Sciences",
    "College of Nursing",
    "College of the Environment and Life Sciences",
    "College of Pharmacy",
    "College of Education and Professional Studies",
]

MAJORS = {
    "College of Arts and Sciences": [
        "Political Science", "History", "English", "Psychology",
        "Sociology", "Economics", "International Studies", "Spanish",
    ],
    "College of Business": [
        "Management", "Marketing", "Finance", "Accounting",
        "International Business", "Supply Chain Management",
    ],
    "College of Engineering": [
        "Mechanical Engineering", "Chemical Engineering",
        "Electrical Engineering", "Civil Engineering",
        "Biomedical Engineering", "Computer Engineering",
    ],
    "College of Health Sciences": [
        "Kinesiology", "Communicative Disorders", "Health Studies",
        "Nutrition", "Physical Therapy",
    ],
    "College of Nursing": ["Nursing"],
    "College of the Environment and Life Sciences": [
        "Biology", "Marine Biology", "Environmental Science",
        "Wildlife Conservation", "Sustainable Agriculture",
    ],
    "College of Pharmacy": ["Pharmacy", "Pharmaceutical Sciences"],
    "College of Education and Professional Studies": [
        "Education", "Elementary Education", "Communication Studies",
    ],
}

STATUSES_TERMINAL = {"Withdrawn", "Not Accepted", "Transferred", "Deferred"}


def format_long_date(d: date) -> str:
    """Match the source system's long date format: 'Oct 07, 2024 at 11:59 PM EDT'"""
    return d.strftime("%b %d, %Y") + " at 11:59 PM EDT"


def format_short_date(d: date) -> str:
    """Match the source system's short date format: '19-Mar-26'"""
    return d.strftime("%d-%b-%y")


def pick_status_initial(rng: random.Random) -> str:
    r = rng.random()
    cum = 0.0
    for status, weight in INITIAL_STATUS_MIX.items():
        cum += weight
        if r < cum:
            return status
    return "Committed"


def pick_new_status(rng: random.Random) -> str:
    r = rng.random()
    cum = 0.0
    for status, weight in NEW_STATUS_MIX.items():
        cum += weight
        if r < cum:
            return status
    return "Submitted"


def pick_category(rng: random.Random) -> str:
    r = rng.random()
    cum = 0.0
    for cat, weight in NEW_APPLICATION_MIX.items():
        cum += weight
        if r < cum:
            return cat
    return "affiliated"


def pick_program(rng: random.Random, category: str) -> tuple:
    candidates = [p for p in PROGRAMS if p[5] == category]
    return rng.choice(candidates)


def pick_term(rng: random.Random) -> tuple:
    """Returns (raw_name, standard_name, start_date, end_date)."""
    std_name, start, end = rng.choice(TERMS)
    variants = CUSTOM_TERM_VARIANTS.get(std_name, [std_name])
    raw = rng.choice(variants)
    return raw, std_name, start, end


def transition_status(current: str, rng: random.Random) -> str:
    """Weekly status transition. Returns new status (may equal current)."""
    if current in STATUSES_TERMINAL or current not in TRANSITIONS:
        return current
    r = rng.random()
    cum = 0.0
    for target, prob in TRANSITIONS[current].items():
        cum += prob
        if r < cum:
            return target
    return current


def make_application(app_id: int, rng: random.Random,
                     status: str, snap_date: date) -> dict:
    """Generate one application row with all 26 export columns filled plausibly."""
    category = pick_category(rng)
    program = pick_program(rng, category)
    program_name, program_type, internal_authorized, org_name, country, _ = program
    term_raw, term_std, term_start, term_end = pick_term(rng)
    college = rng.choice(COLLEGES)
    primary_major = rng.choice(MAJORS[college])
    secondary_major = rng.choice(MAJORS[college] + [None, None, None])  # weighted toward None

    # Event dates - all plausible relative to the snapshot date
    created_days_ago = rng.randint(30, 300)
    created = snap_date - timedelta(days=created_days_ago)
    submitted = created + timedelta(days=rng.randint(1, 14)) if status != "Incomplete" else None
    status_updated = submitted + timedelta(days=rng.randint(0, 30)) if submitted else created

    withdrawn = snap_date - timedelta(days=rng.randint(1, 60)) if status == "Withdrawn" else None
    deferred = snap_date - timedelta(days=rng.randint(1, 60)) if status == "Deferred" else None

    return {
        "Application ID": app_id,
        "Via TRM User ID": app_id % 10000 + 100000,  # some users have multiple apps
        "SSO/Non-SSO": "SSO" if rng.random() < 0.98 else "Non-SSO",
        "Program ID": hash(program_name) % 100000,
        "Program Name": program_name,
        "Program Type": program_type,
        "Application Template": "Standard Application Template",
        "Application Tag": "",
        "Application Status": status,
        "Tracking Step": _tracking_step_for(status),
        "Application Deadline": format_long_date(term_start - timedelta(days=rng.randint(60, 180))),
        "Term Name": term_raw,
        "Term Start Date": format_short_date(term_start),
        "Term End Date": format_short_date(term_end),
        "Countries": country,
        "Cities": "",
        "Application Status Last Updated": format_long_date(status_updated),
        "Application Submitted On": format_long_date(submitted) if submitted else "",
        "Application Created On": format_long_date(created),
        "Internal / Authorized": internal_authorized,
        "Organization Name": org_name,
        "Deferred On": format_short_date(deferred) if deferred else "",
        "Withdrawn On": format_short_date(withdrawn) if withdrawn else "",
        "College or Faculty": college,
        "Primary Major": primary_major,
        "Secondary Major": secondary_major if secondary_major else "-",
    }


def _tracking_step_for(status: str) -> str:
    mapping = {
        "Submitted": "Pre-Decision",
        "In Review": "Pre-Decision",
        "Incomplete": "Pre-Decision",
        "Nominated": "Post-Decision",
        "Approved": "Post-Decision",
        "Accepted": "Post-Decision",
        "Committed": "Committed",
        "Withdrawn": "Withdrawn",
        "Waitlisted": "Pre-Decision",
        "Not Accepted": "Decision",
        "Transferred": "Transferred",
        "Deferred": "Deferred",
        "Conditionally Approved": "Post-Decision",
    }
    return mapping.get(status, "Pre-Decision")


def generate() -> None:
    rng = random.Random(SEED)

    # Week 1: create initial population
    print(f"Generating {N_WEEKS} weeks of synthetic snapshots starting {START_DATE}...")
    applications = {}  # app_id -> current row dict
    next_app_id = 2500000

    for i in range(INITIAL_APPLICATIONS):
        status = pick_status_initial(rng)
        row = make_application(next_app_id, rng, status, START_DATE)
        applications[next_app_id] = row
        next_app_id += 1

    all_snapshots = []
    for week in range(N_WEEKS):
        snap_date = START_DATE + timedelta(weeks=week)

        if week > 0:
            # Transition existing applications
            for app_id, row in list(applications.items()):
                new_status = transition_status(row["Application Status"], rng)
                if new_status != row["Application Status"]:
                    row["Application Status"] = new_status
                    row["Tracking Step"] = _tracking_step_for(new_status)
                    row["Application Status Last Updated"] = format_long_date(snap_date - timedelta(days=rng.randint(0, 6)))
                    if new_status == "Withdrawn":
                        row["Withdrawn On"] = format_short_date(snap_date - timedelta(days=rng.randint(0, 6)))

            # Add new applications this week
            n_new = max(0, int(rng.gauss(NEW_PER_WEEK_MEAN, NEW_PER_WEEK_STDDEV)))
            for _ in range(n_new):
                status = pick_new_status(rng)
                row = make_application(next_app_id, rng, status, snap_date)
                applications[next_app_id] = row
                next_app_id += 1

            # Occasionally, an Incomplete application vanishes (draft deleted)
            for app_id, row in list(applications.items()):
                if row["Application Status"] == "Incomplete" and rng.random() < 0.02:
                    del applications[app_id]

        # Write this week's snapshot
        df = pd.DataFrame(list(applications.values()))
        # Reorder columns to match Via TRM saved view order
        column_order = [
            "Application ID", "Via TRM User ID", "SSO/Non-SSO", "Program ID",
            "Program Name", "Program Type", "Application Template",
            "Application Tag", "Application Status", "Tracking Step",
            "Application Deadline", "Term Name", "Term Start Date",
            "Term End Date", "Countries", "Cities",
            "Application Status Last Updated", "Application Submitted On",
            "Application Created On", "Internal / Authorized",
            "Organization Name", "Deferred On", "Withdrawn On",
            "College or Faculty", "Primary Major", "Secondary Major",
        ]
        df = df[column_order]
        filename = f"snapshot_{snap_date.isoformat()}.xlsx"
        df.to_excel(RAW_DIR / filename, index=False)
        all_snapshots.append((snap_date, len(df)))
        print(f"  {filename}: {len(df)} applications")

    print(f"\nDone. Files written to {RAW_DIR}")
    print(f"Run: python ingest_snapshot.py")


if __name__ == "__main__":
    generate()
