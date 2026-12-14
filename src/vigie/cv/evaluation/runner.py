"""Exécution d'une variante (``no-llm`` ou ``cli:<modèle>``) sur le jeu d'évaluation.

Chaque offre est préparée une fois (pertinence, sélection de base), puis rédigée, vérifiée et rendue
comme par ``vigie cv make`` ; les mesures sont lues sur le rendu final, jamais sur le brouillon.
Aucune écriture : ni fichier de sortie, ni ligne de ``cv_runs``. Un échec de rédaction n'est pas
masqué : il est compté et l'offre n'a pas de rendu (aucun repli sur la sélection de base).
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from vigie.career.source import CvSource
from vigie.cv.config import CvConfig, CvRelevanceConfig
from vigie.cv.conversation import WriterError
from vigie.cv.draft_render import layout_feedback, render_draft
from vigie.cv.evaluation.fixtures import EvalCase
from vigie.cv.evaluation.metrics import CaseResult, measure_case
from vigie.cv.fail_closed import LAYOUT_CONTROL
from vigie.cv.measure import LinesCache
from vigie.cv.pipeline import Prepared, prepare
from vigie.cv.render import RenderError
from vigie.cv.schema import Draft
from vigie.cv.verify import OfferInfo, Rejection, verify_draft
from vigie.cv.writer import PROMPT_VERSION, Verification, write_draft
from vigie.llm.decisions import DecisionsClient
from vigie.llm.openrouter import OpenRouterClient
from vigie.match.config import MatchConfig
from vigie.match.embedders.base import Embedder
from vigie.radar.store import Store

NO_LLM = "no-llm"


@dataclass(frozen=True)
class Variant:
    label: str  # ``select:…``, ``no-llm`` ou ``cli:<modèle>``
    model: str | None  # None : sélection de base seule, sans LLM
    relevance: CvRelevanceConfig | None = None  # variante ``select:…`` : sa propre pertinence


def select_variants(cv_cfg: CvConfig) -> list[Variant]:
    """Une variante de sélection par méthode de pertinence : celle de ``cv.relevance`` d'abord,
    puis celles de ``cv.evaluation.relevance`` (sans doublon)."""
    found: dict[str, Variant] = {}
    for relevance in (cv_cfg.relevance, *cv_cfg.evaluation.relevance):
        found.setdefault(relevance.select_label, Variant(relevance.select_label, None, relevance))
    return list(found.values())


def variants(cv_cfg: CvConfig) -> list[Variant]:
    llm = (Variant(f"cli:{model}", model) for model in cv_cfg.evaluation.models)
    return [*select_variants(cv_cfg), Variant(NO_LLM, None), *llm]


def prepare_cases(
    cases: list[EvalCase],
    *,
    cv: CvSource,
    cv_cfg: CvConfig,
    match_cfg: MatchConfig,
    embedder: Embedder | None,
    cache: LinesCache | None,
    decisions: DecisionsClient | None = None,
    now: datetime | None = None,
) -> dict[str, Prepared]:
    """Préparation de chaque offre dans une base en mémoire (les embeddings y sont mis en cache)."""
    with Store.open(":memory:") as store:
        return {
            case.id: prepare(
                cv=cv,
                cv_cfg=cv_cfg,
                match_cfg=match_cfg,
                store=store,
                offer=case.offer,
                embedder=embedder,
                decisions=decisions,
                cache=cache,
                now=now,
                with_scores=False,
            )
            for case in cases
        }


def _content_rejections(
    draft: Draft, cv: CvSource, cv_cfg: CvConfig, info: OfferInfo, extra_skills: list[str]
) -> list[Rejection]:
    return verify_draft(
        draft,
        cv,
        offer=info,
        key_max=cv_cfg.key_max,
        letter_max_words=cv_cfg.letter.max_words,
        extra_skills=extra_skills,
        experience_max=cv_cfg.experience_max,
    )


def _report(
    progress: Callable[[str], None] | None,
    variant: Variant,
    number: int,
    total: int,
    result: CaseResult,
) -> None:
    """Une ligne par offre et par variante : compteurs seulement, jamais un texte."""
    if progress is None:
        return
    state = f"échec ({result.error})" if result.error else f"{len(result.achievements)} acc."
    attendus = f", attendus {result.expected_hit}/{result.expected}" if not result.error else ""
    progress(f"{variant.label} : offre {number}/{total} ({result.id}) {state}{attendus}")


def run_variant(
    variant: Variant,
    cases: list[EvalCase],
    prepared: dict[str, Prepared],
    *,
    cv: CvSource,
    cv_cfg: CvConfig,
    api: OpenRouterClient | None,
    cache: LinesCache | None,
    extra_skills: list[str] | None = None,
    progress: Callable[[str], None] | None = None,
) -> list[CaseResult]:
    extra = extra_skills or []
    absent = frozenset(skill for case in cases for skill in case.missing)
    results: list[CaseResult] = []
    for number, case in enumerate(cases, start=1):
        item = prepared[case.id]
        info = OfferInfo(case.offer.title, case.offer.company, case.offer.location_label)
        written = None
        error = ""
        draft = item.draft
        if variant.model is not None and api is not None:

            def verify(candidate: Draft, info: OfferInfo = info) -> Verification:
                found = _content_rejections(candidate, cv, cv_cfg, info, extra)
                layout = layout_feedback(
                    candidate, cv, order=cv_cfg.order, key_max=cv_cfg.key_max, cache=cache
                )
                if layout.page1_excess_lines:
                    found.append(Rejection("page1", LAYOUT_CONTROL, "déborde"))
                return Verification(found, layout)

            try:
                written = write_draft(
                    item.context,
                    item.draft,
                    api=api,
                    model=variant.model,
                    temperature=cv_cfg.llm.temperature,
                    max_tokens=cv_cfg.llm.max_tokens,
                    max_tool_calls=cv_cfg.llm.max_tool_calls,
                    max_total_tokens=cv_cfg.llm.max_total_tokens,
                    verify=verify,
                )
                draft = written.draft
            except (WriterError, RenderError) as exc:
                error = type(exc).__name__
        if error:
            results.append(CaseResult.failed(case, item, error))
            _report(progress, variant, number, len(cases), results[-1])
            continue
        content = _content_rejections(draft, cv, cv_cfg, info, extra)
        try:
            first = written.first_rejections if written is not None else 0
            rendered = render_draft(
                draft,
                cv,
                content,
                order=cv_cfg.order,
                key_max=cv_cfg.key_max,
                letter_max_words=cv_cfg.letter.max_words,
                cache=cache,
                relevance={i: r.score for i, r in item.relevance.items()},
            )
        except RenderError:
            results.append(CaseResult.failed(case, item, "RenderError"))
            _report(progress, variant, number, len(cases), results[-1])
            continue
        results.append(
            measure_case(case, item, cv, draft, rendered, written, first, len(content), absent)
        )
        _report(progress, variant, number, len(cases), results[-1])
    return results


def prompt_version() -> str:
    return PROMPT_VERSION
