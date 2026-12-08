CREATE TABLE duct_isolations(code text PRIMARY KEY, bellows_code text NOT NULL REFERENCES organ_bellows(code),
    witnessed_valve text NOT NULL, isolation_receipt text UNIQUE NOT NULL, opened_by text NOT NULL REFERENCES users(username));
CREATE TABLE pressure_traces(code text PRIMARY KEY, isolation_code text NOT NULL REFERENCES duct_isolations(code),
    phase text NOT NULL CHECK(phase IN ('before','hold')), actual_valve text NOT NULL, samples jsonb NOT NULL,
    fingerprint text NOT NULL UNIQUE CHECK(length(fingerprint)=64), recorded_by text NOT NULL REFERENCES users(username),
    measured_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE calibration_traces(code text PRIMARY KEY, samples jsonb NOT NULL,
    leakage boolean NOT NULL);
CREATE TABLE leakage_findings(trace_code text PRIMARY KEY REFERENCES pressure_traces(code), leakage boolean NOT NULL,
    leak_probability double precision NOT NULL CHECK(leak_probability BETWEEN 0 AND 1),
    hold_ratio double precision NOT NULL, reference_digest text NOT NULL CHECK(length(reference_digest)=64), features jsonb NOT NULL);
