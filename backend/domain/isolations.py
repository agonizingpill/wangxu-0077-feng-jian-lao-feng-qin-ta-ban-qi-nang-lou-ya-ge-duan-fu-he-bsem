"""Capture valve isolation and non-reused timed pressure evidence."""
from enum import StrEnum
from hashlib import sha256
import json
from typing import Annotated

from pydantic import BaseModel, Field
from psycopg.types.json import Jsonb

from core.errors import DomainError
from domain.inventory import Ref, bellows

Pressure = Annotated[float, Field(ge=10, le=3000)]


class Phase(StrEnum):
    BEFORE = "before"
    HOLD = "hold"


class IsolationForm(BaseModel):
    code: Ref
    witnessed_valve: Ref
    isolation_receipt: Ref


class TraceForm(BaseModel):
    code: Ref
    phase: Phase
    actual_valve: Ref
    samples: list[Pressure] = Field(min_length=8, max_length=8)


class BatchTraceItem(TraceForm):
    isolation_code: Ref


class TraceBatchForm(BaseModel):
    traces: list[BatchTraceItem] = Field(min_length=1, max_length=2000)


def isolation(conn, code, *, lock=False):
    select = "SELECT * FROM duct_isolations WHERE code=%s"
    row = conn.execute(select + (" FOR UPDATE" if lock else ""), (code,)).fetchone()
    if row is None:
        raise DomainError(404, "Duct isolation not found")
    return row


def trace(conn, code):
    row = conn.execute("SELECT * FROM pressure_traces WHERE code=%s", (code,)).fetchone()
    if row is None:
        raise DomainError(404, "Pressure trace not found")
    return row


def current(conn, code):
    attempt = isolation(conn, code, lock=True)
    if conn.execute("SELECT 1 FROM organ_releases WHERE isolation_code=%s", (code,)).fetchone():
        raise DomainError(409, "The isolation already has a release receipt")
    return attempt


def start(conn, code, form, actor):
    physical = bellows(conn, code, lock=True)
    if form.witnessed_valve != physical["valve_serial"]:
        raise DomainError(409, "Block valve does not match this physical bellow")
    if conn.execute(
        "SELECT 1 FROM duct_isolations i LEFT JOIN organ_releases r ON r.isolation_code=i.code "
        "WHERE i.bellows_code=%s AND r.isolation_code IS NULL", (code,),
    ).fetchone():
        raise DomainError(409, "This bellow already has an active isolated segment")
    return conn.execute("INSERT INTO duct_isolations VALUES (%s,%s,%s,%s,%s) RETURNING *",
                        (form.code, code, form.witnessed_valve, form.isolation_receipt, actor)).fetchone()


def capture(conn, code, form, actor):
    found = current(conn, code)
    if form.actual_valve != found["witnessed_valve"]:
        raise DomainError(409, "Pressure capture used a different block valve")
    has_repair = bool(conn.execute("SELECT 1 FROM bellows_repairs WHERE isolation_code=%s", (code,)).fetchone())
    if (form.phase == Phase.HOLD) != has_repair:
        raise DomainError(409, "Record a hold trace after the documented repair")
    if form.samples[0] < 100:
        raise DomainError(422, "The first pressure sample needs at least 100 bench units")
    digest = sha256(json.dumps(form.samples, separators=(",", ":")).encode()).hexdigest()
    if conn.execute("SELECT 1 FROM pressure_traces WHERE fingerprint=%s", (digest,)).fetchone():
        raise DomainError(409, "An already recorded pressure trace cannot be reused")
    return conn.execute(
        "INSERT INTO pressure_traces(code,isolation_code,phase,actual_valve,samples,fingerprint,recorded_by) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING *",
        (form.code, code, form.phase.value, form.actual_valve, Jsonb(form.samples), digest, actor),
    ).fetchone()


def capture_batch(conn, form: TraceBatchForm, actor: str) -> dict:
    """Record a simultaneous intake batch of eight-tick traces.

    The whole batch shares one transaction; a retried batch skips trace codes
    that were already recorded (same natural key) instead of duplicating them.
    A reused fingerprint with a new code still raises the existing 409 rule.
    """
    items = []
    captured = 0
    existing = 0
    for item in form.traces:
        known = conn.execute(
            "SELECT code FROM pressure_traces WHERE code=%s", (item.code,)
        ).fetchone()
        if known is not None:
            existing += 1
            items.append({"code": item.code, "isolation_code": item.isolation_code, "status": "exists"})
            continue
        capture(conn, item.isolation_code, item, actor)
        captured += 1
        items.append({"code": item.code, "isolation_code": item.isolation_code, "status": "captured"})
    return {
        "received": len(form.traces),
        "captured": captured,
        "existing": existing,
        "items": items,
    }
