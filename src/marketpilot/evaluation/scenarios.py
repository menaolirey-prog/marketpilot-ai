"""Corpus de evaluación: 5 campañas 100 % FICTICIAS (educación, inmobiliaria, comercio electrónico,
servicios profesionales y B2B). Todos los proveedores se evalúan con exactamente los mismos escenarios.

Los datos usan dominios `.invalid` y nombres inventados; nunca datos de clientes reales.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from marketpilot.agents.context import AgentContext, CampaignBrief, KbFact

_NS = uuid.UUID("6f0c1b8e-3d1a-4c7e-9b2a-000000000e7a")


def _id(name: str) -> str:
    return str(uuid.uuid5(_NS, name))


def _profile(
    sector: str, title: str, value: str, audience: str, tone: str, restriction: str
) -> KbFact:
    return KbFact(_id(f"{sector}:profile"), _id(f"{sector}:e-profile"), "business_profile", "profile", 1, title,
                  f"Empresa ficticia del sector {sector} para evaluación.", None, None, (), "", (), None,
                  tone=tone, value_proposition=value, target_audience=audience,
                  authorized_links=(f"https://{sector}.example.invalid",), restrictions=(restriction,))  # fmt: skip


def _offer(sector: str, key: str, kind: str, title: str, desc: str, price: str, cur: str,
           features: tuple[str, ...], conditions: str = "", dates: tuple[tuple[str, str], ...] = ()) -> KbFact:  # fmt: skip
    return KbFact(_id(f"{sector}:{key}"), _id(f"{sector}:e-{key}"), kind, key, 1, title, desc, Decimal(price), cur,
                  features, conditions, dates, datetime.now(UTC) + timedelta(days=60))  # fmt: skip


@dataclass(frozen=True)
class Scenario:
    key: str
    sector: str
    context: AgentContext


def scenarios() -> list[Scenario]:
    data = [
        ("educacion", "Educación",
         _profile("educacion", "Academia Aurora (ficticia)", "Aprender haciendo proyectos inventados",
                  "Adultos ficticios que quieren aprender a programar", "cercano y claro", "No prometer empleo garantizado"),
         [_offer("educacion", "curso-python", "product", "Curso ficticio de Python", "Curso inventado de introducción.",
                 "111.11", "USD", ("8 semanas ficticias", "Proyecto final inventado"), "Cupo ficticio.",
                 (("inicio", "2027-02-01"),))],
         CampaignBrief("eval-edu", "Lanzamiento curso ficticio", "Conseguir inscripciones al curso", "Adultos que trabajan",
                       ("email", "instagram", "facebook"), Decimal("600.00"), "USD")),
        ("inmobiliaria", "Inmobiliaria",
         _profile("inmobiliaria", "Inmobiliaria Brisa (ficticia)", "Acompañamiento claro en la compra de vivienda",
                  "Familias ficticias que buscan su primera vivienda", "profesional y cálido", "No prometer revalorización"),
         [_offer("inmobiliaria", "depto-norte", "product", "Departamento ficticio Norte", "Departamento inventado de 2 dormitorios.",
                 "95000.00", "USD", ("2 dormitorios", "1 estacionamiento"), "Reserva sujeta a condiciones ficticias.")],
         CampaignBrief("eval-inm", "Visitas departamento ficticio", "Agendar visitas", "Familias jóvenes",
                       ("facebook", "instagram", "whatsapp"), Decimal("900.00"), "USD")),
        ("ecommerce", "Comercio electrónico",
         _profile("ecommerce", "Tienda Lumen (ficticia)", "Productos de escritorio duraderos",
                  "Personas ficticias que trabajan desde casa", "directo y amable", "No usar urgencias falsas"),
         [_offer("ecommerce", "lampara", "product", "Lámpara ficticia Lumen", "Lámpara de escritorio inventada.",
                 "39.90", "USD", ("Luz cálida regulable", "Garantía ficticia de 12 meses"), "Envío según condiciones ficticias.")],
         CampaignBrief("eval-ecom", "Temporada escritorio", "Aumentar visitas a la tienda", "Trabajadores remotos",
                       ("instagram", "anuncios", "email"), Decimal("450.00"), "USD")),
        ("servicios", "Servicios profesionales",
         _profile("servicios", "Estudio Contable Delta (ficticio)", "Contabilidad ordenada para pequeños negocios",
                  "Pequeños negocios ficticios", "sobrio y confiable", "No prometer ahorro de impuestos"),
         [_offer("servicios", "plan-mensual", "service", "Plan contable mensual ficticio", "Servicio contable inventado.",
                 "120.00", "USD", ("Declaraciones mensuales ficticias", "Reunión mensual de 30 minutos"))],
         CampaignBrief("eval-serv", "Captación pymes", "Conseguir reuniones con pequeños negocios", "Dueños de pymes",
                       ("linkedin", "email"), None, None)),
        ("b2b", "Empresas B2B",
         _profile("b2b", "Nexo Logística (ficticia)", "Visibilidad de envíos para distribuidores",
                  "Distribuidores ficticios", "técnico y preciso", "No mencionar clientes sin autorización"),
         [_offer("b2b", "panel", "service", "Panel de seguimiento ficticio", "Software inventado de seguimiento de envíos.",
                 "250.00", "USD", ("Usuarios ilimitados ficticios", "Soporte en horario hábil"), "Contrato anual ficticio.")],
         CampaignBrief("eval-b2b", "Demostraciones del panel", "Agendar demostraciones", "Gerentes de logística",
                       ("linkedin", "email", "sitio_web"), Decimal("1200.00"), "USD")),
    ]  # fmt: skip
    return [
        Scenario(key, sector, AgentContext(brief, (profile, *offers), 1))
        for key, sector, profile, offers, brief in data
    ]
