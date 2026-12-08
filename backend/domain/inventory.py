"""Track organ air branches and physically distinct valve identifiers."""
from typing import Annotated

from pydantic import BaseModel, Field, StringConstraints

from core.errors import DomainError

Ref = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[A-Z0-9-]{3,39}$")]


class OrganForm(BaseModel):
    code: Ref
    name: str = Field(min_length=3, max_length=96)


class BellowsForm(BaseModel):
    code: Ref
    valve_serial: Ref
    segment: str = Field(min_length=3, max_length=56)
    min_hold_ratio: float = Field(ge=.70, le=.99)


def organ(conn, code):
    row = conn.execute("SELECT * FROM organs WHERE code=%s", (code,)).fetchone()
    if row is None:
        raise DomainError(404, "Organ not found")
    return row


def bellows(conn, code, *, lock=False):
    select = "SELECT * FROM organ_bellows WHERE code=%s"
    row = conn.execute(select + (" FOR UPDATE" if lock else ""), (code,)).fetchone()
    if row is None:
        raise DomainError(404, "Air bellow not found")
    return row


def add_organ(conn, form):
    return conn.execute("INSERT INTO organs VALUES (%s,%s) RETURNING *",
                        (form.code, form.name)).fetchone()


def add_segment(conn, code, form):
    organ(conn, code)
    return conn.execute("INSERT INTO organ_bellows VALUES (%s,%s,%s,%s,%s) RETURNING *",
                        (form.code, code, form.valve_serial, form.segment, form.min_hold_ratio)).fetchone()
