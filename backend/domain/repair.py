"""Bind a physical seam repair to the before trace and independently verify held pressure."""
from pydantic import BaseModel, Field

from core.errors import DomainError
from domain.findings import result
from domain.inventory import Ref, bellows
from domain.isolations import Phase, current, trace


class RepairForm(BaseModel):
    before_trace: Ref
    patched_seam: str = Field(min_length=3, max_length=100)
    repair_receipt: Ref


class ReleaseForm(BaseModel):
    hold_trace: Ref
    release_receipt: Ref


def work(conn, code):
    row = conn.execute("SELECT * FROM bellows_repairs WHERE isolation_code=%s", (code,)).fetchone()
    if row is None:
        raise DomainError(404, "No physical seam repair recorded")
    return row


def release_receipt(conn, code):
    row = conn.execute("SELECT * FROM organ_releases WHERE isolation_code=%s", (code,)).fetchone()
    if row is None:
        raise DomainError(404, "No pressure hold release")
    return row


def record(conn, code, form, actor):
    existing = conn.execute(
        "SELECT * FROM bellows_repairs WHERE isolation_code=%s", (code,)
    ).fetchone()
    if existing is not None:
        # A retried repair submission must not create a second seam record.
        return existing
    current(conn, code)
    evidence = trace(conn, form.before_trace)
    if evidence["isolation_code"] != code or evidence["phase"] != Phase.BEFORE:
        raise DomainError(409, "Repair diagnosis must come from this isolated bellow")
    if not result(conn, form.before_trace)["leakage"]:
        raise DomainError(409, "The isolated pressure trace does not indicate a leak")
    return conn.execute(
        "INSERT INTO bellows_repairs(isolation_code,before_trace,patched_seam,repair_receipt,repaired_by) "
        "VALUES (%s,%s,%s,%s,%s) RETURNING *",
        (code, form.before_trace, form.patched_seam, form.repair_receipt, actor),
    ).fetchone()


def release(conn, code, form, actor):
    existing = conn.execute(
        "SELECT * FROM organ_releases WHERE isolation_code=%s", (code,)
    ).fetchone()
    if existing is not None:
        # Idempotent sign-off replay: the original receipt is the record of
        # record and a retry never inserts a second release.
        return existing
    bundle = current(conn, code)
    fitted = work(conn, code)
    held = trace(conn, form.hold_trace)
    minimum = bellows(conn, bundle["bellows_code"])["min_hold_ratio"]
    if held["isolation_code"] != code or held["phase"] != Phase.HOLD or held["measured_at"] <= fitted["repaired_at"]:
        raise DomainError(409, "A later hold measurement from this isolated bellow is required")
    if actor in {fitted["repaired_by"], held["recorded_by"]}:
        raise DomainError(409, "Reviewer must be independent from repair and pressure capture")
    finding = result(conn, form.hold_trace)
    if finding["leakage"] or finding["hold_ratio"] < minimum:
        raise DomainError(409, "The measured post-repair pressure hold still fails")
    return conn.execute(
        "INSERT INTO organ_releases(isolation_code,hold_trace,release_receipt,reviewed_by) VALUES (%s,%s,%s,%s) RETURNING *",
        (code, form.hold_trace, form.release_receipt, actor),
    ).fetchone()
