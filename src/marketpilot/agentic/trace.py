"""Structured traces of agent runs (agent_runs / agent_steps).

Each write is its own transaction so a trace survives a failing run. Details are sanitised: only small
scalar values (codes, counters, ids, short labels). Prompts, raw model responses and model reasoning are
never stored.
"""

import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import Engine, text

from marketpilot.db.tenancy import Actor, tenant_transaction

_MAX_DETAIL_BYTES = 8192
_MAX_STR = 200


def _clean(value: Any, depth: int = 0) -> Any:
    if depth > 3:
        return None
    if isinstance(value, bool | int | float) or value is None:
        return value
    if isinstance(value, str):
        return value[:_MAX_STR]
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, list | tuple):
        return [_clean(v, depth + 1) for v in list(value)[:20]]
    if isinstance(value, dict):
        return {str(k)[:60]: _clean(v, depth + 1) for k, v in list(value.items())[:30]}
    return str(value)[:_MAX_STR]


def sanitize(detail: dict[str, Any] | None) -> dict[str, Any]:
    cleaned = _clean(detail or {})
    if not isinstance(cleaned, dict):
        return {}
    if len(json.dumps(cleaned, ensure_ascii=False).encode()) > _MAX_DETAIL_BYTES:
        return {"truncated": True}
    return cleaned


def llm_mode(engine: Engine, tenant_id: uuid.UUID) -> tuple[str, str, str | None]:
    """(mode, provider, model): LIVE for a real provider, DEMO for the simulated one. Never inferred
    from results: a failing LIVE run stays LIVE (no silent fallback). Read as the server."""
    with tenant_transaction(engine, tenant_id, Actor.system()) as conn:
        row = conn.execute(text("SELECT provider, model FROM tenant_llm_settings")).one_or_none()
    if row is None:
        return "DEMO", "sin_configurar", None
    return ("DEMO" if row.provider == "mock" else "LIVE"), str(row.provider), row.model


@dataclass
class Trace:
    engine: Engine
    tenant_id: uuid.UUID
    actor: Actor
    run_id: uuid.UUID
    started: float = field(default_factory=time.monotonic)
    seq: int = 0
    llm_calls: int = 0
    tool_calls: int = 0
    retries: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    finished: bool = False

    @classmethod
    def start(
        cls, engine: Engine, tenant_id: uuid.UUID, actor: Actor, *, agent: str, mode: str,
        provider: str, model: str | None, subject_type: str, subject_id: uuid.UUID | None,
        started_by: uuid.UUID | None,
    ) -> "Trace":  # fmt: skip
        with tenant_transaction(engine, tenant_id, actor) as conn:
            run_id = conn.execute(
                text(
                    "INSERT INTO agent_runs (tenant_id, agent, mode, provider, model, subject_type, "
                    "subject_id, started_by) VALUES (:t, :a, :m, :p, :mo, :st, :s, :u) RETURNING id"
                ),
                {"t": tenant_id, "a": agent, "m": mode, "p": provider, "mo": model,
                 "st": subject_type, "s": subject_id, "u": started_by},
            ).scalar_one()  # fmt: skip
        return cls(engine, tenant_id, actor, uuid.UUID(str(run_id)))

    def step(
        self, kind: str, name: str, status: str, *, latency_ms: int = 0, tokens_in: int = 0,
        tokens_out: int = 0, llm_run_id: uuid.UUID | None = None, detail: dict[str, Any] | None = None,
    ) -> None:  # fmt: skip
        self.seq += 1
        if kind == "llm":
            self.llm_calls += 1
            self.tokens_in += tokens_in
            self.tokens_out += tokens_out
        elif kind == "tool":
            self.tool_calls += 1
        elif kind == "retry":
            self.retries += 1
        with tenant_transaction(self.engine, self.tenant_id, self.actor) as conn:
            conn.execute(
                text(
                    "INSERT INTO agent_steps (tenant_id, run_id, seq, kind, name, status, latency_ms, "
                    "tokens_in, tokens_out, llm_run_id, detail) VALUES (:t, :r, :s, :k, :n, :st, :l, "
                    ":ti, :to, :lr, CAST(:d AS jsonb))"
                ),
                {"t": self.tenant_id, "r": self.run_id, "s": self.seq, "k": kind, "n": name[:80],
                 "st": status[:40], "l": max(0, latency_ms), "ti": max(0, tokens_in),
                 "to": max(0, tokens_out), "lr": llm_run_id,
                 "d": json.dumps(sanitize(detail), ensure_ascii=False)},
            )  # fmt: skip

    def finish(self, status: str, error_code: str | None = None) -> None:
        if self.finished:
            return
        self.finished = True
        with tenant_transaction(self.engine, self.tenant_id, self.actor) as conn:
            conn.execute(
                text(
                    "UPDATE agent_runs SET status = :s, error_code = :e, llm_calls = :lc, tool_calls = :tc, "
                    "retries = :r, tokens_in = :ti, tokens_out = :to, latency_ms = :l, finished_at = now() "
                    "WHERE id = :i"
                ),
                {"s": status, "e": error_code, "lc": self.llm_calls, "tc": self.tool_calls,
                 "r": self.retries, "ti": self.tokens_in, "to": self.tokens_out,
                 "l": int((time.monotonic() - self.started) * 1000), "i": self.run_id},
            )  # fmt: skip
