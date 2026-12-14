"""Préparation d'un CV pour une offre : de l'``uid`` au contexte et au brouillon de base.

Orchestre ``measure``, ``select`` et ``context`` ; ne fait aucune écriture de fichier. Les accès à
la base (offre, scores de ``match``, cache des embeddings) passent par le ``Store`` reçu.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from vigie.career.source import CvSource
from vigie.cv.config import CvConfig
from vigie.cv.context import build_context, evaluation_block, target_language
from vigie.cv.measure import LinesCache, Measures, measure
from vigie.cv.render import Language
from vigie.cv.schema import Draft
from vigie.cv.select import Relevance, Selection, base_draft, relevance_scores, select_base
from vigie.match.config import MatchConfig
from vigie.match.embedders.base import Embedder
from vigie.match.runner import key_for
from vigie.match.store import EmbeddingStore, ScoreStore
from vigie.radar.models import Offer
from vigie.radar.store import Store


@dataclass(frozen=True)
class Prepared:
    offer: Offer
    language: Language
    measures: Measures
    relevance: dict[str, Relevance]
    selection: Selection
    draft: Draft  # brouillon de base (sans LLM)
    context: dict[str, Any]


def _evaluation(
    match_cfg: MatchConfig, store: Store, uid: str
) -> tuple[dict[str, Any] | None, float | None]:
    key = key_for(match_cfg)
    scores = ScoreStore(store)
    hybrid = scores.get_many([uid], key).get(uid)
    final = scores.get_many([uid], key.llm).get(uid) if key.llm is not None else None
    if hybrid is None:
        return None, None
    block = evaluation_block(hybrid[1], final[1] if final else None)
    return block, (final or hybrid)[0] if block is not None else None


def prepare(
    *,
    cv: CvSource,
    cv_cfg: CvConfig,
    match_cfg: MatchConfig,
    store: Store,
    offer: Offer,
    embedder: Embedder,
    cache: LinesCache | None = None,
    now: datetime | None = None,
    with_scores: bool = True,
) -> Prepared:
    language = target_language(cv_cfg.language, offer)
    measures = measure(cv, language, cache)
    relevance = relevance_scores(
        cv, offer, language, embedder, EmbeddingStore(store), cv_cfg.weights, now=now
    )
    selection = select_base(cv, measures, relevance, order=cv_cfg.order, key_max=cv_cfg.key_max)
    # Sans score de ``match`` (évaluation sur données fictives) : ni profil lu, ni écart signalé.
    evaluation, score = _evaluation(match_cfg, store, offer.uid) if with_scores else (None, None)
    missing = evaluation["missing_must_have"] if evaluation else []
    draft = base_draft(
        cv, offer, language, selection, relevance, missing_skills=missing, key_max=cv_cfg.key_max
    )
    context = build_context(
        offer=offer,
        cv=cv,
        cv_cfg=cv_cfg,
        language=language,
        measures=measures,
        relevance=relevance,
        selection=selection,
        evaluation=evaluation,
        score=score,
    )
    return Prepared(offer, language, measures, relevance, selection, draft, context)
