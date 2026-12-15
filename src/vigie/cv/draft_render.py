"""Composition du CV d'un brouillon : deux pages Typst, Markdown et rapport (sections 7 et 8 de la
spec ``cv``).

Les décisions d'échec fermé (quoi retirer ou remplacer) sont prises par ``fail_closed`` ; ce module
les applique, compose le PDF et le Markdown, mesure la mise en page sur le PDF (pas sur le budget en
lignes, qui est prudent) et recommence jusqu'à ce que le CV tienne sur deux pages. Un CV rendu ne
contient donc aucune phrase non vérifiée.
"""

import json
import math
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from typing import Any

from vigie.career.source import Achievement, CvSource
from vigie.cv.fail_closed import (
    LAYOUT_CONTROL,
    Order,
    Placed,
    Plan,
    chronological,
    next_victim,
    page1_candidates,
    plan_draft,
    section_blocks,
)
from vigie.cv.markdown import escape, markdown_contact
from vigie.cv.measure import LinesCache, Measures, measure_views
from vigie.cv.render import (
    AchievementView,
    BulletView,
    Language,
    Page1,
    RenderError,
    Section,
    achievement_view,
    activities_texts,
    bold_segments,
    build_inputs,
    compile_pdf,
    experience_text,
    header_items,
    labels_for,
    page1_certifications,
    page1_education,
    page1_experience,
    period,
    query_marks,
    shown_year,
    template_version,
)
from vigie.cv.schema import Draft, LetterParagraph
from vigie.cv.verify import Rejection


def slug(text: str) -> str:
    """Nom réduit à ``[a-z0-9-]`` pour un nom de fichier (entreprise)."""
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-") or "offre"


def output_stem(company: str, today: date) -> str:
    return f"cv-{slug(company)}-{today.isoformat()}"


def _year_suffix(year: int) -> str:
    shown = shown_year(year)
    return "" if shown is None else f", {shown}"


def _markdown_description(text: str, terms: tuple[str, ...]) -> str:
    parts = bold_segments(text, terms)
    return "".join(
        f"**{escape(part['text'])}**" if part["bold"] else escape(part["text"]) for part in parts
    )


def to_markdown(cv: CvSource, language: Language, page1: Page1, sections: list[Section]) -> str:
    """Même contenu que le PDF, pour relecture et copier-coller dans un formulaire."""
    labels = labels_for(language)
    identity = cv.identity
    contact = [markdown_contact(item) for item in header_items(identity)]
    out = [f"# {escape(identity.name)}", "", escape(page1.headline)]
    if contact:
        out += ["", " · ".join(contact)]
    if page1.summary:
        out += ["", escape(" ".join(page1.summary))]
    experience = page1_experience(cv, page1, language)
    if experience:
        out += ["", f"## {labels['experience']}", ""]
        out += [f"- {escape(text)}" for text in experience]
    out += ["", f"## {labels['career']}", ""]
    for job in cv.career:
        employer = escape(job.employer)
        employer = f"**{employer}**" if job.id in page1.bold_jobs else employer
        place = f", {escape(job.location)}" if job.location else ""
        out.append(
            f"**{escape(job.title)}** — {employer}{place} ({period(job.start, job.end, language)})"
        )
        if job.description:
            out.append(_markdown_description(job.description, page1.bold_terms))
        out.append("")
    if page1.skills:
        out += [f"## {labels['skills']}", ""]
        out += [
            f"- **{escape(name)}** : {escape(', '.join(items))}" for name, items in page1.skills
        ]
        out.append("")
    education = page1_education(cv, page1)
    if education:
        out += [f"## {labels['education']}", ""]
        out += [
            f"- {escape(e.degree)} — {escape(e.school)}{_year_suffix(e.year)}" for e in education
        ]
        out.append("")
    certifications = page1_certifications(cv, page1)
    if certifications:
        out += [f"## {labels['certifications']}", ""]
        out += [f"- {escape(c.name)}{_year_suffix(c.year)}" for c in certifications]
        out.append("")
    if cv.languages:
        out += [f"## {labels['languages']}", ""]
        out += [f"- {escape(item.name)} ({escape(item.level)})" for item in cv.languages]
        out.append("")
    for section in sections:
        out += [f"## {section.title}", ""]
        for view in section.items:
            client = f" / {escape(view.client)}" if view.client else ""
            out += [f"### {escape(view.title)}{client} ({view.dates})", "", escape(view.summary)]
            if view.bullets:
                out += ["", *(f"- {escape(bullet.text)}" for bullet in view.bullets)]
            out.append("")
    if cv.activities:
        out += [f"## {labels['activities']}", ""]
        out.append(" · ".join(escape(text) for text in activities_texts(cv, language)))
    return "\n".join(out).rstrip() + "\n"


@dataclass(frozen=True)
class RenderedDraft:
    pdf: bytes
    markdown: str
    report: dict[str, Any]
    rejections: tuple[Rejection, ...]  # ceux du vérificateur, puis ceux de la mise en page
    letter: tuple[
        LetterParagraph, ...
    ]  # phrases de lettre conservées (rendu de la lettre : étape 7)


@dataclass(frozen=True)
class _Composition:
    """Ce que la composition en mémoire apprend d'une sélection : pages et place libre."""

    inputs: dict[str, str]
    page1_ok: bool
    page1_overflow_pt: float | None  # points en excès en page 1 (``None`` : gabarit sans mesure)
    late: tuple[Placed, ...]  # accomplissements qui ne sont pas sur la page 2
    pages: int | None
    free_pt: float | None  # place libre sous le dernier bloc de la page 2, en points


def _compose(
    cv: CvSource,
    language: Language,
    page1: Page1,
    key: list[Placed],
    others: list[Placed],
    views: Mapping[str, AchievementView],
) -> _Composition:
    sections = section_blocks(cv, language, key, others, views)
    inputs = build_inputs(cv, language, "draft", [], page1=page1, sections=sections)
    marks = query_marks(inputs)
    page1_marks = [m for m in marks if m.get("kind") == "page1-end"]
    page1_ok = [m.get("page") for m in page1_marks] == [1]
    overflow = page1_marks[0].get("overflow-pt") if len(page1_marks) == 1 else None
    page1_overflow = float(overflow) if isinstance(overflow, int | float) else None
    placed = {m["id"]: m["page"] for m in marks if m.get("kind") == "placed"}
    end = next((m for m in marks if m.get("kind") == "end"), None)
    late = tuple(p for p in [*key, *others] if placed.get(p.id) != 2)
    return _Composition(
        inputs,
        page1_ok,
        page1_overflow,
        late,
        int(end["pages"]) if end is not None else None,
        float(end["free-pt"]) if end is not None else None,
    )


def _excess(measures: Measures, key: list[Placed], others: list[Placed]) -> int:
    """Lignes en trop (calcul en points, spec 1.2), au moins une quand la composition déborde."""
    heights = [measures.heights[p.id] for p in [*key, *others]]
    sections = max(1, bool(key) + bool(others))
    return max(1, measures.budget.excess_lines(heights, sections))


def _placed_view(
    cv: CvSource, item: Achievement, placed: Placed, language: Language
) -> AchievementView:
    """Ce qui est affiché : résumé (condensé ou source) et puces gardées, dans l'ordre saisi."""
    view = achievement_view(cv, item, language, placed.title)
    sources = {bullet.id: bullet for bullet in view.bullets}
    bullets = tuple(
        BulletView(bullet_id, text if text is not None else sources[bullet_id].text)
        for bullet_id, text in placed.bullets
    )
    summary = placed.summary if placed.summary is not None else view.summary
    return replace(view, summary=summary, bullets=bullets)


def _selection(
    plan: Plan, cv: CvSource, language: Language, order: Order, cache: LinesCache | None
) -> tuple[list[Placed], list[Placed], dict[str, AchievementView], Measures]:
    by_id = {item.id: item for item in cv.achievements}
    key = list(plan.key)  # section clé : ordre du brouillon (spec 1.2, section 5)
    others = chronological(list(plan.others), by_id, order)
    views: dict[str, AchievementView] = {}
    for placed in [*key, *others]:
        views[placed.id] = _placed_view(cv, by_id[placed.id], placed, language)
    return key, others, views, measure_views(cv, language, list(views.values()), cache)


@dataclass(frozen=True)
class LayoutFeedback:
    """Ce que la composition d'un brouillon apprend au LLM (outil de vérification, section 9)."""

    page1_excess_lines: (
        int  # lignes en trop en page 1 (0 si elle tient ; au moins 1 si elle déborde)
    )
    page2_excess_lines: int  # lignes en trop en page 2 (0 si elle tient)
    free_lines: int | None  # lignes entières libres en page 2 (``None`` si elle déborde)
    lines: dict[str, int]  # lignes mesurées de chaque accomplissement choisi, par ``id``


def layout_feedback(
    draft: Draft,
    cv: CvSource,
    *,
    order: Order = "recent_first",
    key_max: int = 3,
    cache: LinesCache | None = None,
) -> LayoutFeedback:
    """Compose le brouillon tel qu'il est écrit, en mémoire, sans rien retirer."""
    plan = plan_draft(draft, cv, [], key_max=key_max, letter_max_words=0)
    key, others, views, measures = _selection(plan, cv, draft.language, order, cache)
    composition = _compose(cv, draft.language, plan.page1, key, others, views)
    lines = {p.id: measures.lines[p.id] for p in [*key, *others]}
    if not composition.page1_ok:
        line_pt = measures.budget.line_pt
        overflow = composition.page1_overflow_pt
        # Sans mesure du gabarit (`overflow-pt` facultatif), une ligne au moins : elle déborde.
        excess = max(1, math.ceil(overflow / line_pt)) if overflow is not None and line_pt else 1
        return LayoutFeedback(excess, 0, None, lines)
    if composition.late or composition.pages != 2 or composition.free_pt is None:
        return LayoutFeedback(0, _excess(measures, key, others), None, lines)
    free = math.floor(composition.free_pt / measures.budget.line_pt)
    return LayoutFeedback(0, 0, free, lines)


def check_layout(
    draft: Draft,
    cv: CvSource,
    *,
    order: Order = "recent_first",
    key_max: int = 3,
    cache: LinesCache | None = None,
) -> list[Rejection]:
    """Contrôle « Mise en page » de ``verify`` : compose le brouillon tel qu'il est écrit, en
    mémoire, sans rien retirer. Un accomplissement inconnu est ignoré (rejeté par « Sources »)."""
    feedback = layout_feedback(draft, cv, order=order, key_max=key_max, cache=cache)
    if feedback.page1_excess_lines:
        return [Rejection("page1", LAYOUT_CONTROL, "déborde")]
    if feedback.page2_excess_lines or feedback.free_lines is None:
        element = f"{max(1, feedback.page2_excess_lines)} ligne(s) en trop"
        return [Rejection("achievements", LAYOUT_CONTROL, element)]
    return []


def ensure_clients_from_source(cv: CvSource, views: Sequence[AchievementView]) -> None:
    """Chaque client affiché dans le CV final est un ``client`` d'un accomplissement de ``cv.yaml``.

    Les clients sont recopiés, jamais générés : ce contrôle ferme la chaîne (un client qui n'est
    plus dans la description de l'emploi n'est plus protégé que par ce rapprochement). Le message
    ne contient aucun nom.
    """
    known = {item.client for item in cv.achievements if item.client}
    if any(view.client is not None and view.client not in known for view in views):
        raise RenderError("client absent du CV de référence")


def render_draft(
    draft: Draft,
    cv: CvSource,
    rejections: list[Rejection],
    *,
    order: Order = "recent_first",
    key_max: int = 3,
    letter_max_words: int = 250,
    cache: LinesCache | None = None,
    relevance: Mapping[str, float] | None = None,
    llm: Mapping[str, Any] | None = None,
    relevance_report: Mapping[str, Any] | None = None,
    offer_description: str | None = None,
) -> RenderedDraft:
    """CV de deux pages exactement, ne contenant que des éléments vérifiés ou recopiés du CV.

    ``llm`` (``model``, ``prompt_version``, ``calls``, ``tokens_in``, ``tokens_out``,
    ``verifications``, ``outcome``, ``cost``) alimente les clés ``llm`` et ``tokens`` du rapport ;
    ``None`` sans LLM. ``relevance_report`` : compteurs de la pertinence (fournisseur, modèle,
    appels, jetons, coût, non répondues), jamais de texte.
    """
    language: Language = draft.language
    plan = plan_draft(draft, cv, rejections, key_max=key_max, letter_max_words=letter_max_words)
    key, others, views, measures = _selection(plan, cv, language, order, cache)

    pinned = frozenset(cv.pinned_achievements())
    layout_rejections: list[Rejection] = []
    candidates = page1_candidates(plan.page1, cv, plan.droppable)
    level = 0
    while True:
        composition = _compose(cv, language, candidates[level][1], key, others, views)
        if not composition.page1_ok:
            if level + 1 >= len(candidates):
                raise RenderError("page 1 : déborde même avec le CV de référence")
            level += 1
            layout_rejections.append(Rejection("page1", LAYOUT_CONTROL, "déborde"))
            continue
        if not composition.late and composition.pages == 2 and composition.free_pt is not None:
            break
        victim = next_victim(key, others, relevance, pinned)
        if victim is None:  # il ne reste que des épinglés, qui ne sont jamais retirés
            raise RenderError("page 2 : deux pages exactement impossibles")
        excess = _excess(measures, key, others)
        (others if victim in others else key).remove(victim)
        layout_rejections.append(
            Rejection(
                f"{victim.group}[{victim.index}]", LAYOUT_CONTROL, f"{excess} ligne(s) en trop"
            )
        )
    ensure_clients_from_source(cv, [views[placed.id] for placed in [*key, *others]])
    pdf = compile_pdf(composition.inputs)
    page1_name, page1 = candidates[level]
    free_pt = max(0.0, composition.free_pt)
    shown = [*key, *others]
    heights = [measures.heights[p.id] for p in shown]
    sections = section_blocks(cv, language, key, others, views)
    report: dict[str, Any] = {
        "offer_uid": draft.offer_uid,
        "language": language,
        "layout": "key_first" if key else "chronological",
        "rationale": draft.rationale,
        # Lignes d'expérience affichées, avec leurs sources (le modèle si aucune n'est retenue).
        "experience": _experience_report(cv, language, page1, plan),
        "education": [e.id for e in page1_education(cv, page1)],
        "certifications": [c.id for c in page1_certifications(cv, page1)],
        # Activités : recopiées telles quelles, jamais transmises au LLM (section 3).
        "activities": activities_texts(cv, language),
        "pinned": sorted(pinned),
        "achievements": [
            {
                "id": p.id,
                "section": "key" if p in key else "others",
                "lines": measures.lines[p.id],
                "reformulated": p.condensed,
                "bullets": [bullet_id for bullet_id, _ in p.bullets],
            }
            for p in shown
        ],
        "page2": {
            "budget_lines": measures.budget.lines,
            "used_lines": sum(measures.lines[p.id] for p in shown),
            "occupied_pt": round(measures.budget.occupied_pt(heights, len(sections)), 2),
            "free_pt": round(free_pt, 2),
            "free_lines": math.floor(free_pt / measures.budget.line_pt),
        },
        "layout_rejections": len(layout_rejections),
        "page1": page1_name,
        "fallbacks": plan.fallbacks,
        "reformulations": {"kept": plan.kept_texts, "replaced_by_source": plan.replaced_texts},
        "letter": {"kept": len(plan.letter), "dropped": len(draft.letter) - len(plan.letter)},
        "gaps": list(plan.gaps),
        "rejections": [
            {"path": r.path, "control": r.control, "element": r.element}
            for r in [*rejections, *layout_rejections]
        ],
        "llm": (
            {
                "model": llm["model"],
                "prompt_version": llm["prompt_version"],
                "verifications": llm["verifications"],
                "outcome": llm["outcome"],
                "cost": llm["cost"],
            }
            if llm is not None
            else None
        ),
        "tokens": (
            {"calls": llm["calls"], "in": llm["tokens_in"], "out": llm["tokens_out"]}
            if llm is not None
            else None
        ),
        "relevance": dict(relevance_report) if relevance_report is not None else None,
        # « complète » (description fournie) ou « extrait » ; ``None`` quand l'offre n'est pas lue.
        "description": offer_description,
        "template": template_version(),
    }
    return RenderedDraft(
        pdf,
        to_markdown(cv, language, page1, sections),
        report,
        (*rejections, *layout_rejections),
        plan.letter,
    )


def _experience_report(
    cv: CvSource, language: Language, page1: Page1, plan: Plan
) -> list[dict[str, Any]]:
    if page1.experience is None:
        return [
            {"text": experience_text(item, language), "sources": [item.id]}
            for item in cv.experience
        ]
    return [
        {"text": text, "sources": list(sources)}
        for text, sources in zip(page1.experience, plan.experience_sources, strict=True)
    ]


def report_json(report: Mapping[str, Any]) -> str:
    return json.dumps(report, indent=2, ensure_ascii=False) + "\n"
