"""Servicio de campañas: creación, brief, comandos tipados, orquestador simulado y reaper.

Las reglas viven en la base de datos (migración 0008); aquí se aplican primero para dar errores claros.
Ningún texto del usuario ni del LLM decide transiciones: solo `Command` tipados. Los eventos de sistema
(`*_READY`, `*_FAILED`, `VALIDATION_*`) solo los emite este módulo (orquestador), nunca la API pública.
"""

import json
import logging
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import MappingProxyType
from typing import Any, Protocol

from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError

from marketpilot.campaigns.machine import (
    GENERATIVE_STATES,
    MAX_RETRIES,
    Command,
    State,
    failure_resume_state,
    rules_for,
)
from marketpilot.db.tenancy import Actor, tenant_transaction
from marketpilot.llm.base import LlmError
from marketpilot.llm.service import LlmService

logger = logging.getLogger("marketpilot.campaigns")
SYSTEM_ACTOR = "system:orchestrator"
_FEEDBACK_COMMANDS = frozenset({Command.REQUEST_STRATEGY_CHANGES, Command.REQUEST_CONTENT_CHANGES})
_CAMP_COLS = (
    "id, name, objective, audience, channels, budget_amount, budget_currency, state, previous_state, "
    "retry_count, row_version, created_by, submitted_by, last_error_code, created_at, updated_at, state_changed_at"
)

_ERRORS: Mapping[str, tuple[int, str]] = MappingProxyType(
    {
        "stale_state": (409, "stale_version"),
        "author_cannot_approve": (403, "author_cannot_approve"),
        "revalidation_required": (409, "revalidation_required"),
        "kb_required": (409, "kb_required"),
        "retry_not_allowed": (409, "retry_not_allowed"),
        "transition_without_event": (409, "invalid_transition"),
        "brief_frozen": (409, "brief_frozen"),
        "not_found": (404, "campaign_not_found"),
    }
)


class CampaignError(Exception):
    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code


def translate_db_error(exc: DBAPIError) -> CampaignError:
    state = getattr(exc.orig, "sqlstate", None)
    match = re.search(r"camp_err:(\w+)", str(exc.orig))
    if match:
        status, code = _ERRORS.get(match.group(1), (409, match.group(1)))
        return CampaignError(status, code)
    constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", "") or ""
    if state == "23505":
        if constraint in ("campaign_events_version_key", "campaign_events_idempotency"):
            return CampaignError(409, "stale_version")
        return CampaignError(409, "conflict")
    if state == "23514":
        return CampaignError(422, "validation")
    if state == "42501":
        return CampaignError(403, "forbidden")
    logger.error("error de base de datos no esperado en campañas (SQLSTATE %s)", state)
    return CampaignError(500, "internal_error")


class ClaimValidator(Protocol):
    """Verificador de afirmaciones (E7). Devuelve True solo si el contenido PASA."""

    def validate(self, tenant_id: uuid.UUID, campaign_id: uuid.UUID) -> bool: ...


class FailClosedValidator:
    """Mientras no exista el verificador determinista (E7), TODO contenido se bloquea (falla cerrada)."""

    def validate(self, tenant_id: uuid.UUID, campaign_id: uuid.UUID) -> bool:
        return False


@dataclass(frozen=True)
class BriefFields:
    name: str
    objective: str
    audience: str
    channels: list[str]
    budget_amount: Decimal | None
    budget_currency: str | None


def _brief_params(fields: BriefFields) -> dict[str, Any]:
    return {
        "name": fields.name,
        "objective": fields.objective,
        "audience": fields.audience,
        "channels": fields.channels,
        "amount": fields.budget_amount,
        "currency": fields.budget_currency,
    }


class CampaignService:
    def __init__(
        self, engine: Engine, llm: LlmService, validator: ClaimValidator | None = None
    ) -> None:
        self._engine = engine
        self._llm = llm
        self._validator: ClaimValidator = validator or FailClosedValidator()

    # ------------------------------------------------------------------ alta y brief
    def create(
        self, tenant_id: uuid.UUID, actor: Actor, fields: BriefFields, creation_key: str | None
    ) -> tuple[uuid.UUID, bool]:
        """Crea la campaña en BORRADOR. Misma `creation_key` => la misma campaña (idempotente)."""
        try:
            with tenant_transaction(self._engine, tenant_id, actor) as conn:
                if creation_key:
                    existing = conn.execute(
                        text("SELECT id FROM campaigns WHERE creation_key = :k"),
                        {"k": creation_key},
                    ).scalar_one_or_none()
                    if existing is not None:
                        return uuid.UUID(str(existing)), True
                campaign_id = uuid.uuid4()
                conn.execute(
                    text(
                        "INSERT INTO campaigns (id, tenant_id, name, objective, audience, channels, budget_amount, "
                        "budget_currency, created_by, creation_key) VALUES (:id, :t, :name, :objective, :audience, "
                        ":channels, :amount, :currency, :u, :k)"
                    ),
                    {
                        **_brief_params(fields),
                        "id": campaign_id,
                        "t": tenant_id,
                        "u": actor.user_id,
                        "k": creation_key,
                    },
                )
                return campaign_id, False
        except DBAPIError as exc:
            if creation_key and getattr(exc.orig, "sqlstate", None) == "23505":
                with tenant_transaction(self._engine, tenant_id, actor) as conn:
                    again = conn.execute(
                        text("SELECT id FROM campaigns WHERE creation_key = :k"),
                        {"k": creation_key},
                    ).scalar_one_or_none()
                if again is not None:
                    return uuid.UUID(str(again)), True
            raise translate_db_error(exc) from exc

    def update_brief(
        self,
        tenant_id: uuid.UUID,
        actor: Actor,
        campaign_id: uuid.UUID,
        fields: BriefFields,
        expected_version: int,
    ) -> None:
        try:
            with tenant_transaction(self._engine, tenant_id, actor) as conn:
                current = self._lock(conn, campaign_id)
                if current.state != State.BORRADOR:
                    raise CampaignError(409, "brief_frozen")
                if current.row_version != expected_version:
                    raise CampaignError(409, "stale_version")
                updated = conn.execute(
                    text(
                        "UPDATE campaigns SET name = :name, objective = :objective, audience = :audience, "
                        "channels = :channels, budget_amount = :amount, budget_currency = :currency, "
                        "row_version = row_version + 1 WHERE id = :id AND row_version = :v"
                    ),
                    {**_brief_params(fields), "id": campaign_id, "v": expected_version},
                ).rowcount
                if updated != 1:
                    raise CampaignError(409, "stale_version")
        except DBAPIError as exc:
            raise translate_db_error(exc) from exc

    # ------------------------------------------------------------------ comandos de personas
    def apply_command(
        self,
        tenant_id: uuid.UUID,
        actor: Actor,
        campaign_id: uuid.UUID,
        command: Command,
        expected_version: int,
        idempotency_key: str | None,
        feedback: str | None,
    ) -> bool:
        """Aplica un comando de persona. Devuelve True si fue una repetición idempotente (sin efecto)."""
        try:
            replay = self._apply(
                tenant_id, actor, campaign_id, command, expected_version, idempotency_key, feedback
            )
        except DBAPIError as exc:
            if (
                idempotency_key
                and getattr(exc.orig, "sqlstate", None) == "23505"
                and self._key_matches(tenant_id, actor, campaign_id, command, idempotency_key)
            ):
                return True
            raise translate_db_error(exc) from exc
        if not replay:
            self.advance(tenant_id, campaign_id)
        return replay

    def _key_matches(
        self, tenant_id: uuid.UUID, actor: Actor, campaign_id: uuid.UUID, command: Command, key: str
    ) -> bool:
        with tenant_transaction(self._engine, tenant_id, actor) as conn:
            ev = conn.execute(
                text(
                    "SELECT command, actor FROM campaign_events WHERE campaign_id = :c AND idempotency_key = :k"
                ),
                {"c": campaign_id, "k": key},
            ).one_or_none()
        return ev is not None and ev.command == command and ev.actor == f"user:{actor.user_id}"

    def _apply(
        self, tenant_id: uuid.UUID, actor: Actor, campaign_id: uuid.UUID, command: Command,
        expected_version: int, key: str | None, feedback: str | None,
    ) -> bool:  # fmt: skip
        with tenant_transaction(self._engine, tenant_id, actor) as conn:
            if (
                actor.role == "viewer"
            ):  # el lector no tiene comandos: respuesta clara (sin bloqueo de fila)
                exists = conn.execute(
                    text("SELECT 1 FROM campaigns WHERE id = :i"), {"i": campaign_id}
                ).scalar_one_or_none()
                raise CampaignError(
                    403 if exists else 404, "insufficient_role" if exists else "campaign_not_found"
                )
            c = self._lock(conn, campaign_id)
            if key:
                ev = conn.execute(
                    text(
                        "SELECT command, actor FROM campaign_events WHERE campaign_id = :c AND idempotency_key = :k"
                    ),
                    {"c": campaign_id, "k": key},
                ).one_or_none()
                if ev is not None:
                    if ev.command == command and ev.actor == f"user:{actor.user_id}":
                        return True
                    raise CampaignError(409, "idempotency_conflict")
            state = State(c.state)
            candidates = rules_for(state, command)
            if not candidates:
                raise CampaignError(409, "invalid_transition")
            if command == Command.RETRY:
                candidates = tuple(r for r in candidates if r.to_state.value == c.previous_state)
                if not candidates or c.retry_count >= MAX_RETRIES:
                    raise CampaignError(409, "retry_not_allowed")
            rule = candidates[0]
            if actor.role not in rule.roles:
                raise CampaignError(403, "insufficient_role")
            if c.row_version != expected_version:
                raise CampaignError(409, "stale_version")
            payload: dict[str, Any] = {}
            if command in _FEEDBACK_COMMANDS:
                if not feedback or not feedback.strip():
                    raise CampaignError(422, "feedback_required")
                payload["feedback"] = feedback.strip()[:2000]  # DATO: nunca se interpreta
            if rule.to_state in GENERATIVE_STATES:
                self._snapshot_kb(conn, tenant_id, campaign_id)
            self._transition(
                conn, c, rule.to_state, command, f"user:{actor.user_id}", key, payload,
                submitted_by=actor.user_id if command == Command.SUBMIT_BRIEF else None,
                retry=command == Command.RETRY,
            )  # fmt: skip
            return False

    def _snapshot_kb(self, conn: Connection, tenant_id: uuid.UUID, campaign_id: uuid.UUID) -> None:
        rows = conn.execute(
            text("SELECT version_id, entry_id, kind, key, version_no FROM kb_authorized")
        ).all()
        if not rows:
            raise CampaignError(409, "kb_required")
        number = conn.execute(
            text(
                "SELECT COALESCE(max(snapshot_no), 0) + 1 FROM campaign_kb_refs WHERE campaign_id = :c"
            ),
            {"c": campaign_id},
        ).scalar_one()
        for r in rows:
            conn.execute(
                text(
                    "INSERT INTO campaign_kb_refs (tenant_id, campaign_id, snapshot_no, version_id, entry_id, kind, "
                    "key, version_no) VALUES (:t, :c, :n, :v, :e, :k, :key, :no)"
                ),
                {"t": tenant_id, "c": campaign_id, "n": number, "v": r.version_id, "e": r.entry_id, "k": r.kind, "key": r.key, "no": r.version_no},
            )  # fmt: skip

    def _transition(
        self, conn: Connection, c: Any, to_state: State, command: Command, actor: str, key: str | None,
        payload: dict[str, Any], *, submitted_by: uuid.UUID | None = None, retry: bool = False,
        error_code: str | None = None,
    ) -> None:  # fmt: skip
        new_version = c.row_version + 1
        conn.execute(
            text(
                "INSERT INTO campaign_events (tenant_id, campaign_id, command, from_state, to_state, actor, "
                "idempotency_key, row_version, payload) VALUES (:t, :c, :cmd, :f, :to, :a, :k, :v, CAST(:p AS jsonb))"
            ),
            {"t": c.tenant_id, "c": c.id, "cmd": command.value, "f": c.state, "to": to_state.value, "a": actor, "k": key, "v": new_version, "p": json.dumps(payload, ensure_ascii=False)},
        )  # fmt: skip
        previous = c.previous_state
        if to_state == State.FALLIDA:
            previous = failure_resume_state(State(c.state)).value
        elif c.state == State.FALLIDA:
            previous = None
        updated = conn.execute(
            text(
                "UPDATE campaigns SET state = :to, row_version = :nv, previous_state = :prev, "
                "retry_count = :rc, submitted_by = COALESCE(:sb, submitted_by), last_error_code = :err "
                "WHERE id = :id AND row_version = :v"
            ),
            {"to": to_state.value, "nv": new_version, "prev": previous, "rc": c.retry_count + (1 if retry else 0), "sb": submitted_by, "err": error_code, "id": c.id, "v": c.row_version},
        ).rowcount  # fmt: skip
        if updated != 1:
            raise CampaignError(409, "stale_version")

    def _lock(self, conn: Connection, campaign_id: uuid.UUID) -> Any:
        row = conn.execute(
            text(f"SELECT tenant_id, {_CAMP_COLS} FROM campaigns WHERE id = :i FOR UPDATE"),
            {"i": campaign_id},
        ).one_or_none()
        if row is None:
            raise CampaignError(404, "campaign_not_found")
        return row

    # ------------------------------------------------------------------ orquestador simulado
    def advance(self, tenant_id: uuid.UUID, campaign_id: uuid.UUID) -> None:
        """Avanza los estados generativos con el LLM SIMULADO y el validador (falla cerrada hasta E7)."""
        for _ in range(8):
            with tenant_transaction(self._engine, tenant_id, Actor.system()) as conn:
                row = conn.execute(
                    text(
                        "SELECT state, row_version, submitted_by, created_by FROM campaigns WHERE id = :i"
                    ),
                    {"i": campaign_id},
                ).one_or_none()
            if row is None or State(row.state) not in GENERATIVE_STATES:
                return
            state = State(row.state)
            try:
                if state == State.VALIDANDO_AFIRMACIONES:
                    passed = self._validator.validate(tenant_id, campaign_id)
                    self._emit(tenant_id, campaign_id, row.row_version,
                               Command.VALIDATION_PASSED if passed else Command.VALIDATION_BLOCKED,
                               {} if passed else {"reason": "VALIDATOR_NOT_AVAILABLE_OR_BLOCKED"})  # fmt: skip
                    continue
                agent = (
                    "strategy_simulated"
                    if state == State.GENERANDO_ESTRATEGIA
                    else "content_simulated"
                )
                try:
                    self._llm.run(
                        tenant_id, row.submitted_by or row.created_by, agent=agent, prompt_template=f"{agent}@1",
                        prompt=f"simulated:{agent}:{campaign_id}", idempotency_key=f"campaign:{campaign_id}:{row.row_version}:{agent}",
                        campaign_id=campaign_id,
                    )  # fmt: skip
                except LlmError as exc:
                    self._emit(
                        tenant_id,
                        campaign_id,
                        row.row_version,
                        Command.GENERATION_FAILED,
                        {"code": exc.code},
                        error_code=exc.code,
                    )
                    return
                ready = (
                    Command.STRATEGY_READY
                    if state == State.GENERANDO_ESTRATEGIA
                    else Command.CONTENT_READY
                )
                self._emit(tenant_id, campaign_id, row.row_version, ready, {"simulated": True})
            except CampaignError:
                return  # otra operación (p. ej. CANCEL) ganó la carrera

    def _emit(
        self, tenant_id: uuid.UUID, campaign_id: uuid.UUID, expected_version: int, command: Command,
        payload: dict[str, Any], *, error_code: str | None = None,
    ) -> None:  # fmt: skip
        try:
            with tenant_transaction(self._engine, tenant_id, Actor.system()) as conn:
                c = self._lock(conn, campaign_id)
                if c.row_version != expected_version:
                    raise CampaignError(409, "stale_version")
                rules = rules_for(State(c.state), command)
                if not rules:
                    raise CampaignError(409, "invalid_transition")
                self._transition(
                    conn,
                    c,
                    rules[0].to_state,
                    command,
                    SYSTEM_ACTOR,
                    None,
                    payload,
                    error_code=error_code,
                )
        except DBAPIError as exc:
            raise translate_db_error(exc) from exc

    def reap_stuck(
        self, tenant_id: uuid.UUID, max_age_seconds: float, now: datetime | None = None
    ) -> int:
        """Reaper: lo generativo que supera el tiempo máximo pasa a FALLIDA (código STUCK)."""
        cutoff = (now or datetime.now(UTC)) - timedelta(seconds=max_age_seconds)
        with tenant_transaction(self._engine, tenant_id, Actor.system()) as conn:
            stuck = conn.execute(
                text(
                    "SELECT id, row_version FROM campaigns WHERE state = ANY(:s) AND state_changed_at < :c "
                    "ORDER BY id"
                ),
                {"s": [s.value for s in GENERATIVE_STATES], "c": cutoff},
            ).all()
        reaped = 0
        for row in stuck:
            try:
                self._emit(
                    tenant_id,
                    row.id,
                    row.row_version,
                    Command.GENERATION_FAILED,
                    {"code": "STUCK"},
                    error_code="STUCK",
                )
                reaped += 1
            except CampaignError:
                continue
        return reaped
