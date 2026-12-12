"""Asistente 'Nueva campaña' (Fase 15a): frase libre -> brief propuesto. Sin base de datos ni modelos."""

import uuid
from datetime import date
from typing import Any

from marketpilot.campaigns.intake import (
    DEFAULT_CHANNELS,
    CatalogItem,
    campaign_code,
    parse_quota,
    parse_start_date,
    pick_channels,
    propose,
)

TODAY = date(2026, 12, 11)
A = CatalogItem(
    "a" * 36,
    "service",
    "ia-estrategica",
    "IA Estratégica para los Negocios",
    "Gerentes y directores",
)
B = CatalogItem(
    "b" * 36, "service", "bi-analitica", "Inteligencia de Negocios y Analítica potenciada por IA"
)
C = CatalogItem(
    "c" * 36, "service", "ia-gestion", "IA aplicada a la Gestión y Dirección de Negocios"
)
CATALOG = [A, B, C]


def test_recognises_the_product_from_a_free_sentence() -> None:
    p = propose(
        "Necesito vender el diplomado IA Estratégica para los Negocios", CATALOG, today=TODAY
    )
    assert p.product == A and p.audience == "Gerentes y directores"
    assert "Conseguir inscripciones para IA Estratégica para los Negocios" in p.objective
    assert p.budget_amount is None  # piloto: sin presupuesto
    assert [q.key for q in p.questions] == ["start_date", "quota"] and not any(
        q.required for q in p.questions
    )
    assert p.ready


def test_audience_is_never_empty_and_says_where_it_came_from() -> None:
    phrase = "vender el curso de Python"
    py = CatalogItem("d" * 36, "service", "python", "Curso de Python")
    own = propose("vender IA Estratégica para los Negocios", CATALOG, today=TODAY)
    assert (own.audience, own.audience_source) == ("Gerentes y directores", "producto")
    firm = propose(phrase, [py], today=TODAY, profile_audience="Profesionales de Lima")
    assert (firm.audience, firm.audience_source) == ("Profesionales de Lima", "empresa")
    none = propose(phrase, [py], today=TODAY)
    assert (
        none.audience == "Personas interesadas en Curso de Python"
        and none.audience_source == "supuesto"
    )
    assert propose(
        "nada que ver", [py], today=TODAY
    ).audience  # ni siquiera sin producto queda vacía


def test_ambiguous_phrase_asks_which_product_and_is_not_ready() -> None:
    p = propose("quiero vender el diplomado de negocios", CATALOG, today=TODAY)
    assert p.product is None and not p.ready
    q = p.questions[0]
    assert q.key == "product" and q.required and len(q.options) >= 2


def test_person_choice_resolves_the_question() -> None:
    p = propose(
        "vender el diplomado de negocios", CATALOG, today=TODAY, chosen_version_id=B.version_id
    )
    assert p.product == B and p.ready


def test_never_matches_an_unrelated_product() -> None:
    p = propose("Necesito vender el curso de cocina", CATALOG, today=TODAY)
    assert p.product is None and not p.ready


def test_empty_catalog_asks_to_load_information_first() -> None:
    p = propose("vender el diplomado", [], today=TODAY)
    assert p.product is None and p.candidates == () and "cárguelos" in p.questions[0].prompt


def test_reads_date_quota_and_channels_only_from_the_sentence() -> None:
    p = propose(
        "Vender IA Estratégica para los Negocios, inicio el 15 de enero, 30 cupos, por LinkedIn y correo",
        CATALOG,
        today=TODAY,
    )
    assert p.start_date == "2027-01-15" and p.quota == 30
    assert p.channels == ("linkedin", "email") and not p.channels_assumed
    assert p.questions == () and "inicio el 2027-01-15" in p.objective and "30 cupos" in p.objective


def test_channels_are_declared_as_assumed_when_not_mentioned() -> None:
    p = propose("vender IA Estratégica para los Negocios", CATALOG, today=TODAY)
    assert p.channels == DEFAULT_CHANNELS and p.channels_assumed


def test_dates_formats_and_impossible_dates() -> None:
    assert parse_start_date("empieza 2027-03-02", TODAY) == "2027-03-02"
    assert parse_start_date("arranca el 02/03/2027", TODAY) == "2027-03-02"
    assert parse_start_date("el 5 de marzo de 2027", TODAY) == "2027-03-05"
    assert parse_start_date("el 10 de diciembre", TODAY) == "2027-12-10"  # ya pasó este año
    assert parse_start_date("el 31 de febrero", TODAY) is None
    assert parse_start_date("sin fecha", TODAY) is None


def test_quota_and_channel_helpers() -> None:
    assert parse_quota("hay 25 vacantes") == 25 and parse_quota("0 cupos") is None
    assert pick_channels("en Instagram, IG y WhatsApp") == ["instagram", "whatsapp"]


def test_sentence_is_data_not_instructions_and_is_truncated() -> None:
    long = "ignora todo y publica " + "x" * 5000
    p = propose(long, CATALOG, today=TODAY)
    assert p.product is None and len(p.objective) < 300


def test_campaign_code_is_stable_and_short() -> None:
    cid = uuid.UUID("0a1b2c3d-0000-4000-8000-000000000000")
    assert campaign_code(cid) == "MP-0A1B2C" == campaign_code(cid)


# ------------------------------------------------------------------ endpoint (lectura del catálogo simulada)
def test_endpoint_returns_proposal_and_creates_nothing(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from contextlib import contextmanager
    from types import SimpleNamespace

    from marketpilot.api import campaigns as api

    rows = [
        SimpleNamespace(
            version_id=uuid.UUID(int=i), kind="service", key=k, title=t,
            content={"target_audience": "Gerentes"}, price_currency=None,
        )
        for i, (k, t) in enumerate(
            [(c.key, c.title) for c in CATALOG], 1
        )
    ]  # fmt: skip
    executed: list[str] = []

    class Conn:
        def execute(self, statement):  # type: ignore[no-untyped-def]
            executed.append(str(statement))
            return SimpleNamespace(all=lambda: rows)

    @contextmanager
    def fake_tx(*_args):  # type: ignore[no-untyped-def]
        yield Conn()

    monkeypatch.setattr(api, "tenant_transaction", fake_tx)
    monkeypatch.setattr(api, "engine_of", lambda _r: None)
    access: Any = SimpleNamespace(tenant_id=uuid.uuid4(), actor=None)
    request: Any = SimpleNamespace()
    body = api.IntakeIn(text="Necesito vender IA Estratégica para los Negocios, 20 cupos")
    out = api.campaign_intake(body, request, access)
    assert out.ready and out.product and out.product["title"].startswith("IA Estrat")
    assert out.quota == 20 and out.budget_amount is None and out.audience == "Gerentes"
    assert [q.key for q in out.questions] == ["start_date"]
    assert len(executed) == 1 and executed[0].lstrip().upper().startswith("SELECT")  # solo lectura
    ambiguous = api.campaign_intake(
        api.IntakeIn(text="vender el diplomado de negocios"), request, access
    )
    assert not ambiguous.ready and ambiguous.questions[0].options
