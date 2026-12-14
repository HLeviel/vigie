"""Pertinence des accomplissements et sélection de base, sans LLM (section 5 de la spec ``cv``).

- **Pertinence** : cosinus entre l'embedding de l'accomplissement (titre et texte) et celui de
  l'offre, avec le fournisseur d'embeddings de ``match`` et son cache, plus recouvrement lexical
  entre les compétences de l'accomplissement et le texte de l'offre ; mêmes calculs et mêmes poids
  par défaut que l'étage 1 de ``match``.
- **Sélection de base** : remplissage glouton par pertinence décroissante, **en points** (spec 1.2),
  affichage chronologique, section « Expériences clés » quand un des accomplissements les plus
  pertinents tomberait après la première moitié de la page 2, puis remplissage refait.
- **Brouillon de base** : tous les textes sources à l'identique (``text: null``). C'est la référence
  de l'évaluation et le repli quand le LLM est indisponible.

Le texte de l'offre est une donnée : il est comparé, jamais interprété.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from vigie.career.source import Achievement, CvSource
from vigie.cv.fail_closed import Order
from vigie.cv.measure import Measures, Page2Budget
from vigie.cv.render import (
    Language,
    achievement_summary,
    bullet_text,
    experience_text,
    title_choices,
)
from vigie.cv.schema import Draft
from vigie.match.config import WeightsConfig
from vigie.match.embedders.base import Embedder
from vigie.match.embedders.cache import UsageRecorder, embed_cached
from vigie.match.scoring import normalized_text, semantic_score, skill_in_text
from vigie.match.store import EmbeddingStore
from vigie.match.text import max_chars_for, offer_owner, offer_text
from vigie.radar.models import Offer


@dataclass(frozen=True)
class Relevance:
    score: float  # 0-100
    semantic: float  # 0-100
    lexical: float | None  # 0-100 ; None : l'accomplissement ne liste aucune compétence
    rank: int  # 1 = le plus pertinent


def _dot(a: Sequence[float], b: Sequence[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


def _embedding_text(item: Achievement, language: Language) -> str:
    parts = [text for _, text in title_choices(item, language)]
    parts.append(achievement_summary(item, language))
    parts += [bullet_text(bullet, language) for bullet in item.bullets]
    return " . ".join(parts)


def relevance_scores(
    cv: CvSource,
    offer: Offer,
    language: Language,
    embedder: Embedder,
    store: EmbeddingStore,
    weights: WeightsConfig,
    *,
    now: datetime | None = None,
    recorder: UsageRecorder | None = None,
) -> dict[str, Relevance]:
    """Score de pertinence de chaque accomplissement pour l'offre, avec cache des embeddings."""
    vectors, _ = embed_cached(
        embedder,
        store,
        [(offer_owner(offer), offer_text(offer, max_chars_for(embedder)))],
        "document",
        now,
        recorder,
    )
    offer_vector = vectors[offer_owner(offer)]
    items = [(f"cv:{item.id}", _embedding_text(item, language)) for item in cv.achievements]
    achievement_vectors, _ = embed_cached(embedder, store, items, "query", now, recorder)
    text = normalized_text(f"{offer.title} . {offer.description}")
    raw: dict[str, tuple[float, float, float | None]] = {}
    for item in cv.achievements:
        semantic = semantic_score(_dot(achievement_vectors[f"cv:{item.id}"], offer_vector))
        lexical: float | None = None
        if item.skills:
            found = sum(1 for skill in item.skills if skill_in_text(text, skill))
            lexical = found / len(item.skills) * 100.0
        if lexical is None:
            score = semantic
        else:
            score = weights.semantic * semantic + weights.lexical * lexical
        raw[item.id] = (min(100.0, max(0.0, score)), semantic, lexical)
    ranked = sorted(raw, key=lambda i: (-raw[i][0], i))
    return {
        i: Relevance(round(raw[i][0], 2), round(raw[i][1], 2), raw[i][2], rank)
        for rank, i in enumerate(ranked, start=1)
    }


# --- sélection -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Selection:
    layout: Literal["chronological", "key_first"]
    key: tuple[str, ...]  # section clé : le plus pertinent d'abord
    others: tuple[str, ...]  # suite : ordre chronologique


def chronological(ids: Sequence[str], by_id: Mapping[str, Achievement], order: Order) -> list[str]:
    """Date de début, puis de fin (« en cours » : la plus récente), selon ``cv.order``."""

    def when(item_id: str) -> tuple[str, str]:
        item = by_id[item_id]
        return (item.start, item.end or "9999-12")

    return sorted(ids, key=when, reverse=order == "recent_first")


def _greedy(
    candidates: Sequence[str],
    heights: Mapping[str, float],
    budget: Page2Budget,
    sections: int,
    chosen: Sequence[str] = (),
) -> list[str]:
    """Remplissage par pertinence décroissante ; un accomplissement trop long est sauté."""
    taken = list(chosen)
    for item_id in candidates:
        if budget.fits([*(heights[i] for i in taken), heights[item_id]], sections):
            taken.append(item_id)
    return taken


def _starts_after_half(
    order: Sequence[str], heights: Mapping[str, float], budget: Page2Budget
) -> dict[str, bool]:
    """Pour chaque accomplissement, son bloc commence-t-il après la moitié de la page 2 ?"""
    late: dict[str, bool] = {}
    position = budget.title_pt
    for item_id in order:
        late[item_id] = position > budget.available_pt / 2
        position += heights[item_id] + budget.gap_pt
    return late


def select_base(
    cv: CvSource,
    measures: Measures,
    relevance: Mapping[str, Relevance],
    *,
    order: Order,
    key_max: int,
) -> Selection:
    by_id = {item.id: item for item in cv.achievements}
    heights, budget = measures.heights, measures.budget
    by_relevance = sorted(by_id, key=lambda i: relevance[i].rank)
    # Épinglés d'abord (toujours présents), puis remplissage par pertinence (section 5).
    pinned = [i for i in by_relevance if by_id[i].pin]
    unpinned = [i for i in by_relevance if i not in pinned]
    chosen = _greedy(unpinned, heights, budget, sections=1, chosen=pinned)
    chrono = chronological(chosen, by_id, order)
    top = [i for i in by_relevance if i in chosen][:key_max]
    late = _starts_after_half(chrono, heights, budget)
    if not any(late[i] for i in top):
        return Selection("chronological", (), tuple(chrono))
    # Section clé : le coût du second titre est déduit, puis le remplissage est refait. Les épinglés
    # restent dans la sélection, dans la section clé ou dans la suite.
    key = list(top)
    while key and not budget.fits([heights[i] for i in dict.fromkeys([*key, *pinned])], 2):
        key.pop()  # les moins pertinents d'abord : `top` est trié par pertinence décroissante
    if not key:  # les épinglés remplissent la page : le second titre ne tient pas
        return Selection("chronological", (), tuple(chrono))
    others = _greedy(
        [i for i in unpinned if i not in key],
        heights,
        budget,
        2,
        [*key, *(i for i in pinned if i not in key)],
    )
    rest = [i for i in others if i not in key]
    return Selection("key_first", tuple(key), tuple(chronological(rest, by_id, order)))


# --- brouillon de base ---------------------------------------------------------------------------


def _source_choice(item: Achievement) -> dict[str, object]:
    """Choix sans condensation : résumé source et toutes les puces, recopiés tels quels."""
    return {
        "source": item.id,
        "title": None,
        "summary": None,
        "bullets": [{"source": bullet.id, "text": None} for bullet in item.bullets],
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
) -> Draft:
    """Brouillon sans LLM : textes sources recopiés, compétences de l'offre en tête."""
    by_id = {item.id: item for item in cv.achievements}
    text = normalized_text(f"{offer.title} . {offer.description}")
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
            "key_achievements": [_source_choice(by_id[i]) for i in selection.key],
            "achievements": [_source_choice(by_id[i]) for i in selection.others],
            "letter": [],
            "gaps": [s for s in missing_skills if s not in listed],
            "rationale": "Sélection sans LLM : accomplissements les plus pertinents dans le budget "
            "de la page 2, textes sources à l'identique.",
        }
    )
