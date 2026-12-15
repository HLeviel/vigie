"""Sélection de la page 2 par le code, sans LLM (section 5 de la spec ``cv``).

La pertinence vient de ``relevance`` (Jev ou embeddings) ; ce module ne fait que choisir, de façon
déterministe et **identique avec ou sans LLM** :

1. les accomplissements **épinglés** d'abord, avec l'intitulé retenu ;
2. les autres par **sac à dos exact** (programmation dynamique) : maximiser la somme des
   pertinences sous le budget de la page 2, en demi-points, un accomplissement tenant dans sa
   forme minimale (intitulé retenu et résumé) ; à valeur égale, la sélection qui retient les plus
   récents ;
3. les **puces** des accomplissements retenus, par pertinence décroissante tant qu'elles tiennent
   (celles qui ne tiennent pas sont sautées), rendues dans l'ordre de la source ;
4. le **remplissage** : un accomplissement non retenu est ajouté s'il tient encore, puis les puces ;
5. la section « Expériences clés » quand un des ``key_max`` plus pertinents commence après la
   moitié de la page 2 : le second titre est déduit et la sélection refaite avec ces clés forcées.

Les textes sont ceux de la source, sans condensation.
"""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

from vigie.career.source import Achievement, CvSource
from vigie.cv.fail_closed import Order
from vigie.cv.measure import Measures, Page2Budget
from vigie.cv.relevance import Relevance
from vigie.cv.render import Language, experience_text
from vigie.cv.schema import Draft
from vigie.match.scoring import normalized_text, skill_in_text
from vigie.radar.models import Offer

_EPSILON = 1e-4
_SCALE = 1_000_000  # pertinence en entiers : jamais d'arrondi de flottants dans le sac à dos


# --- sélection ---


@dataclass(frozen=True)
class Selection:
    layout: Literal["chronological", "key_first"]
    key: tuple[str, ...]  # section clé : le plus pertinent d'abord
    others: tuple[str, ...]  # suite : ordre chronologique
    titles: Mapping[str, str] = field(default_factory=dict)  # accomplissement → `id` d'intitulé
    bullets: Mapping[str, tuple[str, ...]] = field(default_factory=dict)  # → puces, ordre source


def chronological(ids: Sequence[str], by_id: Mapping[str, Achievement], order: Order) -> list[str]:
    """Date de début, puis de fin (« en cours » : la plus récente), selon ``cv.order``."""

    def when(item_id: str) -> tuple[str, str]:
        item = by_id[item_id]
        return (item.start, item.end or "9999-12")

    return sorted(ids, key=when, reverse=order == "recent_first")


def _half_points(value: float) -> int:
    """Demi-points au supérieur : un poids arrondi par excès ne fait jamais dépasser le budget."""
    return math.ceil(value * 2 - _EPSILON)


def knapsack(weights: Sequence[int], values: Sequence[int], capacity: int) -> list[int]:
    """Indices retenus par un sac à dos 0/1 exact ; à valeur égale, ceux de plus petit indice.

    L'appelant range les éléments du plus récent au plus ancien : la valeur est complétée par des
    bits de récence (poids 2^(n−1−i) pour l'indice i), ce qui départage sans jamais changer la
    somme des valeurs (entiers Python, sans débordement).
    """
    n = len(weights)
    boosted = [(value << n) | (1 << (n - 1 - i)) for i, value in enumerate(values)]
    best: list[tuple[int, int]] = [(0, 0)] * (max(capacity, 0) + 1)  # (valeur, masque)
    for i in range(n):
        for c in range(max(capacity, 0), weights[i] - 1, -1):
            candidate = best[c - weights[i]][0] + boosted[i]
            if candidate > best[c][0]:
                best[c] = (candidate, best[c - weights[i]][1] | (1 << i))
    mask = best[max(capacity, 0)][1]
    return [i for i in range(n) if mask >> i & 1]


class _Planner:
    """État du choix : hauteurs en points (intitulé retenu, puces gardées)."""

    def __init__(
        self,
        cv: CvSource,
        measures: Measures,
        relevance: Mapping[str, Relevance],
        order: Order,
    ) -> None:
        self.by_id = {item.id: item for item in cv.achievements}
        self.measures = measures
        self.budget: Page2Budget = measures.budget
        self.relevance = relevance
        self.order = order
        self.titles = {i: relevance[i].title_id for i in self.by_id}
        self.by_relevance = sorted(self.by_id, key=lambda i: relevance[i].rank)
        self.recent = chronological(list(self.by_id), self.by_id, "recent_first")

    def minimal(self, item_id: str) -> float:
        """Forme minimale : l'intitulé retenu et le résumé, sans puces."""
        return self.measures.title_pt[self.titles[item_id]] + self.measures.summary_pt[item_id]

    def height(self, item_id: str, bullets: Sequence[str]) -> float:
        return self.minimal(item_id) + sum(self.measures.bullet_pt[b] for b in bullets)

    def fits(self, chosen: Sequence[str], kept: Mapping[str, list[str]], sections: int) -> bool:
        heights = [self.height(i, kept.get(i, [])) for i in chosen]
        return self.budget.fits(heights, sections)

    def fill(self, forced: Sequence[str], sections: int) -> tuple[list[str], dict[str, list[str]]]:
        """Accomplissements et puces choisis ; ``forced`` (épinglés, clés) est toujours pris."""
        chosen = list(dict.fromkeys(forced))
        kept: dict[str, list[str]] = {i: [] for i in chosen}
        budget = self.budget
        used = [self.minimal(i) for i in chosen]
        room = budget.available_pt + budget.gap_pt - sections * budget.title_pt
        room -= sum(used) + budget.gap_pt * len(used)
        candidates = [i for i in self.recent if i not in chosen]  # du plus récent au plus ancien
        weights = [_half_points(self.minimal(i) + budget.gap_pt) for i in candidates]
        values = [round(self.relevance[i].score * _SCALE) for i in candidates]
        capacity = math.floor(room * 2 + _EPSILON)
        chosen += [candidates[k] for k in knapsack(weights, values, capacity)]
        kept = {i: [] for i in chosen}
        self._add_bullets(chosen, kept, sections)
        for item_id in self.by_relevance:  # remplissage : tout ce qui tient encore
            if item_id in chosen:
                continue
            trial = [*chosen, item_id]
            if self.fits(trial, {**kept, item_id: []}, sections):
                chosen, kept[item_id] = trial, []
        self._add_bullets(chosen, kept, sections)
        return chosen, kept

    def _add_bullets(
        self, chosen: Sequence[str], kept: dict[str, list[str]], sections: int
    ) -> None:
        pool = [
            (-self.relevance[i].bullets.get(b.id, 0.0), index, i, b.id)
            for i in chosen
            for index, b in enumerate(self.by_id[i].bullets)
            if b.id not in kept[i]
        ]
        for _, _, item_id, bullet_id in sorted(
            pool, key=lambda t: (t[0], self.rank_key(t[2]), t[1])
        ):
            kept[item_id].append(bullet_id)
            if not self.fits(chosen, kept, sections):
                kept[item_id].remove(bullet_id)  # trop long : sautée
        for item_id in kept:  # rendues dans l'ordre de la source
            order = {b.id: n for n, b in enumerate(self.by_id[item_id].bullets)}
            kept[item_id].sort(key=order.__getitem__)

    def rank_key(self, item_id: str) -> int:
        return self.relevance[item_id].rank

    def starts_after_half(
        self, ordered: Sequence[str], kept: Mapping[str, list[str]]
    ) -> dict[str, bool]:
        late: dict[str, bool] = {}
        position = self.budget.title_pt
        for item_id in ordered:
            late[item_id] = position > self.budget.available_pt / 2
            position += self.height(item_id, kept[item_id]) + self.budget.gap_pt
        return late


def select_base(
    cv: CvSource,
    measures: Measures,
    relevance: Mapping[str, Relevance],
    *,
    order: Order,
    key_max: int,
) -> Selection:
    plan = _Planner(cv, measures, relevance, order)
    pinned = [i for i in plan.by_relevance if plan.by_id[i].pin]
    chosen, kept = plan.fill(pinned, sections=1)
    chrono = chronological(chosen, plan.by_id, order)
    top = [i for i in plan.by_relevance if i in chosen][:key_max]
    late = plan.starts_after_half(chrono, kept)
    if not any(late[i] for i in top):
        return _selection("chronological", [], chrono, plan, kept)
    # Section clé : le second titre est déduit, puis le choix refait avec les clés forcées.
    key = list(top)
    while key and not plan.fits(list(dict.fromkeys([*key, *pinned])), {}, 2):
        key.pop()  # les moins pertinentes d'abord : `top` est trié par pertinence décroissante
    if not key:  # les épinglés remplissent la page : le second titre ne tient pas
        return _selection("chronological", [], chrono, plan, kept)
    chosen, kept = plan.fill([*key, *pinned], sections=2)
    rest = [i for i in chosen if i not in key]
    return _selection("key_first", key, chronological(rest, plan.by_id, order), plan, kept)


def _selection(
    layout: Literal["chronological", "key_first"],
    key: Sequence[str],
    others: Sequence[str],
    plan: _Planner,
    kept: Mapping[str, list[str]],
) -> Selection:
    shown = [*key, *others]
    return Selection(
        layout,
        tuple(key),
        tuple(others),
        {i: plan.titles[i] for i in shown},
        {i: tuple(kept[i]) for i in shown},
    )


# --- brouillon de base ---


def _choice(item: Achievement, selection: Selection) -> dict[str, object]:
    """Choix sans condensation : intitulé retenu, résumé et puces de la source recopiés."""
    title = selection.titles.get(item.id, item.id)
    return {
        "source": item.id,
        "title": None if title == item.id else title,
        "summary": None,
        "bullets": [{"source": b, "text": None} for b in selection.bullets.get(item.id, ())],
    }


def base_draft(
    cv: CvSource,
    offer: Offer,
    language: Language,
    selection: Selection,
    relevance: Mapping[str, Relevance],
    *,
    missing_skills: Sequence[str] = (),
    key_max: int,
    rationale: str = "",
) -> Draft:
    """Brouillon sans LLM : textes sources recopiés, compétences de l'offre en tête."""
    by_id = {item.id: item for item in cv.achievements}
    text = normalized_text(f"{offer.title} . {offer.usage_description}")
    shown = [*selection.key, *selection.others]
    top_jobs: list[str] = []
    for item_id in sorted(shown, key=lambda i: relevance[i].rank)[:key_max]:
        if by_id[item_id].job not in top_jobs:
            top_jobs.append(by_id[item_id].job)  # emploi de rattachement des accomplissements clés
    terms = [
        sector
        for sector in dict.fromkeys(s for job in cv.career for s in job.sectors)
        if skill_in_text(text, normalized_text(sector))
    ]
    skills = [
        {
            "group": group.name,
            "items": sorted(group.items, key=lambda s: not skill_in_text(text, s)),
        }
        for group in cv.skills_groups
    ]
    listed = {s for group in cv.skills_groups for s in group.items}
    listed |= {s for item in cv.achievements for s in item.skills}
    return Draft.model_validate(
        {
            "offer_uid": offer.uid,
            "cv_hash": cv.cv_hash,
            "language": language,
            "headline": cv.identity.headline,
            "summary": [{"text": s.text, "sources": [s.id]} for s in cv.summary],
            "experience": [
                {"text": experience_text(item, language), "sources": [item.id]}
                for item in cv.experience
            ],
            "education": [e.id for e in cv.education],
            "certifications": [c.id for c in cv.certifications],
            "highlights": {"jobs": top_jobs, "terms": terms},
            "skills": skills,
            "layout": selection.layout,
            "key_achievements": [_choice(by_id[i], selection) for i in selection.key],
            "achievements": [_choice(by_id[i], selection) for i in selection.others],
            "letter": [],
            "gaps": [s for s in missing_skills if s not in listed],
            "rationale": rationale,
        }
    )
