"""Validación REAL, limitada y controlada de Groq / Gemini (nivel gratuito) con datos FICTICIOS.

NO se ejecuta en CI ni por defecto. Llama a la red solo si se cumplen TODAS las condiciones:
  1. `--authorize-real-calls` en la línea de comandos (decisión explícita del operador);
  2. MARKETPILOT_RUN_EXTERNAL_LLM_TESTS=1 en el entorno;
  3. política del proveedor en MARKETPILOT_LLM_PROVIDERS con enabled=true y free_tier_confirmed=true,
     y con `default_model` igual al modelo gratuito del perfil;
  4. la clave en la variable indicada por la política (nunca en Git, en el frontend ni en la terminal).

Perfil FIJO por proveedor (`PROFILES`): modelo gratuito, tope de entrada y de salida, tiempo límite y
límite de tokens por minuto de referencia. Por proveedor, como máximo 1 StrategyPlan + 1 ContentBundle,
en secuencia y con presupuesto interno. Único reintento: UNA repetición de la estrategia si el proveedor
la rechazó con HTTP 400 `json_validate_failed` (cada solicitud cuenta y reserva su propia cuota; nunca
ante 401, 403, 429, 5xx, red ni salidas rechazadas por nuestras reglas). Si la siguiente llamada no cabe
en el límite por minuto, se espera a que se libere la ventana. Un 429 DETIENE TODA la prueba (también
los proveedores pendientes). Sin fallback a otro modelo, proveedor ni plan de pago. Las solicitudes no
incluyen herramientas (`tools`, búsqueda, ejecución de código): nada con facturación adicional.

Sin autorización (o con `--dry-run`), solo muestra perfiles y tamaños estimados: cero red.

Resultados por llamada: disponible_valido | afirmacion_bloqueada | estructura_invalida |
cuota_agotada | modelo_no_autorizado | autenticacion | no_habilitado | presupuesto_excedido | error |
omitido. El ContentBundle SOLO se solicita si el StrategyPlan es válido; ante cualquier fallo de la
estrategia (HTTP 5xx, timeout, red, JSON inválido o incompleto, topes) el proveedor se detiene y el
contenido queda `omitido` con el motivo, sin consumir otra solicitud. En errores HTTP se registra el
código exacto (p. ej. 503), nunca el cuerpo, las cabeceras, el prompt ni la clave.
El informe (Markdown) incluye tokens reales informados por el proveedor, latencia, esperas por límite
por minuto, hallazgos del verificador y una evaluación básica del español; la calidad la decide una persona.
"""

import argparse
import json
import math
import os
import re
import time
from collections.abc import Callable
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

MAX_CALLS_PER_PROVIDER = (
    3  # estrategia + (como mucho) 1 reintento por json_validate_failed + contenido
)
MAX_STRATEGY_RETRIES = 1
DEFAULT_TOKEN_BUDGET = 20_000  # presupuesto interno de la prueba (entrada + salida, por proveedor)
WINDOW_SECONDS = 60.0


@dataclass(frozen=True)
class Profile:
    """Configuración independiente por proveedor. Los límites son TOPES PROPIOS y conservadores, no
    garantías del proveedor: los reales de la cuenta se consultan en su consola."""

    model: str
    max_input_tokens: int
    max_output_tokens: int  # incluye razonamiento (gpt-oss) / "thinking" (Gemini)
    timeout_seconds: float
    tokens_per_minute: int | None  # referencia pública usada como tope; None = solo la política


PROFILES: dict[str, Profile] = {
    # Entrada máx. 3 000 (antes 2 500): el intento 3 con Groq midió 1 823 tokens reales (prompt + esquema JSON);
    # strategy@6 (3 ángulos + tendencias como datos) estima ~2 500 y crece con las tendencias reales.
    "groq": Profile("openai/gpt-oss-120b", 3_000, 3_500, 60, 8_000),  # 8K TPM: referencia publicada
    "gemini": Profile("gemini-3.8-flash", 3_000, 6_000, 90, None),  # límites solo en AI Studio
}

_ES = {"de", "la", "que", "el", "en", "y", "los", "para", "con", "por", "una", "las", "del", "su", "se", "es"}  # fmt: skip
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
    waited_seconds: float = 0.0
    http_status: int | None = None  # código HTTP exacto del proveedor en errores (p. ej. 503)
    # Código tipificado de la lista permitida (p. ej. permissions_error).
    provider_code: str | None = None
    attempt: int = 1  # 2 = reintento único por json_validate_failed
    # Metadatos HTTP seguros del error (content-type, cf-ray, id de solicitud, campos JSON permitidos).
    http_meta: dict[str, Any] | None = None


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


def effective_tpm(profile: Profile, policy: ProviderPolicy | None) -> int | None:
    limits = [
        v for v in (profile.tokens_per_minute, policy.tokens_per_minute if policy else None) if v
    ]
    return min(limits) if limits else None


INPUT_OVERHEAD = 1.15  # plantilla de chat y tokenización; el intento 3 (Groq) midió ~1.10 x la base


def _estimate(system: str, prompt: str, schema: Any = None) -> int:
    """Tokens de entrada estimados: ~4 caracteres por token sobre el prompt Y el esquema JSON que se
    envía en `response_format` / `responseJsonSchema` (el proveedor también lo cuenta), con margen."""
    chars = len(system) + len(prompt) + (len(json.dumps(schema)) if schema is not None else 0)
    return math.ceil((chars + 3) // 4 * INPUT_OVERHEAD)


def run_provider(
    provider: str, policy: ProviderPolicy, profile: Profile, *, budget: int,
    sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
) -> list[CallResult]:  # fmt: skip
    if policy.default_model != profile.model:
        detail = f"modelo {policy.default_model!r} distinto del perfil gratuito {profile.model!r}"
        return [CallResult(provider, "strategy", "no_habilitado", detail)]
    ctx = next(s.context for s in scenarios() if s.key == "educacion")  # Academia Aurora (ficticia)
    client = PROVIDER_FACTORIES[provider]()
    key = os.environ.get(policy.api_key_env)
    tpm = effective_tpm(profile, policy)
    window: list[
        tuple[float, int]
    ] = []  # (inicio, tokens reservados) de las llamadas del último minuto
    spent = 0
    results: list[CallResult] = []
    strategy_body: dict[str, Any] | None = None
    queue = ["strategy", "content"]
    retries = 0
    calls = 0
    while queue and calls < MAX_CALLS_PER_PROVIDER:
        agent = queue.pop(0)
        calls += 1
        attempt = 1 + (retries if agent == "strategy" else 0)
        if agent == "content" and strategy_body is None:
            # Sin StrategyPlan válido (error, JSON inválido, timeout, tope...) NO se llama al contenido:
            # no se gasta otra solicitud de la cuota y queda registrado el motivo.
            s = results[-1]  # la estrategia siempre deja una fila antes de llegar aquí
            why = s.outcome + (f": {s.detail}" if s.detail else "")
            results.append(CallResult(provider, "content", "omitido",
                                      f"sin StrategyPlan válido (strategy {why})"))  # fmt: skip
            break
        module = strategy_agent if agent == "strategy" else content_agent
        actx = ctx if agent == "strategy" else AgentContext(ctx.brief, ctx.facts, 1, strategy_body or {}, {"content_attempt": 1})  # fmt: skip
        system, prompt = module.build_prompt(actx)
        need_in = _estimate(system, prompt, module.SCHEMA)
        need = need_in + profile.max_output_tokens
        if need_in > profile.max_input_tokens:
            results.append(CallResult(provider, agent, "presupuesto_excedido", f"entrada ~{need_in} > tope {profile.max_input_tokens}"))  # fmt: skip
            continue  # sin llamada; si era la estrategia, el contenido queda omitido arriba
        if tpm is not None and need > tpm:
            results.append(CallResult(provider, agent, "presupuesto_excedido", f"solicitud ~{need} > {tpm} tokens/min"))  # fmt: skip
            continue
        if spent + need > budget:
            results.append(CallResult(provider, agent, "presupuesto_excedido", f"tope interno {budget} tokens"))  # fmt: skip
            continue
        waited = 0.0
        if tpm is not None:
            window = [(t, n) for t, n in window if clock() - t < WINDOW_SECONDS]
            if window and sum(n for _, n in window) + need > tpm:
                waited = max(0.0, WINDOW_SECONDS - (clock() - window[0][0])) + 1.0
                sleep(waited)  # secuencial: se espera a que se libere el minuto, nunca en paralelo
                window = []
        request = LlmRequest(prompt, profile.max_output_tokens, profile.model, None, system=system,
                             json_schema=module.SCHEMA, schema_name=agent, context={})  # fmt: skip
        started = clock()
        window.append((started, need))
        try:  # sin reintentos
            response = client.complete(
                request, api_key=key, timeout_seconds=profile.timeout_seconds
            )
        except LlmError as exc:
            # Del error solo se usan `code`, `http_status`, `provider_code` y `http_meta` (listas
            # permitidas): nunca cuerpo, cabeceras completas, prompt ni clave.
            elapsed = int((clock() - started) * 1000)
            status, pcode = exc.http_status, exc.provider_code
            extra = ", ".join(x for x in (f"HTTP {status}" if status else "", pcode or "") if x)
            detail = exc.code + (f" ({extra})" if extra else "")
            meta = dict(exc.http_meta) if exc.http_meta else None
            results.append(CallResult(provider, agent, _classify(exc), detail, elapsed, waited_seconds=waited,
                                      http_status=status, provider_code=pcode, http_meta=meta,
                                      attempt=attempt))  # fmt: skip
            if (
                agent == "strategy"
                and isinstance(exc, InvalidOutputError)
                and pcode == "json_validate_failed"
                and retries < MAX_STRATEGY_RETRIES
            ):
                retries += 1
                queue.insert(0, "strategy")  # única repetición; reserva su propia ventana TPM
            continue  # sin otros reintentos ni otros modelos; sin estrategia, el contenido se omite
        r = CallResult(provider, agent, "disponible_valido", "", int((clock() - started) * 1000),
                       response.tokens_in, response.tokens_out, waited_seconds=waited,
                       attempt=attempt)  # fmt: skip
        spent += response.tokens_in + response.tokens_out
        try:
            parsed: StrategyPlan | ContentBundle = module.parse(response.text, actx)
        except (InvalidOutputError, IncompleteOutputError) as exc:
            # Rechazada por esquema o reglas: sin StrategyPlan válido, el contenido se omite.
            r.outcome, r.detail = (
                "estructura_invalida",
                ", ".join(getattr(exc, "reasons", [])) or "esquema",
            )
            # Cifras bloqueadas: solo ruta del campo, cifra, categoría y código; nunca el texto.
            blocked = getattr(exc, "figure_findings", None) or []
            if blocked:
                r.detail += (
                    " ["
                    + "; ".join(f"{b['ruta']}: {b['cifra']} ({b['codigo']})" for b in blocked)
                    + "]"
                )
                r.findings = [dict(b) for b in blocked]
            claims = getattr(exc, "claim_findings", None) or []
            if claims:  # afirmaciones textuales: ruta, categoría y término clave de la lista
                r.detail += (
                    " ["
                    + "; ".join(f"{c['ruta']}: {c['categoria']} ({c['termino']})" for c in claims)
                    + "]"
                )
                r.findings += [dict(c) for c in claims]
            schema = getattr(exc, "schema_errors", None) or []
            if schema:  # solo ruta y tipo de error de Pydantic; nunca el valor
                r.detail += " [" + "; ".join(f"{e['ruta']}: {e['tipo']}" for e in schema) + "]"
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


def dry_run(policies: dict[str, ProviderPolicy]) -> list[str]:
    """Sin red ni claves: perfiles, tamaños estimados y si cada solicitud cabe en el límite por minuto."""
    ctx = next(s.context for s in scenarios() if s.key == "educacion")
    lines = []
    for name, profile in PROFILES.items():
        tpm = effective_tpm(profile, policies.get(name))
        lines.append(f"- **{name}**: modelo `{profile.model}`, entrada máx. {profile.max_input_tokens}, salida máx. "
                     f"{profile.max_output_tokens}, timeout {profile.timeout_seconds:.0f} s, tope por minuto {tpm or 'solo consola'}")  # fmt: skip
        for agent, module in (("strategy", strategy_agent), ("content", content_agent)):
            actx = ctx if agent == "strategy" else AgentContext(ctx.brief, ctx.facts, 1, {}, {})
            system, prompt = module.build_prompt(actx)
            est = _estimate(system, prompt, module.SCHEMA)
            fits = "cabe" if tpm is None or est + profile.max_output_tokens <= tpm else "NO cabe"
            lines.append(f"  - {agent}: entrada ~{est} tokens; {fits} en el tope por minuto")
    return lines


def report(results: list[CallResult], skipped: dict[str, str], dry: list[str]) -> str:
    out = ["# Validación real de proveedores (datos ficticios: Academia Aurora)", ""]
    if dry:
        out += ["## Modo seco (sin llamadas a la red)", "", *dry, ""]
    if skipped:
        out += ["## No ejecutados", "", *(f"- **{p}**: {why}" for p, why in skipped.items()), ""]
    if results:
        out += ["## Resultados", "",
                "| Proveedor | Agente | Resultado | HTTP | Detalle | Espera TPM (s) | Latencia (ms) | Tokens entrada | Tokens salida | Español | Hallazgos |",
                "|---|---|---|---|---|---|---|---|---|---|---|"]  # fmt: skip
        for r in results:
            sp = (
                f"{r.spanish.get('veredicto', '—')} ({r.spanish.get('ratio_es', '—')})"
                if r.spanish
                else "—"
            )
            label = r.agent + (f" (reintento {r.attempt - 1})" if r.attempt > 1 else "")
            out.append(f"| {r.provider} | {label} | {r.outcome} | {r.http_status or '—'} | {r.detail or '—'} | "
                       f"{r.waited_seconds:.0f} | {r.latency_ms} | {r.tokens_in} | {r.tokens_out} | {sp} | {len(r.findings)} |")  # fmt: skip
        stops = [r for r in results if r.outcome == "omitido"]
        if stops:
            out += ["", "## Interrupciones", "",
                    *(f"- **{r.provider}**: Content Agent no se ejecutó (0 solicitudes): {r.detail}." for r in stops)]  # fmt: skip
        metas = [r for r in results if r.http_meta]
        if metas:
            out += ["", "## Metadatos HTTP del error (solo listas permitidas)", "",
                    "| Proveedor | Agente | Content-Type | Server | cf-ray | Id. solicitud | Campos JSON | Otros campos | Código Cloudflare |",
                    "|---|---|---|---|---|---|---|---|---|"]  # fmt: skip
            for r in metas:
                m = r.http_meta or {}
                rid = m.get("request_id") or ("presente" if m.get("request_id_presente") else "no")
                out.append(f"| {r.provider} | {r.agent} | {m.get('content_type') or '—'} | {m.get('server') or '—'} | "
                           f"{'sí' if m.get('cf_ray') else 'no'} | {rid} | {', '.join(m.get('json_campos') or []) or '—'} | "
                           f"{m.get('json_otros_campos', 0)} | {m.get('cloudflare_error_code') or '—'} |")  # fmt: skip
        out += ["", "Revisión humana pendiente: calidad de la estrategia, naturalidad del español y respeto del tono de marca.", ""]  # fmt: skip
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validación real y limitada de proveedores LLM gratuitos"
    )
    parser.add_argument("--providers", default="groq,gemini")
    parser.add_argument("--authorize-real-calls", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--token-budget", type=int, default=DEFAULT_TOKEN_BUDGET)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--json-out", type=Path)
    args = parser.parse_args(argv)
    if not 1_000 <= args.token_budget <= DEFAULT_TOKEN_BUDGET:
        parser.error(f"--token-budget debe estar entre 1000 y {DEFAULT_TOKEN_BUDGET}")
    policies = {str(k): v for k, v in ProviderSettings().llm_providers.items()}
    results: list[CallResult] = []
    skipped: dict[str, str] = {}
    stopped_by: str | None = None
    for provider in [p.strip() for p in args.providers.split(",") if p.strip()]:  # en secuencia
        if stopped_by:
            skipped[provider] = f"no ejecutado: la prueba se detuvo por 429 en {stopped_by}"
            continue
        if provider not in PROFILES:
            skipped[provider] = "solo groq o gemini"
            continue
        ok, why = guard(provider, policies, args.authorize_real_calls and not args.dry_run)
        if not ok:
            skipped[provider] = why
            continue
        batch = run_provider(
            provider, policies[provider], PROFILES[provider], budget=args.token_budget
        )
        results += batch
        if any(r.outcome == "cuota_agotada" for r in batch):
            stopped_by = provider  # 429: se detiene TODO; nunca se pasa a otro proveedor
    dry = dry_run(policies) if not results else []
    text = report(results, skipped, dry)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(
            json.dumps([asdict(r) for r in results], ensure_ascii=False, indent=1), encoding="utf-8"
        )
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
