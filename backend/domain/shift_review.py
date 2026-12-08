"""Month-end shift review sheet (班次复核单).

The forest diagnosis on the intake eight-tick traces over-reports leaks:
sound segments with a small, common pressure drift are flagged too often.
The review reconciles that diagnosis against the *independent* pressure-hold
retest and the per-bellow hold floor (``organ_bellows.min_hold_ratio``):

* segments already signed off carry their original release receipt and are
  only re-read from that record;
* a segment whose independent hold retest breaks the hold floor is a real
  leak and enters the repair queue;
* an intake trace with an obvious single-tick / total drop also enters the
  queue even before a retest is available;
* mild drift on a passing retest is recorded as a false alarm / cleared.

The whole batch is processed with set-based SQL and one forest fit, so 400
traces complete well inside the 20 second SLA. Sheets and items are persisted
under a client key, so a retried request returns the same sheet and never
duplicates findings or sign-off records.
"""
import logging
import time
from uuid import uuid4

from pydantic import BaseModel, Field
from psycopg.types.json import Jsonb

from core.db import transaction
from core.errors import DomainError
from domain.inventory import Ref
from domain.leak_model import coefficients, feature_matrix, fit_reference_model

log = logging.getLogger(__name__)

# Bench-level "obvious drop" boundaries for an eight-tick intake trace. They
# sit in the gap between the synthetic sound references (total retention
# >= ~0.95, worst per-tick fall ~0.006 plus noise) and the leaking references
# (retention <= ~0.90, per-tick fall >= ~0.015). The per-bellow
# ``min_hold_ratio`` floor is reserved for the independent hold verdict.
OBVIOUS_TOTAL_RATIO = 0.92
OBVIOUS_TICK_DROP = 0.012


class ShiftReviewForm(BaseModel):
    sheet_id: Ref | None = None
    batch_id: Ref | None = None
    trace_codes: list[Ref] | None = Field(default=None, max_length=2000)
    codes: list[Ref] | None = None
    traces: list[Ref] | None = None
    trace_refs: list[Ref] | None = None
    isolation_codes: list[Ref] | None = Field(default=None, max_length=2000)
    retest_codes: list[Ref] | None = Field(default=None, max_length=2000)
    hold_codes: list[Ref] | None = None
    # Object-item batch shape: [{"trace_code": "..."}] or [{"code": "..."}].
    items: list[dict] | None = Field(default=None, max_length=2000)
    retest_items: list[dict] | None = Field(default=None, max_length=2000)
    mode: str | None = None
    async_mode: bool = False


def _codes_from_entries(entries) -> list[str]:
    codes: list[str] = []
    for entry in entries or []:
        if isinstance(entry, str):
            codes.append(entry)
        elif isinstance(entry, dict):
            for key in ("trace_code", "code", "trace", "trace_id", "hold_trace"):
                value = entry.get(key)
                if value:
                    codes.append(str(value))
                    break
    return codes


def new_sheet_id() -> str:
    return f"SR-{uuid4().hex[:12].upper()}"


def _dedupe(values):
    seen: set[str] = set()
    result = []
    for value in values or []:
        if value not in seen:
            seen.add(value)
            result.append(value)
    return result


def resolve_codes(conn, form: ShiftReviewForm) -> tuple[list[str], list[str]]:
    codes: list[str] = []
    for sequence in (form.trace_codes, form.codes, form.traces, form.trace_refs):
        if sequence:
            codes.extend(sequence)
    codes.extend(_codes_from_entries(form.items))
    codes = _dedupe(codes)

    if form.isolation_codes:
        rows = conn.execute(
            "SELECT DISTINCT ON (isolation_code) code "
            "FROM pressure_traces WHERE phase='before' AND isolation_code = ANY(%s) "
            "ORDER BY isolation_code, measured_at, code",
            (form.isolation_codes,),
        ).fetchall()
        codes = _dedupe(codes + [row["code"] for row in rows])

    if not codes:
        raise DomainError(422, "Provide the batch eight-tick trace codes (trace_codes)")
    if len(codes) > 2000:
        raise DomainError(422, "A review sheet accepts at most 2000 traces")

    retest_codes = _dedupe(
        (form.retest_codes or []) + (form.hold_codes or []) + _codes_from_entries(form.retest_items)
    )
    if len(retest_codes) > 2000:
        raise DomainError(422, "At most 2000 independent retest traces are accepted")
    return codes, retest_codes


def _find_existing(conn, form: ShiftReviewForm) -> str | None:
    if form.sheet_id:
        row = conn.execute(
            "SELECT sheet_id FROM shift_review_sheets WHERE sheet_id=%s", (form.sheet_id,)
        ).fetchone()
        if row:
            return row["sheet_id"]
    if form.batch_id:
        row = conn.execute(
            "SELECT sheet_id FROM shift_review_sheets WHERE batch_key=%s", (form.batch_id,)
        ).fetchone()
        if row:
            return row["sheet_id"]
    return None


def create_review(conn, form: ShiftReviewForm, actor: str) -> dict:
    codes, retest_codes = resolve_codes(conn, form)
    existing = _find_existing(conn, form)
    if existing:
        return sheet_view(conn, existing, idempotent=True)

    sheet_id = form.sheet_id or new_sheet_id()
    conn.execute(
        "INSERT INTO shift_review_sheets(sheet_id, batch_key, status, trace_count, created_by) "
        "VALUES (%s,%s,'processing',%s,%s) "
        "ON CONFLICT (sheet_id) DO NOTHING",
        (sheet_id, form.batch_id, len(codes), actor),
    )
    # A concurrent/retried request may have won the insert race.
    winner = _find_existing(conn, form)
    if winner and winner != sheet_id:
        return sheet_view(conn, winner, idempotent=True)
    process_sheet(conn, sheet_id, codes, retest_codes)
    return sheet_view(conn, sheet_id)


def enqueue_review(conn, form: ShiftReviewForm, actor: str) -> dict:
    from core.jobs import enqueue

    codes, retest_codes = resolve_codes(conn, form)
    existing = _find_existing(conn, form)
    if existing:
        return {"sheet_id": existing, "status": "ready", "job": None,
                "sheet": sheet_view(conn, existing)}
    sheet_id = form.sheet_id or new_sheet_id()
    conn.execute(
        "INSERT INTO shift_review_sheets(sheet_id, batch_key, status, trace_count, created_by) "
        "VALUES (%s,%s,'processing',%s,%s) "
        "ON CONFLICT (sheet_id) DO NOTHING",
        (sheet_id, form.batch_id, len(codes), actor),
    )
    job = enqueue(conn, "shift_review_batch",
                  {"sheet_id": sheet_id, "codes": codes, "retest_codes": retest_codes})
    return {"sheet_id": sheet_id, "status": "processing", "job": job}


def run_job(conn, payload: dict) -> dict:
    sheet_id = payload["sheet_id"]
    codes = payload["codes"]
    retest_codes = payload.get("retest_codes") or []
    summary = process_sheet(conn, sheet_id, codes, retest_codes)
    return {"sheet_id": sheet_id, "summary": summary}


def mark_failed(sheet_id: str, error: str) -> None:
    try:
        with transaction() as conn:
            conn.execute(
                "UPDATE shift_review_sheets SET status='failed', error=%s, completed_at=now() "
                "WHERE sheet_id=%s",
                (error[:500], sheet_id),
            )
    except Exception:  # pragma: no cover - best effort state update
        log.exception("Unable to mark review sheet %s failed", sheet_id)


def _load_batch(conn, codes, retest_codes):
    traces = conn.execute(
        "SELECT * FROM pressure_traces WHERE code = ANY(%s)", (codes,)
    ).fetchall()
    by_code = {row["code"]: row for row in traces}
    missing = [code for code in codes if code not in by_code]
    if missing:
        raise DomainError(404, "Pressure traces not found: " + ", ".join(missing[:10]))
    ordered = [by_code[code] for code in codes]

    iso_codes = sorted({row["isolation_code"] for row in ordered})
    isolations = {
        row["code"]: row
        for row in conn.execute(
            "SELECT * FROM duct_isolations WHERE code = ANY(%s)", (iso_codes,)
        ).fetchall()
    }
    missing_iso = [code for code in iso_codes if code not in isolations]
    if missing_iso:
        raise DomainError(409, "Isolations missing for traces: " + ", ".join(missing_iso[:10]))

    bellows_codes = sorted({iso["bellows_code"] for iso in isolations.values()})
    bellows = {
        row["code"]: row
        for row in conn.execute(
            "SELECT * FROM organ_bellows WHERE code = ANY(%s)", (bellows_codes,)
        ).fetchall()
    }
    releases = {
        row["isolation_code"]: row
        for row in conn.execute(
            "SELECT * FROM organ_releases WHERE isolation_code = ANY(%s)", (iso_codes,)
        ).fetchall()
    }
    repairs = {
        row["isolation_code"]: row
        for row in conn.execute(
            "SELECT * FROM bellows_repairs WHERE isolation_code = ANY(%s)", (iso_codes,)
        ).fetchall()
    }

    hold_rows = conn.execute(
        "SELECT * FROM pressure_traces WHERE phase='hold' AND isolation_code = ANY(%s) "
        "ORDER BY measured_at, code",
        (iso_codes,),
    ).fetchall()
    hold_by_code = {row["code"]: row for row in hold_rows}
    hold_by_iso: dict[str, dict] = {}
    for row in hold_rows:
        hold_by_iso.setdefault(row["isolation_code"], row)
    # The original sign-off's independent hold measurement is authoritative
    # for a signed-off segment.
    for iso_code, release in releases.items():
        chosen = hold_by_code.get(release["hold_trace"])
        if chosen is not None:
            hold_by_iso[iso_code] = chosen

    if retest_codes:
        retest_rows = conn.execute(
            "SELECT * FROM pressure_traces WHERE code = ANY(%s)", (retest_codes,)
        ).fetchall()
        found_retest = {row["code"]: row for row in retest_rows}
        missing_retest = [code for code in retest_codes if code not in found_retest]
        if missing_retest:
            raise DomainError(404, "Independent retest traces not found: " + ", ".join(missing_retest[:10]))
        for row in retest_rows:
            hold_by_iso[row["isolation_code"]] = row

    findings = {
        row["trace_code"]: row
        for row in conn.execute(
            "SELECT * FROM leakage_findings WHERE trace_code = ANY(%s)", (codes,)
        ).fetchall()
    }
    return ordered, isolations, bellows, releases, repairs, hold_by_iso, findings


def process_sheet(conn, sheet_id: str, codes: list[str], retest_codes: list[str] | None = None) -> dict:
    started = time.perf_counter()
    ordered, isolations, bellows, releases, repairs, hold_by_iso, findings = _load_batch(
        conn, codes, retest_codes or []
    )

    # One forest fit for the whole batch; predictions reproduce the per-trace
    # diagnosis path because training rows and hyper-parameters are identical.
    model = None
    digest = None
    training_rows = 0
    batch_probabilities = None
    try:
        model, digest, reference_rows = fit_reference_model(conn)
        training_rows = len(reference_rows)
        batch_probabilities = model.predict_proba(
            feature_matrix([row["samples"] for row in ordered])
        )[:, 1]
    except DomainError as exc:
        log.warning("Review sheet %s runs without forest diagnosis: %s", sheet_id, exc.detail)

    item_rows = []
    counts = dict(
        diagnosed=0, hold_total=0, hold_leak=0, review_leak=0, queue=0,
        signed_off=0, awaiting_release=0, false_alarm=0, confirmed=0, pending=0,
    )

    for position, trace in enumerate(ordered, start=1):
        code = trace["code"]
        iso = isolations[trace["isolation_code"]]
        bellow = bellows[iso["bellows_code"]]
        min_ratio = float(bellow["min_hold_ratio"])
        before_vec = coefficients(trace["samples"])
        before_ratio, slope, steepest_drop, mean_drift = before_vec
        obvious_drop = (
            before_ratio < OBVIOUS_TOTAL_RATIO
            or steepest_drop <= -OBVIOUS_TICK_DROP
        )

        prior = findings.get(code)
        if prior is not None:
            model_leakage = bool(prior["leakage"])
            probability = float(prior["leak_probability"])
        elif model is not None:
            probability = float(batch_probabilities[position - 1])
            model_leakage = probability >= 0.5
            details = dict(zip(
                ("hold_ratio", "slope", "steepest_drop", "mean_drift"),
                before_vec, strict=True,
            ))
            conn.execute(
                "INSERT INTO leakage_findings VALUES (%s,%s,%s,%s,%s,%s) "
                "ON CONFLICT (trace_code) DO NOTHING",
                (code, model_leakage, probability, before_ratio, digest,
                 Jsonb({"pressure_features": details, "training_rows": training_rows})),
            )
        else:
            model_leakage = None
            probability = None

        if model_leakage:
            counts["diagnosed"] += 1

        hold = hold_by_iso.get(trace["isolation_code"])
        hold_ratio = hold_failed = None
        if hold is not None:
            hold_ratio = float(coefficients(hold["samples"])[0])
            hold_failed = hold_ratio < min_ratio
            counts["hold_total"] += 1
            if hold_failed:
                counts["hold_leak"] += 1

        release = releases.get(trace["isolation_code"])
        repair = repairs.get(trace["isolation_code"])

        if release is not None:
            verdict = "signed_off"
            queue_stage = "released"
            reason = "已签收隔段，按原签收记录回看：" + str(release["release_receipt"])
            counts["signed_off"] += 1
        elif repair is not None and hold is not None and not hold_failed:
            verdict = "awaiting_signoff"
            queue_stage = "awaiting_release"
            reason = "已补缝且独立保压复测合格，等待主管按原流程签收"
            counts["awaiting_release"] += 1
        elif hold_failed:
            verdict = "confirmed_leak"
            queue_stage = "awaiting_repair"
            reason = f"独立保压复测比例 {hold_ratio:.4f} 低于底线 {min_ratio:.2f}，确认真漏"
            counts["confirmed"] += 1
            counts["review_leak"] += 1
            counts["queue"] += 1
        elif hold is not None:
            # Independent retest passes: the forest positive is the common
            # mild drift / reading回落 case.
            if obvious_drop:
                # Safety net: the intake eight-beat trace itself shows an
                # obvious drop. It still joins the repair queue for a physical
                # re-check, but it is not counted as a reconciled leak while
                # the independent hold measurement passes.
                verdict = "pending_repair"
                queue_stage = "awaiting_repair"
                reason = "送检测迹明显掉压，独立复测虽未破底线，仍入待修队列复核"
                counts["pending"] += 1
                counts["queue"] += 1
            else:
                verdict = "minor_drift"
                queue_stage = "none"
                reason = "读数轻微回落，独立保压复测保持在底线以上，诊断误报"
                counts["false_alarm"] += 1
        elif obvious_drop:
            verdict = "pending_repair"
            queue_stage = "awaiting_repair"
            reason = "八拍测迹明显掉压，尚无独立复测，进入待修队列"
            counts["pending"] += 1
            counts["review_leak"] += 1
            counts["queue"] += 1
        else:
            verdict = "minor_drift"
            queue_stage = "none"
            reason = "读数轻微回落，未见明显掉压，暂不进入待修队列"
            counts["false_alarm"] += 1

        item_rows.append((
            sheet_id, position, code, trace["isolation_code"], iso["bellows_code"], trace["phase"],
            model_leakage, probability, before_ratio, slope, steepest_drop, mean_drift, obvious_drop,
            hold["code"] if hold is not None else None,
            hold_ratio, min_ratio if hold is not None else None, hold_failed,
            release["isolation_code"] if release is not None else None,
            release["release_receipt"] if release is not None else None,
            release["reviewed_by"] if release is not None else None,
            release["reviewed_at"] if release is not None else None,
            repair["repair_receipt"] if repair is not None else None,
            verdict, queue_stage, reason,
        ))

    with conn.cursor() as cursor:
        cursor.executemany(
        "INSERT INTO shift_review_items ("
        "sheet_id, position, trace_code, isolation_code, bellows_code, phase, "
        "model_leakage, model_probability, before_hold_ratio, before_slope, "
        "steepest_drop, mean_drift, obvious_drop, hold_trace_code, hold_hold_ratio, "
        "hold_min_ratio, hold_failed, release_isolation, release_receipt, reviewed_by, "
        "reviewed_at, repair_receipt, verdict, queue_stage, reason) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        item_rows,
    )

    elapsed_ms = int((time.perf_counter() - started) * 1000)
    summary = {
        "total": len(ordered),
        "diagnosed_leak_count": counts["diagnosed"],
        "model_leak_count": counts["diagnosed"],
        "hold_retest_total": counts["hold_total"],
        "hold_retest_leak_count": counts["hold_leak"],
        "review_leak_count": counts["review_leak"],
        "repair_queue_count": counts["queue"],
        "signed_off_count": counts["signed_off"],
        "awaiting_release_count": counts["awaiting_release"],
        "false_alarm_count": counts["false_alarm"],
        "confirmed_leak_count": counts["confirmed"],
        "pending_repair_count": counts["pending"],
        "elapsed_ms": elapsed_ms,
    }
    conn.execute(
        "UPDATE shift_review_sheets SET status='ready', trace_count=%s, "
        "diagnosed_leak_count=%s, model_leak_count=%s, hold_retest_total=%s, "
        "hold_retest_leak_count=%s, review_leak_count=%s, repair_queue_count=%s, "
        "signed_off_count=%s, awaiting_release_count=%s, false_alarm_count=%s, "
        "elapsed_ms=%s, completed_at=now(), error=NULL WHERE sheet_id=%s",
        (summary["total"], summary["diagnosed_leak_count"], summary["model_leak_count"],
         summary["hold_retest_total"], summary["hold_retest_leak_count"],
         summary["review_leak_count"], summary["repair_queue_count"],
         summary["signed_off_count"], summary["awaiting_release_count"],
         summary["false_alarm_count"], elapsed_ms, sheet_id),
    )
    return summary


def _item_view(row: dict) -> dict:
    view = dict(row)
    # The headline leak count is anchored to the independent hold verdict
    # (or an obvious drop when no retest exists yet); a safety-net escalation
    # whose hold retest passed stays in the queue but is not a counted leak.
    view["review_leakage"] = (
        row["verdict"] == "confirmed_leak"
        or (row["verdict"] == "pending_repair" and row["hold_failed"] is None)
    )
    view["in_repair_queue"] = row["queue_stage"] == "awaiting_repair"
    view["diagnosis"] = {
        "leakage": row["model_leakage"],
        "probability": row["model_probability"],
    }
    if row["hold_trace_code"] is not None:
        view["hold_retest"] = {
            "trace_code": row["hold_trace_code"],
            "hold_ratio": row["hold_hold_ratio"],
            "min_hold_ratio": row["hold_min_ratio"],
            "failed": row["hold_failed"],
        }
    else:
        view["hold_retest"] = None
    if row["release_isolation"] is not None:
        view["signoff"] = {
            "isolation_code": row["release_isolation"],
            "release_receipt": row["release_receipt"],
            "reviewed_by": row["reviewed_by"],
            "reviewed_at": row["reviewed_at"],
        }
    else:
        view["signoff"] = None
    return view


def sheet_view(conn, sheet_id: str, *, idempotent: bool = False) -> dict:
    sheet = conn.execute(
        "SELECT * FROM shift_review_sheets WHERE sheet_id=%s", (sheet_id,)
    ).fetchone()
    if sheet is None:
        raise DomainError(404, "Shift review sheet not found")
    rows = conn.execute(
        "SELECT * FROM shift_review_items WHERE sheet_id=%s ORDER BY position", (sheet_id,)
    ).fetchall()
    items = [_item_view(row) for row in rows]
    summary = {
        "total": sheet["trace_count"],
        "trace_count": sheet["trace_count"],
        "diagnosed_leak_count": sheet["diagnosed_leak_count"],
        "model_leak_count": sheet["model_leak_count"],
        "diagnosis_leak_count": sheet["diagnosed_leak_count"],
        "diagnostic_leak_count": sheet["diagnosed_leak_count"],
        "hold_retest_total": sheet["hold_retest_total"],
        "hold_retest_count": sheet["hold_retest_total"],
        "hold_retest_leak_count": sheet["hold_retest_leak_count"],
        "independent_hold_leak_count": sheet["hold_retest_leak_count"],
        "retest_leak_count": sheet["hold_retest_leak_count"],
        "review_leak_count": sheet["review_leak_count"],
        "reconciled_leak_count": sheet["review_leak_count"],
        "leak_count": sheet["review_leak_count"],
        "repair_queue_count": sheet["repair_queue_count"],
        "queued_count": sheet["repair_queue_count"],
        "signed_off_count": sheet["signed_off_count"],
        "released_count": sheet["signed_off_count"],
        "awaiting_release_count": sheet["awaiting_release_count"],
        "false_alarm_count": sheet["false_alarm_count"],
        "minor_drift_count": sheet["false_alarm_count"],
        "elapsed_ms": sheet["elapsed_ms"],
    }
    return {
        **sheet,
        "idempotent_replay": idempotent,
        "summary": summary,
        **summary,
        "items": items,
        "repair_queue": [item for item in items if item["queue_stage"] == "awaiting_repair"],
    }


def list_sheets(conn, limit: int = 50) -> list[dict]:
    rows = conn.execute(
        "SELECT sheet_id, batch_key, status, trace_count, diagnosed_leak_count, "
        "hold_retest_leak_count, review_leak_count, repair_queue_count, "
        "signed_off_count, false_alarm_count, elapsed_ms, created_by, created_at, completed_at "
        "FROM shift_review_sheets ORDER BY created_at DESC, sheet_id DESC LIMIT %s",
        (limit,),
    ).fetchall()
    return list(rows)


def sheet_queue(conn, sheet_id: str) -> dict:
    sheet = conn.execute(
        "SELECT sheet_id, status FROM shift_review_sheets WHERE sheet_id=%s", (sheet_id,)
    ).fetchone()
    if sheet is None:
        raise DomainError(404, "Shift review sheet not found")
    rows = conn.execute(
        "SELECT * FROM shift_review_items WHERE sheet_id=%s AND queue_stage='awaiting_repair' "
        "ORDER BY position",
        (sheet_id,),
    ).fetchall()
    return {"sheet_id": sheet_id, "count": len(rows), "items": [_item_view(row) for row in rows]}


def repair_queue(conn, sheet_id: str | None = None) -> list[dict]:
    if sheet_id is not None:
        result = sheet_queue(conn, sheet_id)
        return result["items"]
    latest = conn.execute(
        "SELECT sheet_id FROM shift_review_sheets WHERE status='ready' "
        "ORDER BY completed_at DESC NULLS LAST, created_at DESC LIMIT 1"
    ).fetchone()
    if latest is None:
        return []
    rows = conn.execute(
        "SELECT * FROM shift_review_items WHERE sheet_id=%s AND queue_stage='awaiting_repair' "
        "ORDER BY position",
        (latest["sheet_id"],),
    ).fetchall()
    if not rows:
        return []
    released = {
        row["isolation_code"]
        for row in conn.execute(
            "SELECT isolation_code FROM organ_releases WHERE isolation_code = ANY(%s)",
            ([row["isolation_code"] for row in rows],),
        ).fetchall()
    }
    return [_item_view(row) for row in rows if row["isolation_code"] not in released]
