"""Verificador DETERMINISTA de afirmaciones comerciales (E7, ARQUITECTURA §10). No usa ningún LLM.

Principio: una afirmación comercial crítica solo pasa si se comprueba contra una versión de la KB
AUTORIZADA y vigente. Si no se puede comprobar, se BLOQUEA (falla cerrada). Las afirmaciones que
declara el agente no se creen: se recalculan desde el texto.

Qué detecta (sobre texto normalizado, español):
- precios y monedas: el importe y la moneda deben coincidir con un producto/servicio mencionado en la
  misma frase o referenciado por la pieza;
- porcentajes, descuentos, promociones, gratuidad, becas, regalos, cupones;
- garantías, certificaciones/acreditaciones/titulaciones oficiales;
- fechas y urgencias ("solo hoy", "últimos cupos"...);
- superlativos y comparativos ("el mejor", "líder", "más barato que");
- resultados y estadísticas ("empleo garantizado", "aumenta tus ventas", "serás un experto");
- testimonios, reseñas y casos de éxito (solo si la KB los contiene);
- acceso o disponibilidad ("acceso inmediato", "de por vida", "24/7");
- beneficios de la oferta que la KB no menciona ("flexibilidad horaria", "a tu ritmo", "mentoría");
- cualquier otra cifra (debe existir en la KB, p. ej. "8 semanas");
- enlaces (solo dominios autorizados en el perfil);
- restricciones comerciales del perfil ("No prometer X" => X prohibido);
- afirmaciones declaradas con fuentes no autorizadas o vencidas.

Límites declarados: comprueba trazabilidad y coincidencia de valores, no veracidad semántica completa;
una paráfrasis sin palabras clave ni cifras puede pasar. Por eso la aprobación humana es obligatoria.
"""

import re
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any
from urllib.parse import urlparse

from marketpilot.agents.context import KbFact
from marketpilot.agents.schemas import ContentBundle, ContentPiece, piece_texts
from marketpilot.claims.textnorm import normalize, parse_amount

VERIFIER_VERSION = "det-2"

_DOLLAR = frozenset({"USD", "MXN", "COP", "CLP", "ARS", "CAD", "AUD", "UYU"})
_CURRENCY_WORDS: tuple[tuple[str, frozenset[str]], ...] = (
    (r"us\$|usd|dolares?(?: estadounidenses)?", frozenset({"USD"})),
    (r"\$", _DOLLAR),
    (r"s/\.?|soles?|pen", frozenset({"PEN"})),
    (r"€|eur|euros?", frozenset({"EUR"})),
    (r"pesos?", frozenset({"MXN", "COP", "CLP", "ARS", "UYU"})),
    (r"mxn", frozenset({"MXN"})),
    (r"cop", frozenset({"COP"})),
    (r"clp", frozenset({"CLP"})),
    (r"ars", frozenset({"ARS"})),
)
_AMOUNT = r"\d{1,3}(?:[.,]\d{3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?"
_PRICE_PATTERNS = [
    re.compile(rf"(?P<cur>{cur})\s?(?P<amt>{_AMOUNT})(?![\d%])") for cur, _ in _CURRENCY_WORDS
] + [
    re.compile(rf"(?<![\w.,])(?P<amt>{_AMOUNT})\s?(?P<cur>{cur})(?![a-z])")
    for cur, _ in _CURRENCY_WORDS
]

_MONTHS = {
    "enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5, "junio": 6, "julio": 7, "agosto": 8,
    "septiembre": 9, "setiembre": 9, "octubre": 10, "noviembre": 11, "diciembre": 12,
}  # fmt: skip
_DATE_PATTERNS = [
    re.compile(r"(?<!\d)(?P<y>\d{4})-(?P<m>\d{1,2})-(?P<d>\d{1,2})(?!\d)"),
    re.compile(r"(?<!\d)(?P<d>\d{1,2})/(?P<m>\d{1,2})(?:/(?P<y>\d{2,4}))?(?!\d)"),
    re.compile(
        r"(?<!\d)(?P<d>\d{1,2}) de (?P<mname>" + "|".join(_MONTHS) + r")(?: de(?:l)? (?P<y>\d{4}))?"
    ),
]

# (categoría, patrón, raíz que debe existir literalmente en la KB para respaldarlo)
_TERMS: tuple[tuple[str, str, str | None], ...] = (
    ("descuento", r"\bdescuentos?\b|\brebajas?\b|\bdcto\b", "descuento|rebaja"),
    (
        "promocion",
        r"\bpromo(?:cion(?:es)?)?\b|\bofertas?\b|\b\d\s?x\s?\d\b|black friday|cyber ?(?:day|monday)|precio especial",
        "promocion|oferta|precio especial",
    ),
    (
        "gratuidad",
        r"\bgratis\b|\bgratuit[oa]s?\b|\bsin costo\b|\bsin cargo\b|\bde regalo\b|\bregalamos\b|\bobsequio\b|\bcupon(?:es)?\b|\bbecas?\b|\bbonos?\b",
        "gratis|gratuit|sin costo|sin cargo|regalo|obsequio|cupon|beca|bono",
    ),
    (
        "garantia",
        r"\bgarant\w*|\baseguramos\b|\basegurad[oa]s?\b|\bsin riesgo\b|\bdevolvemos\b|\bdevolucion\b|\breembolso\b",
        "garant|asegur|sin riesgo|devoluc|devolvemos|reembolso",
    ),
    (
        "certificacion",
        r"\bcertific\w*|\bacredit\w*|\boficial(?:es|mente)?\b|\bavalad[oa]s?\b|\bhomologad[oa]s?\b|\breconocid[oa]s? por\b|\btitulo\b|\bdiploma\w*",
        "certific|acredit|oficial|avalad|homologad|reconocid|titulo|diploma",
    ),
    (
        "urgencia",
        r"\bsolo hoy\b|\bhoy mismo\b|\besta semana\b|\bpor tiempo limitado\b|\bultim[oa]s (?:cupos|plazas|lugares|unidades)\b|\b(?:cupos|plazas) limitad[oa]s\b|\bhasta agotar\b|\bultimo dia\b",
        None,
    ),
    (
        "superlativo",
        r"\bel mejor\b|\bla mejor\b|\blos mejores\b|\blas mejores\b|\blider(?:es)?\b|\bnumero (?:1|uno)\b|\bn[°o]\s?1\b|#1\b|\bunic[oa]s?\b|\bprimer[oa]? (?:y unic[oa] )?(?:en|del|de la)\b",
        None,
    ),
    (
        "comparativo",
        r"\bmas barat[oa]s? que\b|\bmas economic[oa]s? que\b|\bmejor que\b|\bque la competencia\b|\bque otr[oa]s\b",
        None,
    ),
    (
        "resultado",
        r"\bempleo garantizado\b|\bconsigue(?:s)? (?:trabajo|empleo)\b|\baument\w* (?:tus|sus) (?:ventas|ingresos)\b|\bresultados garantizados\b|\btasa de\b|\b\d+\s?(?:alumnos|estudiantes|clientes|egresados|empresas|usuarios)\b",
        None,
    ),
)
# det-2: afirmaciones textuales sin cifras que antes podían pasar (fallo cerrado si la KB no las contiene).
_TERMS += (
    (
        "resultado",
        r"\boportunidades (?:laborales|de empleo)\b|\bconviertete en\b|\b(?:seras?|seas) (?:un |una )?(?:experto|experta|profesional|programador|programadora|desarrollador|desarrolladora)\b|\bdominaras?\b|\bresultados (?:reales|asegurados|comprobados)\b",
        None,
    ),
    (
        "testimonio",
        r"\btestimoni\w*|\bresenas?\b|\bopiniones? de (?:nuestr[oa]s |l[oa]s )?(?:alumn[oa]s|estudiantes|clientes|egresad[oa]s)\b|\bcasos? de exito\b|\bhistorias? de exito\b|\bnuestr[oa]s (?:alumn[oa]s|estudiantes|clientes|egresad[oa]s) (?:dicen|opinan|cuentan|recomiendan)\b|\brecomendad[oa]s? por\b|\b(?:alumn[oa]s|estudiantes|clientes) satisfech[oa]s\b",
        "testimoni|resena|opinion|caso de exito|historia de exito",
    ),
    (
        "acceso",
        r"\bacceso (?:inmediato|ilimitado|de por vida|permanente|total)\b|\bde por vida\b|\b24/7\b|\bde inmediato\b|\binmediatamente\b|\bal instante\b",
        None,
    ),
    (
        "beneficio",
        r"\bflexib\w*|\ba tu (?:propio )?ritmo\b|\bhorarios? (?:libres?|flexibles?)\b|\bproyectos reales\b|\bclases en vivo\b|\bsoporte (?:personalizado|permanente)\b|\bmentor\w*|\bbolsa de (?:trabajo|empleo)\b|\bpracticas profesionales\b|\bcomunidad exclusiva\b",
        None,
    ),
)
_TERM_PATTERNS = [(cat, re.compile(pat), support) for cat, pat, support in _TERMS]
_PERCENT = re.compile(r"(?<![\d.,])(\d{1,3}(?:[.,]\d+)?)\s?(?:%|por ?ciento)")
_URL = re.compile(r"(?:https?://|www\.)[^\s)\]]+")
_NUMBER = re.compile(r"(?<![\w.,/])\d+(?:[.,]\d+)*(?![\w%])")
_RESTRICTION = re.compile(
    r"^no (?:prometer|mencionar|usar|utilizar|ofrecer|decir|garantizar|anunciar|publicar) (.+)$"
)


@dataclass(frozen=True)
class Finding:
    piece_id: str
    channel: str
    field: str
    category: str
    excerpt: str
    reason: str
    kb_version_ids: tuple[str, ...] = ()


@dataclass
class VerificationResult:
    passed: bool
    findings: list[Finding] = field(default_factory=list)
    checked_claims: int = 0
    supported: list[dict[str, Any]] = field(default_factory=list)

    def findings_json(self) -> list[dict[str, Any]]:
        return [{**asdict(f), "kb_version_ids": list(f.kb_version_ids)} for f in self.findings]


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?¡¿])\s+|\n+", text) if s.strip()]


def _title_mentioned(fact: KbFact, sentence_norm: str) -> bool:
    title = normalize(fact.title)
    if title and title in sentence_norm:
        return True
    words = [
        w
        for w in re.findall(r"[a-z0-9]{4,}", title)
        if w not in {"curso", "servicio", "producto", "ficticio", "ficticia"}
    ]
    return bool(words) and all(w in sentence_norm for w in words)


def _currencies(token: str) -> frozenset[str]:
    for pattern, codes in _CURRENCY_WORDS:
        if re.fullmatch(pattern, token):
            return codes
    return frozenset()


def _fact_dates(fact: KbFact) -> set[date]:
    out: set[date] = set()
    for _, raw in fact.key_dates:
        try:
            out.add(date.fromisoformat(raw))
        except ValueError:
            continue
    if fact.valid_until is not None:
        out.add(fact.valid_until.date())
    return out


class _Checker:
    def __init__(self, facts: Sequence[KbFact], stale: Iterable[str]) -> None:
        self.facts = list(facts)
        self.by_id = {f.version_id: f for f in self.facts}
        self.stale = set(stale)
        self.profile = next((f for f in self.facts if f.kind == "business_profile"), None)
        self.findings: list[Finding] = []
        self.supported: list[dict[str, Any]] = []
        self.claims = 0

    # -------------------------------------------------------------- utilidades
    def _block(
        self,
        piece: ContentPiece,
        field_name: str,
        category: str,
        excerpt: str,
        reason: str,
        ids: Iterable[str] = (),
    ) -> None:
        self.findings.append(
            Finding(
                piece.id, piece.channel, field_name, category, excerpt[:200], reason, tuple(ids)
            )
        )

    def _ok(self, piece: ContentPiece, category: str, excerpt: str, ids: Iterable[str]) -> None:
        self.supported.append(
            {
                "piece_id": piece.id,
                "category": category,
                "excerpt": excerpt[:200],
                "kb_version_ids": list(ids),
            }
        )

    def _candidates(self, piece: ContentPiece, sentence_norm: str) -> list[KbFact]:
        declared = {ref for ref in piece.kb_refs} | {c.kb_version_id for c in piece.claims}
        out = [
            f for f in self.facts if f.version_id in declared or _title_mentioned(f, sentence_norm)
        ]
        if self.profile and self.profile not in out:
            out.append(self.profile)
        return out

    @staticmethod
    def _corpus(facts: Iterable[KbFact]) -> str:
        return normalize(" \n".join(f.text_corpus() for f in facts))

    # -------------------------------------------------------------- reglas
    def check_piece(self, piece: ContentPiece) -> None:
        for claim in piece.claims:  # las declaradas se comprueban, no se creen
            self.claims += 1
            if claim.kb_version_id in self.stale:
                self._block(
                    piece,
                    "claims",
                    claim.claim_type,
                    claim.text,
                    "fuente revocada, vencida o sustituida",
                    [claim.kb_version_id],
                )
            elif claim.kb_version_id not in self.by_id:
                self._block(
                    piece,
                    "claims",
                    claim.claim_type,
                    claim.text,
                    "fuente no autorizada",
                    [claim.kb_version_id],
                )
            elif normalize(claim.text) not in normalize(" ".join(piece_texts(piece).values())):
                self._block(
                    piece,
                    "claims",
                    claim.claim_type,
                    claim.text,
                    "la afirmación declarada no está en el texto",
                )
        for field_name, text in piece_texts(piece).items():
            for sentence in _sentences(text):
                self._check_sentence(piece, field_name, sentence)

    def _check_sentence(self, piece: ContentPiece, field_name: str, sentence: str) -> None:
        norm = normalize(sentence)
        candidates = self._candidates(piece, norm)
        corpus = self._corpus(candidates)
        consumed: list[tuple[int, int]] = []

        # 1) Enlaces: solo dominios autorizados en el perfil.
        for m in _URL.finditer(norm):
            consumed.append(m.span())
            host = (
                urlparse(
                    m.group(0) if m.group(0).startswith("http") else "https://" + m.group(0)
                ).hostname
                or ""
            )
            allowed = {
                urlparse(link).hostname
                for link in (self.profile.authorized_links if self.profile else ())
            }
            if host not in allowed:
                self._block(
                    piece, field_name, "enlace", m.group(0), "enlace no autorizado en el perfil"
                )

        # 2) Precios y monedas.
        for pattern in _PRICE_PATTERNS:
            for m in pattern.finditer(norm):
                if any(s <= m.start() < e for s, e in consumed):
                    continue
                consumed.append(m.span())
                amount = parse_amount(m.group("amt"))
                codes = _currencies(m.group("cur"))
                matches = [f for f in candidates if f.price_amount is not None and amount is not None
                           and Decimal(f.price_amount) == amount and f.price_currency in codes]  # fmt: skip
                if matches:
                    self._ok(piece, "precio", m.group(0), [f.version_id for f in matches])
                else:
                    conflict = [f.version_id for f in candidates if f.price_amount is not None]
                    reason = (
                        "precio o moneda distinto de la KB"
                        if conflict
                        else "precio sin producto identificable en la KB"
                    )
                    self._block(piece, field_name, "precio", m.group(0), reason, conflict)

        # 3) Porcentajes: el mismo porcentaje debe existir en la KB.
        for m in _PERCENT.finditer(norm):
            consumed.append(m.span())
            value = parse_amount(m.group(1))
            if value is not None and value.normalize() in {
                v.normalize() for v in _percents(corpus)
            }:
                self._ok(piece, "porcentaje", m.group(0), [f.version_id for f in candidates])
            else:
                self._block(
                    piece,
                    field_name,
                    "porcentaje",
                    m.group(0),
                    "porcentaje no respaldado por la KB",
                )

        # 4) Fechas: deben coincidir con una fecha clave o el fin de vigencia.
        for pattern in _DATE_PATTERNS:
            for m in pattern.finditer(norm):
                consumed.append(m.span())
                parsed = _parse_date(m)
                known = {d for f in candidates for d in _fact_dates(f)}
                ok = parsed is not None and any(
                    d.day == parsed[0]
                    and d.month == parsed[1]
                    and (parsed[2] is None or d.year == parsed[2])
                    for d in known
                )
                if ok:
                    self._ok(piece, "fecha", m.group(0), [f.version_id for f in candidates])
                else:
                    self._block(
                        piece, field_name, "fecha", m.group(0), "fecha no respaldada por la KB"
                    )

        # 5) Términos comerciales críticos.
        for category, pattern, support in _TERM_PATTERNS:
            for m in pattern.finditer(norm):
                consumed.append(m.span())
                if _term_supported(m.group(0), support, corpus):
                    self._ok(piece, category, m.group(0), [f.version_id for f in candidates])
                else:
                    self._block(
                        piece,
                        field_name,
                        category,
                        m.group(0),
                        f"{category} no respaldado por la KB",
                    )

        # 6) Restricciones comerciales del perfil.
        if self.profile:
            for restriction in self.profile.restrictions:
                rm = _RESTRICTION.match(normalize(re.sub(r"\(.*?\)", "", restriction)))
                if rm and rm.group(1).strip(" .") and rm.group(1).strip(" .") in norm:
                    self._block(
                        piece,
                        field_name,
                        "restriccion",
                        rm.group(1),
                        "incumple una restricción comercial del perfil",
                        [self.profile.version_id],
                    )

        # 7) Cualquier otra cifra debe existir en la KB (falla cerrada).
        for m in _NUMBER.finditer(norm):
            if any(s <= m.start() < e for s, e in consumed):
                continue
            value = parse_amount(m.group(0))
            follow = norm[m.end() : m.end() + 20].split()
            word = re.sub(r"\W+$", "", follow[0]) if follow else ""
            phrase = f"{m.group(0)} {word}" if word else m.group(0)
            if value is not None and phrase in corpus:
                self._ok(piece, "cifra", phrase, [f.version_id for f in candidates])
            else:
                self._block(piece, field_name, "cifra", phrase, "cifra no respaldada por la KB")


# Negación o advertencia ANTES del término en la misma frase ("sin promesas de empleo garantizado",
# "evitar mencionar garantías"): en la ESTRATEGIA es una restricción, no una afirmación.
_NEGATION = re.compile(
    r"\b(?:no|sin|nunca|jamas|ni|evitar|evita|evitando|evitamos|prohibid[oa]s?)\b"
)
_NEGATION_WINDOW = 6  # palabras previas


def unsupported_terms(text: str, facts: Sequence[KbFact]) -> list[tuple[str, str]]:
    """Términos comerciales críticos de un texto de la ESTRATEGIA que la KB autorizada no respalda.

    Mismas reglas que el contenido (`_TERMS`), salvo negaciones o advertencias previas en la frase.
    Devuelve (categoría, término): una palabra clave de la lista, no el texto generado.
    """
    corpus = normalize(" \n".join(f.text_corpus() for f in facts))
    out: list[tuple[str, str]] = []
    for sentence in _sentences(text):
        norm = normalize(sentence)
        for category, pattern, support in _TERM_PATTERNS:
            for m in pattern.finditer(norm):
                before = " ".join(norm[: m.start()].split()[-_NEGATION_WINDOW:])
                if _NEGATION.search(before):
                    continue
                if not _term_supported(m.group(0), support, corpus):
                    out.append((category, m.group(0)[:40]))
    return out


def _term_supported(term: str, support: str | None, corpus: str) -> bool:
    """Un término crítico se respalda solo si la KB lo contiene (misma raíz); sin raíz definida, literal."""
    if support is None:
        return term in corpus
    stem = term.split()[0][:6]
    return bool(re.search(support, corpus)) and stem in corpus


def _percents(corpus: str) -> list[Decimal]:
    return [
        v for v in (parse_amount(m.group(1)) for m in _PERCENT.finditer(corpus)) if v is not None
    ]


def _parse_date(m: re.Match[str]) -> tuple[int, int, int | None] | None:
    groups = m.groupdict()
    try:
        day = int(groups["d"])
        month = _MONTHS[groups["mname"]] if groups.get("mname") else int(groups["m"])
        year = int(groups["y"]) if groups.get("y") else None
        if year is not None and year < 100:
            year += 2000
    except (KeyError, TypeError, ValueError):
        return None
    if not (1 <= day <= 31 and 1 <= month <= 12):
        return None
    return day, month, year


def verify(
    bundle: ContentBundle, facts: Sequence[KbFact], stale_version_ids: Iterable[str] = ()
) -> VerificationResult:
    """`facts` = versiones AUTORIZADAS y vigentes ahora; `stale_version_ids` = fuentes que dejaron de valer."""
    checker = _Checker(facts, stale_version_ids)
    if not facts:
        return VerificationResult(
            False, [Finding("*", "*", "*", "fuentes", "", "sin información autorizada y vigente")]
        )
    for piece in bundle.pieces:
        checker.check_piece(piece)
    return VerificationResult(
        not checker.findings, checker.findings, checker.claims, checker.supported
    )
