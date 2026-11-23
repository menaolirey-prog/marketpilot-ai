"""Fase G: el arnés de evaluación usa el MISMO corpus ficticio para todos los proveedores y nunca
llama a la red sin autorización explícita (`--allow-network`, política habilitada y clave)."""

import pytest

from marketpilot.evaluation import run as evaluation
from marketpilot.evaluation.scenarios import scenarios


def test_corpus_covers_the_five_sectors_with_fictitious_data_only() -> None:
    items = scenarios()
    assert [s.key for s in items] == ["educacion", "inmobiliaria", "ecommerce", "servicios", "b2b"]
    for s in items:
        assert s.context.profile is not None
        assert all(link.endswith(".invalid") for link in s.context.profile.authorized_links)
        assert all("ficti" in f.title.lower() for f in s.context.facts)


def test_simulated_evaluation_is_complete_and_valid() -> None:
    results = evaluation.evaluate("mock", scenarios(), None)
    assert len(results) == 10
    assert all(r.json_valid and r.rules_ok and r.error is None for r in results)
    assert all(r.channels_covered == 1.0 for r in results)
    assert sum(r.blocked_claims for r in results) == 0  # el simulador solo copia datos de la KB


def test_real_providers_are_reported_as_pending_without_explicit_authorization(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("no debe haber llamadas a la red")

    monkeypatch.setattr("marketpilot.llm.http.post_json", forbidden)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    assert evaluation.main(["--providers", "mock,groq,gemini"]) == 0
    out = capsys.readouterr().out
    assert "**groq**: pendiente" in out and "**gemini**: pendiente" in out
    assert evaluation.main(["--providers", "groq", "--allow-network"]) == 0
    assert "pendiente" in capsys.readouterr().out  # sin política confirmada ni clave
