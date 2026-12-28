"""Máquina de estados de campaña (ARQUITECTURA §7). ÚNICA fuente de reglas en el código.

La tabla se replica en la BD (`campaign_transition_rules`, migración 0008) como segunda barrera; una
prueba exige que ambas coincidan. Ningún texto (brief, feedback, salida de un LLM) decide transiciones:
solo comandos tipados. Los eventos de sistema los emite únicamente el orquestador.
"""

from dataclasses import dataclass
from enum import StrEnum


class State(StrEnum):
    BORRADOR = "BORRADOR"
    GENERANDO_ESTRATEGIA = "GENERANDO_ESTRATEGIA"
    ESTRATEGIA_EN_REVISION = "ESTRATEGIA_EN_REVISION"
    ESTRATEGIA_APROBADA = "ESTRATEGIA_APROBADA"
    GENERANDO_CONTENIDO = "GENERANDO_CONTENIDO"
    VALIDANDO_AFIRMACIONES = "VALIDANDO_AFIRMACIONES"
    CONTENIDO_BLOQUEADO = "CONTENIDO_BLOQUEADO"
    CONTENIDO_EN_REVISION = "CONTENIDO_EN_REVISION"
    CONTENIDO_APROBADO = "CONTENIDO_APROBADO"
    FALLIDA = "FALLIDA"
    CANCELADA = "CANCELADA"


class Command(StrEnum):
    # Comandos de personas (API)
    SUBMIT_BRIEF = "SUBMIT_BRIEF"
    REQUEST_STRATEGY_CHANGES = "REQUEST_STRATEGY_CHANGES"
    APPROVE_STRATEGY = "APPROVE_STRATEGY"
    START_CONTENT = "START_CONTENT"
    REVALIDATE = "REVALIDATE"
    REGENERATE_CONTENT = "REGENERATE_CONTENT"
    REQUEST_CONTENT_CHANGES = "REQUEST_CONTENT_CHANGES"
    APPROVE_CONTENT = "APPROVE_CONTENT"
    REOPEN_STRATEGY = "REOPEN_STRATEGY"
    RETRY = "RETRY"
    CANCEL = "CANCEL"
    # Eventos de sistema (solo orquestador)
    STRATEGY_READY = "STRATEGY_READY"
    GENERATION_FAILED = "GENERATION_FAILED"
    CONTENT_READY = "CONTENT_READY"
    VALIDATION_PASSED = "VALIDATION_PASSED"
    VALIDATION_BLOCKED = "VALIDATION_BLOCKED"
    AUTO_RESUME = "AUTO_RESUME"  # reanudación tras un límite TEMPORAL del proveedor
    AUTO_CONTINUE = "AUTO_CONTINUE"  # campaña en un paso: sigue al contenido sin aprobar nada


USER_COMMANDS = frozenset(
    c
    for c in Command
    if c
    not in {
        Command.STRATEGY_READY,
        Command.GENERATION_FAILED,
        Command.CONTENT_READY,
        Command.VALIDATION_PASSED,
        Command.VALIDATION_BLOCKED,
        Command.AUTO_RESUME,
        Command.AUTO_CONTINUE,
    }
)
SYSTEM_COMMANDS = frozenset(Command) - USER_COMMANDS

GENERATIVE_STATES = frozenset(
    {State.GENERANDO_ESTRATEGIA, State.GENERANDO_CONTENIDO, State.VALIDANDO_AFIRMACIONES}
)
TERMINAL_STATES = frozenset({State.CONTENIDO_APROBADO, State.CANCELADA})
MAX_RETRIES = 3

_EDITORS = frozenset({"editor", "approver", "admin", "owner"})
_APPROVERS = frozenset({"approver", "owner"})
_CANCELLERS = frozenset({"admin", "owner"})
_SYSTEM = frozenset({"system"})


@dataclass(frozen=True)
class Rule:
    command: Command
    from_state: State
    to_state: State
    kind: str  # "user" | "system"
    roles: frozenset[str]


def _rules() -> tuple[Rule, ...]:
    S, C = State, Command
    out: list[Rule] = []

    def user(cmd: Command, froms: list[State], to: State, roles: frozenset[str]) -> None:
        out.extend(Rule(cmd, f, to, "user", roles) for f in froms)

    def system(cmd: Command, froms: list[State], to: State) -> None:
        out.extend(Rule(cmd, f, to, "system", _SYSTEM) for f in froms)

    user(C.SUBMIT_BRIEF, [S.BORRADOR], S.GENERANDO_ESTRATEGIA, _EDITORS)
    system(C.STRATEGY_READY, [S.GENERANDO_ESTRATEGIA], S.ESTRATEGIA_EN_REVISION)
    # El plan lista GENERATION_FAILED solo desde GENERANDO_ESTRATEGIA; el reaper de §7.3 exige también
    # los otros estados generativos (ajuste documentado).
    system(
        C.GENERATION_FAILED,
        [S.GENERANDO_ESTRATEGIA, S.GENERANDO_CONTENIDO, S.VALIDANDO_AFIRMACIONES],
        S.FALLIDA,
    )
    user(C.REQUEST_STRATEGY_CHANGES, [S.ESTRATEGIA_EN_REVISION], S.GENERANDO_ESTRATEGIA, _EDITORS)
    user(C.APPROVE_STRATEGY, [S.ESTRATEGIA_EN_REVISION], S.ESTRATEGIA_APROBADA, _APPROVERS)
    user(C.START_CONTENT, [S.ESTRATEGIA_APROBADA], S.GENERANDO_CONTENIDO, _EDITORS)
    system(C.CONTENT_READY, [S.GENERANDO_CONTENIDO], S.VALIDANDO_AFIRMACIONES)
    system(C.VALIDATION_PASSED, [S.VALIDANDO_AFIRMACIONES], S.CONTENIDO_EN_REVISION)
    system(C.VALIDATION_BLOCKED, [S.VALIDANDO_AFIRMACIONES], S.CONTENIDO_BLOQUEADO)
    user(C.REVALIDATE, [S.CONTENIDO_BLOQUEADO], S.VALIDANDO_AFIRMACIONES, _EDITORS)
    user(C.REGENERATE_CONTENT, [S.CONTENIDO_BLOQUEADO], S.GENERANDO_CONTENIDO, _EDITORS)
    user(C.REQUEST_CONTENT_CHANGES, [S.CONTENIDO_EN_REVISION], S.GENERANDO_CONTENIDO, _EDITORS)
    user(C.APPROVE_CONTENT, [S.CONTENIDO_EN_REVISION], S.CONTENIDO_APROBADO, _APPROVERS)
    user(
        C.REOPEN_STRATEGY,
        [
            S.ESTRATEGIA_APROBADA,
            S.CONTENIDO_BLOQUEADO,
            S.CONTENIDO_EN_REVISION,
            S.CONTENIDO_APROBADO,
        ],
        S.ESTRATEGIA_EN_REVISION,
        _APPROVERS,
    )
    user(C.RETRY, [S.FALLIDA], S.GENERANDO_ESTRATEGIA, _EDITORS)
    user(C.RETRY, [S.FALLIDA], S.GENERANDO_CONTENIDO, _EDITORS)
    system(C.AUTO_RESUME, [S.FALLIDA], S.GENERANDO_ESTRATEGIA)
    system(C.AUTO_RESUME, [S.FALLIDA], S.GENERANDO_CONTENIDO)
    system(
        C.AUTO_CONTINUE, [S.ESTRATEGIA_EN_REVISION, S.CONTENIDO_BLOQUEADO], S.GENERANDO_CONTENIDO
    )
    user(
        C.CANCEL,
        [s for s in State if s not in TERMINAL_STATES],
        S.CANCELADA,
        _CANCELLERS,
    )
    return tuple(out)


RULES: tuple[Rule, ...] = _rules()


def rules_for(state: State, command: Command) -> tuple[Rule, ...]:
    return tuple(r for r in RULES if r.from_state == state and r.command == command)


def user_commands_for(state: State, role: str) -> list[Command]:
    """Comandos de persona que el rol puede intentar desde este estado (la UI los ofrece)."""
    return sorted(
        {r.command for r in RULES if r.from_state == state and r.kind == "user" and role in r.roles}
    )


def failure_resume_state(state: State) -> State:
    """Estado generativo al que RETRY vuelve tras una falla desde `state`."""
    return State.GENERANDO_CONTENIDO if state == State.VALIDANDO_AFIRMACIONES else state
