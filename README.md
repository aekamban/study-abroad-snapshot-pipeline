# Weekly Application Snapshot Pipeline

A small data pipeline that turns a SaaS system's live "current state" export into
a historical database, so a study abroad office can answer questions the source
system can't: *what changed this week*, *how is this cycle building compared to
last year*, *when did this application actually move to Committed*.

Built around DuckDB and Python. The source system in this example is Via TRM,
but the pattern applies to any operational SaaS system that only shows the
present.

## The problem

Via TRM shows the office what's true *right now*. When a student's application
moves from Submitted to Committed, the "Submitted" state is gone — there's no
way for the office to see how many applications sat in Submitted last week, or
how many moved out of it over the last month. Every week's picture erases the
week before.

That makes several genuinely important questions unanswerable:

- **Weekly reporting** — "how many new applications came in this week, and
  where are they landing?" needs a comparison with last week.
- **Cycle tracking** — "how is Fall 2026 filling compared to Fall 2025 at this
  point in the cycle?" needs a year of history at weekly resolution.
- **Bottleneck detection** — "students are getting stuck in In Review — how
  long, and for which programs?" needs to reconstruct status transitions.

The office's existing option — manual weekly copy-paste into a spreadsheet —
loses fidelity fast, breaks silently when someone forgets a week, and can't
support any real analysis.

## The design

Every week, an admin exports the current state from Via as an Excel file and
runs one command:

```
python ingest_snapshot.py
```

The script cleans and appends the export to a DuckDB database as a full copy
tagged with that week's date. The database therefore accumulates one row per
application per week, forever. Two Excel sheets in an analysis workbook are
refreshed on each run: `snapshot_data` (a rolling 14 months of raw rows) and
`weekly_movements` (this week vs. last week, activity only).

Analysts work in the workbook itself — COUNTIFS formulas against those two
sheets drive a Status Funnel (point-in-time inventory by status and program
category), a Week over Week compare (any two dates side by side), and a This
Week's Activity summary (new arrivals, status changes, departures).

### Why these choices

**DuckDB, not Postgres.** Single-file, embedded, zero-admin. The office's data
volume is small (roughly 5,000 applications × 52 weeks = ~250,000 rows per
year) and no one else needs concurrent write access. DuckDB's columnar storage
handles the analytical queries well, and the whole database is a single file
that lives in the same folder as the script — no server, no credentials, no
DBA. A relational store would be over-engineered for this scale.

**Weekly snapshots, not change data capture.** Via has no CDC hooks; polling
its API would be brittle and rate-limited. A weekly full export is simple,
auditable (the raw exports are archived), and matches the office's actual
reporting cadence — nobody needs sub-day resolution on a study abroad
application cycle.

**Derive categorization in views, not at ingest.** The `program_category`
column (Institutional Direct / Affiliated Provider / Faculty-Led / Exchange /
Student-Proposed / Other Internal) is computed from source fields at query
time, not stamped onto rows at load time. This is deliberate: the office's
categorization rules will change, and when they do, updating a view definition
retroactively fixes all history. Stamping the value into rows would mean
either accepting drift or reprocessing every archived export.

**Excel as the presentation layer.** The end user is a director whose fluency
is Excel. Building a Streamlit dashboard would be more technically satisfying
but would lose the pivot-table freedom she uses daily. The pipeline meets her
where she is: two well-shaped tables that her COUNTIFS formulas already know
how to talk to.

**Term names standardized via a CSV lookup.** Via lets admins create custom
term names for institutional programs (e.g. "Institutional Direct: Fall 2026,
Early Start"), which explode the term dimension for reporting. A CSV
(`term_name_map.csv`) maps custom names to standard terms; anyone in the
office can edit it in Excel, and it's reloaded on every ingest run. Unknown
term names pass through raw and are surfaced in the run output so the map can
be built up incrementally rather than requiring all custom names to be
predicted up front.

## Getting started

```bash
# 1. Install dependencies
pip install -r requirements.txt

# 2. Generate a few weeks of synthetic data
python generate_synthetic_data.py

# 3. Create an empty analysis workbook
#    (Excel, save as "Analysis Workbook.xlsx" in the project root)

# 4. Ingest each week
python ingest_snapshot.py --file snapshot_2026-06-03.xlsx
python ingest_snapshot.py --file snapshot_2026-06-10.xlsx
python ingest_snapshot.py --file snapshot_2026-06-17.xlsx
# ... and so on
```

The synthetic data generator produces six weeks of plausible weekly exports
where application IDs persist across weeks, applications transition between
statuses probabilistically, and new applications arrive at a realistic rate.
It's a self-contained way to see the whole pipeline in action.

## Structure

```
├── README.md
├── schema.sql                    DuckDB schema and analysis views
├── ingest_snapshot.py            Clean, load, refresh workbook
├── generate_synthetic_data.py    Realistic multi-week test data
├── term_name_map.csv             Standardization lookup (editable in Excel)
├── requirements.txt
├── LICENSE
├── raw_exports/                  Weekly export archive (empty until you run generate_synthetic_data.py)
└── docs/
    ├── architecture.md           Design decisions in more detail [not yet added]
    └── screenshots/              Workbook sheets against synthetic data [not yet added]
```

`raw_exports/` ships empty (populated by `generate_synthetic_data.py`). `docs/architecture.md` and `docs/screenshots/` are placeholders for a deeper design write-up and workbook screenshots — see `reports/case-study.md` for the decision-focused version in the meantime.

## Key design decisions in one place

| Decision | Chose | Rejected | Because |
|---|---|---|---|
| Storage | DuckDB (single file) | Postgres | Small data, single writer, no DBA. |
| Ingest cadence | Weekly full snapshot | Real-time CDC | No source hooks; weekly matches reporting cadence. |
| Categorization | Derived in views | Stamped at load | Rules change; retroactive fix beats reprocessing. |
| Presentation | Excel workbook | Web dashboard | End user's fluency is Excel + pivot tables. |
| Term names | CSV lookup, editable | Hardcoded | Non-technical office staff can maintain it. |
| Movement view | Pre-computed in SQL | Live COUNTIFS in Excel | Anti-join logic is cleaner in SQL than helper columns. |

## Lessons learned

A few things that turned out to be worth naming (and would go into the runbook
at a real office):

**Openpyxl won't clear a sheet's column structure with `delete_rows`.** If a
previous run left column N with formatting but no data, subsequent `append`
calls silently drop the 14th column even though the dataframe has 14. Fix:
delete the sheet entirely and recreate it on each run.

**Application IDs are the stable key.** Over two consecutive weeks in the
synthetic data, ~4560 IDs appear in both, ~40 are new, ~2 depart. The two
departures are usually abandoned Incomplete drafts — legitimate but easy to
miss without a snapshot pipeline.

**The "current inventory" view is dominated by Withdrawn.** After a few
cycles, Withdrawn applications from years past outweigh anything current.
That's a legitimate view but a misleading headline — the Week over Week view
is often the more useful daily driver.

## License

MIT.
