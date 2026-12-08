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
    return conn.execute("INSERT INTO calibration_traces VALUES (%s,%s,%s) RETURNING *",
                        (form.code, Jsonb(form.samples), form.leakage)).fetchone()


def coefficients(series):
    ratio = np.array(series) / series[0]
    slope = float(np.polyfit(np.arange(len(series)), ratio, 1)[0])
    deltas = np.diff(ratio)
    return [float(ratio[-1]), slope, float(min(deltas)), float(np.abs(deltas).mean())]


def classify(conn, series):
    rows = conn.execute("SELECT * FROM calibration_traces ORDER BY code").fetchall()
    labels = [row["leakage"] for row in rows]
    if min(labels.count(False), labels.count(True)) < 12:
        raise DomainError(409, "Each leakage class requires twelve bench references")
    model = RandomForestClassifier(n_estimators=48, random_state=771, max_depth=5, n_jobs=1)
    model.fit([coefficients(item["samples"]) for item in rows], labels)
    vector = coefficients(series)
    probability = float(model.predict_proba([vector])[0, 1])
    digest = sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()
    details = dict(zip(("hold_ratio", "slope", "steepest_drop", "mean_drift"), vector, strict=True))
    return probability, digest, {"pressure_features": details, "training_rows": len(rows)}
