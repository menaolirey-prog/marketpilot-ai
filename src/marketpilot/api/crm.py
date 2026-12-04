"""CRM: contacts without duplicates, a pipeline with explainable scoring and an append-only history.

Nothing here contacts anybody: next steps are suggestions for a person.
"""

import csv
import io
import re
import uuid
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import Connection, text
from sqlalchemy.exc import IntegrityError

from marketpilot.api.common import audit, engine_of, fail
from marketpilot.auth.deps import AccessContext, require
from marketpilot.auth.permissions import Action
from marketpilot.crm import scoring
from marketpilot.db.tenancy import tenant_transaction

router = APIRouter(prefix="/v1/crm")
Reader = Annotated[AccessContext, Depends(require(Action.READ))]
Writer = Annotated[AccessContext, Depends(require(Action.CAMPAIGN_WRITE))]
Stage = Literal["nuevo", "calificado", "propuesta", "negociacion", "ganado", "perdido"]
Kind = Literal["nota", "llamada", "reunion", "mensaje", "seguimiento", "seguimiento_hecho"]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _phone(value: str | None) -> str | None:
    if value is None or not value.strip():
        return None
    digits = "+" + re.sub(r"\D", "", value)
    if not re.fullmatch(r"\+[1-9]\d{7,14}", digits):
        raise ValueError("teléfono con prefijo internacional, p. ej. +52…")
    return digits


class ContactIn(_In):
    name: Annotated[str, Field(min_length=1, max_length=120)]
    email: Annotated[str, Field(max_length=200)] | None = None
    phone: Annotated[str, Field(max_length=30)] | None = None
    organization: Annotated[str, Field(max_length=160)] = ""
    consent: Literal["desconocido", "otorgado", "rechazado"] = "desconocido"
    campaign_id: uuid.UUID | None = None

    @field_validator("phone")
    @classmethod
    def _p(cls, value: str | None) -> str | None:
        return _phone(value)

    @field_validator("email")
    @classmethod
    def _e(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        value = value.strip()
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]{2,}", value):
            raise ValueError("correo no válido")
        return value


class ContactUpdate(ContactIn):
    pass


class OpportunityIn(_In):
    contact_id: uuid.UUID
    title: Annotated[str, Field(min_length=2, max_length=160)]
    offer: Annotated[str, Field(max_length=200)] = ""
    value_amount: Annotated[Decimal, Field(ge=0, max_digits=14, decimal_places=2)] | None = None
    value_currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")] | None = None
    campaign_id: uuid.UUID | None = None


class StageIn(_In):
    stage: Stage
    lost_reason: Annotated[str, Field(min_length=3, max_length=300)] | None = None


class ActivityIn(_In):
    contact_id: uuid.UUID
    opportunity_id: uuid.UUID | None = None
    kind: Kind
    body: Annotated[str, Field(min_length=1, max_length=2000)]
    due_at: AwareDatetime | None = None
    ref_id: uuid.UUID | None = None


def _rows(result: Any) -> list[dict[str, Any]]:
    return [dict(r._mapping) for r in result]


def _customer_words(conn: Connection, contact: Any) -> list[str]:
    if contact.conversation_id is None:
        return []
    return list(
        conn.execute(
            text(
                "SELECT body FROM sandbox_messages WHERE conversation_id = :c AND role = 'cliente' "
                "ORDER BY created_at DESC LIMIT 20"
            ),
            {"c": contact.conversation_id},
        ).scalars()
    )


def _pending(conn: Connection, contact_id: uuid.UUID) -> list[dict[str, Any]]:
    return _rows(
        conn.execute(
            text(
                "SELECT a.id, a.body, a.due_at, a.opportunity_id FROM crm_activities a "
                "WHERE a.contact_id = :c AND a.kind = 'seguimiento' AND NOT EXISTS ("
                "SELECT 1 FROM crm_activities d WHERE d.ref_id = a.id) ORDER BY a.due_at"
            ),
            {"c": contact_id},
        )
    )


def _assess(conn: Connection, contact: Any, opportunity: Any) -> dict[str, Any]:
    last = conn.execute(
        text("SELECT max(created_at) FROM crm_activities WHERE contact_id = :c"), {"c": contact.id}
    ).scalar_one()
    result = scoring.assess(
        stage=opportunity.stage,
        has_phone=contact.phone is not None,
        has_email=contact.email is not None,
        consent=contact.consent,
        customer_messages=_customer_words(conn, contact),
        last_activity=last,
        pending_followups=len(_pending(conn, contact.id)),
    )
    return asdict(result)


def _log(
    conn: Connection, access: AccessContext, contact: uuid.UUID, opportunity: uuid.UUID | None,
    kind: str, body: str, due_at: datetime | None = None, ref_id: uuid.UUID | None = None,
) -> uuid.UUID:  # fmt: skip
    return uuid.UUID(
        str(
            conn.execute(
                text(
                    "INSERT INTO crm_activities (tenant_id, contact_id, opportunity_id, kind, body, due_at, "
                    "ref_id, created_by) VALUES (:t, :c, :o, :k, :b, :d, :r, :u) RETURNING id"
                ),
                {
                    "t": access.tenant_id,
                    "c": contact,
                    "o": opportunity,
                    "k": kind,
                    "b": body[:2000],
                    "d": due_at,
                    "r": ref_id,
                    "u": access.principal.user_id,
                },
            ).scalar_one()
        )
    )


@router.get("/contacts")
def list_contacts(request: Request, access: Reader, q: str = "") -> list[dict[str, Any]]:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        return _rows(
            conn.execute(
                text(
                    "SELECT c.id, c.name, c.email, c.phone, c.organization, c.source, c.consent, c.synthetic, "
                    "c.created_at, (SELECT count(*) FROM crm_opportunities o WHERE o.contact_id = c.id "
                    "AND o.stage NOT IN ('ganado', 'perdido')) AS open_opportunities "
                    "FROM crm_contacts c WHERE :q = '' OR c.name ILIKE :like OR c.email ILIKE :like "
                    "OR c.phone LIKE :like OR c.organization ILIKE :like ORDER BY c.updated_at DESC LIMIT 200"
                ),
                {"q": q.strip(), "like": f"%{q.strip()}%"},
            )
        )


def _duplicate(conn: Connection, body: ContactIn, own: uuid.UUID | None = None) -> Any:
    return conn.execute(
        text(
            "SELECT id FROM crm_contacts WHERE id IS DISTINCT FROM CAST(:own AS uuid) AND ((CAST(:p AS text) IS NOT NULL "
            "AND phone = CAST(:p AS text)) OR (CAST(:e AS text) IS NOT NULL AND lower(email) = lower(CAST(:e AS text)))) LIMIT 1"
        ),
        {"p": body.phone, "e": body.email, "own": own},
    ).scalar_one_or_none()


@router.post("/contacts", status_code=201)
def create_contact(body: ContactIn, request: Request, access: Writer) -> dict[str, Any]:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        existing = _duplicate(conn, body)
        if existing is not None:
            return {"id": existing, "duplicate": True}
        try:
            cid = conn.execute(
                text(
                    "INSERT INTO crm_contacts (tenant_id, name, email, phone, organization, source, consent, "
                    "campaign_id, created_by) VALUES (:t, :n, :e, :p, :o, :s, :c, :k, :u) RETURNING id"
                ),
                {"t": access.tenant_id, "n": body.name.strip(), "e": body.email, "p": body.phone,
                 "o": body.organization.strip(), "s": "campana" if body.campaign_id else "manual",
                 "c": body.consent, "k": body.campaign_id, "u": access.principal.user_id},
            ).scalar_one()  # fmt: skip
        except IntegrityError:
            raise fail(409, "contact_conflict") from None
        audit(conn, access, request, "crm.contact_created", "crm_contact", cid)
    return {"id": cid, "duplicate": False}


@router.post("/contacts/{contact_id}")
def update_contact(
    contact_id: uuid.UUID, body: ContactUpdate, request: Request, access: Writer
) -> dict[str, Any]:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        if _duplicate(conn, body, contact_id) is not None:
            raise fail(409, "contact_duplicate")
        done = conn.execute(
            text(
                "UPDATE crm_contacts SET name = :n, email = :e, phone = :p, organization = :o, consent = :c, "
                "updated_at = now() WHERE id = :i"
            ),
            {"n": body.name.strip(), "e": body.email, "p": body.phone, "o": body.organization.strip(),
             "c": body.consent, "i": contact_id},
        )  # fmt: skip
        if done.rowcount != 1:
            raise fail(404, "contact_not_found")
        audit(conn, access, request, "crm.contact_updated", "crm_contact", contact_id)
    return {"id": contact_id}


@router.get("/contacts/{contact_id}")
def contact_detail(contact_id: uuid.UUID, request: Request, access: Reader) -> dict[str, Any]:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        contact = conn.execute(
            text("SELECT * FROM crm_contacts WHERE id = :i"), {"i": contact_id}
        ).one_or_none()
        if contact is None:
            raise fail(404, "contact_not_found")
        opportunities = conn.execute(
            text("SELECT * FROM crm_opportunities WHERE contact_id = :i ORDER BY created_at DESC"),
            {"i": contact_id},
        ).all()
        activities = _rows(
            conn.execute(
                text(
                    "SELECT id, opportunity_id, kind, body, due_at, ref_id, created_by, created_at "
                    "FROM crm_activities WHERE contact_id = :i ORDER BY created_at DESC LIMIT 200"
                ),
                {"i": contact_id},
            )
        )
        conversation = []
        if contact.conversation_id is not None:
            conversation = _rows(
                conn.execute(
                    text(
                        "SELECT role, body, created_at FROM sandbox_messages WHERE conversation_id = :c "
                        "ORDER BY created_at"
                    ),
                    {"c": contact.conversation_id},
                )
            )
        return {
            **dict(contact._mapping),
            "opportunities": [
                {**dict(o._mapping), "assessment": _assess(conn, contact, o)} for o in opportunities
            ],
            "activities": activities,
            "pending_followups": _pending(conn, contact_id),
            "conversation": conversation,
        }


@router.post("/opportunities", status_code=201)
def create_opportunity(body: OpportunityIn, request: Request, access: Writer) -> dict[str, Any]:
    if (body.value_amount is None) != (body.value_currency is None):
        raise fail(422, "value_needs_currency")
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        open_one = conn.execute(
            text(
                "SELECT id FROM crm_opportunities WHERE contact_id = :c AND lower(title) = lower(:t) "
                "AND stage NOT IN ('ganado', 'perdido')"
            ),
            {"c": body.contact_id, "t": body.title.strip()},
        ).scalar_one_or_none()
        if open_one is not None:
            return {"id": open_one, "duplicate": True}
        if not conn.execute(
            text("SELECT 1 FROM crm_contacts WHERE id = :c"), {"c": body.contact_id}
        ).first():
            raise fail(404, "contact_not_found")
        oid = conn.execute(
            text(
                "INSERT INTO crm_opportunities (tenant_id, contact_id, title, offer, value_amount, value_currency, "
                "owner_id, campaign_id, synthetic, created_by) VALUES (:t, :c, :ti, :of, :v, :cur, :u, :k, "
                "(SELECT synthetic FROM crm_contacts WHERE id = :c), :u) RETURNING id"
            ),
            {"t": access.tenant_id, "c": body.contact_id, "ti": body.title.strip(), "of": body.offer,
             "v": body.value_amount, "cur": body.value_currency, "k": body.campaign_id,
             "u": access.principal.user_id},
        ).scalar_one()  # fmt: skip
        _log(
            conn,
            access,
            body.contact_id,
            oid,
            "sistema",
            f"Oportunidad creada: {body.title.strip()}",
        )
        audit(conn, access, request, "crm.opportunity_created", "crm_opportunity", oid)
    return {"id": oid, "duplicate": False}


@router.post("/opportunities/{opportunity_id}/stage")
def change_stage(
    opportunity_id: uuid.UUID, body: StageIn, request: Request, access: Writer
) -> dict[str, Any]:
    if (body.stage == "perdido") != (body.lost_reason is not None):
        raise fail(
            422, "lost_reason_required" if body.stage == "perdido" else "lost_reason_only_when_lost"
        )
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        row = conn.execute(
            text("SELECT contact_id, stage FROM crm_opportunities WHERE id = :i FOR UPDATE"),
            {"i": opportunity_id},
        ).one_or_none()
        if row is None:
            raise fail(404, "opportunity_not_found")
        if row.stage in ("ganado", "perdido"):
            raise fail(409, "opportunity_closed")
        closed = body.stage in ("ganado", "perdido")
        conn.execute(
            text(
                "UPDATE crm_opportunities SET stage = :s, lost_reason = :r, updated_at = now(), "
                "closed_at = CASE WHEN :closed THEN now() END WHERE id = :i"
            ),
            {"s": body.stage, "r": body.lost_reason, "closed": closed, "i": opportunity_id},
        )
        note = f"Etapa: {row.stage} → {body.stage}" + (
            f". Motivo: {body.lost_reason}" if body.lost_reason else ""
        )
        _log(conn, access, row.contact_id, opportunity_id, "cambio_etapa", note)
        audit(conn, access, request, "crm.stage_changed", "crm_opportunity", opportunity_id)
    return {"id": opportunity_id, "stage": body.stage}


@router.post("/activities", status_code=201)
def add_activity(body: ActivityIn, request: Request, access: Writer) -> dict[str, Any]:
    if (body.kind == "seguimiento") != (body.due_at is not None):
        raise fail(422, "followup_needs_date")
    if (body.kind == "seguimiento_hecho") != (body.ref_id is not None):
        raise fail(422, "done_needs_followup")
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        if body.ref_id is not None:
            pending = {p["id"] for p in _pending(conn, body.contact_id)}
            if body.ref_id not in pending:
                raise fail(409, "followup_not_pending")
        try:
            aid = _log(conn, access, body.contact_id, body.opportunity_id, body.kind, body.body,
                       body.due_at, body.ref_id)  # fmt: skip
        except IntegrityError:
            raise fail(404, "contact_not_found") from None
        conn.execute(
            text("UPDATE crm_contacts SET updated_at = now() WHERE id = :i"), {"i": body.contact_id}
        )
    return {"id": aid}


@router.get("/pipeline")
def pipeline(request: Request, access: Reader) -> dict[str, Any]:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        rows = conn.execute(
            text(
                "SELECT o.*, c.name AS contact_name, c.organization, c.phone, c.email, c.consent, "
                "c.conversation_id FROM crm_opportunities o JOIN crm_contacts c ON c.id = o.contact_id "
                "ORDER BY o.updated_at DESC LIMIT 500"
            )
        ).all()
        items = []
        for r in rows:
            contact = conn.execute(
                text("SELECT * FROM crm_contacts WHERE id = :i"), {"i": r.contact_id}
            ).one()
            items.append({**dict(r._mapping), "assessment": _assess(conn, contact, r)})
        due = _rows(
            conn.execute(
                text(
                    "SELECT a.id, a.contact_id, c.name AS contact_name, a.body, a.due_at FROM crm_activities a "
                    "JOIN crm_contacts c ON c.id = a.contact_id WHERE a.kind = 'seguimiento' AND NOT EXISTS ("
                    "SELECT 1 FROM crm_activities d WHERE d.ref_id = a.id) ORDER BY a.due_at LIMIT 100"
                )
            )
        )
    totals: dict[str, dict[str, Any]] = {s: {"count": 0, "value": {}} for s in scoring.STAGES}
    for item in items:
        bucket = totals[item["stage"]]
        bucket["count"] += 1
        if item["value_amount"] is not None:
            cur = item["value_currency"]
            bucket["value"][cur] = str(
                Decimal(bucket["value"].get(cur, "0")) + item["value_amount"]
            )
    return {
        "stages": list(scoring.STAGES),
        "opportunities": items,
        "totals": totals,
        "followups": due,
    }


@router.post("/from-conversation/{conversation_id}", status_code=201)
def from_conversation(
    conversation_id: uuid.UUID, request: Request, access: Writer
) -> dict[str, Any]:
    """Records a sales conversation in the CRM: contact, open opportunity, history and a follow-up.
    Idempotent per conversation. Synthetic conversations produce synthetic records."""
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        convo = conn.execute(
            text("SELECT id, contact_name, synthetic, status, handoff_reason, channel, wa_id FROM sandbox_conversations WHERE id = :i"),
            {"i": conversation_id},
        ).one_or_none()  # fmt: skip
        if convo is None:
            raise fail(404, "conversation_not_found")
        words = list(
            conn.execute(
                text("SELECT body FROM sandbox_messages WHERE conversation_id = :c AND role = 'cliente' ORDER BY created_at"),
                {"c": conversation_id},
            ).scalars()
        )  # fmt: skip
        if not words:
            raise fail(409, "conversation_without_messages")
        contact_id = conn.execute(
            text("SELECT id FROM crm_contacts WHERE conversation_id = :c"), {"c": conversation_id}
        ).scalar_one_or_none()
        replayed = contact_id is not None
        phone = f"+{convo.wa_id}" if convo.wa_id else None
        if (
            contact_id is None and phone is not None
        ):  # same person already in the CRM: link, never duplicate
            contact_id = conn.execute(
                text(
                    "UPDATE crm_contacts SET conversation_id = :c, updated_at = now() "
                    "WHERE phone = :p AND conversation_id IS NULL RETURNING id"
                ),
                {"c": conversation_id, "p": phone},
            ).scalar_one_or_none()
        if contact_id is None:
            contact_id = conn.execute(
                text(
                    "INSERT INTO crm_contacts (tenant_id, name, phone, source, synthetic, conversation_id, created_by) "
                    "VALUES (:t, :n, :p, :src, :s, :c, :u) RETURNING id"
                ),
                {"t": access.tenant_id, "n": convo.contact_name, "p": phone,
                 "src": "whatsapp" if convo.channel == "whatsapp" else "sandbox", "s": convo.synthetic,
                 "c": conversation_id, "u": access.principal.user_id},
            ).scalar_one()  # fmt: skip
        found = [n for n, _v, _w in scoring.intents(words)]
        title = "Consulta por WhatsApp" + (f" ({', '.join(found)})" if found else "")
        opp = conn.execute(
            text(
                "SELECT id FROM crm_opportunities WHERE contact_id = :c AND stage NOT IN ('ganado', 'perdido') "
                "ORDER BY created_at LIMIT 1"
            ),
            {"c": contact_id},
        ).scalar_one_or_none()
        if opp is None:
            stage = "calificado" if {"precio", "compra", "reunion"} & set(found) else "nuevo"
            opp = conn.execute(
                text(
                    "INSERT INTO crm_opportunities (tenant_id, contact_id, title, stage, owner_id, synthetic, created_by) "
                    "VALUES (:t, :c, :ti, :st, :u, :s, :u) RETURNING id"
                ),
                {"t": access.tenant_id, "c": contact_id, "ti": title, "st": stage, "u": access.principal.user_id,
                 "s": convo.synthetic},
            ).scalar_one()  # fmt: skip
        last = words[-1]
        _log(conn, access, contact_id, opp, "mensaje",
             f"Conversación registrada ({len(words)} mensajes del cliente). Último: «{last[:300]}»"
             + (f". Derivada a una persona: {convo.handoff_reason}" if convo.handoff_reason else ""))  # fmt: skip
        if not _pending(conn, contact_id):
            due = datetime.now(UTC) + timedelta(days=1)
            _log(
                conn,
                access,
                contact_id,
                opp,
                "seguimiento",
                "Revisar la conversación y responder lo pendiente",
                due,
            )
        audit(conn, access, request, "crm.conversation_recorded", "crm_contact", contact_id)
    return {"contact_id": contact_id, "opportunity_id": opp, "replayed": replayed}


IMPORT_COLUMNS = {
    "nombre": "name", "name": "name", "telefono": "phone", "teléfono": "phone", "phone": "phone",
    "correo": "email", "email": "email", "organizacion": "organization", "organización": "organization",
    "empresa": "organization", "consentimiento": "consent",
}  # fmt: skip
MAX_IMPORT_ROWS = 1000


class ImportIn(_In):
    csv: Annotated[str, Field(min_length=1, max_length=300_000)]
    dry_run: bool = True


def _parse_import(raw: str) -> tuple[list[dict[str, Any]], list[str]]:
    """Validates every row before anything is written. Returns (rows, unknown_columns)."""
    sample = raw.lstrip("﻿")
    dialect = (
        ";" if sample.split("\n", 1)[0].count(";") > sample.split("\n", 1)[0].count(",") else ","
    )
    reader = csv.DictReader(io.StringIO(sample), delimiter=dialect)
    headers = [h.strip().lower() for h in (reader.fieldnames or [])]
    unknown = [h for h in headers if h not in IMPORT_COLUMNS]
    out: list[dict[str, Any]] = []
    for n, raw_row in enumerate(reader, start=2):
        if n - 1 > MAX_IMPORT_ROWS:
            raise fail(413, "import_too_many_rows")
        row = {
            IMPORT_COLUMNS[k.strip().lower()]: (v or "").strip()
            for k, v in raw_row.items()
            if k and k.strip().lower() in IMPORT_COLUMNS
        }
        if not any(row.values()):
            continue
        if row.get("consent", "") == "":
            row.pop("consent", None)
        try:
            contact = ContactIn(**row)
            out.append({"line": n, "contact": contact, "status": "nuevo", "error": None})
        except ValidationError as exc:
            first = exc.errors()[0]
            out.append({"line": n, "contact": None, "status": "error",
                        "error": f"{'.'.join(str(x) for x in first['loc'])}: {first['msg']}"})  # fmt: skip
    return out, unknown


@router.post("/import")
def import_contacts(body: ImportIn, request: Request, access: Writer) -> dict[str, Any]:
    """CSV import of contacts: validated, deduplicated (file and CRM). Dry run by default."""
    rows, unknown = _parse_import(body.csv)
    if not rows:
        raise fail(422, "import_empty")
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        seen: set[str] = set()
        for r in rows:
            c = r["contact"]
            if c is None:
                continue
            keys = {k for k in (c.phone, c.email and c.email.lower()) if k}
            if keys & seen:
                r["status"] = "duplicado_en_archivo"
            elif _duplicate(conn, c) is not None:
                r["status"] = "ya_existe"
            seen |= keys
        created = 0
        if not body.dry_run:
            for r in rows:
                if r["status"] != "nuevo":
                    continue
                c = r["contact"]
                conn.execute(
                    text(
                        "INSERT INTO crm_contacts (tenant_id, name, email, phone, organization, source, consent, "
                        "created_by) VALUES (:t, :n, :e, :p, :o, 'importacion', :c, :u)"
                    ),
                    {"t": access.tenant_id, "n": c.name.strip(), "e": c.email, "p": c.phone,
                     "o": c.organization.strip(), "c": c.consent, "u": access.principal.user_id},
                )  # fmt: skip
                created += 1
            audit(conn, access, request, "crm.contacts_imported", "tenant", access.tenant_id)
    summary: dict[str, int] = {}
    for r in rows:
        summary[r["status"]] = summary.get(r["status"], 0) + 1
    return {
        "dry_run": body.dry_run,
        "created": created,
        "summary": summary,
        "unknown_columns": unknown,
        "rows": [
            {
                "line": r["line"],
                "status": r["status"],
                "error": r["error"],
                "name": r["contact"].name if r["contact"] else None,
            }
            for r in rows[:200]
        ],
    }
