"""Quotes and internal agenda, linked to CRM opportunities.

Nothing here contacts a customer: a quote is approved by a second person and «sent» only records
that someone sent it outside MarketPilot; appointments live in the internal agenda (an .ics file can
be downloaded for a personal calendar, nothing is created in external calendars).
"""

import json
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy import Connection, text

from marketpilot.agents.context import load_tenant_facts
from marketpilot.api.common import audit, engine_of, fail
from marketpilot.auth.deps import AccessContext, require
from marketpilot.auth.permissions import Action
from marketpilot.crm import agenda as free_time
from marketpilot.crm import quotes as q
from marketpilot.db.tenancy import tenant_transaction

router = APIRouter(prefix="/v1/crm")
Reader = Annotated[AccessContext, Depends(require(Action.READ))]
Writer = Annotated[AccessContext, Depends(require(Action.CAMPAIGN_WRITE))]
Approver = Annotated[AccessContext, Depends(require(Action.CAMPAIGN_APPROVE))]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LineIn(_In):
    kb_version_id: uuid.UUID | None = None
    description: Annotated[str, Field(min_length=2, max_length=300)] | None = None
    quantity: Annotated[Decimal, Field(gt=0, le=100000, max_digits=10, decimal_places=2)] = Decimal(
        1
    )
    unit_price: Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=2)] | None = None


class QuoteIn(_In):
    opportunity_id: uuid.UUID
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
    items: Annotated[list[LineIn], Field(min_length=1, max_length=30)]
    tax_rate: Annotated[Decimal, Field(ge=0, le=100, max_digits=5, decimal_places=2)] | None = None
    valid_until: date | None = None
    notes: Annotated[str, Field(max_length=2000)] = ""
    replaces: uuid.UUID | None = None


class SentIn(_In):
    channel: Literal["correo", "whatsapp", "en_persona", "otro"]
    note: Annotated[str, Field(max_length=300)] = ""


class DecisionIn(_In):
    accepted: bool
    note: Annotated[str, Field(max_length=300)] = ""


class AppointmentIn(_In):
    contact_id: uuid.UUID
    opportunity_id: uuid.UUID | None = None
    title: Annotated[str, Field(min_length=2, max_length=160)]
    kind: Literal["llamada", "videollamada", "reunion", "visita"]
    starts_at: AwareDatetime
    ends_at: AwareDatetime
    location: Annotated[str, Field(max_length=300)] = ""
    notes: Annotated[str, Field(max_length=2000)] = ""


class AppointmentStatusIn(_In):
    status: Literal["realizada", "cancelada", "no_asistio"]
    outcome: Annotated[str, Field(min_length=2, max_length=1000)] | None = None
    follow_up_days: Annotated[int, Field(ge=1, le=90)] | None = None


def _rows(result: Any) -> list[dict[str, Any]]:
    return [dict(r._mapping) for r in result]


def _activity(conn: Connection, access: AccessContext, contact: Any, opportunity: Any, kind: str,
              body: str, due_at: datetime | None = None) -> None:  # fmt: skip
    conn.execute(
        text(
            "INSERT INTO crm_activities (tenant_id, contact_id, opportunity_id, kind, body, due_at, created_by) "
            "VALUES (:t, :c, :o, :k, :b, :d, :u)"
        ),
        {"t": access.tenant_id, "c": contact, "o": opportunity, "k": kind, "b": body[:2000],
         "d": due_at, "u": access.principal.user_id},
    )  # fmt: skip


def _lines(conn: Connection, body: QuoteIn, valid_until: date) -> tuple[list[q.Line], list[str]]:
    facts = {f.version_id: f for f in load_tenant_facts(conn)}
    lines: list[q.Line] = []
    conditions: list[str] = []
    for item in body.items:
        if item.kb_version_id is not None:
            fact = facts.get(str(item.kb_version_id))
            if fact is None or fact.kind not in ("product", "service"):
                raise fail(422, "quote_item_not_authorised")
            if fact.price_amount is None or fact.price_currency != body.currency:
                raise fail(422, "quote_item_without_price")
            if item.unit_price is not None and item.unit_price != fact.price_amount:
                raise fail(422, "quote_price_differs_from_catalogue")
            if fact.valid_until is not None and fact.valid_until.date() < valid_until:
                raise fail(422, "quote_outlives_price")
            lines.append(
                q.Line(
                    item.description or fact.title,
                    item.quantity,
                    fact.price_amount,
                    fact.version_id,
                )
            )
            if fact.conditions.strip():
                conditions.append(f"{fact.title}: {fact.conditions.strip()}")
        else:
            if item.description is None or item.unit_price is None:
                raise fail(422, "quote_manual_item_incomplete")
            lines.append(q.Line(item.description.strip(), item.quantity, item.unit_price, None))
    return lines, conditions


@router.post("/quotes", status_code=201)
def create_quote(body: QuoteIn, request: Request, access: Writer) -> dict[str, Any]:
    today = datetime.now(UTC).date()
    valid_until = body.valid_until or q.default_valid_until(today)
    if not today <= valid_until <= today + timedelta(days=365):
        raise fail(422, "quote_validity_out_of_range")
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        opp = conn.execute(
            text("SELECT id, contact_id, stage, synthetic FROM crm_opportunities WHERE id = :i FOR UPDATE"),
            {"i": body.opportunity_id},
        ).one_or_none()  # fmt: skip
        if opp is None:
            raise fail(404, "opportunity_not_found")
        if opp.stage in ("ganado", "perdido"):
            raise fail(409, "opportunity_closed")
        lines, conditions = _lines(conn, body, valid_until)
        conn.execute(
            text("SELECT pg_advisory_xact_lock(hashtext('crm_quotes:' || :t))"),
            {"t": str(access.tenant_id)},
        )
        if body.replaces is not None:
            old = conn.execute(
                text("SELECT number, version, status, opportunity_id FROM crm_quotes WHERE id = :i FOR UPDATE"),
                {"i": body.replaces},
            ).one_or_none()  # fmt: skip
            if old is None or old.opportunity_id != opp.id:
                raise fail(404, "quote_not_found")
            if old.status not in ("borrador", "aprobada", "enviada"):
                raise fail(409, "quote_not_replaceable")
            conn.execute(
                text("UPDATE crm_quotes SET status = 'reemplazada' WHERE id = :i"),
                {"i": body.replaces},
            )
            number, version = old.number, old.version + 1
        else:
            number = conn.execute(
                text("SELECT coalesce(max(number), 0) + 1 FROM crm_quotes")
            ).scalar_one()
            version = 1
        sums = q.totals(lines, body.tax_rate)
        items = q.items_json(lines)
        content = {"number": number, "version": version, "currency": body.currency, "items": items,
                   "tax_rate": body.tax_rate, "total": sums.total, "valid_until": valid_until,
                   "notes": body.notes, "conditions": conditions}  # fmt: skip
        qid = conn.execute(
            text(
                "INSERT INTO crm_quotes (tenant_id, opportunity_id, contact_id, number, version, currency, items, "
                "subtotal, tax_rate, tax, total, valid_until, notes, manual_prices, synthetic, sha256, created_by) "
                "VALUES (:t, :o, :c, :n, :v, :cur, CAST(:items AS jsonb), :sub, :rate, :tax, :total, :vu, :notes, "
                ":manual, :syn, :sha, :u) RETURNING id"
            ),
            {"t": access.tenant_id, "o": opp.id, "c": opp.contact_id, "n": number, "v": version,
             "cur": body.currency, "items": json.dumps(items),
             "sub": sums.subtotal, "rate": body.tax_rate, "tax": sums.tax, "total": sums.total,
             "vu": valid_until, "notes": body.notes.strip(), "manual": any(x.kb_version_id is None for x in lines),
             "syn": opp.synthetic, "sha": q.fingerprint(content), "u": access.principal.user_id},
        ).scalar_one()  # fmt: skip
        label = f"{q.code(number, today.year)} v{version}"
        _activity(conn, access, opp.contact_id, opp.id, "sistema",
                  f"Cotización {label} creada en borrador: {sums.total} {body.currency}")  # fmt: skip
        audit(conn, access, request, "crm.quote_created", "crm_quote", qid)
    return {
        "id": qid,
        "number": number,
        "version": version,
        "code": label,
        "total": str(sums.total),
    }


_QUOTE_COLUMNS = (
    "q.id, q.opportunity_id, q.contact_id, q.number, q.version, q.status, q.currency, q.items, q.subtotal, "
    "q.tax_rate, q.tax, q.total, q.valid_until, q.notes, q.manual_prices, q.synthetic, q.sha256, "
    "q.created_by, q.created_at, q.approved_by, q.approved_at, q.sent_at, q.decided_at"
)


@router.get("/quotes")
def list_quotes(
    request: Request, access: Reader, opportunity_id: uuid.UUID | None = None
) -> list[dict[str, Any]]:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        rows = _rows(
            conn.execute(
                text(
                    f"SELECT {_QUOTE_COLUMNS}, c.name AS contact_name, o.title AS opportunity_title "  # noqa: S608 constant columns
                    "FROM crm_quotes q JOIN crm_contacts c ON c.id = q.contact_id "
                    "JOIN crm_opportunities o ON o.id = q.opportunity_id "
                    "WHERE CAST(:o AS uuid) IS NULL OR q.opportunity_id = CAST(:o AS uuid) "
                    "ORDER BY q.number DESC, q.version DESC LIMIT 200"
                ),
                {"o": opportunity_id},
            )
        )
    for r in rows:
        r["code"] = q.code(r["number"], r["created_at"].year)
        r["expired"] = r["valid_until"] < datetime.now(UTC).date() and r["status"] in (
            "borrador",
            "aprobada",
            "enviada",
        )
    return rows


@router.post("/quotes/{quote_id}/approve")
def approve_quote(quote_id: uuid.UUID, request: Request, access: Approver) -> dict[str, Any]:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        row = conn.execute(
            text("SELECT status, created_by, contact_id, opportunity_id, number, version, created_at, total, currency, "
                 "valid_until FROM crm_quotes WHERE id = :i FOR UPDATE"),
            {"i": quote_id},
        ).one_or_none()  # fmt: skip
        if row is None:
            raise fail(404, "quote_not_found")
        if row.status != "borrador":
            raise fail(409, "quote_invalid_transition")
        if row.created_by == access.principal.user_id:
            raise fail(403, "quote_needs_another_approver")
        if row.valid_until < datetime.now(UTC).date():
            raise fail(409, "quote_expired")
        conn.execute(
            text("UPDATE crm_quotes SET status = 'aprobada', approved_by = :u WHERE id = :i"),
            {"u": access.principal.user_id, "i": quote_id},
        )
        label = f"{q.code(row.number, row.created_at.year)} v{row.version}"
        updated = conn.execute(
            text(
                "UPDATE crm_opportunities SET value_amount = :v, value_currency = :c, updated_at = now() "
                "WHERE id = :o AND stage NOT IN ('ganado', 'perdido') RETURNING id"
            ),
            {"v": row.total, "c": row.currency, "o": row.opportunity_id},
        ).first()
        _activity(conn, access, row.contact_id, row.opportunity_id, "sistema",
                  f"Cotización {label} aprobada internamente" +
                  (f"; valor de la oportunidad = {row.total} {row.currency}" if updated else ""))  # fmt: skip
        audit(conn, access, request, "crm.quote_approved", "crm_quote", quote_id)
    return {"id": quote_id, "status": "aprobada"}


@router.post("/quotes/{quote_id}/sent")
def mark_sent(
    quote_id: uuid.UUID, body: SentIn, request: Request, access: Writer
) -> dict[str, Any]:
    """Records that a PERSON sent the approved quote outside MarketPilot. MarketPilot sends nothing."""
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        row = conn.execute(
            text("SELECT status, contact_id, opportunity_id, number, version, created_at, valid_until "
                 "FROM crm_quotes WHERE id = :i FOR UPDATE"),
            {"i": quote_id},
        ).one_or_none()  # fmt: skip
        if row is None:
            raise fail(404, "quote_not_found")
        if row.status != "aprobada":
            raise fail(409, "quote_not_approved")
        if row.valid_until < datetime.now(UTC).date():
            raise fail(409, "quote_expired")
        conn.execute(
            text("UPDATE crm_quotes SET status = 'enviada', sent_by = :u WHERE id = :i"),
            {"u": access.principal.user_id, "i": quote_id},
        )
        label = f"{q.code(row.number, row.created_at.year)} v{row.version}"
        _activity(conn, access, row.contact_id, row.opportunity_id, "mensaje",
                  f"Cotización {label} enviada por una persona ({body.channel}). {body.note}".strip())  # fmt: skip
        stage = conn.execute(
            text("SELECT stage FROM crm_opportunities WHERE id = :o FOR UPDATE"),
            {"o": row.opportunity_id},
        ).scalar_one()
        if stage in ("nuevo", "calificado"):
            conn.execute(
                text(
                    "UPDATE crm_opportunities SET stage = 'propuesta', updated_at = now() WHERE id = :o"
                ),
                {"o": row.opportunity_id},
            )
            _activity(conn, access, row.contact_id, row.opportunity_id, "cambio_etapa",
                      f"Etapa: {stage} → propuesta (cotización {label} enviada)")  # fmt: skip
        audit(conn, access, request, "crm.quote_sent", "crm_quote", quote_id)
    return {"id": quote_id, "status": "enviada"}


@router.post("/quotes/{quote_id}/decision")
def decide(
    quote_id: uuid.UUID, body: DecisionIn, request: Request, access: Writer
) -> dict[str, Any]:
    status = "aceptada" if body.accepted else "rechazada"
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        row = conn.execute(
            text("SELECT status, contact_id, opportunity_id, number, version, created_at FROM crm_quotes "
                 "WHERE id = :i FOR UPDATE"),
            {"i": quote_id},
        ).one_or_none()  # fmt: skip
        if row is None:
            raise fail(404, "quote_not_found")
        if row.status != "enviada":
            raise fail(409, "quote_not_sent")
        conn.execute(
            text("UPDATE crm_quotes SET status = :s WHERE id = :i"), {"s": status, "i": quote_id}
        )
        label = f"{q.code(row.number, row.created_at.year)} v{row.version}"
        _activity(conn, access, row.contact_id, row.opportunity_id, "nota",
                  f"El cliente {'aceptó' if body.accepted else 'rechazó'} la cotización {label}. {body.note}".strip())  # fmt: skip
        audit(conn, access, request, f"crm.quote_{status}", "crm_quote", quote_id)
    return {"id": quote_id, "status": status}


@router.get("/quotes/{quote_id}/pdf")
def quote_pdf(quote_id: uuid.UUID, request: Request, access: Reader) -> Response:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        row = conn.execute(
            text(f"SELECT {_QUOTE_COLUMNS}, c.name AS client, c.organization FROM crm_quotes q "  # noqa: S608
                 "JOIN crm_contacts c ON c.id = q.contact_id WHERE q.id = :i"),
            {"i": quote_id},
        ).one_or_none()  # fmt: skip
        if row is None:
            raise fail(404, "quote_not_found")
        company = (
            conn.execute(
                text("SELECT name FROM tenants WHERE id = :t"), {"t": access.tenant_id}
            ).scalar_one_or_none()
            or ""
        )
        facts = {f.version_id: f for f in load_tenant_facts(conn)}
    quote = dict(row._mapping)
    conditions = sorted(
        {
            f"{facts[i['kb_version_id']].title}: {facts[i['kb_version_id']].conditions.strip()}"
            for i in quote["items"]
            if i["kb_version_id"] in facts and facts[i["kb_version_id"]].conditions.strip()
        }
    )
    body = q.document(quote, company, row.client, row.organization, conditions)
    name = f"{q.code(row.number, row.created_at.year)}-v{row.version}.pdf"
    return Response(body, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})  # fmt: skip


# ---- agenda -------------------------------------------------------------------------------------


@router.post("/appointments", status_code=201)
def create_appointment(body: AppointmentIn, request: Request, access: Writer) -> dict[str, Any]:
    if body.ends_at <= body.starts_at or body.ends_at - body.starts_at > timedelta(hours=8):
        raise fail(422, "appointment_range_invalid")
    if body.starts_at < datetime.now(UTC) - timedelta(minutes=5):
        raise fail(422, "appointment_in_past")
    user = access.principal.user_id
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        contact = conn.execute(
            text("SELECT id, synthetic FROM crm_contacts WHERE id = :c"), {"c": body.contact_id}
        ).one_or_none()
        if contact is None:
            raise fail(404, "contact_not_found")
        if (
            body.opportunity_id is not None
            and not conn.execute(
                text("SELECT 1 FROM crm_opportunities WHERE id = :o AND contact_id = :c"),
                {"o": body.opportunity_id, "c": body.contact_id},
            ).first()
        ):
            raise fail(404, "opportunity_not_found")
        conn.execute(
            text("SELECT pg_advisory_xact_lock(hashtext('agenda:' || :u))"), {"u": str(user)}
        )
        clash = conn.execute(
            text(
                "SELECT title, starts_at FROM crm_appointments WHERE assigned_to = :u AND status = 'programada' "
                "AND tstzrange(starts_at, ends_at) && tstzrange(:s, :e) LIMIT 1"
            ),
            {"u": user, "s": body.starts_at, "e": body.ends_at},
        ).first()
        if clash is not None:
            raise fail(409, "appointment_overlap")
        aid = conn.execute(
            text(
                "INSERT INTO crm_appointments (tenant_id, contact_id, opportunity_id, title, kind, starts_at, ends_at, "
                "location, notes, assigned_to, synthetic, created_by) VALUES (:t, :c, :o, :ti, :k, :s, :e, :l, :n, "
                ":u, :syn, :u) RETURNING id"
            ),
            {"t": access.tenant_id, "c": body.contact_id, "o": body.opportunity_id, "ti": body.title.strip(),
             "k": body.kind, "s": body.starts_at, "e": body.ends_at, "l": body.location.strip(),
             "n": body.notes.strip(), "u": user, "syn": contact.synthetic},
        ).scalar_one()  # fmt: skip
        _activity(conn, access, body.contact_id, body.opportunity_id, "reunion",
                  f"Agendada ({body.kind}): {body.title.strip()} · {body.starts_at:%Y-%m-%d %H:%M} UTC")  # fmt: skip
        audit(conn, access, request, "crm.appointment_created", "crm_appointment", aid)
    return {"id": aid}


@router.post("/appointments/{appointment_id}/status")
def appointment_status(appointment_id: uuid.UUID, body: AppointmentStatusIn, request: Request,
                       access: Writer) -> dict[str, Any]:  # fmt: skip
    if (body.status in ("realizada", "no_asistio")) != (body.outcome is not None):
        raise fail(
            422,
            "appointment_outcome_required"
            if body.status != "cancelada"
            else "appointment_outcome_only_when_held",
        )
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        row = conn.execute(
            text("SELECT status, contact_id, opportunity_id, title FROM crm_appointments WHERE id = :i FOR UPDATE"),
            {"i": appointment_id},
        ).one_or_none()  # fmt: skip
        if row is None:
            raise fail(404, "appointment_not_found")
        if row.status != "programada":
            raise fail(409, "appointment_closed")
        conn.execute(
            text(
                "UPDATE crm_appointments SET status = :s, outcome = :o, updated_at = now() WHERE id = :i"
            ),
            {"s": body.status, "o": body.outcome, "i": appointment_id},
        )
        label = {
            "realizada": "Realizada",
            "cancelada": "Cancelada",
            "no_asistio": "El cliente no asistió",
        }[body.status]
        _activity(conn, access, row.contact_id, row.opportunity_id, "reunion",
                  f"{label}: {row.title}" + (f". Resultado: {body.outcome}" if body.outcome else ""))  # fmt: skip
        if body.follow_up_days:
            due = datetime.now(UTC) + timedelta(days=body.follow_up_days)
            _activity(conn, access, row.contact_id, row.opportunity_id, "seguimiento",
                      f"Seguimiento tras: {row.title}", due)  # fmt: skip
        audit(
            conn,
            access,
            request,
            "crm.appointment_" + body.status,
            "crm_appointment",
            appointment_id,
        )
    return {"id": appointment_id, "status": body.status}


@router.get("/agenda")
def agenda(request: Request, access: Reader, days: int = 14) -> dict[str, Any]:
    days = max(1, min(days, 90))
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        appointments = _rows(
            conn.execute(
                text(
                    "SELECT a.id, a.contact_id, c.name AS contact_name, a.opportunity_id, a.title, a.kind, "
                    "a.starts_at, a.ends_at, a.location, a.notes, a.status, a.outcome, a.assigned_to, a.synthetic "
                    "FROM crm_appointments a JOIN crm_contacts c ON c.id = a.contact_id "
                    "WHERE a.starts_at >= now() - interval '7 days' AND a.starts_at < now() + make_interval(days => :d) "
                    "ORDER BY a.starts_at"
                ),
                {"d": days},
            )
        )
        followups = _rows(
            conn.execute(
                text(
                    "SELECT f.id, f.contact_id, c.name AS contact_name, f.opportunity_id, f.body, f.due_at, "
                    "f.due_at < now() AS overdue FROM crm_activities f JOIN crm_contacts c ON c.id = f.contact_id "
                    "WHERE f.kind = 'seguimiento' AND f.due_at < now() + make_interval(days => :d) "
                    "AND NOT EXISTS (SELECT 1 FROM crm_activities d WHERE d.ref_id = f.id) ORDER BY f.due_at"
                ),
                {"d": days},
            )
        )
    return {"appointments": appointments, "followups": followups, "days": days}


def _ics_text(value: str) -> str:
    return value.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


@router.get("/appointments/{appointment_id}/ics")
def appointment_ics(appointment_id: uuid.UUID, request: Request, access: Reader) -> Response:
    """A file the person may import into their own calendar. MarketPilot does not create it anywhere."""
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        row = conn.execute(
            text("SELECT a.*, c.name AS contact_name FROM crm_appointments a JOIN crm_contacts c "
                 "ON c.id = a.contact_id WHERE a.id = :i"),
            {"i": appointment_id},
        ).one_or_none()  # fmt: skip
    if row is None:
        raise fail(404, "appointment_not_found")
    stamp = "%Y%m%dT%H%M%SZ"
    lines = [
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//MarketPilot//Agenda interna//ES", "BEGIN:VEVENT",
        f"UID:{row.id}@marketpilot", f"DTSTAMP:{row.created_at.astimezone(UTC):{stamp}}",
        f"DTSTART:{row.starts_at.astimezone(UTC):{stamp}}", f"DTEND:{row.ends_at.astimezone(UTC):{stamp}}",
        f"SUMMARY:{_ics_text(row.title)} ({_ics_text(row.contact_name)})",
        f"LOCATION:{_ics_text(row.location)}", f"DESCRIPTION:{_ics_text(row.notes)}",
        "STATUS:" + ("CANCELLED" if row.status == "cancelada" else "CONFIRMED"), "END:VEVENT", "END:VCALENDAR",
    ]  # fmt: skip
    return Response("\r\n".join(lines) + "\r\n", media_type="text/calendar; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="cita.ics"'})  # fmt: skip


@router.get("/agenda/slots")
def agenda_slots(
    request: Request,
    access: Reader,
    days: int = 7,
    minutes: Literal[15, 30, 45, 60, 90] = 30,
    start_hour: int = 9,
    end_hour: int = 18,
    utc_offset_minutes: int = 0,
) -> dict[str, Any]:
    """Free times in the CURRENT user's internal agenda, to propose in a conversation (by a person)."""
    if not (
        0 <= start_hour < end_hour <= 23 and -720 <= utc_offset_minutes <= 840 and 1 <= days <= 30
    ):
        raise fail(422, "slots_range_invalid")
    now = datetime.now(UTC)
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        busy = [
            (r.starts_at, r.ends_at)
            for r in conn.execute(
                text(
                    "SELECT starts_at, ends_at FROM crm_appointments WHERE assigned_to = :u "
                    "AND status = 'programada' AND ends_at > now() AND starts_at < now() + make_interval(days => :d)"
                ),
                {"u": access.principal.user_id, "d": days + 1},
            )
        ]
    slots = free_time.free_slots(busy, now, days=days, minutes=minutes, start_hour=start_hour,
                              end_hour=end_hour, utc_offset_minutes=utc_offset_minutes)  # fmt: skip
    return {"slots": [s.isoformat() for s in slots], "minutes": minutes, "busy": len(busy)}
