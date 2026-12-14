"""Compétences : normalisation et table de synonymes (commune à ``match`` et à ``cv``).

La table de synonymes sert à la correspondance lexicale ; toutes les formes sont déjà normalisées
(minuscules, sans accents). Une modification de la table incrémente ``SYNONYMS_VERSION``.
"""

from typing import Annotated

from pydantic import AfterValidator

from vigie.radar.normalize import normalize_spaces, strip_accents

# Chaque ligne donne une forme canonique, puis ses variantes.
SYNONYMS_VERSION = 1
_SYNONYM_GROUPS: tuple[tuple[str, ...], ...] = (
    ("machine learning", "ml", "apprentissage automatique"),
    ("large language model", "llm", "llms"),
    ("amazon web services", "aws"),
    ("google cloud platform", "gcp"),
    ("intelligence artificielle", "ia", "ai"),
    ("natural language processing", "nlp", "traitement du langage naturel"),
    ("retrieval augmented generation", "rag"),
    ("kubernetes", "k8s"),
    ("javascript", "js"),
    ("typescript", "ts"),
    ("postgresql", "postgres"),
    ("continuous integration", "ci/cd", "ci cd"),
)
SYNONYMS: dict[str, str] = {variant: group[0] for group in _SYNONYM_GROUPS for variant in group}


def normalize_skill(value: str) -> str:
    """Minuscules, sans accents, espaces normalisés (sans appliquer les synonymes)."""
    return normalize_spaces(strip_accents(value).lower())


def canonical_skill(value: str) -> str:
    """Forme normalisée puis forme canonique selon la table de synonymes."""
    normalized = normalize_skill(value)
    return SYNONYMS.get(normalized, normalized)


def _canonical_list(values: list[str]) -> list[str]:
    """Compétences canoniques, sans vide ni doublon, en conservant l'ordre."""
    seen: dict[str, None] = {}
    for value in values:
        canonical = canonical_skill(value)
        if not canonical:
            raise ValueError("une compétence ne peut pas être vide")
        seen.setdefault(canonical)
    return list(seen)


Skills = Annotated[list[str], AfterValidator(_canonical_list)]
