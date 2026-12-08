"""Run durable isolated segment diagnosis and batch review jobs."""
from core.errors import DomainError
from domain import shift_review
from domain.findings import calculate


def run(conn, kind, payload):
    if kind == "diagnose_bellows":
        return calculate(conn, payload["code"])
    if kind == "shift_review_batch":
        try:
            return shift_review.run_job(conn, payload)
        except Exception as exc:
            shift_review.mark_failed(payload.get("sheet_id", ""), str(exc))
            raise
    raise DomainError(422, "Unknown organ bench task")
