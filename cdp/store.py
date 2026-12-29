"""SQLite schema for the clean, de-identified research store."""
SCHEMA = """
PRAGMA journal_mode = OFF;
PRAGMA synchronous = OFF;

CREATE TABLE patients (
    patient_id  TEXT PRIMARY KEY,   -- keyed hash, never the source Id
    birth_date  TEXT NOT NULL,      -- YYYY-MM-DD, date-shifted
    death_date  TEXT,
    gender      TEXT,
    race        TEXT,
    ethnicity   TEXT
);
CREATE TABLE conditions (
    patient_id  TEXT NOT NULL REFERENCES patients(patient_id),
    encounter_id TEXT,
    start_date  TEXT NOT NULL,
    stop_date   TEXT,               -- NULL = still active
    snomed_code TEXT NOT NULL,
    description TEXT,
    after_death INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE medications (
    patient_id  TEXT NOT NULL REFERENCES patients(patient_id),
    encounter_id TEXT,
    start_date  TEXT NOT NULL,
    stop_date   TEXT,
    rxnorm_code TEXT NOT NULL,
    description TEXT,
    generic_name TEXT NOT NULL,
    reason_code TEXT,
    after_death INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE observations (
    patient_id  TEXT NOT NULL REFERENCES patients(patient_id),
    encounter_id TEXT,
    obs_date    TEXT NOT NULL,
    loinc_code  TEXT NOT NULL,
    description TEXT,
    value_num   REAL,
    value_text  TEXT,
    unit        TEXT,               -- canonical unit for this LOINC code
    source_unit TEXT,               -- unit as written, kept for audit
    value_type  TEXT,
    after_death INTEGER NOT NULL DEFAULT 0
);
-- How many rows each rule touched.
CREATE TABLE rule_counts (
    source_file TEXT, rule TEXT, action TEXT, rows INTEGER
);
CREATE TABLE run_info (key TEXT PRIMARY KEY, value TEXT);
"""

INDEXES = """
CREATE INDEX ix_cond ON conditions(snomed_code, patient_id);
CREATE INDEX ix_med  ON medications(generic_name, patient_id, start_date);
CREATE INDEX ix_obs  ON observations(loinc_code, patient_id, obs_date);
"""

# The reject log lives in a separate audit file (audit.db) for the data
# steward only: its reasons quote the offending raw value (e.g. an unshifted
# date), so it must never be handed to researchers with clinical.db.
AUDIT_SCHEMA = """
CREATE TABLE rejects (
    source_file TEXT, source_line INTEGER, rule TEXT, reason TEXT, patient_id TEXT
);
"""
