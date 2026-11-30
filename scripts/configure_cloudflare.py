"""Pide las credenciales de Cloudflare en tu terminal y las guarda en el .env local (fuera de Git).

El token no se muestra al escribirlo, no se imprime y no pasa por ningún chat.
Uso:  python scripts/configure_cloudflare.py [ruta del .env]
Sin ruta usa el .env de la carpeta hermana "marketpilot" (o el de este repositorio).
"""

import getpass
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from marketpilot.images.cloudflare import CloudflareImages, ImageProviderError  # noqa: E402

ATTEMPTS = 3


def find_env(args: list[str]) -> Path | None:
    candidates = [Path(args[0])] if args else [ROOT.parent / "marketpilot" / ".env", ROOT / ".env"]
    return next((path.resolve() for path in candidates if path.is_file()), None)


def ask(prompt: str, pattern: str, hidden: bool = False) -> str | None:
    """Re-asks on a bad format, so nothing malformed is ever sent. Never echoes the value."""
    for _ in range(ATTEMPTS):
        value = (getpass.getpass if hidden else input)(prompt).strip()
        if re.fullmatch(pattern, value):
            return value
        print(
            f"Formato no válido ({len(value)} caracteres recibidos). Para pegar usa el CLIC DERECHO "
            "(Ctrl+V puede no funcionar en el campo oculto)."
        )
    return None


def save(env: Path, values: dict[str, str]) -> None:
    """Replaces only these keys and keeps every other line. Atomic: never a half-written .env."""
    kept = [
        line for line in env.read_text(encoding="utf-8").splitlines()
        if line.split("=", 1)[0].strip() not in values
    ]  # fmt: skip
    temporary = env.with_name(env.name + ".tmp")  # ignored by Git (.env.*)
    temporary.write_text(
        "\n".join([*kept, *(f"{k}={v}" for k, v in values.items()), ""]),
        encoding="utf-8",
        newline="\n",
    )
    os.replace(temporary, env)


def run(args: list[str]) -> int:
    env = find_env(args)
    if env is None:
        print("No encontré el archivo .env. Indica su ruta como argumento.")
        return 2
    print(f"Se guardará en: {env}")
    account = ask("Account ID de Cloudflare (32 caracteres): ", r"[0-9a-fA-F]{32}")
    if account is None:
        print("No se guardó nada.")
        return 1
    account = account.lower()
    token = ask(
        "Token de API Workers AI (no se verá; pega con clic derecho y pulsa Enter): ",
        r"[A-Za-z0-9_\-]{20,200}",
        hidden=True,
    )
    if token is None:
        print("No se guardó nada.")
        return 1
    print(
        "Confirma en el panel de Cloudflare que tu cuenta usa el plan Workers FREE, sin facturación activada."
    )
    if input("Escribe SI para confirmarlo: ").strip().upper() not in ("SI", "SÍ"):
        print("Sin esa confirmación no se guarda nada.")
        return 1
    print("Verificando con Cloudflare (no genera imágenes)...")
    try:
        CloudflareImages(account, token).check()
    except ImageProviderError as exc:
        print(f"La verificación falló ({exc.code}). No se guardó nada.")
        return 1
    save(
        env,
        {
            "CLOUDFLARE_ACCOUNT_ID": account,
            "CLOUDFLARE_API_TOKEN": token,
            "CLOUDFLARE_FREE_PLAN_CONFIRMED": "true",
        },
    )
    print("Credenciales verificadas y guardadas. No se generó ninguna imagen.")
    return 0


def main() -> int:
    try:
        return run(sys.argv[1:])
    except (KeyboardInterrupt, EOFError):
        print("\nCancelado. No se guardó nada.")
    except Exception as exc:  # never a traceback: its message could contain what was typed
        print(f"Error inesperado ({type(exc).__name__}). Las credenciales no se muestran.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
