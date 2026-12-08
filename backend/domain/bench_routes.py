"""Expose physical organ assets, seals and time series."""
from fastapi import APIRouter, Depends

from core.access import allow
from core.db import transaction
from domain import inventory, isolations

router = APIRouter(tags=["Organ air bench"])


@router.post("/organs", status_code=201)
def add(form: inventory.OrganForm, _actor=Depends(allow("admin"))):
    with transaction() as conn:
        return inventory.add_organ(conn, form)


@router.get("/organs/{code}")
def workshop(code: str, _actor=Depends(allow())):
    with transaction() as conn:
        heart = inventory.organ(conn, code)
        sections = conn.execute("SELECT * FROM organ_bellows WHERE organ_code=%s ORDER BY segment", (code,)).fetchall()
        return {**heart, "bellows": sections}


@router.post("/organs/{code}/bellows", status_code=201)
def register(code: str, form: inventory.BellowsForm, _actor=Depends(allow("admin"))):
    with transaction() as conn:
        return inventory.add_segment(conn, code, form)


@router.post("/bellows/{code}/isolations", status_code=201)
def lock_segment(code: str, form: isolations.IsolationForm, actor=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        return isolations.start(conn, code, form, actor["username"])


@router.get("/isolations/{code}")
def locked(code: str, _actor=Depends(allow())):
    with transaction() as conn:
        return isolations.isolation(conn, code)


@router.post("/isolations/{code}/traces", status_code=201)
def pressure(code: str, form: isolations.TraceForm, actor=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        return isolations.capture(conn, code, form, actor["username"])


@router.post("/traces/batch", status_code=201)
def pressure_batch(form: isolations.TraceBatchForm, actor=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        return isolations.capture_batch(conn, form, actor["username"])


@router.get("/traces/{code}")
def evidence(code: str, _actor=Depends(allow())):
    with transaction() as conn:
        return isolations.trace(conn, code)
