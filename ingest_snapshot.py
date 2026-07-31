"""
Weekly application snapshot ingest
----------------------------------
Loads one weekly export from the source SaaS system, cleans it, appends it to
a DuckDB historical database, and refreshes two sheets inside an analysis
workbook (snapshot_data and weekly_movements).

The source SaaS system in this example is Via TRM, a study abroad software
platform. Via only ever shows the present state of an application; once a
status changes, the previous state is lost. This pipeline solves that by
capturing a full copy of every application every week, so week-over-week
change and year-over-year comparisons become answerable.

Term name standardization is driven by term_name_map.csv (editable in Excel);
the CSV is reloaded on every run, and any term names it doesn't cover are
listed in the output so the map can be built up incrementally.

Weekly routine:
  1. In the source system: open the saved view and export to Excel.
  2. Save the file into RAW_DIR, named:  snapshot_YYYY-MM-DD.xlsx
  3. Close the analysis workbook, then run:
         python ingest_snapshot.py
     (or:  python ingest_snapshot.py --file snapshot_2026-07-15.xlsx  to re-run one)

Re-running the same date is safe: existing rows for that snapshot_date are
replaced, not duplicated. Raw exports are never modified or deleted.
"""

from __future__ import annotations
import argparse
import sys
from datetime import date
from pathlib import Path

import duckdb
import pandas as pd

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
BASE_DIR = Path(__file__).parent
RAW_DIR = BASE_DIR / "raw_exports"          # archived weekly exports
DB_PATH = BASE_DIR / "snapshots.duckdb"     # the historical database
WORKBOOK_PATH = BASE_DIR / "Analysis Workbook.xlsx"  # the analysis workbook
TERM_MAP_CSV = BASE_DIR / "term_name_map.csv"   # editable in Excel; reloaded every run
SCHEMA_PATH = BASE_DIR / "schema.sql"

# The workbook only carries this many days of history (enough for same-week
# year-over-year comparison, with margin). The DuckDB database and the raw
# export archive ALWAYS keep everything - this only limits the Excel sheet
# so it stays fast and under Excel's row ceiling. Set to None to disable.
WORKBOOK_HISTORY_DAYS = 430  # ~14 months

# Export header -> database column. If the source renames a column, fix it here.
# These are the standard column names from Via TRM's saved view export; the
# same principle applies to any source-system export.
COLUMN_MAP = {
    "Application ID": "application_id",
    "Via TRM User ID": "user_id",
    "Application Status": "application_status",
    "Tracking Step": "tracking_step",
    "Application Template": "application_template",
    "Application Tag": "application_tags_raw",
    "Program ID": "program_id",
    "Program Name": "program_name",
    "Program Type": "program_type",
    "Internal / Authorized": "internal_authorized",
    "Organization Name": "organization_name",
    "Term Name": "term_name_raw",
    "Term Start Date": "term_start_date",
    "Term End Date": "term_end_date",
    "Countries": "countries_raw",
    "Cities": "cities",
    "Application Created On": "application_created_on",
    "Application Submitted On": "application_submitted_on",
    "Application Status Last Updated": "application_status_updated",
    "Application Deadline": "application_deadline",
    "College or Faculty": "college",
    "Primary Major": "primary_major",
    "Secondary Major": "secondary_major",
    "SSO/Non-SSO": "sso_status",
    "Withdrawn On": "withdrawn_on",
    "Deferred On": "deferred_on",
}

# Source system exports two different date formats:
#   Long:  "Oct 07, 2024 at 11:59 PM EDT"  (application event dates; blanks possible)
#   Short: "19-Mar-26"                      (term dates, Deferred On, Withdrawn On; blanks possible)
DATETIME_LONG_COLS = [
    "application_deadline", "application_status_updated",
    "application_submitted_on", "application_created_on",
]
DATE_SHORT_COLS = [
    "term_start_date", "term_end_date", "withdrawn_on", "deferred_on",
]

# Values the source system uses as "no data" in text columns
PLACEHOLDERS = {"-", "0", "", "nan", "None"}


def parse_long_date(series: pd.Series) -> pd.Series:
    """'Oct 07, 2024 at 11:59 PM EDT' -> date. Blanks -> NaT.
    Timezone abbreviation is dropped (not reliably parseable); only the
    calendar date is kept, which is all the analysis needs."""
    stripped = series.astype(str).str.replace(r"\s+at\s+.*$", "", regex=True)
    return pd.to_datetime(stripped, format="%b %d, %Y", errors="coerce").dt.date


def parse_short_date(series: pd.Series) -> pd.Series:
    """'19-Mar-26' -> date. Blanks -> NaT."""
    return pd.to_datetime(series, format="%d-%b-%y", errors="coerce").dt.date


def clean_id(series: pd.Series) -> pd.Series:
    """IDs export as numbers; pandas may read them as floats ('12345.0').
    Force to clean integer strings."""
    def fix(v):
        if pd.isna(v):
            return None
        if isinstance(v, float) and v.is_integer():
            return str(int(v))
        return str(v).strip()
    return series.apply(fix)


def clean_text(series: pd.Series) -> pd.Series:
    """Trim whitespace and convert placeholder values ('-', '0', blanks)
    to proper nulls so they don't appear as categories in pivots."""
    s = series.astype(str).str.strip()
    return s.where(~s.isin(PLACEHOLDERS), other=pd.NA)


def find_latest_export() -> Path:
    files = sorted(RAW_DIR.glob("snapshot_*.xlsx"))
    if not files:
        sys.exit(f"No snapshot_*.xlsx files found in {RAW_DIR}")
    return files[-1]


def snapshot_date_from_filename(path: Path) -> date:
    # snapshot_2026-07-15.xlsx -> 2026-07-15
    stem = path.stem.replace("snapshot_", "")
    try:
        return date.fromisoformat(stem)
    except ValueError:
        sys.exit(f"Filename {path.name} is not in the form snapshot_YYYY-MM-DD.xlsx")


def clean(df: pd.DataFrame, snap_date: date, source_file: str,
          con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    # Keep only expected columns; fail loudly if any are missing so a changed
    # saved view is caught immediately rather than silently dropping data.
    missing = [c for c in COLUMN_MAP if c not in df.columns]
    if missing:
        sys.exit(f"Export is missing expected columns: {missing}\n"
                 "Check the saved view configuration was not changed.")
    df = df[list(COLUMN_MAP)].rename(columns=COLUMN_MAP)

    # Types
    for col in DATETIME_LONG_COLS:
        df[col] = parse_long_date(df[col])
    for col in DATE_SHORT_COLS:
        df[col] = parse_short_date(df[col])
    for col in ["application_id", "user_id", "program_id"]:
        df[col] = clean_id(df[col])
    text_cols = [
        "application_status", "tracking_step", "application_template",
        "application_tags_raw", "program_name", "program_type",
        "internal_authorized", "organization_name", "term_name_raw",
        "countries_raw", "cities", "college", "primary_major",
        "secondary_major", "sso_status",
    ]
    for col in text_cols:
        df[col] = clean_text(df[col])

    # Sanity checks on binary fields - a surprise value here usually means
    # the source system changed something and is worth investigating.
    for col, allowed in [("sso_status", {"SSO", "Non-SSO"}),
                         ("internal_authorized", {"Internal", "Authorized"})]:
        odd = set(df[col].dropna().unique()) - allowed
        if odd:
            print(f"  NOTE: unexpected value(s) in {col}: {odd}")

    # Standardize term names via the lookup table; unmapped names pass through
    # raw and are reported so the map can be updated.
    term_map = con.execute(
        "SELECT term_name_raw, term_name_std FROM term_name_map"
    ).df()
    df = df.merge(term_map, on="term_name_raw", how="left")
    unmapped = sorted(df.loc[df["term_name_std"].isna(), "term_name_raw"]
                        .dropna().unique())
    if unmapped:
        print(f"  NOTE: {len(unmapped)} term name(s) not in term_name_map "
              f"(stored raw, fix the map and re-run): {unmapped}")
        df["term_name_std"] = df["term_name_std"].fillna(df["term_name_raw"])

    # Countries: multiple countries -> 'Various'
    df["countries_std"] = df["countries_raw"].apply(
        lambda v: "Various" if isinstance(v, str) and (";" in v or "," in v) else v
    )

    # Snapshot metadata
    df["snapshot_date"] = snap_date
    df["source_file"] = source_file

    # Guard: blank keys or duplicate application IDs would break the PK
    if df["application_id"].isna().any() or df["user_id"].isna().any():
        sys.exit("Export contains blank Application ID or User ID rows - "
                 "investigate in the source system before loading.")
    dupes = df[df.duplicated("application_id", keep=False)]
    if not dupes.empty:
        sys.exit(f"{dupes['application_id'].nunique()} duplicate Application IDs "
                 "in this export - investigate before loading.")
    return df


def load_term_map(con: duckdb.DuckDBPyConnection) -> None:
    """Reload term_name_map from the CSV so it can be maintained in Excel.
    CSV columns: term_name_raw, term_name_std, cycle_year, season."""
    if not TERM_MAP_CSV.exists():
        print(f"  NOTE: {TERM_MAP_CSV.name} not found - term names will pass through raw.")
        return
    tm = pd.read_csv(TERM_MAP_CSV).dropna(subset=["term_name_raw", "term_name_std"])
    expected = {"term_name_raw", "term_name_std", "cycle_year", "season"}
    if set(tm.columns) != expected:
        sys.exit(f"{TERM_MAP_CSV.name} must have exactly these columns: {sorted(expected)}")
    tm["term_name_raw"] = tm["term_name_raw"].astype(str).str.strip()
    tm["term_name_std"] = tm["term_name_std"].astype(str).str.strip()
    con.execute("DELETE FROM term_name_map")
    con.execute("INSERT INTO term_name_map SELECT * FROM tm")
    print(f"  Term map loaded: {len(tm)} mapping(s) from {TERM_MAP_CSV.name}")


def write_workbook(extract: pd.DataFrame, movements: pd.DataFrame) -> None:
    """Replace the snapshot_data and weekly_movements sheets in the analysis
    workbook. Analysis-sheet formulas point at these by name and are untouched.
    The workbook must exist and be CLOSED (not open in Excel)."""
    from openpyxl import load_workbook
    if not WORKBOOK_PATH.exists():
        sys.exit(f"Workbook not found: {WORKBOOK_PATH}\n"
                 f"Create an empty '{WORKBOOK_PATH.name}' first, or copy the template.")
    try:
        wb = load_workbook(WORKBOOK_PATH)

        # snapshot_data: full extract, rolling window
        if "snapshot_data" in wb.sheetnames:
            del wb["snapshot_data"]
        ws = wb.create_sheet("snapshot_data")
        ws.append(list(extract.columns))
        for row in extract.itertuples(index=False):
            ws.append(list(row))

        # weekly_movements: latest week vs. week before, activity only
        if "weekly_movements" in wb.sheetnames:
            del wb["weekly_movements"]
        ws = wb.create_sheet("weekly_movements")
        ws.append(list(movements.columns))
        for row in movements.itertuples(index=False):
            ws.append(list(row))

        wb.save(WORKBOOK_PATH)
    except PermissionError:
        sys.exit("Could not write the workbook - it is probably open in Excel "
                 "(or locked by a sync client). Close it, wait a few seconds, and re-run.")
    print(f"  Workbook refreshed: {WORKBOOK_PATH.name} "
          f"({len(extract)} data rows, {len(movements)} movement rows).")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--file", help="specific export file in raw_exports/")
    args = parser.parse_args()

    export = RAW_DIR / args.file if args.file else find_latest_export()
    snap_date = snapshot_date_from_filename(export)
    print(f"Loading {export.name} as snapshot {snap_date} ...")

    con = duckdb.connect(str(DB_PATH))
    con.execute(SCHEMA_PATH.read_text())  # idempotent: CREATE IF NOT EXISTS
    load_term_map(con)

    df = clean(pd.read_excel(export), snap_date, export.name, con)

    # Sanity check: compare row count to the most recent earlier snapshot.
    # A big swing usually means the saved view's filters were changed or the
    # wrong view was exported - worth checking before trusting the week.
    prev = con.execute("""
        SELECT snapshot_date, rows_loaded FROM ingest_log
        WHERE snapshot_date < ? ORDER BY snapshot_date DESC LIMIT 1
    """, [snap_date]).fetchone()
    if prev:
        prev_date, prev_rows = prev
        change = (len(df) - prev_rows) / prev_rows if prev_rows else 0
        if abs(change) > 0.30:
            print(f"  WARNING: {len(df)} rows vs {prev_rows} on {prev_date} "
                  f"({change:+.0%}). Large swings can be legitimate (e.g. a new "
                  "application cycle opening) but can also mean the saved view was "
                  "changed. Verify before relying on this week - loading anyway.")

    # Replace-then-insert makes re-runs safe (no duplicate snapshots)
    con.execute("DELETE FROM application_snapshots WHERE snapshot_date = ?", [snap_date])
    con.execute("INSERT INTO application_snapshots BY NAME SELECT * FROM df")
    con.execute("""
        INSERT OR REPLACE INTO ingest_log (snapshot_date, source_file, rows_loaded)
        VALUES (?, ?, ?)
    """, [snap_date, export.name, len(df)])
    print(f"  Loaded {len(df)} rows.")

    # Refresh the snapshot_data sheet in the analysis workbook.
    # The workbook carries a rolling window (WORKBOOK_HISTORY_DAYS); the full
    # history always remains in the database and the raw export archive.
    if WORKBOOK_HISTORY_DAYS:
        extract = con.execute(f"""
            SELECT * FROM v_excel_extract
            WHERE snapshot_date >= (
                SELECT max(snapshot_date) - INTERVAL {int(WORKBOOK_HISTORY_DAYS)} DAY
                FROM application_snapshots)
            ORDER BY snapshot_date
        """).df()
    else:
        extract = con.execute("SELECT * FROM v_excel_extract ORDER BY snapshot_date").df()
    extract["snapshot_date"] = pd.to_datetime(extract["snapshot_date"]).dt.date
    extract = extract.astype(object).where(pd.notna(extract), None)  # NaN -> blank cells

    # Weekly movements: latest snapshot vs. the one immediately before it.
    # v_weekly_movements handles the "no prior snapshot yet" case by returning
    # zero rows, so first-ever runs work fine.
    movements = con.execute("SELECT * FROM v_weekly_movements").df()
    if not movements.empty:
        for col in ("date_a", "date_b"):
            movements[col] = pd.to_datetime(movements[col]).dt.date
    movements = movements.astype(object).where(pd.notna(movements), None)

    write_workbook(extract, movements)

    # Spot-check summary
    summary = con.execute("""
        SELECT application_status, count(*) AS n
        FROM application_snapshots WHERE snapshot_date = ?
        GROUP BY 1 ORDER BY n DESC
    """, [snap_date]).df()
    print("\nStatus counts for this snapshot:")
    print(summary.to_string(index=False))
    con.close()


if __name__ == "__main__":
    main()
