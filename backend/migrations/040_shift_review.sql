-- Month-end shift handover review: resumable reference backfill and the
-- reconciled eight-tick review sheet (班次复核单).
CREATE TABLE reference_batches (
    batch_id text PRIMARY KEY,
    status text NOT NULL DEFAULT 'receiving' CHECK (status IN ('receiving', 'complete')),
    item_count integer NOT NULL DEFAULT 0 CHECK (item_count >= 0),
    created_by text NOT NULL REFERENCES users(username),
    created_at timestamptz NOT NULL DEFAULT now(),
    completed_at timestamptz
);

CREATE TABLE reference_batch_items (
    batch_id text NOT NULL REFERENCES reference_batches(batch_id) ON DELETE CASCADE,
    item_code text NOT NULL,
    leakage boolean NOT NULL,
    fingerprint text NOT NULL CHECK (length(fingerprint) = 64),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (batch_id, item_code)
);
CREATE INDEX reference_batch_items_code ON reference_batch_items(item_code);

CREATE TABLE shift_review_sheets (
    sheet_id text PRIMARY KEY,
    batch_key text UNIQUE,
    status text NOT NULL DEFAULT 'ready' CHECK (status IN ('processing', 'ready', 'failed')),
    trace_count integer NOT NULL DEFAULT 0,
    diagnosed_leak_count integer NOT NULL DEFAULT 0,
    model_leak_count integer NOT NULL DEFAULT 0,
    hold_retest_total integer NOT NULL DEFAULT 0,
    hold_retest_leak_count integer NOT NULL DEFAULT 0,
    review_leak_count integer NOT NULL DEFAULT 0,
    repair_queue_count integer NOT NULL DEFAULT 0,
    signed_off_count integer NOT NULL DEFAULT 0,
    awaiting_release_count integer NOT NULL DEFAULT 0,
    false_alarm_count integer NOT NULL DEFAULT 0,
    elapsed_ms integer NOT NULL DEFAULT 0,
    error text,
    created_by text NOT NULL REFERENCES users(username),
    created_at timestamptz NOT NULL DEFAULT now(),
    completed_at timestamptz
);

CREATE TABLE shift_review_items (
    sheet_id text NOT NULL REFERENCES shift_review_sheets(sheet_id) ON DELETE CASCADE,
    position integer NOT NULL,
    trace_code text NOT NULL REFERENCES pressure_traces(code),
    isolation_code text NOT NULL REFERENCES duct_isolations(code),
    bellows_code text NOT NULL REFERENCES organ_bellows(code),
    phase text NOT NULL,
    model_leakage boolean,
    model_probability double precision,
    before_hold_ratio double precision NOT NULL,
    before_slope double precision NOT NULL,
    steepest_drop double precision NOT NULL,
    mean_drift double precision NOT NULL,
    obvious_drop boolean NOT NULL,
    hold_trace_code text REFERENCES pressure_traces(code),
    hold_hold_ratio double precision,
    hold_min_ratio double precision,
    hold_failed boolean,
    release_isolation text REFERENCES organ_releases(isolation_code),
    release_receipt text,
    reviewed_by text,
    reviewed_at timestamptz,
    repair_receipt text,
    verdict text NOT NULL CHECK (verdict IN
        ('signed_off', 'confirmed_leak', 'pending_repair', 'awaiting_signoff', 'minor_drift')),
    queue_stage text NOT NULL CHECK (queue_stage IN
        ('released', 'awaiting_repair', 'awaiting_release', 'none')),
    reason text NOT NULL,
    PRIMARY KEY (sheet_id, trace_code)
);
CREATE INDEX shift_review_items_queue
    ON shift_review_items(sheet_id, queue_stage)
    WHERE queue_stage = 'awaiting_repair';
CREATE INDEX shift_review_items_isolation ON shift_review_items(isolation_code);
