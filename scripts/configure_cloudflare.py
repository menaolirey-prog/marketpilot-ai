"""Pide las credenciales de Cloudflare en tu terminal y las guarda en el .env local (fuera de Git).

El token no se muestra al escribirlo, no se imprime y no pasa por ningún chat.
Uso:  python scripts/configure_cloudflare.py ../marketpilot/.env
"""

import getpass
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from marketpilot.images.cloudflare import CloudflareImages, ImageProviderError


def main() -> int:
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_file():
        print("Indica la ruta de tu archivo .env existente.")
        return 2
    env = Path(sys.argv[1])
    account = input("Account ID de Cloudflare (32 caracteres): ").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{32}", account):
        print("El Account ID no tiene el formato esperado. No se guardó nada.")
        return 1
    token = getpass.getpass(
        "Token de API con permiso Workers AI (no se verá al escribir): "
    ).strip()
    print(
        "Confirma en el panel de Cloudflare que tu cuenta usa el plan Workers FREE, sin facturación activada."
    )
    if input("Escribe SI para confirmarlo: ").strip().upper() != "SI":
        print("Sin esa confirmación no se guarda nada.")
        return 1
    try:
        CloudflareImages(account, token).check()
    except ImageProviderError as exc:
        print(f"Cloudflare no aceptó las credenciales ({exc.code}). No se guardó nada.")
        return 1
    values = {
        "CLOUDFLARE_ACCOUNT_ID": account,
        "CLOUDFLARE_API_TOKEN": token,
        "CLOUDFLARE_FREE_PLAN_CONFIRMED": "true",
    }
    kept = [
        line for line in env.read_text(encoding="utf-8").splitlines()
        if line.split("=", 1)[0] not in values
    ]  # fmt: skip
    env.write_text(
        "\n".join([*kept, *(f"{k}={v}" for k, v in values.items()), ""]),
        encoding="utf-8",
        newline="\n",
    )
    print("Credenciales verificadas y guardadas. No se generó ninguna imagen.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
