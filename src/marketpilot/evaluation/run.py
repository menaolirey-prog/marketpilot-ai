"""Evaluación comparativa de proveedores sobre el MISMO corpus ficticio (sin base de datos).

Uso:
    python -m marketpilot.evaluation.run --providers mock
    python -m marketpilot.evaluation.run --providers mock,groq,gemini --allow-network --out informe.md

Reglas de seguridad:
- Sin `--allow-network` solo se usa el simulador. Con él, un proveedor real se evalúa solo si su política
  (MARKETPILOT_LLM_PROVIDERS) está habilitada con `free_tier_confirmed` y su clave existe en el entorno;
  si no, se reporta como "pendiente" (nunca se inventan resultados).
- Corpus 100 % ficticio. Una llamada por agente y escenario (10 por proveedor), sin reintentos masivos.

Métricas automáticas: JSON válido, reglas de negocio, cobertura de canales, afirmaciones bloqueadas,
incumplimientos de restricciones de marca, latencia y tokens. La calidad de la estrategia y del español
requiere revisión humana: el informe deja esa columna para evaluadores, no la puntúa sola.
"""

import argparse
import os
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from marketpilot.agents import content as content_agent
from marketpilot.agents import strategy as strategy_agent
from marketpilot.agents.context import AgentContext
from marketpilot.claims.verifier import verify
from marketpilot.core.config import ProviderPolicy, ProviderSettings
from marketpilot.evaluation.scenarios import Scenario, scenarios
from marketpilot.llm.base import InvalidOutputError, LlmError, LlmProvider, LlmRequest
from marketpilot.llm.registry import PROVIDER_FACTORIES

MAX_TOKENS = 4096


@dataclass
class Result:
    provider: str
    scenario: str
    agent: str
    json_valid: bool = False
    rules_ok: bool = False
    problems: list[str] = field(default_factory=list)
    channels_covered: float = 0.0
    blocked_claims: int = 0
    brand_violations: int = 0
    latency_ms: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    error: str | None = None


def _usable(
    provider: str, policies: dict[str, ProviderPolicy], allow_network: bool
) -> tuple[bool, str]:
    if provider == "mock":
        return True, "simulado"
    if not allow_network:
        return False, "pendiente: falta --allow-network"
    policy = policies.get(provider)
    if policy is None or not policy.enabled or not policy.free_tier_confirmed:
        return False, "pendiente: política no habilitada o nivel gratuito sin confirmar"
    if not os.environ.get(policy.api_key_env):
        return False, f"pendiente: falta {policy.api_key_env}"
    return True, "habilitado"


def _call(
    client: LlmProvider, agent: str, ctx: AgentContext, model: str, key: str | None
) -> tuple[str, int, int, int]:
    module = strategy_agent if agent == "strategy" else content_agent
    system, prompt = module.build_prompt(ctx)
    request = LlmRequest(prompt, MAX_TOKENS, model, None, system=system, json_schema=module.SCHEMA, schema_name=agent,
                         context={"agent": agent, "agent_context": ctx})  # fmt: skip
    started = time.monotonic()
    response = client.complete(request, api_key=key, timeout_seconds=60)
    return (
        response.text,
        response.tokens_in,
        response.tokens_out,
        int((time.monotonic() - started) * 1000),
    )


def evaluate(
    provider: str, items: Sequence[Scenario], policy: ProviderPolicy | None
) -> list[Result]:
    client = PROVIDER_FACTORIES[provider]()
    model = policy.default_model if policy else "mock-deterministic-1"
    key = os.environ.get(policy.api_key_env) if policy else None
    out: list[Result] = []
    for sc in items:
        strategy_body: dict[str, Any] | None = None
        for agent in ("strategy", "content"):
            ctx = sc.context
            if agent == "content":
                ctx = AgentContext(
                    ctx.brief, ctx.facts, 1, strategy_body or {}, {"content_attempt": 2}
                )
            r = Result(provider, sc.key, agent)
            try:
                text, r.tokens_in, r.tokens_out, r.latency_ms = _call(
                    client, agent, ctx, model, key
                )
            except LlmError as exc:
                r.error = exc.code
                out.append(r)
                continue
            try:
                if agent == "strategy":
                    plan = strategy_agent.parse(text, ctx)
                    strategy_body = plan.model_dump(mode="json")
                    r.channels_covered = len({c.channel for c in plan.channels}) / len(
                        ctx.brief.channels
                    )
                else:
                    bundle = content_agent.parse(text, ctx)
                    result = verify(bundle, ctx.facts)
                    r.blocked_claims = len(result.findings)
                    r.brand_violations = sum(
                        1 for f in result.findings if f.category == "restriccion"
                    )
                    r.channels_covered = len({p.channel for p in bundle.pieces}) / len(
                        ctx.brief.channels
                    )
                r.json_valid = r.rules_ok = True
            except InvalidOutputError as exc:
                r.problems = list(getattr(exc, "reasons", []))
                r.json_valid = bool(r.problems)  # con razones de negocio el JSON era válido
            out.append(r)
    return out


def report(results: list[Result], skipped: dict[str, str]) -> str:
    lines = ["# Evaluación de proveedores (corpus ficticio)", "",
             "Mismos 5 escenarios y 2 agentes para cada proveedor. Sin datos reales.", ""]  # fmt: skip
    if skipped:
        lines += (
            ["## Proveedores no evaluados", ""]
            + [f"- **{p}**: {why}" for p, why in skipped.items()]
            + [""]
        )
    lines += ["## Resumen por proveedor", "",
              "| Proveedor | Ejecuciones | JSON válido | Reglas OK | Cobertura canales | Afirmaciones bloqueadas | Restricciones de marca | Latencia media (ms) | Tokens | Costo estimado | Calidad (revisión humana) |",
              "|---|---|---|---|---|---|---|---|---|---|---|"]  # fmt: skip
    for provider in sorted({r.provider for r in results}):
        rs = [r for r in results if r.provider == provider]
        n = len(rs)
        content_runs = [r for r in rs if r.agent == "content" and r.rules_ok]
        lines.append(
            f"| {provider} | {n} | {sum(r.json_valid for r in rs)}/{n} | {sum(r.rules_ok for r in rs)}/{n} | "
            f"{sum(r.channels_covered for r in rs) / n:.0%} | {sum(r.blocked_claims for r in content_runs)} en "
            f"{len(content_runs)} lotes | {sum(r.brand_violations for r in rs)} | {sum(r.latency_ms for r in rs) // max(n, 1)} | "
            f"{sum(r.tokens_in + r.tokens_out for r in rs)} | 0 (simulado o nivel gratuito) | pendiente |"
        )
    lines += ["", "## Detalle", "", "| Proveedor | Escenario | Agente | Resultado | Problemas | Bloqueadas | Latencia | Tokens |",
              "|---|---|---|---|---|---|---|---|"]  # fmt: skip
    for r in results:
        status = r.error or ("ok" if r.rules_ok else "rechazado")
        lines.append(f"| {r.provider} | {r.scenario} | {r.agent} | {status} | {', '.join(r.problems) or '—'} | "
                     f"{r.blocked_claims} | {r.latency_ms} | {r.tokens_in + r.tokens_out} |")  # fmt: skip
    lines += [
        "",
        "No se declara superioridad de ningún proveedor sin evaluar ambos con los mismos escenarios y revisión humana de calidad.",
        "",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--providers", default="mock")
    parser.add_argument("--allow-network", action="store_true")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    policies = {str(k): v for k, v in ProviderSettings().llm_providers.items()}
    results: list[Result] = []
    skipped: dict[str, str] = {}
    for provider in [p.strip() for p in args.providers.split(",") if p.strip()]:
        if provider not in PROVIDER_FACTORIES:
            skipped[provider] = "proveedor desconocido"
            continue
        ok, why = _usable(provider, policies, args.allow_network)
        if not ok:
            skipped[provider] = why
            continue
        results += evaluate(provider, scenarios(), policies.get(provider))
    text = report(results, skipped)
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
