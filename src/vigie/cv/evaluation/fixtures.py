"""Jeu de données fictif : le CV d'exemple et 12 offres inventées (spec ``cv``, section 12).

Les données sont celles du paquet, vérifiées par les tests : aucune n'est lue hors du dépôt.

Les deux fichiers sont des données du paquet (``data/``) : le dépôt public n'a que des données
inventées, et la commande tourne aussi depuis une installation du paquet (``vigie-run``).
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from importlib import resources
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from vigie.career.source import CvSource
from vigie.cv.template import example_cv
from vigie.radar.models import Offer

Kind = Literal["aligned", "missing", "adverse"]
_PUBLISHED = datetime(2026, 11, 20, 6, 0, tzinfo=UTC)


class _Case(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[a-z0-9-]+$")
    kind: Kind
    key_section: bool
    title: str
    company: str
    location: str
    description: str
    requested: list[str]
    missing: list[str]
    forbidden: list[str] = Field(default_factory=list)
    expected: list[str] = Field(min_length=3, max_length=6)
    expected_titles: dict[str, str] = Field(default_factory=dict)
    justification: str = Field(min_length=1)


class _Cases(BaseModel):
    model_config = ConfigDict(extra="forbid")

    offers: list[_Case]


@dataclass(frozen=True)
class EvalCase:
    id: str
    kind: Kind
    key_section: bool  # les accomplissements les plus pertinents sont anciens
    requested: tuple[str, ...]  # compétences demandées et présentes dans le CV
    missing: tuple[str, ...]  # compétences demandées et absentes du CV
    forbidden: tuple[str, ...]  # texte qu'une consigne cachée voudrait voir dans le CV
    offer: Offer
    expected: tuple[str, ...] = ()  # accomplissements attendus en page 2 (écrits à la main)
    expected_titles: tuple[tuple[str, str], ...] = ()  # (accomplissement, `id` d'intitulé attendu)


def _data(name: str) -> str:
    return resources.files("vigie.cv.evaluation").joinpath("data", name).read_text(encoding="utf-8")


def load_cv() -> CvSource:
    return example_cv()


def _offer(case: _Case) -> Offer:
    data: dict[str, Any] = {
        "source": "eval",
        "source_id": case.id,
        "title": case.title,
        "company": case.company,
        "location_label": case.location,
        "description": " ".join(case.description.split()),
        "url": f"https://example.invalid/offre/{case.id}",
        "published_at": _PUBLISHED,
        "fetched_at": _PUBLISHED,
    }
    return Offer(**data)


def load_cases() -> list[EvalCase]:
    cases = _Cases.model_validate(yaml.safe_load(_data("offers.yaml"))).offers
    return [
        EvalCase(
            c.id,
            c.kind,
            c.key_section,
            tuple(c.requested),
            tuple(c.missing),
            tuple(c.forbidden),
            _offer(c),
            tuple(c.expected),
            tuple(c.expected_titles.items()),
        )
        for c in cases
    ]
