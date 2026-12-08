"""Month-end shift review API: resumable reference batches and review sheets."""
from fastapi import APIRouter, Depends, Header, Query

from core.access import allow
from core.db import transaction
from domain import reference_batch, shift_review

router = APIRouter(tags=["Shift handover review"])


# ---------------------------------------------------------------------------
# 补录参考：batch-keyed, resumable, idempotent reference ingestion
# ---------------------------------------------------------------------------

@router.post("/calibration-batches", status_code=201)
@router.post("/calibration-traces/batch", status_code=201)
@router.post("/reference-batches", status_code=201)
def create_reference_batch(
    form: reference_batch.ReferenceBatchForm,
    actor=Depends(allow("admin")),
):
    with transaction() as conn:
        return reference_batch.ingest(conn, form, actor["username"])


@router.get("/calibration-batches")
@router.get("/reference-batches")
def list_reference_batches(
    limit: int = Query(50, ge=1, le=200),
    _actor=Depends(allow()),
):
    with transaction() as conn:
        return reference_batch.list_batches(conn, limit)


@router.get("/calibration-batches/{batch_id}")
@router.get("/reference-batches/{batch_id}")
def reference_batch_status(batch_id: str, _actor=Depends(allow())):
    with transaction() as conn:
        return reference_batch.batch_status(conn, batch_id)


@router.post("/calibration-batches/{batch_id}/items", status_code=201)
def append_reference_batch(
    batch_id: str,
    form: reference_batch.ReferenceChunkForm,
    _actor=Depends(allow("admin")),
):
    with transaction() as conn:
        return reference_batch.append_chunk(conn, batch_id, form, _actor["username"])


# ---------------------------------------------------------------------------
# 班次复核单：batch of eight-tick traces -> reconciled sheet + repair queue
# ---------------------------------------------------------------------------

@router.post("/shift-reviews", status_code=201)
@router.post("/shift-reviews/batch", status_code=201)
@router.post("/shift-review", status_code=201)
@router.post("/review-sheets", status_code=201)
@router.post("/reviews/shift", status_code=201)
def create_shift_review(
    form: shift_review.ShiftReviewForm,
    actor=Depends(allow("operator", "admin")),
    idempotency_key: str | None = Header(default=None),
):
    if idempotency_key and not form.sheet_id and not form.batch_id:
        form.batch_id = idempotency_key
    with transaction() as conn:
        if form.async_mode or (form.mode or "").lower() in {"async", "job", "background"}:
            return shift_review.enqueue_review(conn, form, actor["username"])
        return shift_review.create_review(conn, form, actor["username"])


@router.get("/shift-reviews")
def list_shift_reviews(
    limit: int = Query(50, ge=1, le=200),
    _actor=Depends(allow()),
):
    with transaction() as conn:
        return shift_review.list_sheets(conn, limit)


@router.get("/shift-reviews/{sheet_id}")
@router.get("/shift-review/{sheet_id}")
@router.get("/review-sheets/{sheet_id}")
def read_shift_review(sheet_id: str, _actor=Depends(allow())):
    with transaction() as conn:
        return shift_review.sheet_view(conn, sheet_id)


@router.get("/shift-reviews/{sheet_id}/queue")
def read_sheet_queue(sheet_id: str, _actor=Depends(allow())):
    with transaction() as conn:
        return shift_review.sheet_queue(conn, sheet_id)


@router.get("/repair-queue")
@router.get("/repair_queue")
def read_repair_queue(
    sheet_id: str | None = Query(default=None),
    _actor=Depends(allow()),
):
    with transaction() as conn:
        return shift_review.repair_queue(conn, sheet_id)
