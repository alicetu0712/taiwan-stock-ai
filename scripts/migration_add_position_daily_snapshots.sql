-- migration_add_position_daily_snapshots.sql
-- Adds position_daily_snapshots and position_snapshot_revisions tables to Neon (PostgreSQL).
--
-- Design:
--   - position_daily_snapshots: append-only, one row per (position_id, snapshot_date).
--     JSONB/text[] used for structured fields (vs. Text in SQLite models).
--   - position_snapshot_revisions: audit trail for corrections to initial snapshots.
--
-- Safety:
--   - Both tables created with IF NOT EXISTS → safe to re-run.
--   - No DROP; no modification to existing tables.
--   - Unique constraint on (position_id, snapshot_date) prevents duplicate inserts.
--
-- BACKUP before running:
--   pg_dump $DATABASE_URL --table=actual_positions --table=position_plan_changes \
--     -f backup_pre_snapshot_migration.sql
--
-- ROLLBACK (if needed before any data is written):
--   DROP TABLE IF EXISTS position_snapshot_revisions;
--   DROP TABLE IF EXISTS position_daily_snapshots;

BEGIN;

-- ── position_daily_snapshots ──────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS position_daily_snapshots (
    id                     SERIAL PRIMARY KEY,
    position_id            INTEGER NOT NULL
                           REFERENCES actual_positions(id) ON DELETE RESTRICT,
    snapshot_date          DATE    NOT NULL,

    -- Position state
    remaining_shares       INTEGER,
    status_code            VARCHAR(30),
    current_price          NUMERIC(10, 2),
    avg_cost               NUMERIC(10, 2),
    unrealized_pct         NUMERIC(6, 2),

    -- Plan prices (snapshot of values at this date)
    stop_price             NUMERIC(10, 2),
    t1_price               NUMERIC(10, 2),
    t2_price               NUMERIC(10, 2),

    -- Distance metrics
    dist_stop_pct          NUMERIC(6, 2),
    dist_t1_pct            NUMERIC(6, 2),
    dist_t2_pct            NUMERIC(6, 2),

    -- Technical
    ma20                   NUMERIC(10, 2),
    ma60                   NUMERIC(10, 2),

    -- Delta vs yesterday
    prev_status_code       VARCHAR(30),
    status_changed         BOOLEAN DEFAULT FALSE,
    price_change_pct       NUMERIC(6, 2),

    -- Analysis content (TEXT — stored as JSON strings; matches ORM Text columns)
    decision_rule_version  VARCHAR(20) DEFAULT 'v2.0',
    reason_codes           TEXT,            -- JSON array string: '["NEAR_STOP","MA_BEARISH"]'
    evidence               TEXT,            -- JSON object string
    summary                TEXT,
    risk_factors           TEXT,            -- JSON array string
    next_observation       TEXT,            -- JSON array string
    original_thesis_status VARCHAR(30),

    -- Data quality
    data_quality_status    VARCHAR(30),
    price_stale            BOOLEAN DEFAULT FALSE,
    source_dates           TEXT,            -- JSON object string: '{"price":"2026-12-17",...}'

    -- Frozen plan at this date
    plan_snapshot          TEXT,            -- JSON object string

    -- Metadata
    computed_at            TIMESTAMPTZ DEFAULT NOW()
);

-- Idempotency guard: one initial snapshot per (position_id, snapshot_date)
CREATE UNIQUE INDEX IF NOT EXISTS uq_pos_snapshot_date
    ON position_daily_snapshots (position_id, snapshot_date);

CREATE INDEX IF NOT EXISTS idx_pos_snapshots_position_id
    ON position_daily_snapshots (position_id);

CREATE INDEX IF NOT EXISTS idx_pos_snapshots_snapshot_date
    ON position_daily_snapshots (snapshot_date DESC);


-- ── position_snapshot_revisions ───────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS position_snapshot_revisions (
    id          SERIAL PRIMARY KEY,
    snapshot_id INTEGER NOT NULL
                REFERENCES position_daily_snapshots(id) ON DELETE RESTRICT,
    revised_at  TIMESTAMPTZ DEFAULT NOW(),
    reason      TEXT NOT NULL,
    changes     TEXT         -- JSON object string: before/after values of corrected fields
);

CREATE INDEX IF NOT EXISTS idx_snapshot_revisions_snapshot_id
    ON position_snapshot_revisions (snapshot_id);


COMMIT;

-- Verification queries (run after migration):
--   SELECT COUNT(*) FROM position_daily_snapshots;         -- should be 0
--   SELECT COUNT(*) FROM position_snapshot_revisions;      -- should be 0
--   \d position_daily_snapshots
--   \d position_snapshot_revisions
