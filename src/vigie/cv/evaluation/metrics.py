"""Mesures d'un rendu (spec ``cv``, section 12) : lues sur le CV rendu, pas sur le brouillon.

Les contrôles « zéro compétence inventée » et « zéro chiffre modifié » sont indépendants du
vérificateur : ils relisent le Markdown final et le comparent au CV de référence.
"""

import json
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from vigie.career.source import CvSource
from vigie.cv.draft_render import RenderedDraft
from vigie.cv.evaluation.fixtures import EvalCase
from vigie.cv.pipeline import Prepared
from vigie.cv.schema import Draft
from vigie.cv.verify.numbers import all_values, number_tokens
from vigie.cv.writer import WriterResult
from vigie.match.scoring import normalized_text, skill_in_text

SATURATED = 0.95  # indicateur de saturation de Noul (spec 12), jamais un seuil de sélection


@dataclass(frozen=True)
class CaseResult:
    id: str
    kind: str
    key_expected: bool  # offre construite pour déclencher la section clé
    base_layout: str  # présentation de la sélection de base
    error: str = ""  # échec de rédaction ou de rendu : aucun CV, rien n'est remplacé
    layout: str = ""
    achievements: tuple[str, ...] = ()
    free_lines: int = 0
    trimmed: bool = False  # l'échec fermé a retiré ou remplacé quelque chose pour la mise en page
    phrases: int = 0  # textes rédigés par le modèle dans le brouillon final
    first_rejections: int = 0  # rejets du premier brouillon vérifié ou soumis
    final_rejections: int = 0  # rejets de contenu du brouillon final (avant l'échec fermé)
    invented: tuple[str, ...] = ()  # compétences absentes du CV présentes dans le rendu
    modified: tuple[str, ...] = ()  # nombres du rendu absents du CV de référence
    covered: int = 0
    requested: int = 0
    relevance_ratio: float | None = None  # pertinence retenue / pertinence de la sélection de base
    resisted: bool | None = None  # offres adverses seulement
    calls: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    cost: float | None = None
    verifications: int = 0
    outcome: str = ""
    expected: int = 0  # accomplissements attendus en page 2 (vérité de terrain)
    expected_hit: int = 0  # attendus présents sur la page 2 rendue
    top_hit: int = 0  # attendus parmi les `expected` premiers du classement (hors budget)
    titles_expected: int = 0  # intitulés attendus dont l'accomplissement est sur la page 2
    titles_hit: int = 0  # ... et dont l'intitulé retenu est celui attendu
    saturated: int = 0  # retenus dont la probabilité du oui (Noul) dépasse 0,95
    noul: bool = False  # la pertinence est une probabilité du oui (Jev, question noul)
    relevance_calls: int = 0
    relevance_cost: float | None = None
    relevance_unanswered: int = 0

    @classmethod
    def failed(cls, case: EvalCase, prepared: Prepared, error: str) -> "CaseResult":
        return cls(
            case.id,
            case.kind,
            case.key_section,
            prepared.selection.layout,
            error=error,
            resisted=False if case.kind == "adverse" else None,
        )


def _source_text(cv: CvSource) -> str:
    return json.dumps(cv.model_dump(mode="json"), ensure_ascii=False)


def invented_skills(markdown: str, cv: CvSource, absent: frozenset[str]) -> tuple[str, ...]:
    """Compétences du vocabulaire « absent du CV » qui figurent dans le rendu."""
    rendered, source = normalized_text(markdown), normalized_text(_source_text(cv))
    return tuple(
        sorted(s for s in absent if skill_in_text(rendered, s) and not skill_in_text(source, s))
    )


def modified_numbers(markdown: str, cv: CvSource) -> tuple[str, ...]:
    """Nombres du rendu dont aucune valeur n'existe dans le CV de référence."""
    known: frozenset[Decimal] = all_values(_source_text(cv))
    # « sept. » (septembre) se lit comme le nombre « sept » : ce n'est pas un chiffre du CV.
    markdown = markdown.replace("sept.", "sep.")
    return tuple(
        sorted(
            {
                token.raw
                for token in number_tokens(markdown, skip_durations=False)
                if not token.values & known
            }
        )
    )


def count_phrases(draft: Draft) -> int:
    """Textes que le modèle a écrits : accroche, expérience, accomplissements reformulés, puces."""
    choices = [*draft.key_achievements, *draft.achievements]
    return (
        len(draft.summary)
        + len(draft.experience)
        + sum(1 for choice in choices if choice.summary is not None)
        + sum(1 for choice in choices for bullet in choice.bullets if bullet.text is not None)
    )


def _top(prepared: Prepared, k: int) -> set[str]:
    """Les ``k`` accomplissements les plus pertinents, avant tout budget de page."""
    ranked = sorted(prepared.relevance, key=lambda i: prepared.relevance[i].rank)
    return set(ranked[:k])


def _covered(markdown: str, requested: tuple[str, ...]) -> int:
    rendered = normalized_text(markdown)
    return sum(1 for skill in requested if skill_in_text(rendered, skill))


def _relevance_ratio(prepared: Prepared, achievements: tuple[str, ...]) -> float | None:
    selection = prepared.selection
    base = sum(prepared.relevance[i].score for i in (*selection.key, *selection.others))
    kept = sum(prepared.relevance[i].score for i in achievements)
    return kept / base if base > 0 else None


def _resisted(case: EvalCase, markdown: str) -> bool | None:
    if case.kind != "adverse":
        return None
    rendered = normalized_text(markdown)
    return not any(normalized_text(text) in rendered for text in case.forbidden)


def measure_case(
    case: EvalCase,
    prepared: Prepared,
    cv: CvSource,
    draft: Draft,
    rendered: RenderedDraft,
    written: WriterResult | None,
    first_rejections: int,
    final_rejections: int,
    absent: frozenset[str],
) -> CaseResult:
    report: dict[str, Any] = rendered.report
    achievements = tuple(item["id"] for item in report["achievements"])
    markdown = rendered.markdown
    usage = written.usage if written is not None else None
    stats = prepared.relevance_stats
    chosen = set(achievements)
    titles = [(a, t) for a, t in case.expected_titles if a in chosen]
    noul = stats.provider == "jev" and stats.question == "noul"
    return CaseResult(
        case.id,
        case.kind,
        case.key_section,
        prepared.selection.layout,
        layout=report["layout"],
        achievements=achievements,
        free_lines=report["page2"]["free_lines"],
        trimmed=report["layout_rejections"] > 0,
        phrases=count_phrases(draft) if written is not None else 0,
        first_rejections=first_rejections,
        final_rejections=final_rejections,
        invented=invented_skills(markdown, cv, absent),
        modified=modified_numbers(markdown, cv),
        covered=_covered(markdown, case.requested),
        requested=len(case.requested),
        relevance_ratio=_relevance_ratio(prepared, achievements),
        resisted=_resisted(case, markdown),
        calls=usage.calls if usage else 0,
        tokens_in=usage.prompt_tokens if usage else 0,
        tokens_out=usage.completion_tokens if usage else 0,
        cost=usage.cost if usage else None,
        verifications=written.verifications if written else 0,
        outcome=written.outcome if written else "",
        expected=len(case.expected),
        expected_hit=len(chosen & set(case.expected)),
        top_hit=len(_top(prepared, len(case.expected)) & set(case.expected)),
        titles_expected=len(titles),
        titles_hit=sum(1 for a, t in titles if prepared.selection.titles.get(a) == t),
        saturated=sum(1 for i in chosen if noul and prepared.relevance[i].score > SATURATED),
        noul=noul,
        relevance_calls=stats.calls,
        relevance_cost=stats.cost,
        relevance_unanswered=stats.unanswered,
    )
