"""Nombres, années et durées d'un texte (contrôles « Chiffres » et « Dates », section 7).

Les nombres sont comparés par **valeur** après normalisation : ``40 000`` (espace normale ou
insécable), ``40000``, ``40k`` et ``40,000`` valent tous 40 000 ; ``1,5`` vaut ``1.5`` ; ``x3``,
``3x`` et « divisé par 3 » valent 3 ; ``30 %`` vaut 30. Un séparateur suivi de trois chiffres
(``1,500``) est ambigu (1,5 ou 1 500) : le nombre porte alors les deux valeurs, et il est accepté
si l'une d'elles figure dans la source.

Limites connues : les nombres écrits en lettres ne sont reconnus que pour les valeurs simples
(``deux`` à ``seize``, dizaines, ``cent``, ``mille``, ``million`` et leurs équivalents anglais) ;
« un » et « une » ne sont jamais lus comme un nombre ; les composés (« vingt-trois ») ne sont pas
assemblés.
"""

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from vigie.radar.normalize import strip_accents

_SPACE = r"[    ]"
_GROUP_SPACE = rf"\d{{1,3}}(?:{_SPACE}\d{{3}}(?!\d))+(?:[.,]\d+)?"
_GROUP_SEP = r"\d{1,3}(?:[.,]\d{3}(?!\d))+(?:[.,]\d+)?"
_PLAIN = r"\d+(?:[.,]\d+)?"
_NUMBER = re.compile(
    rf"(?<!\d)(?P<digits>{_GROUP_SPACE}|{_GROUP_SEP}|{_PLAIN})(?:(?P<suffix>[kK]|M)(?![^\W\d_]|\d))?"
)

_WORD_VALUES: dict[str, int] = {
    **{w: v for v, w in enumerate("deux trois quatre cinq six sept huit neuf dix".split(), 2)},
    **{w: v for v, w in enumerate("onze douze treize quatorze quinze seize".split(), 11)},
    "vingt": 20,
    "trente": 30,
    "quarante": 40,
    "cinquante": 50,
    "soixante": 60,
    "cent": 100,
    "cents": 100,
    "mille": 1000,
    "million": 1_000_000,
    "millions": 1_000_000,
    **{w: v for v, w in enumerate("two three four five six seven eight nine ten".split(), 2)},
    **{w: v for v, w in enumerate("eleven twelve thirteen fourteen fifteen sixteen".split(), 11)},
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "fifty": 50,
    "sixty": 60,
    "hundred": 100,
    "thousand": 1000,
}
_WORDS = "|".join(sorted(_WORD_VALUES, key=len, reverse=True))
_WORD_NUMBER = re.compile(rf"(?<![^\W\d_])(?P<word>{_WORDS})(?![^\W\d_])", re.IGNORECASE)
_PERCENT_WORDS = re.compile(r"pour\s+cent|per\s*cent", re.IGNORECASE)
_DURATION = re.compile(
    rf"(?<![\d.,])(?P<n>\d+(?:[.,]\d+)?|{_WORDS})\s*\+?\s*-?\s*"
    r"(?P<unit>ans?|annees?|mois|years?|months?|yrs?)(?![^\W\d_])",
    re.IGNORECASE,
)
_MONTH_UNITS = {"mois", "month", "months"}


@dataclass(frozen=True)
class NumberToken:
    raw: str  # tel qu'écrit dans le texte (sert d'élément de rejet)
    values: frozenset[Decimal]
    year: bool  # entier de quatre chiffres entre 1900 et 2100 : traité par le contrôle « Dates »
    start: int
    end: int


@dataclass(frozen=True)
class DurationToken:
    raw: str
    months: Decimal
    start: int
    end: int


def _prepare(text: str) -> str:
    """Sans accents (les espaces insécables deviennent des espaces) ; longueur préservée."""
    return strip_accents(text)


def _decimal(text: str) -> Decimal:
    try:
        return Decimal(text)
    except InvalidOperation:  # pragma: no cover - les motifs garantissent des chiffres
        return Decimal(0)


def _values(digits: str) -> frozenset[Decimal]:
    """Valeurs possibles d'une suite de chiffres avec séparateurs."""
    compact = re.sub(_SPACE, "", digits)
    separators = [char for char in compact if char in ".,"]
    if not separators:
        return frozenset({_decimal(compact)})
    if len(set(separators)) > 1:  # ``1.234,56`` ou ``1,234.56`` : le dernier est décimal
        last = max(compact.rfind("."), compact.rfind(","))
        grouping = "." if compact[last] == "," else ","
        integer = compact[:last].replace(grouping, "")
        return frozenset({_decimal(f"{integer}.{compact[last + 1 :]}")})
    if len(separators) > 1:  # ``1.000.000`` : séparateurs de milliers
        return frozenset({_decimal(re.sub(r"[.,]", "", compact))})
    integer, fraction = re.split(r"[.,]", compact)
    decimal = _decimal(f"{integer}.{fraction}")
    if len(fraction) == 3 and 1 <= len(integer) <= 3 and integer != "0":
        return frozenset({decimal, _decimal(integer + fraction)})
    return frozenset({decimal})


def _word_value(word: str) -> Decimal:
    return Decimal(_WORD_VALUES[word.lower()])


def duration_tokens(text: str) -> list[DurationToken]:
    prepared = _prepare(text)
    tokens = []
    for match in _DURATION.finditer(prepared):
        raw_n = match.group("n")
        value = _word_value(raw_n) if raw_n.isalpha() else _values(raw_n)
        number = value if isinstance(value, Decimal) else min(value)
        unit = match.group("unit").lower()
        months = number if unit in _MONTH_UNITS else number * 12
        tokens.append(DurationToken(match.group(0), months, match.start(), match.end()))
    return tokens


def number_tokens(text: str, *, skip_durations: bool = True) -> list[NumberToken]:
    """Nombres du texte ; ceux qui font partie d'une durée (« 10 ans ») sont laissés au contrôle
    des durées lorsque ``skip_durations`` est vrai."""
    prepared = _prepare(text)
    covered = [(d.start, d.end) for d in duration_tokens(text)] if skip_durations else []

    def inside(start: int, end: int) -> bool:
        return any(a <= start and end <= b for a, b in covered)

    tokens: list[NumberToken] = []
    for match in _NUMBER.finditer(prepared):
        if inside(match.start(), match.end()):
            continue
        digits, suffix = match.group("digits"), match.group("suffix")
        values = _values(digits)
        if suffix:
            factor = Decimal(1000 if suffix in "kK" else 1_000_000)
            values = frozenset(v * factor for v in values)
        is_year = (
            suffix is None
            and re.fullmatch(r"\d{4}", digits) is not None
            and 1900 <= int(digits) <= 2100
        )
        tokens.append(NumberToken(match.group(0), values, is_year, match.start(), match.end()))
    phrase_free = _PERCENT_WORDS.sub(lambda m: " " * len(m.group(0)), prepared)
    for word in _WORD_NUMBER.finditer(phrase_free):
        if inside(word.start(), word.end()):
            continue
        value = frozenset({_word_value(word.group("word"))})
        tokens.append(NumberToken(word.group(0), value, False, word.start(), word.end()))
    return sorted(tokens, key=lambda token: token.start)


def all_values(text: str) -> frozenset[Decimal]:
    """Toutes les valeurs numériques du texte, durées et années comprises (côté source)."""
    found: set[Decimal] = set()
    for token in number_tokens(text, skip_durations=False):
        found |= token.values
    return frozenset(found)


def all_months(text: str) -> frozenset[Decimal]:
    return frozenset(token.months for token in duration_tokens(text))
