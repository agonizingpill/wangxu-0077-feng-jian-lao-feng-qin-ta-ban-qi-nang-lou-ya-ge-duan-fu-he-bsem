"""Fit leakage on scaled decline, slope and recovery between pressure ticks."""
from hashlib import sha256
import json

import numpy as np
from psycopg.types.json import Jsonb
from sklearn.ensemble import RandomForestClassifier

from core.errors import DomainError
from domain.inventory import Ref
from domain.isolations import Pressure

from pydantic import BaseModel, Field


class BaselineForm(BaseModel):
    code: Ref
    samples: list[Pressure] = Field(min_length=8, max_length=8)
    leakage: bool


def learn_reference(conn, form):
    # Natural key is the reference code: a retried backfill must return the
    # original reference instead of inserting a second row or failing the batch.
    conn.execute(
        "INSERT INTO calibration_traces(code, samples, leakage) VALUES (%s,%s,%s) "
        "ON CONFLICT (code) DO NOTHING",
        (form.code, Jsonb(form.samples), form.leakage),
    )
    return conn.execute(
        "SELECT * FROM calibration_traces WHERE code=%s", (form.code,)
    ).fetchone()


def coefficients(series):
    ratio = np.array(series, dtype=float) / series[0]
    slope = float(np.polyfit(np.arange(len(series)), ratio, 1)[0])
    deltas = np.diff(ratio)
    return [float(ratio[-1]), slope, float(min(deltas)), float(np.abs(deltas).mean())]


def feature_matrix(samples_list):
    """Vector of the four bench features for every eight-tick trace."""
    return np.array([coefficients(item) for item in samples_list], dtype=float)


def reference_rows(conn):
    return conn.execute("SELECT * FROM calibration_traces ORDER BY code").fetchall()


def fit_reference_model(conn):
    """Fit the 48-tree forest once on the current reference set.

    The training matrix and random state are identical to the per-trace
    ``classify`` path, so batched reviews reproduce the reported diagnoses
    while fitting the forest only once for a whole batch.
    """
    rows = reference_rows(conn)
    labels = [bool(row["leakage"]) for row in rows]
    if min(labels.count(False), labels.count(True)) < 12:
        raise DomainError(409, "Each leakage class requires twelve bench references")
    model = RandomForestClassifier(n_estimators=48, random_state=771, max_depth=5, n_jobs=1)
    model.fit(feature_matrix([row["samples"] for row in rows]), labels)
    digest = sha256(json.dumps(rows, sort_keys=True, default=str).encode()).hexdigest()
    return model, digest, rows


def classify(conn, series):
    model, digest, rows = fit_reference_model(conn)
    vector = coefficients(series)
    probability = float(model.predict_proba([vector])[0, 1])
    details = dict(zip(("hold_ratio", "slope", "steepest_drop", "mean_drift"), vector, strict=True))
    return probability, digest, {"pressure_features": details, "training_rows": len(rows)}
