"""Mesure des accomplissements et budget de la page 2 (section 3 de la spec).

Le gabarit Typst mesure chaque bloc (titre, ligne d'emploi, de client et de dates, texte) dans la
largeur réelle de la page 2 et l'expose par ``metadata`` ; Python le lit avec ``typst.query``.
**Les points servent à tous les calculs de place** : hauteur d'un bloc (sans l'espacement qui le
suit), espacement entre blocs, hauteur d'un titre de section, hauteur disponible de la page 2, lus
dans le gabarit. Les **lignes** (hauteur divisée par la hauteur d'une ligne de corps, arrondie au
supérieur) ne servent qu'à l'affichage et au LLM : additionner des lignes arrondies perdrait
jusqu'à une ligne par bloc.

La mesure est mise en cache par (``id``, empreinte de ce qui est affiché, langue, version du
gabarit) : changer le texte, la langue ou le gabarit invalide l'entrée.
"""

import hashlib
import json
import math
import os
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from vigie.cv.render import (
    AchievementView,
    Language,
    RenderError,
    activities_texts,
    all_views,
    build_inputs,
    query_marks,
    template_version,
)
from vigie.cv.source import CvSource

DEFAULT_CACHE_PATH = Path("out/cv/lines-cache.json")
CACHE_FORMAT = 3
_EPSILON = 1e-4  # tolérance des arrondis de flottants (hauteurs en points)


@dataclass(frozen=True)
class Page2Budget:
    """Budget de la page 2, tel que lu dans le gabarit (points)."""

    body_pt: float  # hauteur disponible de la page 2
    gap_pt: float  # espacement entre deux accomplissements
    title_pt: float  # hauteur d'un titre de section, espacements compris
    line_pt: float  # hauteur d'une ligne de corps
    reserved_pt: float = 0.0  # place des activités, en bas de la page 2 : déduite avant tout choix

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
class Measures:
    heights: dict[str, float]  # `id` d'accomplissement → hauteur en points
    lines: dict[str, int]  # `id` → lignes (affichage)
    budget: Page2Budget
    cached: int  # entrées de cache utilisées
    measured: int  # accomplissements mesurés par Typst pendant cet appel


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
                )
            except (KeyError, TypeError, ValueError):
                return None
        return None

    def save(self) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            handle, tmp = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                json.dump({"format": CACHE_FORMAT, "entries": self.entries}, stream, sort_keys=True)
            os.replace(tmp, self.path)
        except OSError:
            return  # un cache qui ne s'écrit pas n'est pas une erreur


def _line_key(view: AchievementView, language: Language, version: str) -> str:
    return f"lines|{view.id}|{view.fingerprint()}|{language}|{version}"


def _budget_key(cv: CvSource, language: Language, version: str) -> str:
    """Le budget dépend des activités (texte affiché) : leur empreinte fait partie de la clé."""
    texts = json.dumps(activities_texts(cv, language), ensure_ascii=False)
    fingerprint = hashlib.sha256(texts.encode("utf-8")).hexdigest()[:16]
    return f"budget|{language}|{fingerprint}|{version}"


def measure(cv: CvSource, language: Language, cache: LinesCache | None = None) -> Measures:
    """Lignes de chaque accomplissement du CV et budget de la page 2, dans la langue demandée."""
    return measure_views(cv, language, all_views(cv, language), cache)


def measure_views(
    cv: CvSource,
    language: Language,
    views: list[AchievementView],
    cache: LinesCache | None = None,
) -> Measures:
    """Mesure des blocs donnés (texte source ou reformulé) : l'empreinte inclut le texte affiché."""
    cache = cache or LinesCache(None)
    version = template_version()
    known = {view.id: cache.height(_line_key(view, language, version)) for view in views}
    budget = cache.budget(_budget_key(cv, language, version))
    missing = [view for view in views if known[view.id] is None]
    measured = 0
    if missing or budget is None:
        marks = query_marks(build_inputs(cv, language, "measure", views))
        by_id = {m["id"]: float(m["height-pt"]) for m in marks if m.get("kind") == "lines"}
        budget_marks = [m for m in marks if m.get("kind") == "budget"]
        if not budget_marks or any(view.id not in by_id for view in views):
            raise RenderError("mesure Typst incomplète")
        mark = budget_marks[0]
        budget = Page2Budget(
            float(mark["body-pt"]),
            float(mark["gap-pt"]),
            float(mark["title-pt"]),
            float(mark["line-pt"]),
            float(mark["activities-pt"]),
        )
        cache.entries[_budget_key(cv, language, version)] = {
            "body_pt": budget.body_pt,
            "gap_pt": budget.gap_pt,
            "title_pt": budget.title_pt,
            "line_pt": budget.line_pt,
            "reserved_pt": budget.reserved_pt,
        }
        for view in missing:
            known[view.id] = by_id[view.id]
            cache.entries[_line_key(view, language, version)] = by_id[view.id]
        measured = len(missing)
        cache.save()
    heights = {view_id: value for view_id, value in known.items() if value is not None}
    lines = {view_id: budget.lines_for(value) for view_id, value in heights.items()}
    return Measures(heights, lines, budget, cached=len(views) - measured, measured=measured)
