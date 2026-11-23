"""Registro de proveedores. Inmutable; cada llamada obtiene un cliente NUEVO (sin caché ni globales)."""

from collections.abc import Callable, Mapping
from types import MappingProxyType

from marketpilot.llm.base import LlmConfigError, LlmProvider
from marketpilot.llm.mock import MockProvider
from marketpilot.llm.providers import GeminiProvider, GroqProvider

ProviderFactory = Callable[[], LlmProvider]

PROVIDER_FACTORIES: Mapping[str, ProviderFactory] = MappingProxyType(
    {"mock": MockProvider, "groq": GroqProvider, "gemini": GeminiProvider}
)
REAL_PROVIDERS = frozenset({"groq", "gemini"})


def build_llm_client(
    provider: str, factories: Mapping[str, ProviderFactory] = PROVIDER_FACTORIES
) -> LlmProvider:
    factory = factories.get(provider)
    if factory is None:
        raise LlmConfigError("UNKNOWN_PROVIDER")
    return factory()
