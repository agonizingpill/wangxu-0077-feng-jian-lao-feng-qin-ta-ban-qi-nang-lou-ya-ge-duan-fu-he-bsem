"""Idempotent, resumable batch intake for supplementary bench references.

A reference backfill (补录参考) may be interrupted mid-batch. Every request is
keyed by the client-supplied ``batch_id`` and each item by its natural
reference code, so a resumed batch appends only missing items and a retried
chunk never creates a second ``calibration_traces`` row.
"""
from hashlib import sha256
import json
from uuid import uuid4

from pydantic import BaseModel, Field, model_validator
from psycopg.types.json import Jsonb

from core.errors import DomainError
from domain.inventory import Ref
from domain.isolations import Pressure


class ReferenceItem(BaseModel):
    code: Ref
    samples: list[Pressure] = Field(min_length=8, max_length=8)
    leakage: bool


class _ReferencePayload(BaseModel):
    references: list[ReferenceItem] = Field(default_factory=list, max_length=2000)
    # Alternative payload key used by some batch clients.
    items: list[ReferenceItem] | None = Field(default=None, max_length=2000)
    complete: bool = False

    @model_validator(mode="after")
    def _merge_items(self):
        if not self.references and self.items:
            self.references = self.items
        if not self.references:
            raise ValueError("references must contain at least one reference")
        return self


class ReferenceBatchForm(_ReferencePayload):
    batch_id: Ref | None = None


class ReferenceChunkForm(_ReferencePayload):
    pass


def new_batch_id() -> str:
    return f"REFB-{uuid4().hex[:12].upper()}"


def fingerprint(samples) -> str:
    return sha256(json.dumps(list(samples), separators=(",", ":")).encode()).hexdigest()


def _batch_or_404(conn, batch_id: str):
    row = conn.execute("SELECT * FROM reference_batches WHERE batch_id=%s", (batch_id,)).fetchone()
    if row is None:
        raise DomainError(404, "Reference batch not found; create it with the first chunk")
    return row


def ingest(conn, form: ReferenceBatchForm, actor: str) -> dict:
    batch_id = form.batch_id or new_batch_id()
    conn.execute(
        "INSERT INTO reference_batches(batch_id, created_by) VALUES (%s,%s) "
        "ON CONFLICT (batch_id) DO NOTHING",
        (batch_id, actor),
    )
    return _apply_items(conn, batch_id, form.references, form.complete)


def append_chunk(conn, batch_id: str, form: ReferenceChunkForm, actor: str) -> dict:
    _batch_or_404(conn, batch_id)
    return _apply_items(conn, batch_id, form.references, form.complete)


def _apply_items(conn, batch_id: str, items: list[ReferenceItem], complete: bool) -> dict:
    seen_in_request: set[str] = set()
    item_results = []
    stored = 0
    existing_reference = 0
    duplicate_batch_item = 0

    for item in items:
        if item.code in seen_in_request:
            # Same code repeated inside one payload: collapse to one record.
            duplicate_batch_item += 1
            item_results.append({"code": item.code, "leakage": item.leakage, "result": "duplicate_in_request"})
            continue
        seen_in_request.add(item.code)
        digest = fingerprint(item.samples)

        inserted = conn.execute(
            "INSERT INTO calibration_traces(code, samples, leakage) VALUES (%s,%s,%s) "
            "ON CONFLICT (code) DO NOTHING RETURNING code",
            (item.code, Jsonb(item.samples), item.leakage),
        ).fetchone()
        if inserted is not None:
            stored += 1
            reference_result = "stored"
        else:
            existing_reference += 1
            reference_result = "existing_reference"

        batch_inserted = conn.execute(
            "INSERT INTO reference_batch_items(batch_id, item_code, leakage, fingerprint) "
            "VALUES (%s,%s,%s,%s) ON CONFLICT (batch_id, item_code) DO NOTHING RETURNING item_code",
            (batch_id, item.code, item.leakage, digest),
        ).fetchone()
        if batch_inserted is None:
            duplicate_batch_item += 1
            result = "already_in_batch"
        else:
            result = reference_result

        item_results.append({"code": item.code, "leakage": item.leakage, "result": result})

    if complete:
        conn.execute(
            "UPDATE reference_batches SET status='complete', completed_at=now() WHERE batch_id=%s",
            (batch_id,),
        )
    counts = conn.execute(
        "SELECT count(*) AS item_count, "
        "count(*) FILTER (WHERE leakage) AS leak_count "
        "FROM reference_batch_items WHERE batch_id=%s",
        (batch_id,),
    ).fetchone()
    header = _batch_or_404(conn, batch_id)
    return {
        "batch_id": batch_id,
        "status": header["status"],
        "requested": len(items),
        "stored": stored,
        "existing_reference": existing_reference,
        "duplicate_items": duplicate_batch_item,
        "batch_item_count": counts["item_count"],
        "batch_leak_count": counts["leak_count"],
        "items": item_results,
        "resume": {
            "batch_id": batch_id,
            "received_codes": [
                row["item_code"]
                for row in conn.execute(
                    "SELECT item_code FROM reference_batch_items WHERE batch_id=%s ORDER BY created_at, item_code",
                    (batch_id,),
                ).fetchall()
            ],
        },
    }


def batch_status(conn, batch_id: str) -> dict:
    header = _batch_or_404(conn, batch_id)
    items = conn.execute(
        "SELECT item_code, leakage, fingerprint, created_at "
        "FROM reference_batch_items WHERE batch_id=%s ORDER BY created_at, item_code",
        (batch_id,),
    ).fetchall()
    references = conn.execute(
        "SELECT code, leakage FROM calibration_traces WHERE code IN "
        "(SELECT item_code FROM reference_batch_items WHERE batch_id=%s) ORDER BY code",
        (batch_id,),
    ).fetchall()
    return {**header, "items": items, "reference_count": len(references)}


def list_batches(conn, limit: int = 50) -> list[dict]:
    return conn.execute(
        "SELECT b.*, (SELECT count(*) FROM reference_batch_items i WHERE i.batch_id=b.batch_id) AS item_count "
        "FROM reference_batches b ORDER BY b.created_at DESC, b.batch_id DESC LIMIT %s",
        (limit,),
    ).fetchall()
