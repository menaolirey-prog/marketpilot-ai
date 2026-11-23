"""Verificación de JWT con JWKS local: firma, algoritmos, emisor, audiencia, tiempo y rotación.

Sin base de datos ni red. Los tokens y claves se generan en la propia prueba.
"""

import base64
import json
from typing import Any

import jwt
import pytest

from marketpilot.auth.jwks import JwksCache
from marketpilot.auth.tokens import AuthError, TokenVerifier

from .authkit import FakeClock, FakeIdp, FakeJwksFetcher, ec_key, oidc, rsa_key

ISSUER = "https://idp-a.example.invalid"
OTHER = "https://idp-b.example.invalid"


class Env:
    def __init__(self) -> None:
        self.idp = FakeIdp(ISSUER)
        self.idp.add_key("k1", rsa_key(slot=1), "RS256")
        self.idp.add_key("e1", ec_key(), "ES256")
        self.other = FakeIdp(OTHER, audience="otra-api")
        self.other.add_key("o1", rsa_key(slot=2), "RS256")
        self.fetcher = FakeJwksFetcher(self.idp, self.other)
        self.clock = FakeClock()
        self.cache = JwksCache(
            self.fetcher, clock=self.clock, ttl_seconds=600, min_refresh_interval=30
        )
        self.verifier = TokenVerifier(
            [oidc(self.idp), oidc(self.other)], self.cache, leeway_seconds=30
        )

    def reject(self, token: str, code: str) -> None:
        with pytest.raises(AuthError) as info:
            self.verifier.verify(token)
        assert info.value.code == code, info.value.code


@pytest.fixture
def env() -> Env:
    return Env()


def _b64(data: dict[str, Any]) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()


# ------------------------------------------------------------------ válidos
@pytest.mark.parametrize("kid", ["k1", "e1"])
def test_valid_rs256_and_es256_tokens_yield_the_issuer_subject_pair(env: Env, kid: str) -> None:
    identity = env.verifier.verify(env.idp.mint("persona-1", kid=kid))
    assert (identity.issuer, identity.subject) == (ISSUER, "persona-1")


def test_audience_list_containing_ours_is_accepted(env: Env) -> None:
    token = env.idp.mint("p", aud=["otra", env.idp.audience])
    assert env.verifier.verify(token).subject == "p"


def test_same_subject_from_two_issuers_are_different_identities(env: Env) -> None:
    a = env.verifier.verify(env.idp.mint("igual"))
    b = env.verifier.verify(env.other.mint("igual", aud="otra-api"))
    assert a != b and a.subject == b.subject


def test_tenant_role_or_org_claims_do_not_affect_the_identity(env: Env) -> None:
    token = env.idp.mint("p", extra={"tenant_id": "x", "role": "owner", "org": "y"})
    identity = env.verifier.verify(token)
    assert (identity.issuer, identity.subject) == (ISSUER, "p")


# ------------------------------------------------------------------ rechazos
def test_expired_tokens_are_rejected_but_small_clock_skew_is_tolerated(env: Env) -> None:
    env.reject(env.idp.mint("p", exp_in=-120), "expired")
    assert env.verifier.verify(env.idp.mint("p", exp_in=-10)).subject == "p"  # dentro del margen
    assert AuthError("expired").public_code == "token_expired"
    assert AuthError("signature").public_code == "invalid_token"


def test_not_yet_valid_and_future_issued_tokens_are_rejected(env: Env) -> None:
    env.reject(env.idp.mint("p", nbf_in=3600), "ImmatureSignatureError")
    env.reject(env.idp.mint("p", iat_in=3600), "ImmatureSignatureError")


def test_tampered_token_fails_signature_verification(env: Env) -> None:
    head, payload, sig = env.idp.mint("victima").split(".")
    forged = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    forged["sub"] = "administrador"
    env.reject(f"{head}.{_b64(forged)}.{sig}", "InvalidSignatureError")
    env.reject(f"{head}.{payload}.{sig[:-4]}AAAA", "InvalidSignatureError")


def test_token_signed_with_an_unknown_key_but_a_known_kid_is_rejected(env: Env) -> None:
    attacker = rsa_key(slot=99)
    env.reject(env.idp.mint("p", kid="k1", key=attacker), "InvalidSignatureError")


@pytest.mark.parametrize("alg", ["none", "HS256", "RS384", "PS256", "ES384"])
def test_disallowed_algorithms_are_rejected(env: Env, alg: str) -> None:
    header = {"alg": alg, "typ": "JWT", "kid": "k1"}
    payload = {"iss": ISSUER, "aud": env.idp.audience, "sub": "p", "exp": 9999999999}
    token = f"{_b64(header)}.{_b64(payload)}."
    if alg == "HS256":  # ataque clásico: firmar con HMAC usando la clave pública como secreto
        public_pem = (
            rsa_key(slot=1)
            .public_key()
            .public_bytes(
                encoding=__import__("cryptography").hazmat.primitives.serialization.Encoding.PEM,
                format=__import__(
                    "cryptography"
                ).hazmat.primitives.serialization.PublicFormat.SubjectPublicKeyInfo,
            )
        )
        import hashlib
        import hmac

        signing_input = f"{_b64(header)}.{_b64(payload)}".encode()
        sig = hmac.new(public_pem, signing_input, hashlib.sha256).digest()
        token = (
            f"{_b64(header)}.{_b64(payload)}.{base64.urlsafe_b64encode(sig).rstrip(b'=').decode()}"
        )
    elif alg != "none":
        token = f"{_b64(header)}.{_b64(payload)}.{base64.urlsafe_b64encode(b'x' * 64).rstrip(b'=').decode()}"
    env.reject(token, "algorithm")
    assert env.fetcher.calls == 0  # ni siquiera se consultó el JWKS


def test_algorithm_key_type_confusion_is_rejected(env: Env) -> None:
    """Cabecera ES256 apuntando a una clave RSA (o al revés): se rechaza antes de verificar."""
    token = jwt.encode(
        {"iss": ISSUER, "aud": env.idp.audience, "sub": "p", "exp": 9999999999},
        ec_key(),
        algorithm="ES256",
        headers={"kid": "k1"},  # k1 es RSA
    )
    env.reject(token, "key_type")


def test_wrong_issuer_audience_and_missing_required_claims(env: Env) -> None:
    env.reject(env.idp.mint("p", iss="https://desconocido.example.invalid"), "issuer")
    env.reject(env.idp.mint("p", iss=ISSUER + "/"), "issuer")  # comparación exacta
    env.reject(env.idp.mint("p", aud="otra-api"), "audience")
    env.reject(env.idp.mint("p", aud=["x", "y"]), "audience")
    env.reject(env.idp.mint("p", drop=("aud",)), "MissingRequiredClaimError")
    env.reject(env.idp.mint("p", drop=("exp",)), "MissingRequiredClaimError")
    env.reject(env.idp.mint("p", drop=("sub",)), "MissingRequiredClaimError")
    env.reject(env.idp.mint("p", drop=("iss",)), "issuer")
    # Token del emisor B no vale con la audiencia del emisor A (y viceversa).
    env.reject(env.other.mint("p", aud=env.idp.audience), "audience")


@pytest.mark.parametrize("subject", ["", None, "x" * 256, "a\nb", 123])
def test_invalid_subjects_are_rejected(env: Env, subject: Any) -> None:
    with pytest.raises(AuthError):
        env.verifier.verify(env.idp.mint(subject))


@pytest.mark.parametrize("header", ["jku", "jwk", "x5u", "x5c", "crit"])
def test_key_injection_headers_are_rejected(env: Env, header: str) -> None:
    value: Any = ["exp"] if header == "crit" else "https://atacante.example.invalid/jwks"
    # PyJWT ya rechaza `crit` desconocido al leer la cabecera; el resto lo rechaza nuestro verificador.
    env.reject(
        env.idp.mint("p", headers={header: value}), "malformed" if header == "crit" else "header"
    )


def test_malformed_missing_kid_and_oversized_tokens_are_rejected(env: Env) -> None:
    for token in ("", "abc", "a.b", "a.b.c.d", "x" * 9000):
        with pytest.raises(AuthError):
            env.verifier.verify(token)
    no_kid = jwt.encode(
        {"iss": ISSUER, "aud": env.idp.audience, "sub": "p", "exp": 9999999999},
        rsa_key(slot=1),
        algorithm="RS256",
    )
    env.reject(no_kid, "kid")
    env.reject(env.idp.mint("p", kid="k1", headers={"kid": ""}), "kid")


def test_weak_rsa_keys_published_in_the_jwks_are_ignored(env: Env) -> None:
    env.idp.add_key("debil", rsa_key(bits=1024), "RS256")
    env.reject(env.idp.mint("p", kid="debil"), "key")


# ------------------------------------------------------------------ rotación de claves
def test_rotation_new_key_is_picked_up_on_first_unknown_kid_but_refresh_is_rate_limited(
    env: Env,
) -> None:
    env.verifier.verify(env.idp.mint("p"))  # calienta la caché
    assert env.fetcher.calls == 1
    env.clock.advance(60)
    env.idp.add_key("k2", rsa_key(slot=3), "RS256")  # el IdP rota
    assert env.verifier.verify(env.idp.mint("p", kid="k2")).subject == "p"
    assert env.fetcher.calls == 2
    # Tokens con kids inventados no pueden forzar descargas continuas.
    before = env.fetcher.calls
    for i in range(20):
        env.reject(
            env.idp.mint("p", kid="k1", headers={"kid": f"fake-{i}"}, key=rsa_key(slot=1)), "key"
        )
    assert env.fetcher.calls - before <= 1
    env.clock.advance(31)
    with pytest.raises(AuthError):
        env.verifier.verify(
            env.idp.mint("p", kid="k1", headers={"kid": "otro"}, key=rsa_key(slot=1))
        )
    assert env.fetcher.calls - before <= 2


def test_retired_key_stops_being_accepted_after_the_cache_refreshes(env: Env) -> None:
    token = env.idp.mint("p", kid="k1")
    assert env.verifier.verify(token).subject == "p"
    del env.idp.keys["k1"]  # el IdP revoca la clave
    assert env.verifier.verify(token).subject == "p"  # aún dentro del TTL de la caché
    env.clock.advance(601)  # TTL vencido: se refresca
    env.reject(token, "key")


def test_idp_outage_keeps_known_keys_for_a_while_but_not_forever(env: Env) -> None:
    token = env.idp.mint("p", kid="k1")
    env.verifier.verify(token)
    env.fetcher.failing = True
    env.clock.advance(
        700
    )  # TTL vencido y el IdP no responde: se siguen usando las claves conocidas
    assert env.verifier.verify(token).subject == "p"
    env.clock.advance(86400)  # demasiado obsoleta
    env.reject(token, "key")


def test_unknown_issuer_never_triggers_a_jwks_download(env: Env) -> None:
    env.reject(env.idp.mint("p", iss="https://atacante.example.invalid"), "issuer")
    assert env.fetcher.calls == 0
