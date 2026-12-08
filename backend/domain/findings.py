"""Persist worker-backed classifications tied to recorded pressure traces."""
from psycopg.types.json import Jsonb

from core.errors import DomainError
from core.jobs import enqueue
from domain.isolations import current, trace
from domain.leak_model import classify


def result(conn, code, *, required=True):
    row = conn.execute("SELECT * FROM leakage_findings WHERE trace_code=%s", (code,)).fetchone()
    if required and row is None:
        raise DomainError(409, "The pressure trace still needs a model finding")
    return row


def queue(conn, code):
    evidence = trace(conn, code)
    current(conn, evidence["isolation_code"])
    prior = result(conn, code, required=False)
    if prior is not None:
        # The diagnosis record already exists; replay returns the original
        # job descriptor instead of enqueueing another diagnosis.
        job = conn.execute(
            "SELECT id, kind, status FROM jobs "
            "WHERE kind='diagnose_bellows' AND payload->>'code'=%s "
            "ORDER BY id DESC LIMIT 1",
            (code,),
        ).fetchone()
        return dict(job) if job is not None else {"id": None, "kind": "diagnose_bellows", "status": "succeeded"}
    pending = conn.execute(
        "SELECT id, kind, status FROM jobs "
        "WHERE kind='diagnose_bellows' AND payload->>'code'=%s AND status='queued' "
        "ORDER BY id DESC LIMIT 1",
        (code,),
    ).fetchone()
    if pending is not None:
        return dict(pending)
    return enqueue(conn, "diagnose_bellows", {"code": code})


def calculate(conn, code):
    evidence = trace(conn, code)
    current(conn, evidence["isolation_code"])
    prior = result(conn, code, required=False)
    if prior is not None:
        return prior
    probability, digest, model = classify(conn, evidence["samples"])
    return conn.execute(
        "INSERT INTO leakage_findings VALUES (%s,%s,%s,%s,%s,%s) RETURNING *",
        (code, probability >= .5, probability, model["pressure_features"]["hold_ratio"], digest, Jsonb(model)),
    ).fetchone()
