"""Mesure des accomplissements et budget de la page 2 (section 3 de la spec).

Le gabarit Typst mesure chaque **partie** d'un accomplissement (ligne de titre, résumé, chaque puce)
dans la largeur réelle de la page 2 et l'expose par ``metadata`` ; Python le lit avec
``typst.query``. La hauteur d'un accomplissement est la somme de ses parties affichées (la hauteur
d'une partie compte l'espace qui la précède), ce qui chiffre un accomplissement sans certaines
puces. **Les points servent à tous les calculs de place** : hauteur d'un bloc (sans l'espacement
qui le suit), espacement entre blocs, hauteur d'un titre de section, hauteur disponible de la
page 2, lus dans le gabarit. Les **lignes** (hauteur divisée par la hauteur d'une ligne de corps,
arrondie au supérieur) ne servent qu'à l'affichage et au LLM : additionner des lignes arrondies
perdrait jusqu'à une ligne par bloc.

La mesure est mise en cache par (empreinte de la partie affichée, langue, version du gabarit) :
changer le texte, la langue ou le gabarit invalide l'entrée.
"""

import hashlib
import json
import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from vigie.career.source import CvSource
from vigie.cv.render import (
    AchievementView,
    Language,
    Part,
    RenderError,
    achievement_view,
    activities_texts,
    all_views,
    build_inputs,
    query_marks,
    template_version,
    title_choices,
)
from vigie.files import replace_private

DEFAULT_CACHE_PATH = Path("out/cv/lines-cache.json")
CACHE_FORMAT = 4
_EPSILON = 1e-4  # tolérance des arrondis de flottants (hauteurs en points)


@dataclass(frozen=True)
class Page2Budget:
    """Budget de la page 2, tel que lu dans le gabarit (points)."""

    body_pt: float  # hauteur disponible de la page 2
    gap_pt: float  # espacement entre deux accomplissements
    title_pt: float  # hauteur d'un titre de section, espacements compris
    line_pt: float  # hauteur d'une ligne de corps
    reserved_pt: float = 0.0  # place des activités, en bas de la page 2 : déduite avant tout choix
    part_gap_pt: float = 0.0  # espace entre deux parties d'un accomplissement (dans leur hauteur)

    @property
    def available_pt(self) -> float:
        """Hauteur disponible pour les accomplissements : la page 2 moins les activités."""
        return self.body_pt - self.reserved_pt

    def lines_for(self, height_pt: float) -> int:
        """Lignes d'un bloc (affichage) : hauteur divisée par une ligne, arrondie au supérieur."""
        return math.ceil(height_pt / self.line_pt - _EPSILON)

    @property
    def lines(self) -> int:
        """Budget en lignes entières, pour le LLM (la place se calcule en points)."""
        return math.floor(self.available_pt / self.line_pt + _EPSILON)

    @property
    def section_cost(self) -> int:
        return self.lines_for(self.title_pt)

    def occupied_pt(self, heights: Sequence[float], sections: int) -> float:
        """Somme des hauteurs, espacements entre blocs (n − 1) et titres de section."""
        return sum(heights) + self.gap_pt * max(len(heights) - 1, 0) + sections * self.title_pt

    def fits(self, heights: Sequence[float], sections: int) -> bool:
        return self.occupied_pt(heights, sections) <= self.available_pt + _EPSILON

    def excess_lines(self, heights: Sequence[float], sections: int) -> int:
        """Lignes en trop (arrondi au supérieur), 0 si la sélection tient."""
        over = self.occupied_pt(heights, sections) - self.available_pt
        return max(0, math.ceil(over / self.line_pt - _EPSILON))


@dataclass(frozen=True)
class PartLines:
    """Lignes de chaque partie d'un accomplissement (affichage et LLM)."""

    title: int
    summary: int
    bullets: dict[str, int]  # `id` de puce → lignes


@dataclass(frozen=True)
class Measures:
    heights: dict[str, float]  # `id` d'accomplissement → hauteur en points (somme des parties)
    lines: dict[str, int]  # `id` → lignes (affichage)
    budget: Page2Budget
    cached: int  # accomplissements dont toutes les parties étaient en cache
    measured: int  # accomplissements dont au moins une partie a été mesurée par Typst
    parts: dict[str, PartLines] = field(default_factory=dict)
    # `id` d'intitulé (défaut : `id` de l'accomplissement) → lignes de sa ligne de titre ; rempli
    # par ``measure`` (tous les intitulés), pas par la mesure d'un brouillon.
    title_lines: dict[str, int] = field(default_factory=dict)
    # Hauteurs en points, par partie (la hauteur d'une partie compte l'espace qui la précède) :
    # intitulé (`id` de version ; défaut : `id` de l'accomplissement), résumé (`id` d'accomplis-
    # sement) et puce (`id` de puce). La hauteur d'un accomplissement est la somme de ses parties.
    title_pt: dict[str, float] = field(default_factory=dict)
    summary_pt: dict[str, float] = field(default_factory=dict)
    bullet_pt: dict[str, float] = field(default_factory=dict)


class LinesCache:
    """Cache JSON des mesures. Un fichier illisible ou d'un autre format est ignoré (cache vide) :
    la mesure est alors refaite, rien n'échoue."""

    def __init__(self, path: Path | None) -> None:
        self.path = path
        self.entries: dict[str, object] = {}
        if path is not None:
            self.entries = self._load(path)

    @staticmethod
    def _load(path: Path) -> dict[str, object]:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        entries = data.get("entries") if isinstance(data, dict) else None
        if not isinstance(data, dict) or data.get("format") != CACHE_FORMAT:
            return {}
        return dict(entries) if isinstance(entries, dict) else {}

    def height(self, key: str) -> float | None:
        value = self.entries.get(key)
        if isinstance(value, int | float) and not isinstance(value, bool) and value > 0:
            return float(value)
        return None

    def budget(self, key: str) -> Page2Budget | None:
        value = self.entries.get(key)
        if isinstance(value, dict):
            try:
                return Page2Budget(
                    float(value["body_pt"]),
                    float(value["gap_pt"]),
                    float(value["title_pt"]),
                    float(value["line_pt"]),
                    float(value["reserved_pt"]),
                    float(value["part_gap_pt"]),
                )
            except (KeyError, TypeError, ValueError):
                return None
        return None

    def save(self) -> None:
        if self.path is None:
            return
        try:
            replace_private(
                self.path,
                json.dumps({"format": CACHE_FORMAT, "entries": self.entries}, sort_keys=True),
            )
        except OSError:
            return  # un cache qui ne s'écrit pas n'est pas une erreur


def _part_key(part: Part, language: Language, version: str) -> str:
    return f"part|{part.key}|{language}|{version}"


def _budget_key(cv: CvSource, language: Language, version: str) -> str:
    """Le budget dépend des activités (texte affiché) : leur empreinte fait partie de la clé."""
    texts = json.dumps(activities_texts(cv, language), ensure_ascii=False)
    fingerprint = hashlib.sha256(texts.encode("utf-8")).hexdigest()[:16]
    return f"budget|{language}|{fingerprint}|{version}"


def measure(cv: CvSource, language: Language, cache: LinesCache | None = None) -> Measures:
    """Lignes de chaque accomplissement du CV et budget de la page 2, dans la langue demandée."""
    return measure_views(cv, language, all_views(cv, language), cache, all_titles=True)


def measure_views(
    cv: CvSource,
    language: Language,
    views: list[AchievementView],
    cache: LinesCache | None = None,
    *,
    all_titles: bool = False,
) -> Measures:
    """Mesure des accomplissements donnés (texte source ou condensé, puces gardées) : chaque partie
    distincte est mesurée une fois, la hauteur d'un accomplissement est la somme de ses parties.
    Avec ``all_titles``, la ligne de titre de **chaque** intitulé (par défaut et alternatifs) est
    aussi mesurée : sa hauteur dépend de l'intitulé choisi (section 3)."""
    cache = cache or LinesCache(None)
    version = template_version()
    parts = {part.key: part for view in views for part in view.parts()}
    title_parts: dict[str, Part] = {}
    if all_titles:
        by_id = {item.id: item for item in cv.achievements}
        for view in views:
            item = by_id[view.id]
            for title_id, _ in title_choices(item, language):
                variant = achievement_view(cv, item, language, title_id).title_part()
                title_parts[title_id] = variant
                parts.setdefault(variant.key, variant)
    known = {key: cache.height(_part_key(part, language, version)) for key, part in parts.items()}
    budget = cache.budget(_budget_key(cv, language, version))
    missing = [parts[key] for key, value in known.items() if value is None]
    if missing or budget is None:
        marks = query_marks(build_inputs(cv, language, "measure", [], parts=missing))
        by_key = {m["key"]: float(m["height-pt"]) for m in marks if m.get("kind") == "part"}
        budget_marks = [m for m in marks if m.get("kind") == "budget"]
        if not budget_marks or any(part.key not in by_key for part in missing):
            raise RenderError("mesure Typst incomplète")
        mark = budget_marks[0]
        budget = Page2Budget(
            float(mark["body-pt"]),
            float(mark["gap-pt"]),
            float(mark["title-pt"]),
            float(mark["line-pt"]),
            float(mark["activities-pt"]),
            float(mark["part-gap-pt"]),
        )
        cache.entries[_budget_key(cv, language, version)] = {
            "body_pt": budget.body_pt,
            "gap_pt": budget.gap_pt,
            "title_pt": budget.title_pt,
            "line_pt": budget.line_pt,
            "reserved_pt": budget.reserved_pt,
            "part_gap_pt": budget.part_gap_pt,
        }
        for part in missing:
            known[part.key] = by_key[part.key]
            cache.entries[_part_key(part, language, version)] = by_key[part.key]
        cache.save()
    heights: dict[str, float] = {}
    lines: dict[str, int] = {}
    details: dict[str, PartLines] = {}
    summary_pt: dict[str, float] = {}
    bullet_pt: dict[str, float] = {}
    measured = 0
    missing_keys = {part.key for part in missing}
    for view in views:
        view_parts = view.parts()
        measured += any(part.key in missing_keys for part in view_parts)
        values = [float(known[part.key] or 0.0) for part in view_parts]
        heights[view.id] = sum(values)
        lines[view.id] = budget.lines_for(heights[view.id])
        own = [
            budget.lines_for(value - (0.0 if part.kind == "title" else budget.part_gap_pt))
            for part, value in zip(view_parts, values, strict=True)
        ]
        summary_pt[view.id] = values[1]
        bullet_pt.update({bullet.id: v for bullet, v in zip(view.bullets, values[2:], strict=True)})
        details[view.id] = PartLines(
            own[0],
            own[1],
            {bullet.id: count for bullet, count in zip(view.bullets, own[2:], strict=True)},
        )
    title_lines = {
        title_id: budget.lines_for(float(known[part.key] or 0.0))
        for title_id, part in title_parts.items()
    }
    title_pt = {title_id: float(known[part.key] or 0.0) for title_id, part in title_parts.items()}
    return Measures(
        heights,
        lines,
        budget,
        len(views) - measured,
        measured,
        details,
        title_lines,
        title_pt,
        summary_pt,
        bullet_pt,
    )
