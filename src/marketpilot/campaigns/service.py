"""Servicio de campañas: creación, brief, comandos tipados, orquestador de agentes, verificación y reaper.

Las reglas viven en la base de datos (migración 0008); aquí se aplican primero para dar errores claros.
Ningún texto del usuario ni del LLM decide transiciones: solo `Command` tipados. Los eventos de sistema
(`*_READY`, `*_FAILED`, `VALIDATION_*`) solo los emite este módulo (orquestador), nunca la API pública.
"""

import json
import logging
import re
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import MappingProxyType
from typing import Any

from pydantic import BaseModel, ValidationError
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError

from marketpilot.agentic.trace import Trace, llm_mode
from marketpilot.agents import content as content_agent
from marketpilot.agents import strategy as strategy_agent
from marketpilot.agents.context import AgentContext, CampaignBrief, load_facts
from marketpilot.agents.schemas import ContentBundle, StrategyPlan
from marketpilot.campaigns.machine import (
    GENERATIVE_STATES,
    MAX_RETRIES,
    Command,
    State,
    failure_resume_state,
    rules_for,
)
from marketpilot.claims.verifier import VERIFIER_VERSION, Finding, VerificationResult, verify
from marketpilot.db.tenancy import Actor, tenant_transaction
from marketpilot.llm.base import InvalidOutputError, LlmError
from marketpilot.llm.service import LlmService
from marketpilot.trends import context as trend_context

logger = logging.getLogger("marketpilot.campaigns")
SYSTEM_ACTOR = "system:orchestrator"
_FEEDBACK_COMMANDS = frozenset({Command.REQUEST_STRATEGY_CHANGES, Command.REQUEST_CONTENT_CHANGES})
_CAMP_COLS = (
    "id, name, objective, audience, channels, budget_amount, budget_currency, state, previous_state, "
    "retry_count, row_version, created_by, submitted_by, last_error_code, created_at, updated_at, state_changed_at, "
    "autopilot, event_date"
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
        "no_strategy_artifact": (409, "no_strategy_artifact"),
        "claims_not_verified": (409, "claims_not_verified"),
        "artifact_is_immutable": (409, "artifact_is_immutable"),
        "artifact_invalid_transition": (409, "artifact_invalid_transition"),
        "approver_mismatch": (403, "approver_mismatch"),
        "append_only": (409, "append_only"),
    }
)


# Provider limits that reopen by themselves: the generation is resumed automatically, not failed for good.
TEMPORARY_LIMITS = frozenset(
    {"PROVIDER_RATE_LIMITED", "RATE_LIMITED", "PROVIDER_QUOTA", "CIRCUIT_OPEN"}
)
MAX_AUTO_RESUMES = 3
MIN_RESUME_WAIT = 30.0
RESUME_MARGIN = 5.0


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


_AGENTS: Mapping[State, tuple[str, Command]] = MappingProxyType(
    {
        State.GENERANDO_ESTRATEGIA: ("strategy", Command.STRATEGY_READY),
        State.GENERANDO_CONTENIDO: ("content", Command.CONTENT_READY),
    }
)
_FEEDBACK_FOR = MappingProxyType(
    {
        "strategy": Command.REQUEST_STRATEGY_CHANGES.value,
        "content": Command.REQUEST_CONTENT_CHANGES.value,
    }
)


class StrategyBlocked(Exception):
    """A human strategy edit that does not pass the commercial verifier. Nothing is stored."""

    def __init__(self, problems: list[str], findings: list[dict[str, str]]) -> None:
        super().__init__("strategy_blocked")
        self.problems = problems
        self.findings = findings


class _ClaimsBlocked(Exception):
    def __init__(self, artifact: Any, result: VerificationResult) -> None:
        super().__init__("claims_blocked")
        self.artifact = artifact
        self.result = result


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


_REJECTION_KEYS = ("reasons", "schema_errors", "figure_findings", "claim_findings")


def _rejection(payload: dict[str, Any]) -> dict[str, Any]:
    """Por qué se rechazó una salida (solo rutas, cifras, términos y códigos; nunca el texto)."""
    kept = payload.get("rejected") or payload
    return {k: kept[k] for k in _REJECTION_KEYS if kept.get(k)}


def _with_correction(prompt: str, rejected: dict[str, Any]) -> str:
    """El reintento le dice al modelo qué debe corregir: repetir la misma petición repite el error."""
    if not rejected:
        return prompt
    lines = [
        f'- {f.get("ruta")}: quita la cifra "{f.get("cifra")}" (no está en DATOS_KB ni en el BRIEF con esa unidad).'
        for f in rejected.get("figure_findings", [])
    ] + [
        f'- {f.get("ruta")}: quita "{f.get("termino")}" ({f.get("categoria")}): DATOS_KB no lo respalda.'
        for f in rejected.get("claim_findings", [])
    ]
    lines += [
        f"- esquema: {json.dumps(e, ensure_ascii=False)}" for e in rejected.get("schema_errors", [])
    ]
    lines = lines or [f"- {r}" for r in rejected.get("reasons", [])]
    return (
        f"{prompt}\n\nCORRECCION_OBLIGATORIA: tu respuesta anterior fue rechazada por estos motivos. Genera otra "
        "completa que no los repita en NINGÚN campo:\n" + "\n".join(lines)
    )


def _provider_rejected_schema(exc: LlmError) -> bool:
    """HTTP 400 `json_validate_failed`: el PROVEEDOR rechazó su propia salida por no cumplir el esquema."""
    return isinstance(exc, InvalidOutputError) and exc.provider_code == "json_validate_failed"


def _ms_since(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


def _seconds_to_next_minute() -> float:
    """La cuota por minuto del proveedor se reserva por minuto de calendario (E3): el reintento espera
    al minuto siguiente para reservar su propia cuota sin superar el TPM."""
    now = datetime.now(UTC)
    return 61.0 - now.second - now.microsecond / 1_000_000


class CampaignService:
    def __init__(
        self,
        engine: Engine,
        llm: LlmService,
        *,
        sleep: Callable[[float], None] = time.sleep,
        retry_wait: Callable[[], float] = _seconds_to_next_minute,
    ) -> None:
        # El verificador de afirmaciones es determinista y obligatorio: no se puede sustituir ni omitir.
        self._engine = engine
        self._llm = llm
        self._sleep = sleep
        self._retry_wait = retry_wait

    # ------------------------------------------------------------------ alta y brief
    def create(
        self, tenant_id: uuid.UUID, actor: Actor, fields: BriefFields, creation_key: str | None,
        *, autopilot: bool = False, event_date: date | None = None,
    ) -> tuple[uuid.UUID, bool]:  # fmt: skip
        """Crea la campaña en BORRADOR. Misma `creation_key` => la misma campaña (idempotente).
        Con `autopilot` la estrategia y el contenido se encadenan y se aprueban juntos al final."""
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
                        "budget_currency, created_by, creation_key, autopilot, event_date) VALUES (:id, :t, :name, "
                        ":objective, :audience, :channels, :amount, :currency, :u, :k, :auto, :event)"
                    ),
                    {
                        **_brief_params(fields),
                        "id": campaign_id,
                        "t": tenant_id,
                        "u": actor.user_id,
                        "k": creation_key,
                        "auto": autopilot,
                        "event": event_date,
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
        advance: bool = True,
    ) -> bool:
        """Aplica un comando de persona. Devuelve True si fue una repetición idempotente (sin efecto).
        Con `advance=False` quien llama ejecuta después `advance()` (generación en segundo plano)."""
        try:
            replay = self._apply(
                tenant_id, actor, campaign_id, command, expected_version, idempotency_key, feedback
            )
        except _ClaimsBlocked as blocked:
            # La transacción de aprobación se revirtió; el bloqueo queda registrado aparte (auditable).
            self._record_check(tenant_id, actor, blocked.artifact, blocked.result, "approval")
            raise CampaignError(409, "claims_blocked") from None
        except DBAPIError as exc:
            if (
                idempotency_key
                and getattr(exc.orig, "sqlstate", None) == "23505"
                and self._key_matches(tenant_id, actor, campaign_id, command, idempotency_key)
            ):
                return True
            raise translate_db_error(exc) from exc
        if not replay:
            if command == Command.REOPEN_STRATEGY:
                self._reopen_strategy_draft(tenant_id, campaign_id)
            if advance:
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
            approving: Any = None
            if command == Command.APPROVE_CONTENT:
                approving = self._latest_artifact(conn, campaign_id, "content", "borrador")
                if approving is None:
                    raise CampaignError(409, "claims_not_verified")
                if approving.created_by is not None and approving.created_by == actor.user_id:
                    raise CampaignError(403, "author_cannot_approve")
                result = self._verify_artifact(
                    conn, approving
                )  # re-verificación obligatoria al aprobar
                if not result.passed:
                    raise _ClaimsBlocked(approving, result)
                self._insert_check(conn, approving, result, "approval")
            elif command == Command.APPROVE_STRATEGY:
                approving = self._latest_artifact(conn, campaign_id, "strategy", "borrador")
                if approving is not None:
                    chosen = StrategyPlan.model_validate(approving.body)
                    if chosen.angles and chosen.chosen_angle is None:
                        raise CampaignError(
                            409, "angle_required"
                        )  # la persona elige antes de aprobar
                if approving is not None and approving.source == "human_edit":
                    # Verificado de nuevo al aprobar: la base de conocimiento pudo cambiar.
                    try:
                        self._strategy_problems(
                            conn,
                            c,
                            StrategyPlan.model_validate(approving.body),
                            approving.kb_snapshot_no,
                        )
                    except StrategyBlocked:
                        raise CampaignError(409, "claims_blocked") from None
            self._transition(
                conn, c, rule.to_state, command, f"user:{actor.user_id}", key, payload,
                submitted_by=actor.user_id if command == Command.SUBMIT_BRIEF else None,
                retry=command == Command.RETRY,
            )  # fmt: skip
            if approving is not None:
                conn.execute(
                    text(
                        "UPDATE campaign_artifacts SET status = 'aprobado', approved_by = :u WHERE id = :i"
                    ),
                    {"u": actor.user_id, "i": approving.id},
                )
            if command == Command.APPROVE_CONTENT and c.autopilot:
                # Paquete completo: la misma persona aprueba la estrategia que vio junto al contenido.
                conn.execute(
                    text(
                        "UPDATE campaign_artifacts SET status = 'aprobado', approved_by = :u "
                        "WHERE campaign_id = :c AND kind = 'strategy' AND status = 'borrador'"
                    ),
                    {"u": actor.user_id, "c": campaign_id},
                )
            if command == Command.REOPEN_STRATEGY:
                conn.execute(
                    text(
                        "UPDATE campaign_artifacts SET status = 'reemplazado' "
                        "WHERE campaign_id = :c AND status <> 'reemplazado'"
                    ),
                    {"c": campaign_id},
                )
            return False

    # ------------------------------------------------------------------ artefactos y verificación
    @staticmethod
    def _latest_artifact(
        conn: Connection, campaign_id: uuid.UUID, kind: str, status: str | None = None
    ) -> Any:
        return conn.execute(
            text(
                "SELECT id, tenant_id, campaign_id, kind, version_no, status, source, body, llm_run_id, "
                "kb_snapshot_no, created_by FROM campaign_artifacts WHERE campaign_id = :c AND kind = :k "
                "AND (CAST(:s AS text) IS NULL OR status = :s) ORDER BY version_no DESC LIMIT 1"
            ),
            {"c": campaign_id, "k": kind, "s": status},
        ).one_or_none()

    @staticmethod
    def _verify_artifact(conn: Connection, artifact: Any) -> VerificationResult:
        """Verificación determinista contra las versiones de KB que SIGUEN autorizadas ahora."""
        try:
            bundle = ContentBundle.model_validate(artifact.body)
        except ValidationError:
            return VerificationResult(
                False, [Finding("*", "*", "*", "estructura", "", "contenido con formato inválido")]
            )
        facts = load_facts(conn, artifact.campaign_id, artifact.kb_snapshot_no)
        stale = conn.execute(
            text(
                "SELECT version_id FROM artifact_stale_refs WHERE artifact_id = :a AND reason IS NOT NULL"
            ),
            {"a": artifact.id},
        ).scalars()
        return verify(bundle, facts, [str(v) for v in stale])

    @staticmethod
    def _insert_check(
        conn: Connection, artifact: Any, result: VerificationResult, reason: str
    ) -> None:
        conn.execute(
            text(
                "INSERT INTO claim_checks (tenant_id, campaign_id, artifact_id, result, reason, findings, verifier_version) "
                "VALUES (:t, :c, :a, :r, :reason, CAST(:f AS jsonb), :v)"
            ),
            {"t": artifact.tenant_id, "c": artifact.campaign_id, "a": artifact.id, "r": "PASA" if result.passed else "BLOQUEA",
             "reason": reason, "f": json.dumps(result.findings_json(), ensure_ascii=False), "v": VERIFIER_VERSION},
        )  # fmt: skip

    def _record_check(
        self,
        tenant_id: uuid.UUID,
        actor: Actor,
        artifact: Any,
        result: VerificationResult,
        reason: str,
    ) -> None:
        with tenant_transaction(self._engine, tenant_id, actor) as conn:
            self._insert_check(conn, artifact, result, reason)

    def _reopen_strategy_draft(self, tenant_id: uuid.UUID, campaign_id: uuid.UUID) -> None:
        """Tras REOPEN_STRATEGY, la última estrategia vuelve a revisión como un borrador NUEVO (mismo cuerpo)."""
        with tenant_transaction(self._engine, tenant_id, Actor.system()) as conn:
            last = self._latest_artifact(conn, campaign_id, "strategy")
            if last is None or last.source != "agent" or last.status != "reemplazado":
                return
            conn.execute(
                text(
                    "INSERT INTO campaign_artifacts (tenant_id, campaign_id, kind, version_no, source, schema_version, body, "
                    "llm_run_id, provider, model, kb_snapshot_no) SELECT tenant_id, campaign_id, kind, version_no + 1, source, "
                    "schema_version, body, llm_run_id, provider, model, kb_snapshot_no FROM campaign_artifacts WHERE id = :i"
                ),
                {"i": last.id},
            )

    def edit_content(
        self,
        tenant_id: uuid.UUID,
        actor: Actor,
        campaign_id: uuid.UUID,
        body: dict[str, Any],
        expected_version: int,
    ) -> uuid.UUID:
        """Corrección humana del contenido BLOQUEADO: nueva versión `human_edit` que debe volver a verificarse."""
        try:
            with tenant_transaction(self._engine, tenant_id, actor) as conn:
                if actor.role == "viewer":
                    raise CampaignError(403, "insufficient_role")
                c = self._lock(conn, campaign_id)
                if c.state != State.CONTENIDO_BLOQUEADO:
                    raise CampaignError(409, "content_not_editable")
                if c.row_version != expected_version:
                    raise CampaignError(409, "stale_version")
                try:
                    bundle = ContentBundle.model_validate(body)
                except ValidationError:
                    raise CampaignError(422, "invalid_content") from None
                snapshot = self._current_snapshot(conn, campaign_id)
                ctx = self._context(conn, c, snapshot, "content")
                if content_agent.check(bundle, ctx):
                    raise CampaignError(422, "invalid_content")
                return self._store_artifact(
                    conn, c, "content", bundle, None, snapshot, created_by=actor.user_id
                )
        except DBAPIError as exc:
            raise translate_db_error(exc) from exc

    def select_content_pieces(
        self,
        tenant_id: uuid.UUID,
        actor: Actor,
        campaign_id: uuid.UUID,
        piece_ids: list[str],
        expected_version: int,
    ) -> uuid.UUID:
        """Aprobación pieza por pieza (Fase 15f): se deja en el borrador SOLO las piezas elegidas.

        La versión nueva no añade ni cambia texto (solo quita piezas), pero queda a nombre de quien la
        crea (la base de datos no permite poner autoría ajena): esa persona no puede aprobarla (cuatro
        ojos) y la aprueba otra con rol aprobador en un paso aparte (APPROVE_CONTENT), que vuelve a
        verificar las afirmaciones. Lo no elegido queda en la versión sustituida.
        """
        try:
            with tenant_transaction(self._engine, tenant_id, actor) as conn:
                if actor.role not in ("editor", "approver", "admin", "owner"):
                    raise CampaignError(403, "insufficient_role")
                c = self._lock(conn, campaign_id)
                if c.state != State.CONTENIDO_EN_REVISION:
                    raise CampaignError(409, "content_not_selectable")
                if c.row_version != expected_version:
                    raise CampaignError(409, "stale_version")
                draft = self._latest_artifact(conn, campaign_id, "content", "borrador")
                if draft is None:
                    raise CampaignError(409, "claims_not_verified")
                bundle = ContentBundle.model_validate(draft.body)
                wanted = list(dict.fromkeys(piece_ids))
                known = {p.id for p in bundle.pieces}
                if not wanted or any(i not in known for i in wanted):
                    raise CampaignError(422, "invalid_selection")
                if len(wanted) == len(known):
                    return uuid.UUID(str(draft.id))  # todo el paquete: no hay nada que quitar
                chosen = ContentBundle(
                    schema_version=bundle.schema_version,
                    pieces=[p for p in bundle.pieces if p.id in wanted],
                )
                snapshot = self._current_snapshot(conn, campaign_id)
                ctx = self._context(conn, c, snapshot, "content")
                # Aprobar solo algunas piezas deja canales sin contenido a propósito.
                if [p for p in content_agent.check(chosen, ctx) if p != "canal_sin_contenido"]:
                    raise CampaignError(422, "invalid_content")
                new_id = self._store_artifact(
                    conn, c, "content", chosen, None, snapshot, created_by=actor.user_id
                )  # fmt: skip
                artifact = self._latest_artifact(conn, campaign_id, "content", "borrador")
                self._insert_check(
                    conn, artifact, self._verify_artifact(conn, artifact), "validation"
                )
                return new_id
        except DBAPIError as exc:
            raise translate_db_error(exc) from exc

    def _strategy_problems(
        self, conn: Connection, c: Any, plan: StrategyPlan, snapshot: int
    ) -> None:
        """Same rules as for the agent's output, against the campaign's authorised knowledge."""
        ctx = self._context(conn, c, snapshot, "strategy")
        problems = strategy_agent.check(plan, ctx)
        if problems:
            raise StrategyBlocked(
                problems,
                strategy_agent.claim_findings(plan, ctx)
                + strategy_agent.figure_findings(plan, ctx),
            )

    def edit_strategy(
        self,
        tenant_id: uuid.UUID,
        actor: Actor,
        campaign_id: uuid.UUID,
        body: dict[str, Any],
        expected_version: int,
        base_version_no: int,
        record: Callable[[Connection, uuid.UUID], None],
    ) -> uuid.UUID:
        """Human edit of the strategy under review: a new verified `human_edit` version that stays
        pending. No language model is called and the campaign state does not change."""
        try:
            with tenant_transaction(self._engine, tenant_id, actor) as conn:
                if actor.role == "viewer":
                    raise CampaignError(403, "insufficient_role")
                c = self._lock(conn, campaign_id)
                if c.state != State.ESTRATEGIA_EN_REVISION:
                    raise CampaignError(409, "strategy_not_editable")
                if c.row_version != expected_version:
                    raise CampaignError(409, "stale_version")
                latest = self._latest_artifact(conn, campaign_id, "strategy")
                if latest is None or latest.version_no != base_version_no:
                    raise CampaignError(409, "stale_version")
                try:
                    plan = StrategyPlan.model_validate(body)
                except ValidationError:
                    raise CampaignError(422, "invalid_strategy") from None
                # El texto de un «hecho verificado» no lo cubre el verificador: no se reescribe ni se añade.
                known = {
                    (f.get("statement"), f.get("kb_version_id"))
                    for f in latest.body.get("verified_facts", [])
                }
                if any((f.statement, f.kb_version_id) not in known for f in plan.verified_facts):
                    raise StrategyBlocked(["hecho_verificado_modificado"], [])
                snapshot = self._current_snapshot(conn, campaign_id)
                self._strategy_problems(conn, c, plan, snapshot)
                artifact_id = self._store_artifact(
                    conn, c, "strategy", plan, None, snapshot, created_by=actor.user_id
                )
                conn.execute(
                    text(
                        "INSERT INTO claim_checks (tenant_id, campaign_id, artifact_id, result, reason, findings, "
                        "verifier_version) VALUES (:t, :c, :a, 'PASA', 'manual', '[]'::jsonb, :v)"
                    ),
                    {"t": tenant_id, "c": campaign_id, "a": artifact_id, "v": VERIFIER_VERSION},
                )
                record(conn, artifact_id)
                return artifact_id
        except DBAPIError as exc:
            raise translate_db_error(exc) from exc

    @staticmethod
    def _current_snapshot(conn: Connection, campaign_id: uuid.UUID) -> int:
        number: int = conn.execute(
            text(
                "SELECT COALESCE(max(snapshot_no), 0) FROM campaign_kb_refs WHERE campaign_id = :c"
            ),
            {"c": campaign_id},
        ).scalar_one()
        return number

    @staticmethod
    def _context(conn: Connection, c: Any, snapshot: int, agent: str) -> AgentContext:
        feedback = conn.execute(
            text(
                "SELECT payload->>'feedback' FROM campaign_events WHERE campaign_id = :c AND command = :cmd "
                "AND payload ? 'feedback' ORDER BY row_version DESC LIMIT 3"
            ),
            {"c": c.id, "cmd": _FEEDBACK_FOR[agent]},
        ).scalars()
        brief = CampaignBrief(
            campaign_id=str(c.id), name=c.name, objective=c.objective, audience=c.audience,
            channels=tuple(c.channels), budget_amount=c.budget_amount, budget_currency=c.budget_currency,
            feedback=tuple(f for f in feedback if f),
        )  # fmt: skip
        strategy = None
        extra: dict[str, Any] = {}
        facts = load_facts(conn, c.id, snapshot)
        if agent == "strategy":
            # Las 3 mejores oportunidades de tendencia, como DATOS (sin titulares ni cifras).
            extra["trend_opportunities"] = trend_context.strategy_data(
                conn, facts, datetime.now(UTC)
            )
        if agent == "content":
            approved = conn.execute(
                text(
                    "SELECT body FROM campaign_artifacts WHERE campaign_id = :c AND kind = 'strategy' "
                    "AND (status = 'aprobado' OR (:auto AND status = 'borrador')) "
                    "ORDER BY version_no DESC LIMIT 1"
                ),
                {"c": c.id, "auto": c.autopilot},
            ).scalar_one_or_none()
            strategy = approved
            done = conn.execute(
                text(
                    "SELECT count(*) FROM campaign_artifacts WHERE campaign_id = :c AND kind = 'content' AND source = 'agent'"
                ),
                {"c": c.id},
            ).scalar_one()
            extra["content_attempt"] = int(done) + 1
        return AgentContext(brief, facts, snapshot, strategy, extra)

    @staticmethod
    def _store_artifact(
        conn: Connection, c: Any, kind: str, output: BaseModel, run_id: uuid.UUID | None, snapshot: int,
        *, created_by: uuid.UUID | None = None,
    ) -> uuid.UUID:  # fmt: skip
        conn.execute(
            text(
                "UPDATE campaign_artifacts SET status = 'reemplazado' WHERE campaign_id = :c AND kind = :k AND status = 'borrador'"
            ),
            {"c": c.id, "k": kind},
        )
        artifact_id = uuid.uuid4()
        body = output.model_dump(mode="json")
        conn.execute(
            text(
                "INSERT INTO campaign_artifacts (id, tenant_id, campaign_id, kind, version_no, source, schema_version, body, "
                "llm_run_id, provider, model, kb_snapshot_no, created_by) "
                "SELECT :id, :t, :c, :k, COALESCE((SELECT max(version_no) FROM campaign_artifacts WHERE campaign_id = :c "
                "AND kind = :k), 0) + 1, :src, :sv, CAST(:b AS jsonb), :run, "
                "(SELECT provider FROM llm_runs WHERE id = :run), (SELECT model FROM llm_runs WHERE id = :run), :n, :u"
            ),
            {"id": artifact_id, "t": c.tenant_id, "c": c.id, "k": kind, "src": "agent" if run_id else "human_edit",
             "sv": body["schema_version"], "b": json.dumps(body, ensure_ascii=False), "run": run_id, "n": snapshot,
             "u": created_by},
        )  # fmt: skip
        return artifact_id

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

    # ------------------------------------------------------------------ orquestador
    def advance(
        self, tenant_id: uuid.UUID, campaign_id: uuid.UUID, max_calls: int | None = None
    ) -> None:
        """Avanza los estados generativos: agentes (E6/E7) y verificador determinista de afirmaciones.
        Con `max_calls=1` se ejecuta como mucho UNA generación (una sola solicitud al proveedor)."""
        generated = False
        for _ in range(8):
            with tenant_transaction(self._engine, tenant_id, Actor.system()) as conn:
                row = conn.execute(
                    text(
                        "SELECT state, row_version, submitted_by, created_by, autopilot FROM campaigns "
                        "WHERE id = :i"
                    ),
                    {"i": campaign_id},
                ).one_or_none()
            if row is None or State(row.state) not in GENERATIVE_STATES:
                return
            state = State(row.state)
            try:
                if state == State.VALIDANDO_AFIRMACIONES:
                    self._validate(tenant_id, campaign_id, row.row_version)
                    if row.autopilot and max_calls != 1:
                        self._rewrite_blocked(tenant_id, campaign_id, row.row_version + 1)
                    continue
                if generated and max_calls == 1:
                    return  # el tope de una sola generación ya se usó
                generated = True
                if not self._generate(tenant_id, campaign_id, state, row, max_calls):
                    return
                if state == State.GENERANDO_ESTRATEGIA and row.autopilot and max_calls != 1:
                    # Solo justo después de generar: una estrategia reabierta espera a una persona.
                    self._emit(
                        tenant_id, campaign_id, row.row_version + 1, Command.AUTO_CONTINUE, {}
                    )
            except CampaignError:
                return  # otra operación (p. ej. CANCEL) ganó la carrera

    def _rewrite_blocked(self, tenant_id: uuid.UUID, campaign_id: uuid.UUID, version: int) -> None:
        """Campaña en un paso: UN solo reintento automático si el verificador bloqueó el contenido.
        Si vuelve a bloquearse, decide una persona (la base de datos también impone el tope)."""
        with tenant_transaction(self._engine, tenant_id, Actor.system()) as conn:
            pending = conn.execute(
                text(
                    "SELECT 1 FROM campaigns c WHERE c.id = :i AND c.state = 'CONTENIDO_BLOQUEADO' "
                    "AND NOT EXISTS (SELECT 1 FROM campaign_events e WHERE e.campaign_id = c.id "
                    "AND e.command = 'AUTO_CONTINUE' AND e.from_state = 'CONTENIDO_BLOQUEADO')"
                ),
                {"i": campaign_id},
            ).scalar_one_or_none()
        if pending is not None:
            self._emit(tenant_id, campaign_id, version, Command.AUTO_CONTINUE, {})

    def _unchanged(
        self, tenant_id: uuid.UUID, campaign_id: uuid.UUID, state: State, version: int
    ) -> bool:
        with tenant_transaction(self._engine, tenant_id, Actor.system()) as conn:
            now = conn.execute(
                text("SELECT state, row_version FROM campaigns WHERE id = :i"), {"i": campaign_id}
            ).one_or_none()
        return now is not None and (State(now.state), now.row_version) == (state, version)

    def _generate(
        self, tenant_id: uuid.UUID, campaign_id: uuid.UUID, state: State, row: Any,
        max_calls: int | None = None,
    ) -> bool:  # fmt: skip
        agent, ready = _AGENTS[state]
        with tenant_transaction(self._engine, tenant_id, Actor.system()) as conn:
            c = self._lock(conn, campaign_id)
            snapshot = self._current_snapshot(conn, campaign_id)
            ctx = self._context(conn, c, snapshot, agent)
            rejected = self._last_rejection(conn, campaign_id)
        module = strategy_agent if agent == "strategy" else content_agent
        system, prompt = module.build_prompt(ctx)
        output: BaseModel | None = None
        run_id: uuid.UUID | None = None
        failure: dict[str, Any] = {}
        mode, provider, model = llm_mode(self._engine, tenant_id)
        trace = Trace.start(
            self._engine, tenant_id, Actor.system(), agent=agent, mode=mode, provider=provider,
            model=model, subject_type="campaign", subject_id=campaign_id,
            started_by=row.submitted_by or row.created_by,
        )  # fmt: skip
        # Como máximo DOS solicitudes por generación: el segundo intento solo ocurre si la salida no cumple
        # el esquema o las reglas, o si el proveedor la rechazó con `json_validate_failed`. Cada intento es
        # una ejecución E3 distinta (clave de idempotencia propia, cuota reservada por separado).
        for attempt in (1,) if max_calls == 1 else (1, 2):
            if attempt == 2:
                trace.step(
                    "retry", f"{agent}-2", "reintento", detail={"motivo": failure.get("code")}
                )
            started = time.monotonic()
            try:
                result = self._llm.run(
                    tenant_id, row.submitted_by or row.created_by, agent=agent, prompt_template=module.PROMPT_VERSION,
                    prompt=_with_correction(prompt, rejected), system=system, json_schema=module.SCHEMA, schema_name=agent,
                    idempotency_key=f"campaign:{campaign_id}:{row.row_version}:{agent}:{attempt}",
                    campaign_id=campaign_id, context={"agent": agent, "agent_context": ctx},
                    max_calls=max_calls,
                )  # fmt: skip
            except LlmError as exc:
                trace.step("llm", f"{agent}-{attempt}", exc.code, latency_ms=_ms_since(started),
                           detail={"provider_code": exc.provider_code})  # fmt: skip
                failure = {"code": exc.code}
                if rejected:  # la reanudación debe saber qué corregir
                    failure["rejected"] = rejected
                if getattr(exc, "retry_after", None) is not None:
                    failure["retry_after"] = round(float(exc.retry_after), 1)  # type: ignore[attr-defined]
                if exc.provider_code:
                    failure["provider_code"] = (
                        exc.provider_code
                    )  # de una lista permitida (llm.http)
                if attempt == 1 and _provider_rejected_schema(exc):
                    self._sleep(max(0.0, min(self._retry_wait(), 61.0)))
                    if not self._unchanged(tenant_id, campaign_id, state, row.row_version):
                        trace.finish("error", "CHANGED_DURING_RETRY_WAIT")
                        return False  # cancelada o modificada durante la espera: sin otra solicitud
                    continue
                break  # 401, 403, 429, 5xx, red, cuota, presupuesto...: sin reintento
            if result.replay:
                trace.finish("error", "REPLAY")
                return False  # otra ejecución del orquestador atiende esta versión
            trace.step("llm", f"{agent}-{attempt}", "ok", latency_ms=_ms_since(started),
                       tokens_in=result.tokens_in, tokens_out=result.tokens_out,
                       llm_run_id=result.run_id)  # fmt: skip
            try:
                output = module.parse(result.text or "", ctx)
                pick = mode == "DEMO" or c.autopilot
                if pick and isinstance(output, StrategyPlan) and output.angles:
                    # Solo con el proveedor simulado: la demostración deja elegido el primer ángulo para
                    # que el flujo siga. Con un proveedor real elige una persona, salvo en la campaña en un paso,
                    # donde se propone el primero y la persona lo aprueba o pide cambios al final.
                    output = output.model_copy(update={"chosen_angle": 0})
                run_id = result.run_id
                trace.step("validation", "esquema_y_reglas", "ok")
                break
            except InvalidOutputError as exc:
                failure = {"code": exc.code, "reasons": list(getattr(exc, "reasons", []))[:10]}
                # Diagnóstico seguro: solo rutas, tipos, cifras y códigos; nunca el texto generado.
                for key in ("schema_errors", "figure_findings", "claim_findings"):
                    if getattr(exc, key, None):
                        failure[key] = list(getattr(exc, key))[:10]
                rejected = _rejection(failure)
                trace.step("validation", "esquema_y_reglas", "rechazado",
                           detail={"motivos": failure.get("reasons", []),
                                   "errores_esquema": len(failure.get("schema_errors", []))})  # fmt: skip
        if output is None or run_id is None:
            trace.finish("error" if "reasons" not in failure else "bloqueado",
                         str(failure.get("code", "INVALID_OUTPUT")))  # fmt: skip
            code = str(failure.get("code", "INVALID_OUTPUT"))
            self._emit(  # una CampaignError aquí la atiende advance(); la traza ya está cerrada
                tenant_id,
                campaign_id,
                row.row_version,
                Command.GENERATION_FAILED,
                failure,
                error_code=code,
            )
            if code in TEMPORARY_LIMITS and max_calls != 1:  # a single-call run never reschedules
                self._schedule_resume(tenant_id, campaign_id, row.row_version + 1, code,
                                      failure.get("retry_after"))  # fmt: skip
            return False
        produced, produced_run = output, run_id

        def store(conn: Connection, c: Any) -> dict[str, Any]:
            artifact = self._store_artifact(conn, c, agent, produced, produced_run, snapshot)
            return {"artifact_id": str(artifact)}

        try:
            self._emit(
                tenant_id,
                campaign_id,
                row.row_version,
                ready,
                {"agent": agent},
                on_transition=store,
            )
        except CampaignError:
            trace.finish("error", "STALE_VERSION")
            raise
        trace.step("result", "artefacto", "guardado")
        trace.finish("ok")
        return True

    @staticmethod
    def _last_rejection(conn: Connection, campaign_id: uuid.UUID) -> dict[str, Any]:
        """Motivos del rechazo inmediatamente anterior, si esta generación lo está corrigiendo."""
        last = conn.execute(
            text(
                "SELECT command, from_state, payload FROM campaign_events WHERE campaign_id = :c "
                "ORDER BY row_version DESC LIMIT 2"
            ),
            {"c": campaign_id},
        ).all()
        if len(last) < 2:
            return {}
        if last[0].command in (Command.AUTO_RESUME, Command.RETRY):
            failed = last[1]
            return (
                _rejection(failed.payload or {})
                if failed.command == Command.GENERATION_FAILED
                else {}
            )
        if (last[0].command, last[0].from_state) != (
            Command.AUTO_CONTINUE, State.CONTENIDO_BLOQUEADO,
        ):  # fmt: skip
            return {}
        found = conn.execute(
            text(
                "SELECT k.findings FROM claim_checks k JOIN campaign_artifacts a ON a.id = k.artifact_id "
                "WHERE a.campaign_id = :c AND a.kind = 'content' ORDER BY a.version_no DESC, k.checked_at DESC LIMIT 1"
            ),
            {"c": campaign_id},
        ).scalar_one_or_none()
        return {
            "claim_findings": [
                {"ruta": f"{f['piece_id']}.{f['field']}", "categoria": f["category"], "termino": f["excerpt"]}
                for f in (found or [])[:10]
            ]
        }  # fmt: skip

    def _validate(
        self, tenant_id: uuid.UUID, campaign_id: uuid.UUID, expected_version: int
    ) -> None:
        """Verificación determinista; el resultado y la transición van en la MISMA transacción."""
        try:
            with tenant_transaction(self._engine, tenant_id, Actor.system()) as conn:
                c = self._lock(conn, campaign_id)
                if c.row_version != expected_version or c.state != State.VALIDANDO_AFIRMACIONES:
                    raise CampaignError(409, "stale_version")
                artifact = self._latest_artifact(conn, campaign_id, "content", "borrador")
                if artifact is None:
                    self._transition(conn, c, State.CONTENIDO_BLOQUEADO, Command.VALIDATION_BLOCKED, SYSTEM_ACTOR,
                                     None, {"reason": "NO_CONTENT"})  # fmt: skip
                    return
                result = self._verify_artifact(conn, artifact)
                self._insert_check(conn, artifact, result, "validation")
                command = Command.VALIDATION_PASSED if result.passed else Command.VALIDATION_BLOCKED
                to_state = (
                    State.CONTENIDO_EN_REVISION if result.passed else State.CONTENIDO_BLOQUEADO
                )
                self._transition(conn, c, to_state, command, SYSTEM_ACTOR, None,
                                 {"artifact_id": str(artifact.id), "findings": len(result.findings)})  # fmt: skip
        except DBAPIError as exc:
            raise translate_db_error(exc) from exc

    def _schedule_resume(self, tenant_id: uuid.UUID, campaign_id: uuid.UUID, failed_version: int,
                         reason: str, retry_after: float | None) -> None:  # fmt: skip
        """A temporary provider limit: resume automatically when the window reopens (never sooner),
        at most MAX_AUTO_RESUMES times per step (a step ends when something other than a failure or a
        resumption happens). Nothing waits inside an HTTP request."""
        wait = max(MIN_RESUME_WAIT, float(retry_after or MIN_RESUME_WAIT)) + RESUME_MARGIN
        with tenant_transaction(self._engine, tenant_id, Actor.system()) as conn:
            done = conn.execute(
                text(
                    "SELECT count(*) FROM generation_resumes WHERE campaign_id = :c AND created_at > "
                    "(SELECT max(at) FROM campaign_events WHERE campaign_id = :c "
                    "AND command NOT IN ('GENERATION_FAILED', 'AUTO_RESUME'))"
                ),
                {"c": campaign_id},
            ).scalar_one()
            if done >= MAX_AUTO_RESUMES:
                return
            conn.execute(
                text(
                    "INSERT INTO generation_resumes (tenant_id, campaign_id, failed_version, reason, resume_at) "
                    "VALUES (:t, :c, :v, :r, now() + make_interval(secs => :w)) "
                    "ON CONFLICT (tenant_id, campaign_id, failed_version) DO NOTHING"
                ),
                {"t": tenant_id, "c": campaign_id, "v": failed_version, "r": reason, "w": wait},
            )

    def resume(self, tenant_id: uuid.UUID, resume_id: uuid.UUID) -> str:
        """Resumes a campaign stopped by a temporary limit: back to the interrupted generative step
        (previous_state) with the system command AUTO_RESUME, without touching approved steps or the
        person's retries. If anything changed since the failure (cancelled, retried by hand, edited),
        the resumption is discarded."""
        with tenant_transaction(self._engine, tenant_id, Actor.system()) as conn:
            job = conn.execute(
                text(
                    "SELECT id, campaign_id, failed_version, max_calls FROM generation_resumes WHERE id = :i "
                    "AND status = 'pendiente' AND resume_at <= now() FOR UPDATE SKIP LOCKED"
                ),
                {"i": resume_id},
            ).one_or_none()
            if job is None:
                return "sin_trabajo"
            c = self._lock(conn, job.campaign_id)
            outcome = "reanudada"
            if (
                c.state != State.FALLIDA.value
                or c.row_version != job.failed_version
                or c.last_error_code not in TEMPORARY_LIMITS
                or c.previous_state is None
            ):
                outcome = "sin_cambios_necesarios"
            else:
                self._transition(conn, c, State(c.previous_state), Command.AUTO_RESUME, SYSTEM_ACTOR, None,
                                 {"motivo": c.last_error_code})  # fmt: skip
            conn.execute(
                text(
                    "UPDATE generation_resumes SET status = :s, outcome = :o, done_at = now() WHERE id = :i"
                ),
                {
                    "s": "hecha" if outcome == "reanudada" else "descartada",
                    "o": outcome,
                    "i": job.id,
                },
            )
            campaign, max_calls = job.campaign_id, int(job.max_calls)
        if outcome == "reanudada":
            self.advance(tenant_id, campaign, max_calls)
        return outcome

    def pending_resume(self, conn: Connection, campaign_id: uuid.UUID) -> dict[str, Any] | None:
        row = conn.execute(
            text(
                "SELECT reason, resume_at FROM generation_resumes WHERE campaign_id = :c AND status = 'pendiente' "
                "ORDER BY resume_at LIMIT 1"
            ),
            {"c": campaign_id},
        ).one_or_none()
        return None if row is None else {"reason": row.reason, "resume_at": row.resume_at}

    def _emit(
        self, tenant_id: uuid.UUID, campaign_id: uuid.UUID, expected_version: int, command: Command,
        payload: dict[str, Any], *, error_code: str | None = None,
        on_transition: "Callable[[Connection, Any], dict[str, Any]] | None" = None,
    ) -> None:  # fmt: skip
        try:
            with tenant_transaction(self._engine, tenant_id, Actor.system()) as conn:
                c = self._lock(conn, campaign_id)
                if c.row_version != expected_version:
                    raise CampaignError(409, "stale_version")
                rules = rules_for(State(c.state), command)
                if not rules:
                    raise CampaignError(409, "invalid_transition")
                if on_transition is not None:
                    payload = {**payload, **on_transition(conn, c)}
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
