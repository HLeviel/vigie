"""Compétences reconnues dans un texte (contrôle « Compétences » et « gaps », section 7).

Vocabulaire : compétences du CV de référence (réalisations, groupes), table de synonymes de
``match`` (``vigie.match.profile.SYNONYMS``, sans copie), noms de langues, et compétences
supplémentaires fournies par l'appelant (profil, ``gaps``). Une compétence est identifiée par sa
forme canonique. Les formes courtes ambiguës (``AI``, ``CI``, ``ML``, ``TS``, ``JS``) ne sont lues
que **en majuscules** : « j'ai » n'est pas une compétence.

Limite connue : une compétence absente de ce vocabulaire et écrite en minuscules n'est pas
reconnue ; le contrôle « Entités » attrape en revanche tout mot en majuscule absent de la source.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass

from vigie.career.skills import SYNONYMS, canonical_skill
from vigie.career.source import CvSource
from vigie.radar.normalize import strip_accents

# Langues : (forme canonique, variantes). Les noms de langue ne figurent pas dans la table de
# synonymes de `match` ; ils sont ici parce qu'une langue « ajoutée » est un cas d'invention.
LANGUAGES: tuple[tuple[str, ...], ...] = (
    ("anglais", "english"),
    ("francais", "french"),
    ("espagnol", "spanish"),
    ("allemand", "german"),
    ("italien", "italian"),
    ("portugais", "portuguese"),
    ("japonais", "japanese"),
    ("chinois", "chinese"),
    ("arabe", "arabic"),
    ("russe", "russian"),
    ("neerlandais", "dutch"),
    ("coreen", "korean"),
    ("polonais", "polish"),
)
_LANGUAGE_FORMS = {form: group[0] for group in LANGUAGES for form in group}
_AMBIGUOUS_SHORT = frozenset({"ai", "ci", "ml", "ts", "js"})  # lus seulement en majuscules


@dataclass(frozen=True)
class SkillMention:
    skill: str  # forme canonique
    start: int
    end: int


def _pattern(forms: Iterable[str]) -> re.Pattern[str]:
    ordered = sorted(set(forms), key=len, reverse=True)
    alternatives = "|".join(
        r"\s+".join(re.escape(part) for part in form.split()) for form in ordered
    )
    return re.compile(rf"(?<![\w/])(?:{alternatives})(?![\w/])", re.IGNORECASE)


class SkillVocabulary:
    def __init__(self, cv: CvSource, extra: Iterable[str] = ()) -> None:
        forms: dict[str, str] = dict(SYNONYMS)
        forms.update({canonical: canonical for canonical in set(SYNONYMS.values())})
        own = {
            canonical_skill(skill)
            for skill in (
                *(s for item in cv.achievements for s in item.skills),
                *(s for group in cv.skills_groups for s in group.items),
                *extra,
            )
            if skill.strip()
        }
        forms.update({skill: skill for skill in own})
        forms.update(_LANGUAGE_FORMS)
        self._forms = forms
        self._long = _pattern(f for f in forms if f not in _AMBIGUOUS_SHORT)
        short = sorted(form.upper() for form in _AMBIGUOUS_SHORT if form in forms)
        self._short = (
            re.compile(r"(?<![\w/])(" + "|".join(short) + r")(?![\w/])") if short else None
        )

    def canonical(self, form: str) -> str | None:
        return self._forms.get(canonical_skill(form))

    def mentions(self, text: str) -> list[SkillMention]:
        prepared = strip_accents(text)  # longueur préservée : les positions valent pour `text`
        found: list[SkillMention] = []
        for match in self._long.finditer(prepared):
            form = re.sub(r"\s+", " ", match.group(0).lower())
            found.append(SkillMention(self._forms[form], match.start(), match.end()))
        if self._short is not None:
            for match in self._short.finditer(prepared):
                skill = self._forms[match.group(0).lower()]
                found.append(SkillMention(skill, match.start(), match.end()))
        return sorted(found, key=lambda m: m.start)

    def skills_in(self, text: str) -> frozenset[str]:
        return frozenset(m.skill for m in self.mentions(text))

    def mask(self, text: str) -> str:
        """Texte où chaque compétence reconnue est remplacée par des espaces (même longueur)."""
        chars = list(strip_accents(text))
        for mention in self.mentions(text):
            chars[mention.start : mention.end] = " " * (mention.end - mention.start)
        return "".join(chars)
