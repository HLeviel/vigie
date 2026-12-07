"""Mesure des lignes de chaque accomplissement et budget de la page 2 (section 3 de la spec).

Le nombre de lignes n'est **pas saisi** : le gabarit Typst mesure chaque bloc (titre, ligne
d'emploi, de client et de dates, texte) dans la largeur réelle de la page 2 et l'expose par
``metadata`` ; Python le lit avec ``typst.query``. Lignes = hauteur du bloc, espacement qui le suit
compris, divisée par la hauteur d'une ligne de corps (écart entre deux et une lignes, interligne
compris), arrondie au supérieur. Avec le gabarit actuel, c'est le nombre de lignes de texte du
bloc plus une ligne d'espacement ; la somme des lignes des blocs choisis ne dépasse donc jamais la
place disponible.

La mesure est mise en cache par (``id``, empreinte de ce qui est affiché, langue, version du
gabarit) : changer le texte, la langue ou le gabarit invalide l'entrée.
"""

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from vigie.cv.render import (
    AchievementView,
    Language,
    RenderError,
    all_views,
    build_inputs,
    query_marks,
    template_version,
)
from vigie.cv.source import CvSource

DEFAULT_CACHE_PATH = Path("out/cv/lines-cache.json")
CACHE_FORMAT = 1


@dataclass(frozen=True)
class Page2Budget:
    lines: int  # lignes disponibles en page 2, titre de section non déduit
    section_cost: int  # coût d'un titre de section, en lignes
    line_pt: float  # hauteur d'une ligne de corps, en points

    def available(self, sections: int = 1) -> int:
        """Lignes pour les accomplissements une fois ``sections`` titres de section posés."""
        return self.lines - sections * self.section_cost


@dataclass(frozen=True)
class Measures:
    lines: dict[str, int]  # `id` d'accomplissement → lignes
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

    def lines(self, key: str) -> int | None:
        value = self.entries.get(key)
        return value if isinstance(value, int) and value > 0 else None

    def budget(self, key: str) -> Page2Budget | None:
        value = self.entries.get(key)
        if isinstance(value, dict):
            try:
                return Page2Budget(
                    int(value["lines"]), int(value["section_cost"]), float(value["line_pt"])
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


def _budget_key(language: Language, version: str) -> str:
    return f"budget|{language}|{version}"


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
    known = {view.id: cache.lines(_line_key(view, language, version)) for view in views}
    budget = cache.budget(_budget_key(language, version))
    missing = [view for view in views if known[view.id] is None]
    measured = 0
    if missing or budget is None:
        marks = query_marks(build_inputs(cv, language, "measure", views))
        by_id = {m["id"]: int(m["lines"]) for m in marks if m.get("kind") == "lines"}
        budget_marks = [m for m in marks if m.get("kind") == "budget"]
        if not budget_marks or any(view.id not in by_id for view in views):
            raise RenderError("mesure Typst incomplète")
        mark = budget_marks[0]
        budget = Page2Budget(int(mark["lines"]), int(mark["section-cost"]), float(mark["line-pt"]))
        cache.entries[_budget_key(language, version)] = {
            "lines": budget.lines,
            "section_cost": budget.section_cost,
            "line_pt": budget.line_pt,
        }
        for view in missing:
            known[view.id] = by_id[view.id]
            cache.entries[_line_key(view, language, version)] = by_id[view.id]
        measured = len(missing)
        cache.save()
    lines = {view_id: count for view_id, count in known.items() if count is not None}
    return Measures(lines, budget, cached=len(views) - measured, measured=measured)
