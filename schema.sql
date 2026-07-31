-- ============================================================================
-- Study Abroad Application Snapshot Database
-- DuckDB schema | Grain: one row per application per snapshot date
-- ============================================================================
-- The upstream SaaS system (Via TRM in the example) only ever shows the
-- present state of an application; once a status changes, the previous state
-- is lost. This schema captures a full copy of every application every week,
-- so we can reconstruct how the current cycle built up, compare week over
-- week, and eventually compare year over year.

CREATE TABLE IF NOT EXISTS application_snapshots (
    -- Snapshot metadata (added on ingest, not from the source system)
    snapshot_date              DATE        NOT NULL,  -- weekly pull date
    source_file                VARCHAR,               -- raw export filename, for audit trail

    -- Keys
    application_id             VARCHAR     NOT NULL,
    user_id                    VARCHAR     NOT NULL,

    -- Funnel state
    application_status         VARCHAR,
    tracking_step               VARCHAR,
    application_template       VARCHAR,
    application_tags_raw       VARCHAR,               -- multi-value, stored as exported; do not parse

    -- Program dimensions
    program_id                 VARCHAR,
    program_name               VARCHAR,
    program_type                VARCHAR,
    internal_authorized        VARCHAR,               -- 'Internal' / 'Authorized'
    organization_name          VARCHAR,               -- provider

    -- Term & location
    term_name_raw              VARCHAR,               -- as exported (may be custom internal name)
    term_name_std              VARCHAR,               -- standardized on ingest (Fall 2026, Spring 2027, ...)
    term_start_date            DATE,
    term_end_date               DATE,
    countries_raw               VARCHAR,               -- as exported
    countries_std               VARCHAR,               -- 'Various' when multiple
    cities                      VARCHAR,

    -- Event dates (velocity analysis)
    application_created_on     DATE,
    application_submitted_on   DATE,
    application_status_updated DATE,
    application_deadline       DATE,

    -- Student dimensions (data-synced in the source system; may lag for new applications)
    college                     VARCHAR,
    primary_major                VARCHAR,
    secondary_major              VARCHAR,

    -- Diagnostics
    sso_status                  VARCHAR,               -- 'SSO' / 'Non-SSO': distinguishes sync delay from non-SSO login
    withdrawn_on                DATE,
    deferred_on                 DATE,

    PRIMARY KEY (snapshot_date, application_id)
);

-- Term name standardization lookup, maintained as custom terms are created.
-- Internal/custom names (e.g. custom institutional program tracks) map to
-- standard terms (Fall 2026, Spring 2027) so reporting rolls up cleanly.
CREATE TABLE IF NOT EXISTS term_name_map (
    term_name_raw  VARCHAR PRIMARY KEY,
    term_name_std  VARCHAR NOT NULL,                  -- standard term (Fall 2026, ...)
    cycle_year     INTEGER NOT NULL,                  -- e.g. 2026: the year YoY comparisons key on
    season         VARCHAR NOT NULL                   -- Fall / Winter / Spring / Spring Break / Summer / Spring-Summer / Academic Year
);

-- Ingest log: one row per successful weekly load, for the runbook and gap-spotting.
CREATE TABLE IF NOT EXISTS ingest_log (
    snapshot_date  DATE PRIMARY KEY,
    source_file    VARCHAR NOT NULL,
    rows_loaded    INTEGER NOT NULL,
    loaded_at      TIMESTAMP DEFAULT current_timestamp,
    notes          VARCHAR
);

-- ============================================================================
-- Analysis views
-- ============================================================================

-- Most recent snapshot only (the "current state" view).
CREATE OR REPLACE VIEW v_latest AS
SELECT *
FROM application_snapshots
WHERE snapshot_date = (SELECT max(snapshot_date) FROM application_snapshots);

-- Funnel counts: applications and unique users by snapshot, status, and slice.
CREATE OR REPLACE VIEW v_funnel_counts AS
SELECT
    snapshot_date,
    term_name_std,
    program_type,
    internal_authorized,
    countries_std,
    application_status,
    count(*)                        AS applications,
    count(DISTINCT user_id)         AS unique_users
FROM application_snapshots
GROUP BY ALL;

-- Year-over-year alignment: tags each snapshot with its ISO week so
-- "same point in the cycle" comparisons line up across years.
CREATE OR REPLACE VIEW v_yoy AS
SELECT
    year(snapshot_date)      AS snapshot_year,
    weekofyear(snapshot_date) AS snapshot_week,
    snapshot_date,
    term_name_std,
    program_type,
    application_status,
    count(*)                 AS applications,
    count(DISTINCT user_id)  AS unique_users
FROM application_snapshots
GROUP BY ALL;

-- Status transitions: what changed between consecutive snapshots, per application.
-- New applications appear with prev_status NULL; withdrawn/vanished rows can be
-- found by reversing the join.
CREATE OR REPLACE VIEW v_status_transitions AS
WITH ordered AS (
    SELECT
        application_id,
        snapshot_date,
        application_status,
        lag(application_status) OVER (
            PARTITION BY application_id ORDER BY snapshot_date
        ) AS prev_status
    FROM application_snapshots
)
SELECT *
FROM ordered
WHERE prev_status IS DISTINCT FROM application_status;

-- Excel extract source: one tidy denormalized table for the analysis workbook.
-- The program_category CASE derives standardized program categories from
-- source fields; storing raw and deriving in a view lets us fix categorization
-- retroactively by dropping and recreating the view, no data reload needed.
CREATE OR REPLACE VIEW v_excel_extract AS
SELECT
    snapshot_date,
    term_name_std        AS term,
    program_type,
    internal_authorized,
    organization_name    AS provider,
    program_name,
    countries_std        AS country,
    application_status,
    tracking_step,
    college,
    primary_major,
    application_id,
    user_id,
    CASE
        WHEN program_name LIKE '%Institutional Direct%' THEN 'Institutional Direct'
        WHEN program_type LIKE '%Faculty/Teacher Led%' THEN 'Faculty-Led'
        WHEN program_name IN ('Student-Proposed Program', 'Unlisted Provider Program') THEN 'Student-Proposed'
        WHEN program_type LIKE '%Exchange%' THEN 'Exchange'
        WHEN internal_authorized = 'Authorized' THEN 'Affiliated Provider'
        ELSE 'Other Internal'
    END AS program_category
FROM application_snapshots;

-- Weekly movement between the two most recent snapshots.
-- Compares the latest snapshot against the one immediately before it and
-- classifies every application as new, moved, or departed.
-- Unchanged applications are excluded by design (the sheet answers "what
-- changed this week", not "what still exists").
CREATE OR REPLACE VIEW v_weekly_movements AS
WITH two_weeks AS (
    SELECT DISTINCT snapshot_date
    FROM application_snapshots
    ORDER BY snapshot_date DESC
    LIMIT 2
),
latest AS (SELECT max(snapshot_date) AS d FROM two_weeks),
prior  AS (SELECT min(snapshot_date) AS d FROM two_weeks),
a AS (
    SELECT * FROM application_snapshots
    WHERE snapshot_date = (SELECT d FROM prior)
),
b AS (
    SELECT * FROM application_snapshots
    WHERE snapshot_date = (SELECT d FROM latest)
)
-- New: in latest but not in prior
SELECT
    (SELECT d FROM prior)  AS date_a,
    (SELECT d FROM latest) AS date_b,
    'new'                  AS movement_type,
    b.application_id,
    NULL                   AS status_before,
    b.application_status   AS status_after,
    b.program_name,
    b.program_type,
    b.internal_authorized,
    b.term_name_std,
    b.college,
    CASE
        WHEN b.program_name LIKE '%Institutional Direct%' THEN 'Institutional Direct'
        WHEN b.program_type LIKE '%Faculty/Teacher Led%' THEN 'Faculty-Led'
        WHEN b.program_name IN ('Student-Proposed Program', 'Unlisted Provider Program') THEN 'Student-Proposed'
        WHEN b.program_type LIKE '%Exchange%' THEN 'Exchange'
        WHEN b.internal_authorized = 'Authorized' THEN 'Affiliated Provider'
        ELSE 'Other Internal'
    END AS program_category
FROM b
WHERE b.application_id NOT IN (SELECT application_id FROM a)

UNION ALL

-- Moved: in both, status changed
SELECT
    (SELECT d FROM prior)  AS date_a,
    (SELECT d FROM latest) AS date_b,
    'moved'                AS movement_type,
    b.application_id,
    a.application_status   AS status_before,
    b.application_status   AS status_after,
    b.program_name,
    b.program_type,
    b.internal_authorized,
    b.term_name_std,
    b.college,
    CASE
        WHEN b.program_name LIKE '%Institutional Direct%' THEN 'Institutional Direct'
        WHEN b.program_type LIKE '%Faculty/Teacher Led%' THEN 'Faculty-Led'
        WHEN b.program_name IN ('Student-Proposed Program', 'Unlisted Provider Program') THEN 'Student-Proposed'
        WHEN b.program_type LIKE '%Exchange%' THEN 'Exchange'
        WHEN b.internal_authorized = 'Authorized' THEN 'Affiliated Provider'
        ELSE 'Other Internal'
    END AS program_category
FROM b
JOIN a USING (application_id)
WHERE a.application_status IS DISTINCT FROM b.application_status

UNION ALL

-- Departed: in prior but not in latest (keep the LAST-KNOWN state)
SELECT
    (SELECT d FROM prior)  AS date_a,
    (SELECT d FROM latest) AS date_b,
    'departed'             AS movement_type,
    a.application_id,
    a.application_status   AS status_before,
    NULL                   AS status_after,
    a.program_name,
    a.program_type,
    a.internal_authorized,
    a.term_name_std,
    a.college,
    CASE
        WHEN a.program_name LIKE '%Institutional Direct%' THEN 'Institutional Direct'
        WHEN a.program_type LIKE '%Faculty/Teacher Led%' THEN 'Faculty-Led'
        WHEN a.program_name IN ('Student-Proposed Program', 'Unlisted Provider Program') THEN 'Student-Proposed'
        WHEN a.program_type LIKE '%Exchange%' THEN 'Exchange'
        WHEN a.internal_authorized = 'Authorized' THEN 'Affiliated Provider'
        ELSE 'Other Internal'
    END AS program_category
FROM a
WHERE a.application_id NOT IN (SELECT application_id FROM b);
