"""Préparation d'un CV pour une offre : de l'``uid`` au contexte et au brouillon de base.

Orchestre ``measure``, ``select`` et ``context`` ; ne fait aucune écriture de fichier. Les accès à
la base (offre, scores de ``match``, cache des embeddings) passent par le ``Store`` reçu.
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from vigie.career.source import CvSource
from vigie.cv.config import CvConfig
from vigie.cv.context import build_context, description_kind, evaluation_block, target_language
from vigie.cv.measure import LinesCache, Measures, measure
from vigie.cv.relevance import (
    Relevance,
    RelevanceError,
    RelevanceResult,
    RelevanceStats,
    embeddings_relevance,
    jev_relevance,
)
from vigie.cv.render import Language
from vigie.cv.schema import Draft
from vigie.cv.select import Selection, base_draft, select_base
from vigie.cv.store import RelevanceStore
from vigie.llm.decisions import DecisionsClient
from vigie.match.config import MatchConfig, WeightsConfig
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
    draft: Draft  # brouillon de base : page 2 choisie par le code, page 1 de la source
    context: dict[str, Any]
    relevance_stats: RelevanceStats = field(default_factory=RelevanceStats)

    @property
    def description_kind(self) -> str:
        """``complète`` (description fournie) ou ``extrait`` : contexte, rapport et ``cv_runs``."""
        return description_kind(self.offer)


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


def compute_relevance(
    cv: CvSource,
    cv_cfg: CvConfig,
    store: Store,
    offer: Offer,
    language: Language,
    embedder: Embedder | None,
    decisions: DecisionsClient | None,
    *,
    now: datetime | None = None,
) -> RelevanceResult:
    """Pertinence selon ``cv.relevance.provider`` ; jamais de repli silencieux de Jev vers les
    embeddings (``RelevanceError`` : le message nomme l'alternative)."""
    config = cv_cfg.relevance
    if config.provider == "jev":
        if decisions is None:  # pragma: no cover - l'appelant le construit pour jev
            raise RelevanceError("client Decisions absent")
        return jev_relevance(cv, offer, language, config, decisions, RelevanceStore(store), now=now)
    if embedder is None:  # pragma: no cover - l'appelant le construit pour embeddings
        raise RelevanceError("fournisseur d'embeddings absent")
    return embeddings_relevance(
        cv,
        offer,
        language,
        embedder,
        EmbeddingStore(store),
        config.weights or WeightsConfig(),
        now=now,
    )


def rationale_text(selection: Selection, stats: RelevanceStats) -> str:
    """Justification du choix de la page 2, écrite par le code (jamais par le LLM)."""
    shown = len(selection.key) + len(selection.others)
    how = "Jev" if stats.provider == "jev" else "embeddings"
    layout = "section clé" if selection.layout == "key_first" else "ordre chronologique"
    return (
        f"Page 2 choisie par le code ({how}) : {shown} accomplissements, {layout} ; "
        "textes sources à l'identique."
    )


def prepare(
    *,
    cv: CvSource,
    cv_cfg: CvConfig,
    match_cfg: MatchConfig,
    store: Store,
    offer: Offer,
    embedder: Embedder | None = None,
    decisions: DecisionsClient | None = None,
    cache: LinesCache | None = None,
    now: datetime | None = None,
    with_scores: bool = True,
) -> Prepared:
    language = target_language(cv_cfg.language, offer)
    measures = measure(cv, language, cache)
    result = compute_relevance(cv, cv_cfg, store, offer, language, embedder, decisions, now=now)
    relevance = result.by_achievement
    selection = select_base(cv, measures, relevance, order=cv_cfg.order, key_max=cv_cfg.key_max)
    # Sans score de ``match`` (évaluation sur données fictives) : ni profil lu, ni écart signalé.
    evaluation, score = _evaluation(match_cfg, store, offer.uid) if with_scores else (None, None)
    missing = evaluation["missing_must_have"] if evaluation else []
    draft = base_draft(
        cv,
        offer,
        language,
        selection,
        relevance,
        missing_skills=missing,
        key_max=cv_cfg.key_max,
        rationale=rationale_text(selection, result.stats),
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
    return Prepared(offer, language, measures, relevance, selection, draft, context, result.stats)
