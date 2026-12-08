"""Run durable isolated segment diagnosis."""
from core.errors import DomainError
from domain.findings import calculate


def run(conn, kind, payload):
    if kind == "diagnose_bellows":
        return calculate(conn, payload["code"])
    raise DomainError(422, "Unknown organ bench task")
