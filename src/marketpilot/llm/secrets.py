"""Resolución de secretos en tiempo de llamada. La clave vive solo en memoria de esa solicitud."""

import os
from typing import Protocol

_ENV_PREFIX = "env:"
_ALLOWED_VAR_PREFIX = "MARKETPILOT_SECRET_"


class SecretResolver(Protocol):
    def resolve(self, ref: str) -> str | None: ...


class EnvSecretResolver:
    """`env:MARKETPILOT_SECRET_<NOMBRE>` -> variable de entorno. Cualquier otra referencia no resuelve."""

    def resolve(self, ref: str) -> str | None:
        if not ref.startswith(_ENV_PREFIX):
            return None
        name = ref[len(_ENV_PREFIX) :]
        if not name.startswith(_ALLOWED_VAR_PREFIX):
            return None
        return os.environ.get(name) or None
