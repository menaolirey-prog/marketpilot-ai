"""Pruebas de integración OPCIONALES contra proveedores REALES (Groq / Gemini).

No corren en CI ni por defecto. Requieren, a la vez:
- MARKETPILOT_RUN_EXTERNAL_LLM_TESTS=1 (decisión explícita de consumir cuota gratuita);
- la política del proveedor en MARKETPILOT_LLM_PROVIDERS con enabled=true y free_tier_confirmed=true;
- la clave en la variable de entorno indicada por la política (nunca en el repositorio).
Hacen UNA llamada por proveedor con un escenario ficticio y validan el contrato completo (JSON, reglas).
"""

import os

import pytest

from marketpilot.agents import strategy
from marketpilot.core.config import ProviderSettings
from marketpilot.evaluation.scenarios import scenarios
from marketpilot.llm.base import LlmRequest
from marketpilot.llm.registry import PROVIDER_FACTORIES

pytestmark = pytest.mark.external_llm


@pytest.mark.parametrize("provider", ["groq", "gemini"])
def test_real_provider_returns_a_valid_strategy_for_a_fictitious_scenario(provider: str) -> None:
    if os.environ.get("MARKETPILOT_RUN_EXTERNAL_LLM_TESTS") != "1":
        pytest.skip("Prueba externa opcional: MARKETPILOT_RUN_EXTERNAL_LLM_TESTS no es 1")
    policy = ProviderSettings().llm_providers.get(provider)  # type: ignore[call-overload]
    if policy is None or not policy.enabled or not policy.free_tier_confirmed:
        pytest.skip(f"{provider}: política no habilitada o nivel gratuito sin confirmar")
    key = os.environ.get(policy.api_key_env)
    if not key:
        pytest.skip(f"{provider}: falta {policy.api_key_env}")
    ctx = scenarios()[0].context
    system, prompt = strategy.build_prompt(ctx)
    request = LlmRequest(prompt, 4096, policy.default_model, None, system=system, json_schema=strategy.SCHEMA,
                         schema_name="strategy")  # fmt: skip
    response = PROVIDER_FACTORIES[provider]().complete(request, api_key=key, timeout_seconds=60)
    plan = strategy.parse(response.text, ctx)
    assert plan.schema_version == "strategy.v1" and response.tokens_in > 0
