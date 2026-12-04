"""Trend research: SSRF protection, parsing, counting of evidence, isolation and drafts (no network)."""
# ruff: noqa: F811

import io
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import Engine

from marketpilot.agents import critic
from marketpilot.agents.schemas import CarouselSlide
from marketpilot.creative import voice
from marketpilot.db.rls_audit import audit_all
from marketpilot.trends import analysis, feeds

from .test_auth_api import Caller, Cast, admin, call, cast, client, detail, fetcher, idp  # noqa: F401
from .test_campaigns import world  # noqa: F401
from .test_kb_api import approved, team  # noqa: F401
from .test_voice import _slides, fake_synth

NOW = datetime.now(UTC)
RSS = """<rss><channel>
<item><title>Agentes para automatizar &lt;b&gt;procesos&lt;/b&gt;</title><link>https://a.example/1</link>
<pubDate>{date}</pubDate><description>&lt;p&gt;Texto&lt;/p&gt;</description></item>
<item><title>Sin fecha</title><link>https://a.example/2</link></item>
<item><title>Inseguro</title><link>javascript:alert(1)</link><pubDate>{date}</pubDate></item>
</channel></rss>"""
KB = [("Automatización empresarial", "Automatización de procesos")]


def _rss() -> bytes:
    return RSS.format(date=NOW.strftime("%a, %d %b %Y %H:%M:%S +0000")).encode()


def public(host: str) -> list[str]:
    return ["93.184.215.14"]


@pytest.mark.parametrize(
    "url",
    ["http://a.example/f", "https://a.example:8443/f", "https://u:p@a.example/f", "file:///etc/passwd",
     "https:///x", "https://a.example/ x"],
)  # fmt: skip
def test_addresses_that_are_not_plain_https_are_refused(url: str) -> None:
    with pytest.raises(feeds.FeedError, match="feed_url_invalid"):
        feeds.check_url(url, public)


@pytest.mark.parametrize(
    "ip",
    ["127.0.0.1", "10.0.0.5", "172.18.0.3", "192.168.1.1", "169.254.169.254", "::1", "fd00::1",
     "::ffff:10.0.0.1", "0.0.0.0", "100.64.0.1", "224.0.0.1"],  # noqa: S104
)  # fmt: skip
def test_hosts_that_resolve_to_anything_internal_are_refused(ip: str) -> None:
    with pytest.raises(feeds.FeedError, match="feed_host_not_public"):
        feeds.check_url("https://a.example/f", lambda h: ["93.184.215.14", ip])


class Reply:
    def __init__(self, status: int, headers: dict[str, str], body: bytes = b"") -> None:
        self.status, self._headers, self._body = status, headers, io.BytesIO(body)

    def getheader(self, name: str, default: str = "") -> str:
        return self._headers.get(name, default)

    def read(self, amount: int) -> bytes:
        return self._body.read(amount)


def test_redirects_are_checked_again_and_limited() -> None:
    def to(location: str) -> Any:
        return lambda *_: nullcontext(Reply(302, {"Location": location}))

    def resolve(host: str) -> list[str]:
        return ["10.0.0.1"] if "intranet" in host else public(host)

    with pytest.raises(feeds.FeedError, match="feed_host_not_public"):
        feeds.fetch("https://a.example/f", resolve, to("https://intranet.example/"))
    with pytest.raises(feeds.FeedError, match="feed_url_invalid"):
        feeds.fetch("https://a.example/f", resolve, to("http://a.example/"))
    with pytest.raises(feeds.FeedError, match="feed_too_many_redirects"):
        feeds.fetch("https://a.example/f", resolve, to("https://a.example/f"))


def test_the_request_goes_to_the_checked_address_with_limits() -> None:
    seen: list[tuple[str, str, str]] = []

    def answer(kind: str, body: bytes) -> Any:
        def reply(*target: str) -> Any:
            seen.append((target[0], target[1], target[2]))
            return nullcontext(Reply(200, {"Content-Type": kind}, body))

        return reply

    ok = feeds.fetch("https://a.example/f?x=1", public, answer("application/rss+xml", _rss()))
    assert ok == _rss() and seen == [("a.example", "93.184.215.14", "/f?x=1")]
    with pytest.raises(feeds.FeedError, match="feed_content_type"):
        feeds.fetch("https://a.example/f", public, answer("text/html", b"x"))
    with pytest.raises(feeds.FeedError, match="feed_too_large"):
        feeds.fetch("https://a.example/f", public, answer("text/xml", b"x" * (feeds.MAX_BYTES + 1)))


def test_parsing_keeps_only_dated_https_items_as_plain_text_and_refuses_dtd() -> None:
    (entry,) = feeds.parse(_rss())
    assert entry.title == "Agentes para automatizar procesos" and entry.summary == "Texto"
    atom = (
        b'<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>T</title>'
        b'<link href="https://b.example/x"/><updated>2026-11-01T10:00:00Z</updated></entry></feed>'
    )
    assert feeds.parse(atom)[0].url == "https://b.example/x"
    with pytest.raises(feeds.FeedError, match="feed_unsafe_xml"):
        feeds.parse(b'<!DOCTYPE x [<!ENTITY a "b">]><rss/>')


def _item(n: int, host: str, title: str = "", days: int = 1) -> dict[str, Any]:
    return {
        "title": title or f"Agentes que automatizan tareas {n}", "url": f"https://{host}/{n}",
        "summary": "", "published_at": NOW - timedelta(days=days), "fetched_at": NOW, "source": host,
    }  # fmt: skip


def test_signal_level_is_counted_from_independent_sites_and_needs_an_authorised_service() -> None:
    one = analysis.opportunities([_item(1, "a.example"), _item(2, "a.example")], KB, NOW)
    assert one[0]["signal"] == "noticia aislada" and one[0]["confidence"] == "baja"
    many = [_item(i, f"{h}.example") for i, h in enumerate("abca")]
    assert analysis.opportunities(many, KB, NOW)[0]["confidence"] == "alta"
    assert analysis.opportunities(many, [("Panadería", "Pan artesanal")], NOW) == []
    assert analysis.opportunities([_item(1, "a.example", days=90)], KB, NOW) == []
    noise = [
        _item(1, "a.example", "Robots que automatizan la colada"),
        _item(2, "b.example", "Agentic benchmark"),
    ]
    assert analysis.opportunities(noise, KB, NOW) == []
    people = [("Capacitación", "Capacitación en IA")]
    assert (
        analysis.opportunities(
            [_item(3, "a.example", "Why your fine-tuning job is slow")], people, NOW
        )
        == []
    )
    same = [_item(i, f"{h}.example", "El mismo titular de agentes") for i, h in enumerate("abcd")]
    assert analysis.opportunities(same, KB, NOW)[0]["items"] == 1  # syndicated copies count once


def test_relevance_is_scored_from_the_offer_not_from_how_many_sites_repeat_it() -> None:
    offer = [
        ("Capacitación en IA para docentes", "Talleres prácticos para escuelas"),
        ("Automatización empresarial", "Revisión de procesos; también capacitación al equipo"),
    ]
    loud = [
        _item(i, f"{h}.example", f"Agentes que automatizan tareas {i}")
        for i, h in enumerate("abcdef")
    ]
    quiet = [_item(9, "z.example", "Docentes y escuelas: capacitación en IA para el aula")]
    found = {o["key"]: o for o in analysis.opportunities([*loud, *quiet], offer, NOW)}
    assert found["automatizacion"]["confidence"] == "alta"  # many sites
    assert found["formacion"]["confidence"] == "baja"  # one site
    assert (
        found["formacion"]["relevance_detail"]["score"]
        > found["automatizacion"]["relevance_detail"]["score"]
    )
    assert found["formacion"]["relevance"] == "alta"
    assert analysis.opportunities([*loud, *quiet], offer, NOW)[0]["key"] == "formacion"
    reasons = [p["reason"] for p in found["formacion"]["relevance_detail"]["points"]]
    assert any("docentes" in r.lower() for r in reasons) and all(
        p["points"] > 0 for p in found["formacion"]["relevance_detail"]["points"]
    )
    one_site = analysis.relevance(analysis.TOPICS[0], offer, ["Agentes"])
    many_sites = analysis.relevance(analysis.TOPICS[0], offer, ["Agentes"] * 50)
    assert one_site == many_sites


def test_reel_script_uses_only_approved_sentences_and_paragraphs_never_vanish() -> None:
    slides = [
        CarouselSlide.model_validate({"role": s.role, "headline": s.headline, "body": s.body})
        for s in _slides()
    ]
    script = critic.reel_script(slides, "Conozca más")
    assert len(script) == 5 and "Usos ilustrativos, no proyectos ejecutados." in script[2]

    def plan(lines: list[str]) -> voice.Narration:
        return voice.plan(
            _slides(), [True] * 5, voice.DEFAULT_VOICE, synth=fake_synth(0.2), script=lines
        )

    assert any(ln.caption for ln in plan(script).scenes[2].lines)
    closing = [*script[:4], script[4] + " Conozca más en https://www.ciia-2.com/"]
    shown = " ".join(ln.text for sc in plan(closing).scenes for ln in sc.lines if ln.caption)
    assert "punto com" not in shown and "Lo repetitivo" not in shown and "El alcance" in shown
    other = [*script[:2], "Posibilidades según el caso.", *script[3:]]
    assert not any(ln.caption for ln in plan(other).scenes[2].lines)  # paragraph stays on screen


def test_generic_openings_lose_against_concrete_questions() -> None:
    generic = critic.score("Descubra nuestras soluciones de vanguardia para usted y su gran equipo")
    assert critic.score("¿Qué proceso se repite?")[0] > 0
    assert critic.score("¿Qué pasos repetidos conviene revisar?")[0] > generic[0]


@pytest.mark.integration
def test_feed_flow_opportunity_draft_and_isolation(
    call: Caller, world: Cast, admin: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    approved(call, world.t1, "Automatización ficticia de procesos")
    monkeypatch.setattr(feeds, "fetch", lambda url: _rss())
    monkeypatch.setattr(feeds, "check_url", lambda url: ("a.example", "93.184.215.14", "/f"))

    def post(who: str, path: str, body: Any = None, tenant: Any = world.t1) -> Any:
        return call("POST", f"/v1/trends{path}", who, tenant, json=body)

    feed = {"title": "Fuente ficticia", "url": "https://a.example/f"}
    assert post("viewer1", "/feeds", feed).status_code == 403
    made = post("editor1", "/feeds", feed)
    assert made.status_code == 201, made.text
    assert detail(post("editor1", "/feeds", feed)) == "feed_exists"
    first = post("editor1", "/refresh").json()
    assert first["results"] == [{"feed": "Fuente ficticia", "status": "ok", "new_items": 1}]
    assert post("editor1", "/refresh").json()["checked"] == 0  # its interval has not passed
    found = call("GET", "/v1/trends/opportunities", "viewer1", world.t1).json()
    assert "automatizacion" in {o["key"] for o in found}
    assert post("viewer1", "/drafts", {"key": "automatizacion"}).status_code == 403
    draft = post("editor1", "/drafts", {"key": "automatizacion"})
    assert draft.status_code == 201, draft.text
    cid = draft.json()["campaign_id"]
    again = post("editor1", "/drafts", {"key": "automatizacion"}).json()
    assert again == {"campaign_id": cid, "replayed": True}
    assert call("GET", f"/v1/campaigns/{cid}", "viewer1", world.t1).json()["state"] == "BORRADOR"
    assert call("GET", "/v1/trends/feeds", "other2", world.t2).json() == []
    assert call("GET", "/v1/trends/opportunities", "other2", world.t2).json() == []
    change = {"active": False, "every_hours": 24}
    other = post("other2", f"/feeds/{made.json()['id']}", change, tenant=world.t2)
    assert other.status_code == 404
    assert post("editor1", f"/feeds/{made.json()['id']}", change).status_code == 200
    with admin.connect() as conn:
        assert audit_all(conn) == []
