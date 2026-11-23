"""Validación REAL, limitada y controlada de Groq / Gemini (nivel gratuito) con datos FICTICIOS.

NO se ejecuta en CI ni por defecto. Llama a la red solo si se cumplen TODAS las condiciones:
  1. `--authorize-real-calls` en la línea de comandos (decisión explícita del operador);
  2. MARKETPILOT_RUN_EXTERNAL_LLM_TESTS=1 en el entorno;
  3. política del proveedor en MARKETPILOT_LLM_PROVIDERS con enabled=true y free_tier_confirmed=true;
  4. la clave en la variable indicada por la política (nunca en Git, en el frontend ni en la terminal).

Por proveedor: como máximo 1 StrategyPlan + 1 ContentBundle (2 llamadas), sin reintentos, tiempo
límite acotado y presupuesto interno de tokens; si una llamada lo supera, se detiene. Sin fallback a
otro modelo ni a planes de pago: un 429 o cuota agotada termina la prueba de ese proveedor.

Sin autorización (o con `--dry-run`), solo construye los prompts y muestra tamaños: cero red.

Resultados por llamada: disponible_valido | afirmacion_bloqueada | estructura_invalida |
cuota_agotada | modelo_no_autorizado | autenticacion | no_habilitado | presupuesto_excedido | error.
El informe (Markdown) incluye tokens reales informados por el proveedor, latencia, hallazgos del
verificador y una evaluación básica del español; la calidad final la decide una persona.
"""

import argparse
import json
import os
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from marketpilot.agents import content as content_agent
from marketpilot.agents import strategy as strategy_agent
from marketpilot.agents.context import AgentContext
from marketpilot.agents.schemas import ContentBundle, StrategyPlan
from marketpilot.claims.verifier import verify
from marketpilot.core.config import ProviderPolicy, ProviderSettings
from marketpilot.evaluation.scenarios import scenarios
from marketpilot.llm.base import (
    IncompleteOutputError,
    InvalidOutputError,
    LlmConfigError,
    LlmError,
    LlmRequest,
    ProviderQuotaError,
    RateLimitError,
)
from marketpilot.llm.registry import PROVIDER_FACTORIES

MAX_CALLS_PER_PROVIDER = 2
DEFAULT_MAX_OUTPUT_TOKENS = 8192  # incluye razonamiento (gpt-oss) / "thinking" (Gemini)
DEFAULT_TIMEOUT_SECONDS = 90
DEFAULT_TOKEN_BUDGET = 40_000  # presupuesto interno de la prueba (entrada + salida, por proveedor)

_ES = {
    "de",
    "la",
    "que",
    "el",
    "en",
    "y",
    "los",
    "para",
    "con",
    "por",
    "una",
    "las",
    "del",
    "su",
    "se",
    "es",
}
_EN = {"the", "and", "of", "to", "for", "with", "your", "you", "is", "are", "this", "our"}


@dataclass
class CallResult:
    provider: str
    agent: str
    outcome: str
    detail: str = ""
    latency_ms: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    findings: list[dict[str, Any]] = field(default_factory=list)
    spanish: dict[str, Any] = field(default_factory=dict)


def spanish_check(texts: list[str]) -> dict[str, Any]:
    """Evaluación BÁSICA del español (heurística): proporción de palabras funcionales ES vs EN."""
    words = re.findall(r"[a-záéíóúñü]+", " ".join(texts).lower())
    es = sum(w in _ES for w in words)
    en = sum(w in _EN for w in words)
    ratio = es / max(es + en, 1)
    return {
        "palabras": len(words),
        "ratio_es": round(ratio, 2),
        "tildes_o_enie": bool(re.search(r"[áéíóúñ]", " ".join(texts).lower())),
        "veredicto": "español" if ratio >= 0.85 and len(words) >= 30 else "revisar",
    }


def _texts(model: StrategyPlan | ContentBundle) -> list[str]:
    if isinstance(model, StrategyPlan):
        return [
            model.summary,
            model.positioning.statement,
            *(m.message for m in model.value_messages),
        ]
    return [p.body for p in model.pieces] + [p.cta for p in model.pieces]


def _classify(exc: LlmError) -> str:
    if isinstance(exc, RateLimitError | ProviderQuotaError):
        return "cuota_agotada"
    if isinstance(exc, InvalidOutputError | IncompleteOutputError):
        return "estructura_invalida"
    if exc.code == "MODEL_NOT_AUTHORIZED":
        return "modelo_no_autorizado"
    if exc.code == "AUTH":
        return "autenticacion"
    if isinstance(exc, LlmConfigError):
        return "no_habilitado"
    return "error"


def guard(provider: str, policies: dict[str, ProviderPolicy], authorized: bool) -> tuple[bool, str]:
    """Todas las condiciones para llamar a la red. Nunca revela la clave: solo si existe."""
    policy = policies.get(provider)
    if not authorized:
        return False, "sin --authorize-real-calls (modo seco)"
    if os.environ.get("MARKETPILOT_RUN_EXTERNAL_LLM_TESTS") != "1":
        return False, "MARKETPILOT_RUN_EXTERNAL_LLM_TESTS no es 1"
    if policy is None or not policy.enabled:
        return False, "política no habilitada en MARKETPILOT_LLM_PROVIDERS"
    if not policy.free_tier_confirmed:
        return False, "nivel gratuito sin confirmar (free_tier_confirmed=false)"
    if not os.environ.get(policy.api_key_env):
        return False, f"falta la variable {policy.api_key_env} en el entorno"
    return True, "autorizado"


def run_provider(
    provider: str, policy: ProviderPolicy, *, max_output: int, timeout: float, budget: int
) -> list[CallResult]:
    ctx = next(s.context for s in scenarios() if s.key == "educacion")  # Academia Aurora (ficticia)
    client = PROVIDER_FACTORIES[provider]()
    key = os.environ.get(policy.api_key_env)
    spent = 0
    results: list[CallResult] = []
    strategy_body: dict[str, Any] | None = None
    for agent in ("strategy", "content")[:MAX_CALLS_PER_PROVIDER]:
        module = strategy_agent if agent == "strategy" else content_agent
        actx = (
            ctx
            if agent == "strategy"
            else AgentContext(ctx.brief, ctx.facts, 1, strategy_body or {}, {"content_attempt": 1})
        )
        system, prompt = module.build_prompt(actx)
        if spent + len(system + prompt) // 4 + max_output > budget:
            results.append(
                CallResult(provider, agent, "presupuesto_excedido", f"tope interno {budget} tokens")
            )
            break
        request = LlmRequest(prompt, max_output, policy.default_model, None, system=system, json_schema=module.SCHEMA,
                             schema_name=agent, context={})  # fmt: skip
        started = time.monotonic()
        try:
            response = client.complete(
                request, api_key=key, timeout_seconds=timeout
            )  # sin reintentos
        except LlmError as exc:
            outcome = _classify(exc)
            results.append(
                CallResult(
                    provider, agent, outcome, exc.code, int((time.monotonic() - started) * 1000)
                )
            )
            if outcome in (
                "cuota_agotada",
                "autenticacion",
                "modelo_no_autorizado",
                "no_habilitado",
            ):
                break  # no insistir: ni reintentos ni otros modelos
            continue
        r = CallResult(provider, agent, "disponible_valido", "", int((time.monotonic() - started) * 1000),
                       response.tokens_in, response.tokens_out)  # fmt: skip
        spent += response.tokens_in + response.tokens_out
        try:
            parsed: StrategyPlan | ContentBundle = module.parse(response.text, actx)
        except InvalidOutputError as exc:
            r.outcome, r.detail = (
                "estructura_invalida",
                ", ".join(getattr(exc, "reasons", [])) or "esquema",
            )
            results.append(r)
            continue
        r.spanish = spanish_check(_texts(parsed))
        if isinstance(parsed, StrategyPlan):
            strategy_body = parsed.model_dump(mode="json")
        else:
            verdict = verify(parsed, ctx.facts)  # verificador determinista obligatorio
            r.findings = verdict.findings_json()
            if not verdict.passed:
                r.outcome = "afirmacion_bloqueada"
        results.append(r)
    return results


def dry_run(max_output: int) -> list[str]:
    ctx = next(s.context for s in scenarios() if s.key == "educacion")
    lines = []
    for agent, module in (("strategy", strategy_agent), ("content", content_agent)):
        actx = ctx if agent == "strategy" else AgentContext(ctx.brief, ctx.facts, 1, {}, {})
        system, prompt = module.build_prompt(actx)
        est = (len(system) + len(prompt)) // 4
        lines.append(
            f"- {agent}: entrada estimada ~{est} tokens; salida máxima {max_output}; esquema {len(json.dumps(module.SCHEMA))} caracteres"
        )
    return lines


def report(results: list[CallResult], skipped: dict[str, str], dry: list[str]) -> str:
    out = ["# Validación real de proveedores (datos ficticios: Academia Aurora)", ""]
    if dry:
        out += ["## Modo seco (sin llamadas a la red)", "", *dry, ""]
    if skipped:
        out += ["## No ejecutados", "", *(f"- **{p}**: {why}" for p, why in skipped.items()), ""]
    if results:
        out += ["## Resultados", "", "| Proveedor | Agente | Resultado | Detalle | Latencia (ms) | Tokens entrada | Tokens salida | Español | Hallazgos |",
                "|---|---|---|---|---|---|---|---|---|"]  # fmt: skip
        for r in results:
            sp = (
                f"{r.spanish.get('veredicto', '—')} ({r.spanish.get('ratio_es', '—')})"
                if r.spanish
                else "—"
            )
            out.append(
                f"| {r.provider} | {r.agent} | {r.outcome} | {r.detail or '—'} | {r.latency_ms} | {r.tokens_in} | {r.tokens_out} | {sp} | {len(r.findings)} |"
            )
        out += [
            "",
            "Revisión humana pendiente: calidad de la estrategia, naturalidad del español y respeto del tono de marca.",
            "",
        ]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validación real y limitada de proveedores LLM gratuitos"
    )
    parser.add_argument("--providers", default="groq,gemini")
    parser.add_argument("--authorize-real-calls", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--max-output-tokens", type=int, default=DEFAULT_MAX_OUTPUT_TOKENS)
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_SECONDS)
    parser.add_argument("--token-budget", type=int, default=DEFAULT_TOKEN_BUDGET)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--json-out", type=Path)
    args = parser.parse_args(argv)
    if not (
        256 <= args.max_output_tokens <= 16_384
        and 5 <= args.timeout <= 180
        and args.token_budget <= 100_000
    ):
        parser.error(
            "límites fuera de rango (salida 256-16384, timeout 5-180 s, presupuesto <= 100000)"
        )
    policies = {str(k): v for k, v in ProviderSettings().llm_providers.items()}
    results: list[CallResult] = []
    skipped: dict[str, str] = {}
    for provider in [p.strip() for p in args.providers.split(",") if p.strip()]:
        if provider not in ("groq", "gemini"):
            skipped[provider] = "solo groq o gemini"
            continue
        ok, why = guard(provider, policies, args.authorize_real_calls and not args.dry_run)
        if not ok:
            skipped[provider] = why
            continue
        results += run_provider(provider, policies[provider], max_output=args.max_output_tokens,
                                timeout=args.timeout, budget=args.token_budget)  # fmt: skip
    dry = dry_run(args.max_output_tokens) if not results else []
    text = report(results, skipped, dry)
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    if args.json_out:
        args.json_out.write_text(
            json.dumps([asdict(r) for r in results], ensure_ascii=False, indent=1), encoding="utf-8"
        )
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
