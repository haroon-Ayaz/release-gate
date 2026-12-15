-- release-gate persistence schema. Idempotent: safe to run on every start.
-- Check runs are append-only: UPDATE, DELETE and TRUNCATE on the run tables raise.

CREATE TABLE IF NOT EXISTS jobs (
    job_id      text PRIMARY KEY,
    first_seen  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS check_runs (
    id           bigserial PRIMARY KEY,
    job_id       text NOT NULL REFERENCES jobs (job_id),
    started_at   timestamptz NOT NULL DEFAULT now(),
    mode         text NOT NULL,
    passed       boolean NOT NULL,
    n_findings   integer NOT NULL,
    rules_run    text[] NOT NULL DEFAULT '{}',
    tool_version text NOT NULL,
    job_dir      text NOT NULL
);
CREATE INDEX IF NOT EXISTS check_runs_job_idx ON check_runs (job_id, id);

-- Exact file hashes that one run checked.
CREATE TABLE IF NOT EXISTS run_files (
    run_id   bigint NOT NULL REFERENCES check_runs (id),
    rel_path text NOT NULL,
    sha256   text NOT NULL,
    PRIMARY KEY (run_id, rel_path)
);

CREATE TABLE IF NOT EXISTS findings (
    id        bigserial PRIMARY KEY,
    run_id    bigint NOT NULL REFERENCES check_runs (id),
    part_id   text,
    rule_id   text NOT NULL,
    rule_name text NOT NULL,
    severity  text NOT NULL,
    message   text NOT NULL,
    expected  text,
    actual    text
);
-- Feature locator (Finding.feature, e.g. "hole@(96.0,37.0)" or "edge:L2"). Added after first release.
-- ADD COLUMN does not touch rows, so the immutability triggers are unaffected.
ALTER TABLE findings ADD COLUMN IF NOT EXISTS feature text;
CREATE INDEX IF NOT EXISTS findings_run_idx ON findings (run_id);

-- Latest known state of each part (mutable summary, updated on every run).
CREATE TABLE IF NOT EXISTS parts (
    job_id       text NOT NULL REFERENCES jobs (job_id),
    part_id      text NOT NULL,
    material     text,
    length_mm    double precision,
    width_mm     double precision,
    thickness_mm double precision,
    revision     text,
    PRIMARY KEY (job_id, part_id)
);

-- Revision each file kind declared for each part, as observed by one run.
CREATE TABLE IF NOT EXISTS revisions (
    id        bigserial PRIMARY KEY,
    run_id    bigint NOT NULL REFERENCES check_runs (id),
    job_id    text NOT NULL REFERENCES jobs (job_id),
    part_id   text NOT NULL,
    file_kind text NOT NULL,
    revision  text NOT NULL
);
CREATE INDEX IF NOT EXISTS revisions_run_idx ON revisions (run_id);

-- Every distinct file content ever seen for a job.
CREATE TABLE IF NOT EXISTS files (
    id          bigserial PRIMARY KEY,
    job_id      text NOT NULL REFERENCES jobs (job_id),
    rel_path    text NOT NULL,
    sha256      text NOT NULL,
    size_bytes  bigint,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (job_id, rel_path, sha256)
);

-- Immutability: any UPDATE, DELETE or TRUNCATE on a run table is rejected.
CREATE OR REPLACE FUNCTION release_gate_forbid_mutation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'release-gate run records are immutable: % on % is not allowed',
        TG_OP, TG_TABLE_NAME;
END;
$$;

DROP TRIGGER IF EXISTS check_runs_immutable ON check_runs;
CREATE TRIGGER check_runs_immutable
    BEFORE UPDATE OR DELETE OR TRUNCATE ON check_runs
    FOR EACH STATEMENT EXECUTE FUNCTION release_gate_forbid_mutation();

DROP TRIGGER IF EXISTS run_files_immutable ON run_files;
CREATE TRIGGER run_files_immutable
    BEFORE UPDATE OR DELETE OR TRUNCATE ON run_files
    FOR EACH STATEMENT EXECUTE FUNCTION release_gate_forbid_mutation();

DROP TRIGGER IF EXISTS findings_immutable ON findings;
CREATE TRIGGER findings_immutable
    BEFORE UPDATE OR DELETE OR TRUNCATE ON findings
    FOR EACH STATEMENT EXECUTE FUNCTION release_gate_forbid_mutation();

DROP TRIGGER IF EXISTS revisions_immutable ON revisions;
CREATE TRIGGER revisions_immutable
    BEFORE UPDATE OR DELETE OR TRUNCATE ON revisions
    FOR EACH STATEMENT EXECUTE FUNCTION release_gate_forbid_mutation();
