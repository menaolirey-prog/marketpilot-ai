"""Uso: python scripts/e2e/prueba_integral.py (app local en 127.0.0.1:5173 con Dex de desarrollo).

Prueba integral reproducible en la empresa DEMO «Academia Aurora» (IA simulada, coste cero).

campaña → estrategia → contenido → corrección/aprobación (cuatro ojos) → pieza aprobada →
calendario (modo SIMULADOR, adaptador oficial contra el simulador) → consulta simulada por WhatsApp →
Agente de ventas (borrador) → CRM → cotización (cuatro ojos) → agenda → analítica.
Nada se publica ni se envía. Sesiones reales de Dex; llamadas a la API con el token de cada persona.
"""

import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from demo_lib import APP, browser, login, sync_playwright

OUT = Path(__file__).resolve().parents[2] / "docs" / "evidence" / "prueba-integral"
OUT.mkdir(parents=True, exist_ok=True)
results: list[tuple[str, bool, str]] = []


def ok(step: str, cond: bool, info: str = "") -> bool:
    results.append((step, bool(cond), info))
    print(("OK   " if cond else "FALLA") + f" {step} {info}"[:300], flush=True)
    return bool(cond)


with sync_playwright() as p:
    b = browser(p)
    sessions = {}
    for who in ("aurora-owner", "aurora-editor", "aurora-approver"):
        page = login(b, who)
        token: dict[str, str] = {}
        page.on(
            "request",
            lambda r, t=token: (
                t.setdefault("auth", r.headers.get("authorization", ""))
                if "/api/v1/" in r.url and r.headers.get("authorization")
                else None
            ),
        )
        page.get_by_role("navigation", name="Secciones").get_by_role(
            "button", name="Contenido"
        ).click()
        for _ in range(20):
            if token.get("auth"):
                break
            page.wait_for_timeout(500)
        sessions[who] = (page, token)
    owner_page, _ = sessions["aurora-owner"]
    me = owner_page.request.get(
        f"{APP}/api/v1/me", headers={"Authorization": sessions["aurora-owner"][1]["auth"]}
    ).json()
    tenant = next(t["id"] for t in me["tenants"] if "Aurora" in t["name"])

    def api(who: str, method: str, path: str, body: object = None) -> tuple[int, object]:
        page, token = sessions[who]
        headers = {"Authorization": token["auth"], "X-Tenant-Id": tenant}
        if body is not None:
            headers["Content-Type"] = "application/json"
        r = page.request.fetch(
            f"{APP}/api{path}",
            method=method,
            headers=headers,
            data=json.dumps(body) if body is not None else None,
            fail_on_status_code=False,
        )
        try:
            return r.status, r.json()
        except Exception:
            return r.status, r.body()

    def wait_state(cid: str, done: set[str], seconds: int = 120) -> dict:
        end = time.time() + seconds
        while True:
            _, c = api("aurora-editor", "GET", f"/v1/campaigns/{cid}")
            if c["state"] in done or time.time() > end:
                return c
            time.sleep(2)

    def command(who: str, cid: str, name: str, version: int) -> dict:
        status, body = api(
            who,
            "POST",
            f"/v1/campaigns/{cid}/commands",
            {"command": name, "expected_version": version},
        )
        ok(f"comando {name} ({who})", status == 200, str(status))
        return body["campaign"] if status == 200 else {}

    # 0. Presupuesto de IA del mes (proveedor simulado: coste cero)
    s, _ = api(
        "aurora-owner",
        "PUT",
        "/v1/llm/budget",
        {"limit_tokens": 200000, "limit_amount": "5", "currency": "USD", "hard_stop": True},
    )
    ok("0. Presupuesto de diciembre en la demo (IA simulada)", s == 200, str(s))

    # 1-3. Campaña, estrategia y contenido con aprobación de otra persona
    s, c = api(
        "aurora-editor",
        "POST",
        "/v1/campaigns",
        {
            "name": "Prueba integral de la plataforma",
            "objective": "Dar a conocer el curso de la academia",
            "audience": "Personas adultas interesadas en formarse",
            "channels": ["instagram", "facebook"],
            "budget_amount": "500.00",
            "budget_currency": "USD",
        },
    )
    ok("1. Campaña creada por la editora", s == 201, str(s))
    cid = c["id"]
    c = command("aurora-editor", cid, "SUBMIT_BRIEF", c["row_version"])
    c = wait_state(cid, {"ESTRATEGIA_EN_REVISION", "FALLIDA"})
    ok(
        "2. Estrategia generada (Strategy Agent)",
        c["state"] == "ESTRATEGIA_EN_REVISION",
        c["state"],
    )
    s, _ = api(
        "aurora-editor",
        "POST",
        f"/v1/campaigns/{cid}/commands",
        {"command": "APPROVE_STRATEGY", "expected_version": c["row_version"]},
    )
    ok("2b. La autora NO puede aprobar su estrategia", s == 403, str(s))
    c = command("aurora-approver", cid, "APPROVE_STRATEGY", c["row_version"])
    c = command("aurora-editor", cid, "START_CONTENT", c["row_version"])
    c = wait_state(cid, {"CONTENIDO_EN_REVISION", "CONTENIDO_BLOQUEADO", "FALLIDA"})
    ok(
        "3. Contenido generado y verificado contra la base de conocimiento",
        c["state"] in ("CONTENIDO_EN_REVISION", "CONTENIDO_BLOQUEADO"),
        c["state"],
    )
    if c["state"] == "CONTENIDO_BLOQUEADO":
        _, arts = api("aurora-editor", "GET", f"/v1/campaigns/{cid}/artifacts")
        content = next(a for a in arts["artifacts"] if a["kind"] == "content")
        bad = {f["piece_id"] for f in content["latest_check"]["findings"]}
        ok(
            "3b. El verificador bloqueó afirmaciones no autorizadas",
            bool(bad),
            f"piezas bloqueadas: {sorted(bad)}",
        )
        fixed = dict(content["body"])
        fixed["pieces"] = [x for x in fixed["pieces"] if x["id"] not in bad]
        s, r = api(
            "aurora-editor",
            "PUT",
            f"/v1/campaigns/{cid}/content",
            {"expected_version": c["row_version"], "body": fixed},
        )
        ok("3c. Corrección humana: se retiran las piezas bloqueadas", s == 200, str(s))
        c = command("aurora-editor", cid, "REVALIDATE", c["row_version"])
    c = command("aurora-approver", cid, "APPROVE_CONTENT", c["row_version"])
    ok(
        "4. Contenido aprobado por otra persona",
        c.get("state") == "CONTENIDO_APROBADO",
        str(c.get("state")),
    )
    _, arts = api("aurora-editor", "GET", f"/v1/campaigns/{cid}/artifacts")
    content = next(a for a in arts["artifacts"] if a["kind"] == "content" and a["active"])
    piece = next(
        (x for x in content["body"]["pieces"] if x["channel"] == "instagram"),
        content["body"]["pieces"][0],
    )

    # 5. Pieza visual aprobada
    _, kits = api("aurora-editor", "GET", "/v1/creative/brand-kits")
    ok(
        "5a. Kit de marca aprobado disponible",
        any(k["status"] == "aprobado" for k in kits),
        str(len(kits)),
    )
    s, r = api(
        "aurora-editor",
        "POST",
        "/v1/creative/renders",
        {"campaign_id": cid, "piece_ref": piece["id"], "format": "post_cuadrado"},
    )
    ok("5b. Pieza visual generada", s == 201, f"{s} {str(r)[:120]}")
    render = r["render_id"]
    s, _ = api("aurora-approver", "POST", f"/v1/creative/renders/{render}/approve")
    ok("5c. Pieza aprobada por otra persona", s == 200, str(s))

    # 6. Calendario en modo SIMULADOR con cuentas del simulador
    s, r = api("aurora-owner", "POST", "/v1/social/connections/simulated", {"provider": "meta"})
    ok("6a. Cuenta de Meta del simulador conectada (OAuth simulado)", s == 201, str(r))
    _, st = api("aurora-editor", "GET", "/v1/social/connections")
    ig = next(
        x["id"] for x in st["connections"] if x["kind"] == "instagram" and x["mode"] == "simulador"
    )
    s, r = api(
        "aurora-editor",
        "POST",
        "/v1/publications",
        {
            "render_id": render,
            "channel": "instagram",
            "scheduled_at": datetime.now(UTC).isoformat(),
            "mode": "SIMULADOR",
            "connection_id": ig,
        },
    )
    ok("6b. Publicación programada en el calendario (SIMULADOR)", s == 201, str(r))
    pid = r["id"]
    status = ""
    for _ in range(12):
        time.sleep(5)
        _, cal = api("aurora-editor", "GET", "/v1/publications")
        row = next(i for i in cal["items"] if i["id"] == pid)
        status = row["status"]
        if status not in ("programada", "enviando"):
            break
    ok(
        "6c. La cola la envió al simulador del contrato de Instagram",
        status == "publicada",
        f"{status} {row.get('external_ref')} {row.get('last_error')}",
    )

    # 7-8. Consulta simulada por WhatsApp, Agente de ventas en borrador y CRM
    s, r = api(
        "aurora-editor",
        "POST",
        "/v1/whatsapp/simulate",
        {
            "wa_id": "5215500000099",
            "name": "Cliente simulado",
            "body": "Hola, vi su publicación. ¿Cuánto cuesta el curso? Me parece algo caro, ¿podemos agendar una llamada?",
        },
    )
    ok(
        "7a. Consulta simulada recibida por el webhook firmado",
        s in (200, 201),
        f"{s} {str(r)[:120]}",
    )
    _, inbox = api("aurora-editor", "GET", "/v1/whatsapp/inbox")
    convo = next(x for x in inbox if x.get("wa_id") == "5215500000099")
    s, r = api("aurora-editor", "POST", f"/v1/whatsapp/conversations/{convo['id']}/draft")
    ok(
        "7b. Agente de ventas propone respuesta en BORRADOR (no se envía)",
        s == 200 and r.get("status") == "ok",
        str(r),
    )
    s, r = api("aurora-editor", "POST", f"/v1/crm/from-conversation/{convo['id']}")
    ok("8a. Conversación registrada en el CRM", s in (200, 201), str(r))
    contact, opp = r["contact_id"], r["opportunity_id"]
    _, card = api("aurora-editor", "GET", f"/v1/crm/contacts/{contact}")
    o = card["opportunities"][0]
    ok(
        "8b. Puntuación explicable y objeción detectada",
        bool(o["assessment"]["points"]) and bool(o["assessment"].get("objections")),
        f"{o['assessment']['score']}/100 · {[x[0] for x in o['assessment'].get('objections', [])]} · {o['assessment']['next_step'][:90]}",
    )

    # 9. Cotización (cuatro ojos), envío registrado por una persona y agenda
    s, q = api(
        "aurora-editor",
        "POST",
        "/v1/crm/quotes",
        {
            "opportunity_id": opp,
            "currency": "USD",
            "tax_rate": "16",
            "items": [
                {"description": "Curso (precio de prueba)", "unit_price": "100.00", "quantity": "1"}
            ],
        },
    )
    ok("9a. Cotización creada en borrador", s == 201, str(q))
    s, _ = api("aurora-editor", "POST", f"/v1/crm/quotes/{q['id']}/approve")
    ok("9b. La autora no puede aprobarla", s == 403, str(s))
    s, _ = api("aurora-approver", "POST", f"/v1/crm/quotes/{q['id']}/approve")
    ok("9c. Aprobada por otra persona", s == 200, str(s))
    pdf_page, pdf_tok = sessions["aurora-editor"]
    pdf = pdf_page.request.get(
        f"{APP}/api/v1/crm/quotes/{q['id']}/pdf",
        headers={"Authorization": pdf_tok["auth"], "X-Tenant-Id": tenant},
    )
    (OUT / "cotizacion.pdf").write_bytes(pdf.body())
    ok(
        "9d. PDF de la cotización",
        pdf.status == 200 and pdf.body()[:4] == b"%PDF",
        f"{len(pdf.body())} bytes",
    )
    s, _ = api(
        "aurora-editor",
        "POST",
        f"/v1/crm/quotes/{q['id']}/sent",
        {"channel": "correo", "note": "Prueba: nadie la envió de verdad"},
    )
    ok("9e. Envío registrado (MarketPilot no envía)", s == 200, str(s))
    _, slots = api("aurora-editor", "GET", "/v1/crm/agenda/slots?utc_offset_minutes=-360")
    start = datetime.fromisoformat(slots["slots"][0])
    s, _ = api(
        "aurora-editor",
        "POST",
        "/v1/crm/appointments",
        {
            "contact_id": contact,
            "opportunity_id": opp,
            "title": "Llamada de prueba",
            "kind": "llamada",
            "starts_at": start.isoformat(),
            "ends_at": (start + timedelta(minutes=30)).isoformat(),
        },
    )
    ok("9f. Cita en un horario libre de la agenda interna", s == 201, f"{s} {start.isoformat()}")

    # 10. Analítica: simulado separado de observado
    _, board = api(
        "aurora-viewer" if "aurora-viewer" in sessions else "aurora-owner",
        "GET",
        "/v1/analytics/commercial",
    )
    sim = board["embudo"]["simulado"]
    ok(
        "10a. El embudo simulado incluye la oportunidad en «propuesta»",
        sim["alcanzaron"]["propuesta"] >= 1,
        json.dumps(sim["alcanzaron"]),
    )
    ok(
        "10b. WhatsApp simulado contado aparte",
        board["whatsapp"]["simulado"]["por_canal"]["whatsapp"] >= 1,
        json.dumps(board["whatsapp"]["simulado"]["por_canal"]),
    )
    ok(
        "10c. Alcance en redes marcado como no disponible",
        any("Instagram" in u["metrica"] for u in board["no_disponible"]),
    )
    camp = next(x for x in board["campanas"] if x["id"] == cid)
    ok(
        "10d. La campaña muestra su pieza aprobada",
        camp["produccion"]["piezas_aprobadas"] >= 1,
        json.dumps(camp["produccion"]),
    )

    # Capturas de las pantallas nuevas
    page = sessions["aurora-owner"][0]
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.get_by_label("Empresa activa").select_option(label="Academia Aurora (demo)")
    nav = page.get_by_role("navigation", name="Secciones")
    for section, label, name in (
        ("Resultados", "Analítica", "analitica"),
        ("Clientes", "Agenda", "agenda"),
        ("Contenido", "Calendario", "calendario"),
        ("Configuración", "Integraciones", "integraciones"),
        ("Clientes", "CRM", "crm"),
    ):
        nav.get_by_role("button", name=section).click()
        page.get_by_role("navigation", name=section).get_by_role("button", name=label).click()
        page.wait_for_timeout(2500)
        page.screenshot(path=str(OUT / f"{name}.png"), full_page=True)
    ok("11. Pantallas sin errores de consola", not errors, str(errors[:3]))
    b.close()

passed = sum(r[1] for r in results)
(OUT / "resultado.json").write_text(
    json.dumps(
        {
            "fecha": datetime.now(UTC).isoformat(),
            "pasos": [{"paso": s, "ok": k, "detalle": i} for s, k, i in results],
        },
        ensure_ascii=False,
        indent=2,
    ),
    encoding="utf-8",
)
print(f"\n{passed}/{len(results)} pasos correctos")
