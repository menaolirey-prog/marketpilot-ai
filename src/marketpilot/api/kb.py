"""API de la Business Knowledge Base (plan E4, ARQUITECTURA §8).

Las reglas viven en la base de datos (migración 0006); aquí se validan los datos, se dan errores
claros y se registra la auditoría. El tenant sale siempre de X-Tenant-Id verificado contra las
membresías, y el actor autenticado viaja con cada transacción (la BD lo vuelve a verificar).
"""

import datetime as dtmod
import logging
import re
import unicodedata
import uuid
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import Connection, text
from sqlalchemy.exc import DBAPIError

from marketpilot.api.common import audit, engine_of, fail
from marketpilot.auth.deps import AccessContext, require
from marketpilot.auth.permissions import Action
from marketpilot.db.tenancy import tenant_transaction

logger = logging.getLogger("marketpilot.api.kb")
router = APIRouter(prefix="/v1/kb")

Reader = Annotated[AccessContext, Depends(require(Action.READ))]
Writer = Annotated[AccessContext, Depends(require(Action.KB_WRITE))]
Approver = Annotated[AccessContext, Depends(require(Action.KB_APPROVE))]

_HTTP_URL = re.compile(r"^https?://[^\s]+$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


# ------------------------------------------------------------------ esquemas
class KeyDate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str = Field(min_length=1, max_length=120)
    date: dtmod.date


class KbFields(BaseModel):
    """Campos editables de una versión (perfil, producto o servicio)."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=5000)
    target_audience: str = Field(default="", max_length=2000)
    value_proposition: str = Field(default="", max_length=2000)
    tone: str = Field(default="", max_length=500)
    authorized_links: list[str] = Field(default_factory=list, max_length=20)
    commercial_restrictions: list[Annotated[str, Field(min_length=1, max_length=500)]] = Field(
        default_factory=list, max_length=20
    )
    features: list[Annotated[str, Field(min_length=1, max_length=300)]] = Field(
        default_factory=list, max_length=30
    )
    conditions: str = Field(default="", max_length=3000)
    price_amount: Decimal | None = Field(default=None, ge=0, max_digits=14, decimal_places=2)
    price_currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    key_dates: list[KeyDate] = Field(default_factory=list, max_length=20)
    valid_from: datetime | None = None
    valid_until: datetime | None = None
    review_due_at: datetime | None = None

    @field_validator("title")
    @classmethod
    def _title(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("título vacío")
        return value.strip()

    @field_validator("authorized_links")
    @classmethod
    def _links(cls, values: list[str]) -> list[str]:
        for link in values:
            if not _HTTP_URL.match(link) or len(link) > 1000:
                raise ValueError("enlace no válido (solo http/https)")
        return values

    @field_validator("valid_from", "valid_until", "review_due_at")
    @classmethod
    def _aware(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value

    @model_validator(mode="after")
    def _consistent(self) -> "KbFields":
        if (self.price_amount is None) != (self.price_currency is None):
            raise ValueError("el precio exige importe y moneda")
        if self.valid_from and self.valid_until and self.valid_until <= self.valid_from:
            raise ValueError("valid_until debe ser posterior a valid_from")
        if self.review_due_at and self.valid_until and self.review_due_at > self.valid_until:
            raise ValueError("la revisión debe ser anterior o igual al fin de vigencia")
        return self


class CreateEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["product", "service"]
    fields: KbFields


class EditDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fields: KbFields
    rev: int | None = Field(default=None, ge=0)  # si se envía, debe coincidir (bloqueo optimista)


class EvidenceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    evidence_type: Literal["documento", "url", "declaracion_firmada", "otro"]
    reference: str = Field(min_length=1, max_length=2000)
    captured_at: datetime | None = None
    checksum: str | None = None
    note: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def _by_type(self) -> "EvidenceIn":
        if self.evidence_type == "url" and not _HTTP_URL.match(self.reference):
            raise ValueError("la referencia de una URL debe ser http/https")
        if self.checksum is not None and not _SHA256.match(self.checksum):
            raise ValueError("checksum debe ser SHA-256 hexadecimal en minúsculas")
        return self


class RevIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rev: int = Field(ge=0)


class RejectIn(RevIn):
    note: str = Field(min_length=1, max_length=2000)


class RevokeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: str = Field(min_length=1, max_length=2000)


class EvidenceOut(BaseModel):
    id: uuid.UUID
    evidence_type: str
    reference: str
    captured_at: datetime | None
    checksum: str | None
    note: str | None
    registered_by: uuid.UUID
    created_at: datetime


class VersionOut(BaseModel):
    id: uuid.UUID
    entry_id: uuid.UUID
    version_no: int
    status: str
    derived: str  # borrador | en_revision | vigente | programada | vencida | sustituida | demo
    fields: dict[str, Any]
    created_by: uuid.UUID
    last_edited_by: uuid.UUID
    submitted_at: datetime | None
    submitted_by: uuid.UUID | None
    approved_by: uuid.UUID | None
    approved_at: datetime | None
    review_note: str | None
    rev: int
    created_at: datetime
    evidence: list[EvidenceOut] | None = None


class EntryOut(BaseModel):
    id: uuid.UUID
    kind: str
    key: str
    latest: VersionOut | None
    authorized: VersionOut | None
    versions: list[VersionOut] | None = None


class EventOut(BaseModel):
    id: uuid.UUID
    version_id: uuid.UUID
    actor: str
    action: str
    from_status: str | None
    to_status: str | None
    note: str | None
    at: datetime


class AuthorizedOut(BaseModel):
    version_id: uuid.UUID
    entry_id: uuid.UUID
    kind: str
    key: str
    version_no: int
    status: str
    fields: dict[str, Any]
    approved_at: datetime | None


# ------------------------------------------------------------------ lógica de apoyo
_CONTENT_KEYS = (
    "target_audience",
    "value_proposition",
    "tone",
    "authorized_links",
    "commercial_restrictions",
    "features",
    "conditions",
)

_ERRORS: dict[str, tuple[int, str]] = {
    "evidence_required": (422, "evidence_required"),
    "validity_required": (422, "validity_required"),
    "author_cannot_approve": (403, "author_cannot_approve"),
    "approver_role_required": (403, "approver_role_required"),
    "not_submitted": (409, "not_submitted"),
    "awaiting_review_is_frozen": (409, "awaiting_review"),
    "approved_is_immutable": (409, "approved_is_immutable"),
    "reject_requires_note": (422, "note_required"),
    "revoke_requires_note": (422, "note_required"),
    "evidence_only_on_drafts": (409, "evidence_only_on_drafts"),
    "demo_only_in_demo_tenants": (403, "demo_only_in_demo_tenants"),
}


@contextmanager
def _kb_errors() -> Iterator[None]:
    try:
        yield
    except DBAPIError as exc:
        state = getattr(exc.orig, "sqlstate", None)
        message = str(exc.orig)
        match = re.search(r"kb_err:(\w+)", message)
        if match:
            status, code = _ERRORS.get(match.group(1), (409, match.group(1)))
            raise fail(status, code) from exc
        constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", "") or ""
        if state == "23505":
            if constraint == "kb_one_open_version":
                raise fail(409, "open_version_exists") from exc
            raise fail(409, "conflict") from exc
        if state == "23514":
            raise fail(422, "validation") from exc
        if state == "42501":
            raise fail(403, "forbidden") from exc
        logger.error("error de base de datos no esperado en KB (SQLSTATE %s)", state)
        raise fail(500, "internal_error") from exc


def _slug(title: str) -> str:
    ascii_ = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_.lower()).strip("-")[:70].strip("-")
    return slug or "item"


def _derived(row: Any, now: datetime) -> str:
    if row.status == "DEMO":
        return "sustituida" if row.superseded_at else "demo"
    if row.status == "PENDIENTE":
        return "en_revision" if row.submitted_at else "borrador"
    if row.superseded_at:
        return "sustituida"
    if row.valid_from and row.valid_from > now:
        return "programada"
    critical = row.price_amount is not None or bool(row.key_dates)
    if (row.valid_until and row.valid_until <= now) or (
        critical and (row.review_due_at is None or row.review_due_at <= now)
    ):
        return "vencida"
    return "vigente"


def _fields(row: Any) -> dict[str, Any]:
    content = row.content or {}
    out: dict[str, Any] = {
        "title": row.title,
        "description": row.description,
        "price_amount": None if row.price_amount is None else str(row.price_amount),
        "price_currency": row.price_currency,
        "key_dates": row.key_dates,
        "valid_from": row.valid_from,
        "valid_until": row.valid_until,
        "review_due_at": row.review_due_at,
    }
    defaults: dict[str, Any] = {
        k: ([] if k in ("authorized_links", "commercial_restrictions", "features") else "")
        for k in _CONTENT_KEYS
    }
    out.update({k: content.get(k, defaults[k]) for k in _CONTENT_KEYS})
    return out


_VERSION_COLS = (
    "id, entry_id, version_no, status, title, description, content, price_amount, price_currency, "
    "key_dates, valid_from, valid_until, review_due_at, created_by, last_edited_by, created_at, "
    "submitted_at, submitted_by, approved_by, approved_at, review_note, superseded_at, rev"
)


def _version_out(row: Any, now: datetime, evidence: Sequence[Any] | None = None) -> VersionOut:
    return VersionOut(
        id=row.id,
        entry_id=row.entry_id,
        version_no=row.version_no,
        status=row.status,
        derived=_derived(row, now),
        fields=_fields(row),
        created_by=row.created_by,
        last_edited_by=row.last_edited_by,
        submitted_at=row.submitted_at,
        submitted_by=row.submitted_by,
        approved_by=row.approved_by,
        approved_at=row.approved_at,
        review_note=row.review_note,
        rev=row.rev,
        created_at=row.created_at,
        evidence=None if evidence is None else [EvidenceOut(**e._asdict()) for e in evidence],
    )


def _db_values(fields: KbFields) -> dict[str, Any]:
    content = {
        "target_audience": fields.target_audience,
        "value_proposition": fields.value_proposition,
        "tone": fields.tone,
        "authorized_links": fields.authorized_links,
        "commercial_restrictions": fields.commercial_restrictions,
        "features": fields.features,
        "conditions": fields.conditions,
    }
    return {
        "title": fields.title,
        "description": fields.description,
        "content": _json(content),
        "price_amount": fields.price_amount,
        "price_currency": fields.price_currency,
        "key_dates": _json(
            [{"label": d.label, "date": d.date.isoformat()} for d in fields.key_dates]
        ),
        "valid_from": fields.valid_from,
        "valid_until": fields.valid_until,
        "review_due_at": fields.review_due_at,
    }


def _json(value: Any) -> str:
    import json

    return json.dumps(value, ensure_ascii=False)


_EVIDENCE_COLS = (
    "id, evidence_type, reference, captured_at, checksum, note, registered_by, created_at"
)


def _evidence_rows(conn: Connection, version_id: uuid.UUID) -> Sequence[Any]:
    return conn.execute(
        text(
            f"SELECT {_EVIDENCE_COLS} FROM kb_evidence WHERE version_id = :v ORDER BY created_at, id"
        ),
        {"v": version_id},
    ).all()


def _verifiable(rows: Sequence[Any]) -> bool:
    for e in rows:
        if e.evidence_type == "documento":
            return True
        if e.evidence_type == "url" and e.captured_at and e.checksum:
            return True
        if e.evidence_type == "declaracion_firmada" and (e.note or "").strip():
            return True
    return False


def _completeness(row: Any, evidence: Sequence[Any]) -> list[str]:
    problems = []
    if not _verifiable(evidence):
        problems.append("evidence_required")
    critical = row.price_amount is not None or bool(row.key_dates)
    if row.valid_from is None or (
        critical and (row.valid_until is None or row.review_due_at is None)
    ):
        problems.append("validity_required")
    return problems


def _entry_row(conn: Connection, entry_id: uuid.UUID) -> Any:
    row = conn.execute(
        text("SELECT id, kind, key FROM kb_entries WHERE id = :e"), {"e": entry_id}
    ).one_or_none()
    if row is None:
        raise fail(404, "entry_not_found")
    return row


def _versions(conn: Connection, entry_id: uuid.UUID) -> Sequence[Any]:
    return conn.execute(
        text(
            f"SELECT {_VERSION_COLS} FROM kb_entry_versions WHERE entry_id = :e ORDER BY version_no DESC"
        ),
        {"e": entry_id},
    ).all()


def _entry_out(conn: Connection, entry: Any, *, detail: bool) -> EntryOut | None:
    now = datetime.now(UTC)
    rows = _versions(conn, entry.id)
    if not rows:  # el actor (p. ej. lector) no ve ninguna versión de este registro
        return None
    outs = [_version_out(r, now, _evidence_rows(conn, r.id) if detail else None) for r in rows]
    authorized = next((o for o in outs if o.derived in ("vigente", "demo")), None)
    return EntryOut(
        id=entry.id,
        kind=entry.kind,
        key=entry.key,
        latest=outs[0],
        authorized=authorized,
        versions=outs if detail else None,
    )


def _lock_version(conn: Connection, entry_id: uuid.UUID, version_id: uuid.UUID) -> Any:
    row = conn.execute(
        text(
            f"SELECT {_VERSION_COLS} FROM kb_entry_versions WHERE id = :v AND entry_id = :e FOR UPDATE"
        ),
        {"v": version_id, "e": entry_id},
    ).one_or_none()
    if row is None:
        raise fail(404, "version_not_found")
    return row


def _check_rev(row: Any, rev: int | None) -> None:
    if rev is not None and rev != row.rev:
        raise fail(409, "stale_revision")  # el contenido cambió desde que se revisó


def _insert_version(
    conn: Connection, access: AccessContext, entry_id: uuid.UUID, number: int, fields: KbFields
) -> uuid.UUID:
    version_id = uuid.uuid4()
    conn.execute(
        text(
            "INSERT INTO kb_entry_versions (id, tenant_id, entry_id, version_no, status, title, description, "
            "content, price_amount, price_currency, key_dates, valid_from, valid_until, review_due_at, "
            "created_by, last_edited_by) VALUES (:id, :t, :e, :n, 'PENDIENTE', :title, :description, "
            "CAST(:content AS jsonb), :price_amount, :price_currency, CAST(:key_dates AS jsonb), "
            ":valid_from, :valid_until, :review_due_at, :u, :u)"
        ),
        {
            "id": version_id,
            "t": access.tenant_id,
            "e": entry_id,
            "n": number,
            "u": access.principal.user_id,
            **_db_values(fields),
        },
    )
    return version_id


def _create_entry(
    conn: Connection,
    access: AccessContext,
    request: Request,
    kind: str,
    key: str,
    fields: KbFields,
) -> uuid.UUID:
    entry_id = uuid.uuid4()
    conn.execute(
        text(
            "INSERT INTO kb_entries (id, tenant_id, kind, key, created_by) VALUES (:i, :t, :k, :key, :u)"
        ),
        {
            "i": entry_id,
            "t": access.tenant_id,
            "k": kind,
            "key": key,
            "u": access.principal.user_id,
        },
    )
    version_id = _insert_version(conn, access, entry_id, 1, fields)
    audit(conn, access, request, "kb.created", "kb_version", version_id)
    return entry_id


def _apply_edit(
    conn: Connection, access: AccessContext, request: Request, entry_id: uuid.UUID, body: EditDraft
) -> None:
    latest = conn.execute(
        text(
            f"SELECT {_VERSION_COLS} FROM kb_entry_versions WHERE entry_id = :e "
            "ORDER BY version_no DESC LIMIT 1 FOR UPDATE"
        ),
        {"e": entry_id},
    ).one_or_none()
    if latest is None:
        raise fail(404, "entry_not_found")
    values = _db_values(body.fields)
    if latest.status == "PENDIENTE":
        if latest.submitted_at is not None:
            raise fail(409, "awaiting_review")
        _check_rev(latest, body.rev)
        conn.execute(
            text(
                "UPDATE kb_entry_versions SET title = :title, description = :description, "
                "content = CAST(:content AS jsonb), price_amount = :price_amount, "
                "price_currency = :price_currency, key_dates = CAST(:key_dates AS jsonb), "
                "valid_from = :valid_from, valid_until = :valid_until, review_due_at = :review_due_at, "
                "last_edited_by = :u, source_kind = 'manual' WHERE id = :v"
            ),
            {**values, "u": access.principal.user_id, "v": latest.id},
        )
        audit(conn, access, request, "kb.draft_edited", "kb_version", latest.id)
        return
    # Versión aprobada o DEMO: la edición NUNCA la altera; nace otra versión pendiente.
    new_id = _insert_version(conn, access, entry_id, latest.version_no + 1, body.fields)
    audit(conn, access, request, "kb.version_created", "kb_version", new_id)


# ------------------------------------------------------------------ perfil empresarial
@router.get("/profile", response_model=EntryOut | None)
def get_profile(request: Request, access: Reader) -> EntryOut | None:
    with (
        _kb_errors(),
        tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn,
    ):
        entry = conn.execute(
            text("SELECT id, kind, key FROM kb_entries WHERE kind = 'business_profile'")
        ).one_or_none()
        return None if entry is None else _entry_out(conn, entry, detail=True)


@router.put("/profile", response_model=EntryOut)
def put_profile(body: EditDraft, request: Request, access: Writer) -> EntryOut:
    with (
        _kb_errors(),
        tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn,
    ):
        entry = conn.execute(
            text("SELECT id, kind, key FROM kb_entries WHERE kind = 'business_profile'")
        ).one_or_none()
        if entry is None:
            entry_id = _create_entry(
                conn, access, request, "business_profile", "profile", body.fields
            )
        else:
            entry_id = entry.id
            _apply_edit(conn, access, request, entry_id, body)
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        out = _entry_out(conn, _entry_row(conn, entry_id), detail=True)
    if out is None:
        raise fail(404, "entry_not_found")
    return out


# ------------------------------------------------------------------ catálogo
@router.get("/entries", response_model=list[EntryOut])
def list_entries(request: Request, access: Reader) -> list[EntryOut]:
    with (
        _kb_errors(),
        tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn,
    ):
        entries = conn.execute(
            text(
                "SELECT id, kind, key FROM kb_entries WHERE kind IN ('product', 'service') ORDER BY created_at, id"
            )
        ).all()
        outs = [_entry_out(conn, e, detail=False) for e in entries]
    return [o for o in outs if o is not None]


@router.post("/entries", response_model=EntryOut, status_code=201)
def create_entry(body: CreateEntry, request: Request, access: Writer) -> EntryOut:
    with (
        _kb_errors(),
        tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn,
    ):
        base = _slug(body.fields.title)
        taken = set(
            conn.execute(
                text("SELECT key FROM kb_entries WHERE kind = :k AND key LIKE :p"),
                {"k": body.kind, "p": f"{base}%"},
            ).scalars()
        )
        key, n = base, 1
        while key in taken:
            n += 1
            key = f"{base}-{n}"
        entry_id = _create_entry(conn, access, request, body.kind, key, body.fields)
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        out = _entry_out(conn, _entry_row(conn, entry_id), detail=True)
    if out is None:
        raise fail(500, "internal_error")
    return out


@router.get("/entries/{entry_id}", response_model=EntryOut)
def get_entry(entry_id: uuid.UUID, request: Request, access: Reader) -> EntryOut:
    with (
        _kb_errors(),
        tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn,
    ):
        out = _entry_out(conn, _entry_row(conn, entry_id), detail=True)
    if out is None:
        raise fail(404, "entry_not_found")
    return out


@router.put("/entries/{entry_id}/draft", response_model=EntryOut)
def edit_draft(entry_id: uuid.UUID, body: EditDraft, request: Request, access: Writer) -> EntryOut:
    with (
        _kb_errors(),
        tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn,
    ):
        _entry_row(conn, entry_id)
        _apply_edit(conn, access, request, entry_id, body)
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        out = _entry_out(conn, _entry_row(conn, entry_id), detail=True)
    if out is None:
        raise fail(404, "entry_not_found")
    return out


@router.get("/entries/{entry_id}/history", response_model=list[EventOut])
def history(entry_id: uuid.UUID, request: Request, access: Writer) -> list[EventOut]:
    with (
        _kb_errors(),
        tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn,
    ):
        _entry_row(conn, entry_id)
        rows = conn.execute(
            text(
                "SELECT id, version_id, actor, action, from_status, to_status, note, at FROM kb_events "
                "WHERE entry_id = :e ORDER BY at, id"
            ),
            {"e": entry_id},
        ).all()
    return [EventOut(**r._asdict()) for r in rows]


# ------------------------------------------------------------------ evidencias
@router.post(
    "/entries/{entry_id}/versions/{version_id}/evidence",
    response_model=EvidenceOut,
    status_code=201,
)
def add_evidence(
    entry_id: uuid.UUID, version_id: uuid.UUID, body: EvidenceIn, request: Request, access: Writer
) -> EvidenceOut:
    with (
        _kb_errors(),
        tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn,
    ):
        _lock_version(conn, entry_id, version_id)
        row = conn.execute(
            text(
                "INSERT INTO kb_evidence (tenant_id, version_id, evidence_type, reference, captured_at, "
                "checksum, note, registered_by) VALUES (:t, :v, :type, :ref, :cap, :sum, :note, :u) "
                f"RETURNING {_EVIDENCE_COLS}"
            ),
            {
                "t": access.tenant_id,
                "v": version_id,
                "type": body.evidence_type,
                "ref": body.reference,
                "cap": body.captured_at,
                "sum": body.checksum,
                "note": body.note,
                "u": access.principal.user_id,
            },
        ).one()
        audit(conn, access, request, "kb.evidence_added", "kb_version", version_id)
    return EvidenceOut(**row._asdict())


@router.delete("/entries/{entry_id}/versions/{version_id}/evidence/{evidence_id}", status_code=204)
def remove_evidence(
    entry_id: uuid.UUID,
    version_id: uuid.UUID,
    evidence_id: uuid.UUID,
    request: Request,
    access: Writer,
) -> None:
    with (
        _kb_errors(),
        tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn,
    ):
        _lock_version(conn, entry_id, version_id)
        deleted = conn.execute(
            text("DELETE FROM kb_evidence WHERE id = :i AND version_id = :v"),
            {"i": evidence_id, "v": version_id},
        ).rowcount
        if deleted != 1:
            raise fail(404, "evidence_not_found")
        audit(conn, access, request, "kb.evidence_removed", "kb_version", version_id)


# ------------------------------------------------------------------ flujo de aprobación
def _transition(
    request: Request,
    access: AccessContext,
    entry_id: uuid.UUID,
    version_id: uuid.UUID,
    *,
    rev: int | None,
    expect_submitted: bool | None,
    expect_status: str,
    sql_set: str,
    params: dict[str, Any],
    audit_action: str,
    check_complete: bool = False,
) -> None:
    with (
        _kb_errors(),
        tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn,
    ):
        row = _lock_version(conn, entry_id, version_id)
        if row.status != expect_status or (
            expect_submitted is not None and (row.submitted_at is not None) != expect_submitted
        ):
            raise fail(409, "invalid_state")
        _check_rev(row, rev)
        if check_complete:
            problems = _completeness(row, _evidence_rows(conn, version_id))
            if problems:
                raise fail(422, problems[0])
        conn.execute(
            text(f"UPDATE kb_entry_versions SET {sql_set} WHERE id = :v"),
            {"v": version_id, "u": access.principal.user_id, **params},
        )
        audit(conn, access, request, audit_action, "kb_version", version_id)


def _full(request: Request, access: AccessContext, entry_id: uuid.UUID) -> EntryOut:
    with tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn:
        out = _entry_out(conn, _entry_row(conn, entry_id), detail=True)
    if out is None:
        raise fail(404, "entry_not_found")
    return out


@router.post("/entries/{entry_id}/versions/{version_id}/submit", response_model=EntryOut)
def submit(
    entry_id: uuid.UUID, version_id: uuid.UUID, body: RevIn, request: Request, access: Writer
) -> EntryOut:
    _transition(
        request, access, entry_id, version_id, rev=body.rev, expect_submitted=False,
        expect_status="PENDIENTE", sql_set="submitted_at = now(), submitted_by = :u",
        params={}, audit_action="kb.submitted", check_complete=True,
    )  # fmt: skip
    return _full(request, access, entry_id)


@router.post("/entries/{entry_id}/versions/{version_id}/approve", response_model=EntryOut)
def approve(
    entry_id: uuid.UUID, version_id: uuid.UUID, body: RevIn, request: Request, access: Approver
) -> EntryOut:
    _transition(
        request, access, entry_id, version_id, rev=body.rev, expect_submitted=True,
        expect_status="PENDIENTE", sql_set="status = 'APROBADO', approved_by = :u, approved_at = now()",
        params={}, audit_action="kb.approved",
    )  # fmt: skip
    return _full(request, access, entry_id)


@router.post("/entries/{entry_id}/versions/{version_id}/reject", response_model=EntryOut)
def reject(
    entry_id: uuid.UUID, version_id: uuid.UUID, body: RejectIn, request: Request, access: Approver
) -> EntryOut:
    _transition(
        request, access, entry_id, version_id, rev=body.rev, expect_submitted=True,
        expect_status="PENDIENTE", sql_set="submitted_at = NULL, review_note = :note",
        params={"note": body.note}, audit_action="kb.rejected",
    )  # fmt: skip
    return _full(request, access, entry_id)


@router.post("/entries/{entry_id}/versions/{version_id}/revoke", response_model=EntryOut)
def revoke(
    entry_id: uuid.UUID, version_id: uuid.UUID, body: RevokeIn, request: Request, access: Approver
) -> EntryOut:
    _transition(
        request, access, entry_id, version_id, rev=None, expect_submitted=None,
        expect_status="APROBADO",
        sql_set="status = 'PENDIENTE', approved_by = NULL, approved_at = NULL, submitted_at = NULL, review_note = :note",
        params={"note": body.note}, audit_action="kb.revoked",
    )  # fmt: skip
    return _full(request, access, entry_id)


@router.get("/approvals", response_model=list[EntryOut])
def approvals(request: Request, access: Approver) -> list[EntryOut]:
    """Bandeja: versiones enviadas a revisión (con su evidencia) y que el usuario puede decidir."""
    with (
        _kb_errors(),
        tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn,
    ):
        entries = conn.execute(
            text(
                "SELECT DISTINCT e.id, e.kind, e.key, v.created_at AS at FROM kb_entries e "
                "JOIN kb_entry_versions v ON v.tenant_id = e.tenant_id AND v.entry_id = e.id "
                "WHERE v.status = 'PENDIENTE' AND v.submitted_at IS NOT NULL ORDER BY at, e.id"
            )
        ).all()
        outs = [_entry_out(conn, e, detail=True) for e in entries]
    return [o for o in outs if o is not None]


# ------------------------------------------------------------------ información vigente
@router.get("/authorized", response_model=list[AuthorizedOut])
def authorized(request: Request, access: Reader) -> list[AuthorizedOut]:
    """Solo APROBADO vigente (y DEMO en tenants demo), filtrado en SQL. Disponible para todos los roles."""
    with (
        _kb_errors(),
        tenant_transaction(engine_of(request), access.tenant_id, access.actor) as conn,
    ):
        rows = conn.execute(
            text(
                "SELECT version_id, entry_id, kind, key, version_no, status, title, description, content, "
                "price_amount, price_currency, key_dates, valid_from, valid_until, review_due_at, approved_at "
                "FROM kb_authorized ORDER BY kind, key"
            )
        ).all()
    return [
        AuthorizedOut(
            version_id=r.version_id,
            entry_id=r.entry_id,
            kind=r.kind,
            key=r.key,
            version_no=r.version_no,
            status=r.status,
            fields=_fields(r),
            approved_at=r.approved_at,
        )
        for r in rows
    ]
