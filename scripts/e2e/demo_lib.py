"""Utilidades de la demostración web con navegador REAL (Chrome del sistema vía Playwright).

Las contraseñas ficticias se leen de .dev-oidc/CREDENCIALES-FICTICIAS.txt y nunca se imprimen.
Las capturas van a docs/evidence/demo-web/ (no versionado).
"""

import re
from pathlib import Path

from playwright.sync_api import Browser, Page, sync_playwright

ROOT = Path(__file__).resolve().parents[2]  # raíz del repositorio
OUT = ROOT / "docs" / "evidence" / "demo-web"
OUT.mkdir(parents=True, exist_ok=True)
APP = "http://127.0.0.1:5173"
_CREDS = {
    m.group(1): m.group(2)
    for m in re.finditer(
        r"^(\S+@example\.invalid)\s+(\S+)",
        (ROOT / ".dev-oidc" / "CREDENCIALES-FICTICIAS.txt").read_text(encoding="utf-8"),
        re.M,
    )
}
LOG: list[str] = []


def note(msg: str) -> None:
    LOG.append(msg)
    print(msg, flush=True)


def shot(page: Page, name: str) -> None:
    page.screenshot(path=str(OUT / f"{name}.png"), full_page=True)
    note(f"  [captura] {name}.png")


def text(page: Page, limit: int = 1500) -> str:
    return re.sub(r"\n\s*\n+", "\n", page.inner_text("body"))[:limit]


def browser(p) -> Browser:  # type: ignore[no-untyped-def]
    return p.chromium.launch(channel="chrome", headless=True)


def login(b: Browser, user: str) -> Page:
    """Inicio de sesión real: SPA -> Dex (PKCE) -> callback -> token en memoria."""
    ctx = b.new_context(viewport={"width": 1366, "height": 900}, locale="es-ES")
    page = ctx.new_page()
    page.goto(APP)
    page.get_by_role("button", name=re.compile("Iniciar sesión|Acceder|Entrar", re.I)).first.click()
    page.wait_for_url(re.compile(r"/dex/"), timeout=15000)
    email = f"{user}@example.invalid"
    page.fill("input[name=login]", email)
    page.fill("input[name=password]", _CREDS[email])  # nunca se imprime
    page.click("button[type=submit]")
    page.wait_for_url(re.compile(r"^http://127\.0\.0\.1:5173/(?!dex)"), timeout=20000)
    page.wait_for_load_state("networkidle")
    return page


__all__ = ["APP", "LOG", "OUT", "browser", "login", "note", "shot", "sync_playwright", "text"]
