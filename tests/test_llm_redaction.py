"""Nothing that identifies a person by e-mail or phone leaves for a provider."""

import pytest

from marketpilot.llm.redact import redact_contacts


def test_contact_data_is_removed() -> None:
    text = "Contacto: www.example.invalid · ana.perez@example.invalid · WhatsApp +00 900 000 000."
    out = redact_contacts(text)
    assert "ana.perez" not in out and "900 000" not in out and "www.example.invalid" in out
    assert "123" not in redact_contacts("Teléfono: 123 456 789")


@pytest.mark.parametrize(
    "kept",
    [
        "13 semanas, 78 horas",
        "Precio: 1500.00 USD",
        "2026-11-28",
        "f8cc35a3-d8e1-4fb8-a224-94fa4fb74176",
        "https://example.invalid/programas/ia-estrategica",
        "7 módulos y 168 horas",
    ],
)
def test_figures_dates_ids_and_links_are_kept(kept: str) -> None:
    assert redact_contacts(kept) == kept
