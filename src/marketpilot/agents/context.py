"""Contexto de los agentes: SOLO información autorizada de la KB del tenant y el brief de la campaña.

Se construye en SQL desde las versiones registradas en la instantánea de la campaña que siguen
autorizadas (vista `kb_authorized`); nada pendiente, vencido ni de otra empresa puede entrar.
"""

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import Connection, text


@dataclass(frozen=True)
class KbFact:
    version_id: str
    entry_id: str
    kind: str  # business_profile | product | service
    key: str
    version_no: int
    title: str
    description: str
    price_amount: Decimal | None
    price_currency: str | None
    features: tuple[str, ...]
    conditions: str
    key_dates: tuple[tuple[str, str], ...]  # (etiqueta, AAAA-MM-DD)
    valid_until: datetime | None
    tone: str = ""
    value_proposition: str = ""
    target_audience: str = ""
    authorized_links: tuple[str, ...] = ()
    restrictions: tuple[str, ...] = ()

    def text_corpus(self) -> str:
        """Texto respaldado por esta versión (para comprobar frases literales)."""
        parts = [self.title, self.description, self.conditions, *self.features, self.value_proposition,
                 self.target_audience, self.tone, *(f"{label} {d}" for label, d in self.key_dates)]  # fmt: skip
        if self.price_amount is not None:
            parts.append(f"{self.price_amount} {self.price_currency or ''}")
        return " \n".join(p for p in parts if p)

    def as_prompt_data(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "kb_version_id": self.version_id,
            "tipo": self.kind,
            "titulo": self.title,
            "descripcion": self.description,
        }
        if self.price_amount is not None:
            data["precio"] = f"{self.price_amount} {self.price_currency}"
        if self.features:
            data["caracteristicas"] = list(self.features)
        if self.conditions:
            data["condiciones"] = self.conditions
        if self.key_dates:
            data["fechas"] = [{"etiqueta": label, "fecha": d} for label, d in self.key_dates]
        if self.valid_until:
            data["vigente_hasta"] = self.valid_until.date().isoformat()
        if self.kind == "business_profile":
            data.update(
                {
                    "tono": self.tone,
                    "propuesta_de_valor": self.value_proposition,
                    "publico": self.target_audience,
                    "enlaces_autorizados": list(self.authorized_links),
                    "restricciones": list(self.restrictions),
                }
            )
        return data


@dataclass(frozen=True)
class CampaignBrief:
    campaign_id: str
    name: str
    objective: str
    audience: str
    channels: tuple[str, ...]
    budget_amount: Decimal | None
    budget_currency: str | None
    feedback: tuple[str, ...] = ()

    def as_prompt_data(self) -> dict[str, Any]:
        return {
            "nombre": self.name,
            "objetivo": self.objective,
            "audiencia": self.audience,
            "canales": list(self.channels),
            "presupuesto": None
            if self.budget_amount is None
            else f"{self.budget_amount} {self.budget_currency}",
            "comentarios_de_revision": list(self.feedback),
        }


@dataclass(frozen=True)
class AgentContext:
    brief: CampaignBrief
    facts: tuple[KbFact, ...]
    snapshot_no: int
    strategy: dict[str, Any] | None = None  # estrategia APROBADA (para el agente de contenido)
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def profile(self) -> KbFact | None:
        return next((f for f in self.facts if f.kind == "business_profile"), None)

    @property
    def fact_ids(self) -> frozenset[str]:
        return frozenset(f.version_id for f in self.facts)


_FACTS_SQL = text(
    "SELECT a.version_id, a.entry_id, a.kind, a.key, a.version_no, a.title, a.description, a.content, "
    "a.price_amount, a.price_currency, a.key_dates, a.valid_until FROM kb_authorized a "
    "JOIN campaign_kb_refs r ON r.version_id = a.version_id AND r.campaign_id = :c AND r.snapshot_no = :n "
    "ORDER BY a.kind, a.key"
)


def _fact(r: Any) -> KbFact:
    content = r.content or {}
    return KbFact(
        version_id=str(r.version_id),
        entry_id=str(r.entry_id),
        kind=r.kind,
        key=r.key,
        version_no=r.version_no,
        title=r.title,
        description=r.description or "",
        price_amount=r.price_amount,
        price_currency=r.price_currency,
        features=tuple(content.get("features", [])),
        conditions=content.get("conditions", "") or "",
        key_dates=tuple((d.get("label", ""), d.get("date", "")) for d in (r.key_dates or [])),
        valid_until=r.valid_until,
        tone=content.get("tone", "") or "",
        value_proposition=content.get("value_proposition", "") or "",
        target_audience=content.get("target_audience", "") or "",
        authorized_links=tuple(content.get("authorized_links", [])),
        restrictions=tuple(content.get("commercial_restrictions", [])),
    )


def load_facts(conn: Connection, campaign_id: uuid.UUID, snapshot_no: int) -> tuple[KbFact, ...]:
    """Versiones de la instantánea que SIGUEN autorizadas ahora (filtro en SQL)."""
    return tuple(_fact(r) for r in conn.execute(_FACTS_SQL, {"c": campaign_id, "n": snapshot_no}))


_TENANT_FACTS_SQL = text(
    "SELECT a.version_id, a.entry_id, a.kind, a.key, a.version_no, a.title, a.description, a.content, "
    "a.price_amount, a.price_currency, a.key_dates, a.valid_until FROM kb_authorized a ORDER BY a.kind, a.key"
)


def load_tenant_facts(conn: Connection) -> tuple[KbFact, ...]:
    """Toda la KB AUTORIZADA y vigente de la empresa de la transacción (RLS por empresa)."""
    return tuple(_fact(r) for r in conn.execute(_TENANT_FACTS_SQL))
