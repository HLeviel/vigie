"""Enchaînement de ``vigie cv eval`` : préparation, variantes, rapport (sans accès fichier)."""

from collections.abc import Callable
from datetime import date

from vigie.cv.config import CvConfig
from vigie.cv.evaluation.fixtures import load_cases, load_cv
from vigie.cv.evaluation.report import VariantResult, render_report
from vigie.cv.evaluation.runner import (
    NO_LLM,
    Variant,
    prepare_cases,
    prompt_version,
    run_variant,
    variants,
)
from vigie.cv.measure import LinesCache
from vigie.cv.pipeline import Prepared
from vigie.cv.render import template_version
from vigie.llm.decisions import DecisionsClient
from vigie.llm.openrouter import OpenRouterClient
from vigie.match.config import MatchConfig, WeightsConfig
from vigie.match.embedders.base import Embedder


def relevance_label(cv_cfg: CvConfig, embedder: Embedder | None) -> str:
    """Pertinence utilisée, pour le rapport (aucun texte d'offre ni de CV)."""
    config = cv_cfg.relevance
    if config.provider == "jev":
        return f"Jev {config.model}, question {config.question}"
    weights = config.weights or WeightsConfig()
    name = embedder.name if embedder is not None else "?"
    return (
        f"embeddings {name}, poids sémantique {weights.semantic:g} et lexical {weights.lexical:g}"
    )


def evaluate(
    cv_cfg: CvConfig,
    match_cfg: MatchConfig,
    *,
    embedder: Embedder | None,
    decisions: DecisionsClient | None = None,
    api: OpenRouterClient | None,
    extra_skills: list[str],
    cache: LinesCache | None,
    day: date,
    progress: Callable[[str], None] | None = None,
    on_report: Callable[[str], None] | None = None,
) -> tuple[str, list[VariantResult]]:
    """Rapport Markdown et résultats ; ``api`` est exigé dès que ``cv.evaluation.models`` n'est
    pas vide (le rappel de la clé manquante est fait par l'appelant).

    ``progress`` reçoit une ligne par offre et par variante ; ``on_report`` le rapport complet
    réécrit après chaque variante terminée."""
    cv, cases = load_cv(), load_cases()
    prepared: dict[str, dict[str, Prepared]] = {}

    def prepared_for(variant: Variant) -> dict[str, Prepared]:
        config = variant.relevance or cv_cfg.relevance
        key = config.select_label
        if key not in prepared:
            prepared[key] = prepare_cases(
                cases,
                cv=cv,
                cv_cfg=cv_cfg.model_copy(update={"relevance": config}),
                match_cfg=match_cfg,
                embedder=embedder,
                decisions=decisions,
                cache=cache,
            )
        return prepared[key]

    not_run = [] if cv_cfg.evaluation.models else ["cli:<modèle> (cv.evaluation.models est vide)"]

    def render(results: list[VariantResult]) -> str:
        return render_report(
            results,
            day=day,
            relevance=relevance_label(cv_cfg, embedder),
            template=template_version(),
            prompt=prompt_version(),
            not_run=not_run,
        )

    results: list[VariantResult] = []
    for variant in variants(cv_cfg):
        done = run_variant(
            variant,
            cases,
            prepared_for(variant),
            cv=cv,
            cv_cfg=cv_cfg,
            api=api,
            cache=cache,
            extra_skills=extra_skills,
            progress=progress,
        )
        results.append(VariantResult(variant.label, done))
        if on_report is not None:
            on_report(render(results))
    return render(results), results


__all__ = ["NO_LLM", "evaluate"]
