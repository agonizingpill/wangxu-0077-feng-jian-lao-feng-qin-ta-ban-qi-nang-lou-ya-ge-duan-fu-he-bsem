CREATE TABLE bellows_repairs(isolation_code text PRIMARY KEY REFERENCES duct_isolations(code),
    before_trace text NOT NULL UNIQUE REFERENCES leakage_findings(trace_code), patched_seam text NOT NULL,
    repair_receipt text UNIQUE NOT NULL, repaired_by text NOT NULL REFERENCES users(username), repaired_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE organ_releases(isolation_code text PRIMARY KEY REFERENCES bellows_repairs(isolation_code),
    hold_trace text NOT NULL UNIQUE REFERENCES leakage_findings(trace_code), release_receipt text UNIQUE NOT NULL,
    reviewed_by text NOT NULL REFERENCES users(username), reviewed_at timestamptz NOT NULL DEFAULT now());
