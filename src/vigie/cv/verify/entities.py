"""Entités d'un texte (contrôle « Entités », section 7).

Un mot en majuscule qui n'ouvre pas une phrase (nom d'organisation, de produit, d'école ou de
lieu) doit figurer dans la source citée. Les compétences reconnues sont retirées au préalable :
elles relèvent du contrôle « Compétences » (« LLM » pour « grand modèle de langage »). Les mots
isolés d'une lettre type (« Madame », « Monsieur »…) sont tolérés.

Limite connue : un nom propre écrit en minuscules, ou en tête de phrase sans autre signe, n'est pas
détecté.
"""

import re

from vigie.cv.verify.skills import SkillVocabulary
from vigie.radar.normalize import strip_accents

_WORD = re.compile(r"[^\W\d_][\w]*")
_ALNUM = re.compile(r"[^\W_]+")
_SENTENCE_END = ".!?:;\n"
_OPENERS = " \t\"'«»“”([-–•*"
_GENERIC = frozenset(
    "madame monsieur mesdames messieurs bonjour bonsoir cordialement dear sir madam regards "
    "sincerely".split()
)


def tokens(text: str) -> frozenset[str]:
    """Mots du texte, sans accents ni casse (vocabulaire d'une source)."""
    return frozenset(strip_accents(t).lower() for t in _ALNUM.findall(text))


def _starts_sentence(text: str, position: int) -> bool:
    index = position - 1
    while index >= 0 and text[index] in _OPENERS:
        index -= 1
    return index < 0 or text[index] in _SENTENCE_END


def unknown_entities(text: str, allowed: frozenset[str], vocabulary: SkillVocabulary) -> list[str]:
    """Mots en majuscule du texte absents des mots autorisés (source), dans l'ordre d'apparition."""
    masked = vocabulary.mask(text)
    rejected: list[str] = []
    for match in _WORD.finditer(masked):
        word = match.group(0)
        if not word[0].isupper() or len(word) == 1:
            continue
        simple = word[1:] == word[1:].lower()
        if simple and _starts_sentence(masked, match.start()):
            continue
        normalized = word.lower()
        if normalized in _GENERIC or normalized in allowed or word in rejected:
            continue
        rejected.append(word)
    return rejected
