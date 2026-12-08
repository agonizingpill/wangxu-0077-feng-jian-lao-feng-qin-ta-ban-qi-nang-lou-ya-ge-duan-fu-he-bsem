CREATE TABLE organs(code text PRIMARY KEY, name text NOT NULL);
CREATE TABLE organ_bellows(code text PRIMARY KEY, organ_code text NOT NULL REFERENCES organs(code),
    valve_serial text UNIQUE NOT NULL, segment text NOT NULL, min_hold_ratio double precision NOT NULL
    CHECK(min_hold_ratio BETWEEN .70 AND .99), UNIQUE(organ_code,segment));
