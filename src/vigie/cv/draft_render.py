"""Rendu d'un brouillon en CV de deux pages, échec fermé (sections 7 et 8 de la spec ``cv``).

Le brouillon ne contient ni parcours, ni titres, ni dates, ni clients : tout cela est recopié de
``cv.yaml`` à partir des ``id``. Ce module applique les rejets du vérificateur **en retirant ou en
remplaçant** l'élément fautif, jamais en le réparant :

- une reformulation rejetée est remplacée par le texte source ; un accomplissement dont la source
  est rejetée (inconnue, doublon) est retiré ;
- une phrase de lettre rejetée est supprimée ;
- un titre ou une accroche rejetés reviennent à ceux du CV de référence ; une compétence, un terme
  ou un emploi en gras rejetés sont retirés ;
- si la page 2 déborde (constaté sur le PDF, pas sur le budget en lignes, qui est prudent),
  les accomplissements sont retirés par pertinence croissante (ceux de la suite chronologique
  d'abord, puis ceux de la section clé) jusqu'à tenir ; si la page 1 déborde, les lignes
  d'expérience générées sont remplacées par les modèles, puis l'accroche par celle du CV de
  référence, puis les formations et certifications non épinglées sont retirées une à une.

L'ordre de présentation est imposé ici (chronologique selon ``cv.order``), quel que soit l'ordre
du brouillon. Un CV rendu ne contient donc aucune phrase non vérifiée et tient sur deux pages.
"""

import json
import math
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Any, Literal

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
    reference_page1,
    shown_year,
    template_version,
)
from vigie.cv.schema import AchievementChoice, Draft, LetterParagraph
from vigie.cv.source import Achievement, Certification, CvSource, Education
from vigie.cv.verify import Rejection
from vigie.match.profile import canonical_skill

LAYOUT_CONTROL = "Mise en page"
KEY = "key_achievements"
OTHERS = "achievements"
_INDEXED = re.compile(r"^(?P<name>[a-z_]+)\[(?P<index>\d+)\](?:\.(?P<field>.+))?$")
_ITEM = re.compile(r"^items\[(?P<position>\d+)\]$")
_HIGHLIGHT = re.compile(r"^highlights\.(?P<kind>jobs|terms)\[(?P<index>\d+)\]$")
Order = Literal["recent_first", "oldest_first"]


@dataclass(frozen=True)
class Placed:
    """Un accomplissement retenu ; ``group`` et ``index`` retrouvent sa place dans le brouillon."""

    id: str
    group: str
    index: int
    rank: int  # position dans le brouillon (clé d'abord) : plus petit = cité plus tôt
    summary: str | None  # condensation conservée du résumé ; None : texte source
    bullets: tuple[tuple[str, str | None], ...] = ()  # puces gardées (`id`, condensation ou None)

    @property
    def condensed(self) -> bool:
        return self.summary is not None or any(text is not None for _, text in self.bullets)


@dataclass
class _Parsed:
    """Rejets du vérificateur, rangés par élément du brouillon."""

    headline: bool = False
    summary: bool = False
    experience: bool = False
    letter_total: bool = False
    fields: dict[tuple[str, int], set[str]] = field(default_factory=dict)
    highlight_jobs: set[int] = field(default_factory=set)
    highlight_terms: set[int] = field(default_factory=set)

    def at(self, name: str, index: int) -> set[str]:
        return self.fields.get((name, index), set())


def _parse(rejections: list[Rejection]) -> _Parsed:
    parsed = _Parsed()
    for rejection in rejections:
        path = rejection.path
        if path == "headline":
            parsed.headline = True
        elif path == "letter":
            parsed.letter_total = True
        elif path == "experience":  # trop de lignes, ou aucune : retour au modèle
            parsed.experience = True
        elif highlight := _HIGHLIGHT.match(path):
            target = (
                parsed.highlight_jobs if highlight["kind"] == "jobs" else parsed.highlight_terms
            )
            target.add(int(highlight["index"]))
        elif found := _INDEXED.match(path):
            if found["name"] == "summary":
                parsed.summary = True
            elif found["name"] == "experience":
                parsed.experience = True
            key = (found["name"], int(found["index"]))
            parsed.fields.setdefault(key, set()).add(found["field"] or "")
    return parsed


@dataclass(frozen=True)
class Plan:
    """Brouillon débarrassé de tout ce que le vérificateur a rejeté."""

    page1: Page1
    key: tuple[Placed, ...]
    others: tuple[Placed, ...]
    letter: tuple[LetterParagraph, ...]
    gaps: tuple[str, ...]
    experience_sources: tuple[tuple[str, ...], ...]  # sources de chaque ligne d'expérience gardée
    droppable: tuple[
        tuple[str, str], ...
    ]  # (rubrique, `id`) non épinglés, moins pertinents d'abord
    fallbacks: dict[str, bool]
    kept_texts: int  # reformulations conservées
    replaced_texts: int  # reformulations remplacées par le texte source


def _labels_by_skill(cv: CvSource) -> dict[str, str]:
    return {
        canonical: label
        for group in cv.skills_groups
        for canonical, label in zip(group.items, group.labels, strict=True)
    }


def _skills(draft: Draft, cv: CvSource, parsed: _Parsed) -> tuple[tuple[str, tuple[str, ...]], ...]:
    labels = _labels_by_skill(cv)
    groups = {group.name for group in cv.skills_groups}
    lines: list[tuple[str, tuple[str, ...]]] = []
    for index, line in enumerate(draft.skills):
        rejected = parsed.at("skills", index)
        if line.group not in groups or "group" in rejected:
            continue
        items: list[str] = []
        for position, item in enumerate(line.items):
            if f"items[{position}]" in rejected:
                continue
            label = labels.get(canonical_skill(item))
            if label is not None and label not in items:
                items.append(label)
        if items:
            lines.append((line.group, tuple(items)))
    return tuple(lines)


def _picked(
    name: str, wanted: list[str], items: Sequence[Education | Certification], parsed: _Parsed
) -> tuple[tuple[str, ...], list[tuple[str, str]]]:
    """Formation ou certifications retenues, dans l'ordre du CV : les choisies valides et toutes
    les épinglées. Renvoie aussi les non épinglées, la dernière citée (la moins pertinente) d'abord.
    """
    known = {item.id for item in items}
    chosen: list[str] = []
    for index, item_id in enumerate(wanted):
        if item_id in known and item_id not in chosen and not parsed.at(name, index):
            chosen.append(item_id)
    pinned = {item.id for item in items if item.pin}
    kept = tuple(item.id for item in items if item.id in pinned or item.id in chosen)
    droppable = [(name, item_id) for item_id in reversed(chosen) if item_id not in pinned]
    return kept, droppable


def _bullets(
    choice: AchievementChoice, item: Achievement, rejected: set[str]
) -> tuple[tuple[tuple[str, str | None], ...], int, int]:
    """Puces gardées, dans l'ordre saisi : une puce rejetée (autre accomplissement, doublon) est
    retirée, une condensation rejetée est remplacée par la puce source."""
    order = {bullet.id: position for position, bullet in enumerate(item.bullets)}
    chosen: dict[str, str | None] = {}
    kept = replaced = 0
    for index, bullet in enumerate(choice.bullets):
        if f"bullets[{index}].source" in rejected or bullet.source not in order:
            continue
        if bullet.source in chosen:
            continue
        text = bullet.text
        if text is not None:
            if f"bullets[{index}].text" in rejected:
                text = None
                replaced += 1
            else:
                kept += 1
        chosen[bullet.source] = text
    return tuple(sorted(chosen.items(), key=lambda pair: order[pair[0]])), kept, replaced


def _choices(
    draft: Draft, cv: CvSource, parsed: _Parsed, key_max: int
) -> tuple[list[Placed], list[Placed], int, int]:
    by_id = {item.id: item for item in cv.achievements}
    known = set(by_id)
    seen: set[str] = set()
    placed: dict[str, list[Placed]] = {KEY: [], OTHERS: []}
    kept = replaced = 0
    rank = 0
    for name, choices in ((KEY, draft.key_achievements), (OTHERS, draft.achievements)):
        for index, choice in enumerate(choices):
            rank += 1
            rejected = parsed.at(name, index)
            if "source" in rejected or choice.source not in known or choice.source in seen:
                continue
            seen.add(choice.source)
            summary = choice.summary
            if summary is not None:
                if "summary" in rejected:
                    summary = None
                    replaced += 1
                else:
                    kept += 1
            bullets, bullet_kept, bullet_replaced = _bullets(choice, by_id[choice.source], rejected)
            kept, replaced = kept + bullet_kept, replaced + bullet_replaced
            placed[name].append(Placed(choice.source, name, index, rank, summary, bullets))
    # Section clé : seulement avec `key_first`, `key_max` éléments au plus ; le reste passe dans la
    # suite chronologique (la règle ne dépend pas des rejets, elle est imposée au rendu).
    key = placed[KEY] if draft.layout == "key_first" else []
    others = [*placed[KEY][len(key) :], *placed[OTHERS]]
    if len(key) > key_max:
        key, others = key[:key_max], [*key[key_max:], *others]
    # Un accomplissement épinglé omis est ajouté, texte source : il figure dans tout CV produit.
    for item in cv.achievements:
        if item.pin and item.id not in seen:
            rank += 1
            every = tuple((bullet.id, None) for bullet in item.bullets)
            others.append(Placed(item.id, OTHERS, len(draft.achievements), rank, None, every))
    return key, others, kept, replaced


def plan_draft(
    draft: Draft,
    cv: CvSource,
    rejections: list[Rejection],
    *,
    key_max: int,
    letter_max_words: int,
) -> Plan:
    """Applique l'échec fermé aux rejets du vérificateur (voir le docstring du module)."""
    parsed = _parse(rejections)
    reference = reference_page1(cv)
    headline = reference.headline if parsed.headline else draft.headline
    summary = reference.summary if parsed.summary else tuple(s.text for s in draft.summary)
    skills = _skills(draft, cv, parsed)
    jobs = {job.id for job in cv.career}
    bold_jobs = frozenset(
        job_id
        for index, job_id in enumerate(draft.highlights.jobs)
        if job_id in jobs and index not in parsed.highlight_jobs
    )
    bold_terms = tuple(
        term
        for index, term in enumerate(draft.highlights.terms)
        if term and index not in parsed.highlight_terms
    )
    # Lignes d'expérience : une ligne rejetée, trop de lignes ou aucune ligne : retour au modèle
    # complet du CV de référence (None).
    generated = bool(draft.experience) and bool(cv.experience) and not parsed.experience
    education, dropped_education = _picked("education", draft.education, cv.education, parsed)
    certifications, dropped_certs = _picked(
        "certifications", draft.certifications, cv.certifications, parsed
    )
    page1 = Page1(
        headline,
        summary,
        skills or reference.skills,
        bold_jobs,
        bold_terms,
        experience=tuple(line.text for line in draft.experience) if generated else None,
        education=education,
        certifications=certifications,
    )

    letter = [
        paragraph for index, paragraph in enumerate(draft.letter) if not parsed.at("letter", index)
    ]
    while letter and sum(len(p.text.split()) for p in letter) > letter_max_words:
        letter.pop()  # lettre trop longue : on retire la fin, jamais on ne la raccourcit
    gaps = tuple(gap for index, gap in enumerate(draft.gaps) if not parsed.at("gaps", index))

    key, others, kept, replaced = _choices(draft, cv, parsed, key_max)
    return Plan(
        page1,
        tuple(key),
        tuple(others),
        tuple(letter),
        gaps,
        tuple(tuple(line.sources) for line in draft.experience) if generated else (),
        tuple([*dropped_certs, *dropped_education]),
        {
            "headline": parsed.headline,
            "summary": parsed.summary,
            "experience": not generated and bool(cv.experience),
            "skills": not skills,
        },
        kept,
        replaced,
    )


# --- ordre, budget, retraits ---------------------------------------------------------------


def _chronological(
    items: list[Placed], by_id: Mapping[str, Achievement], order: Order
) -> list[Placed]:
    def when(placed: Placed) -> tuple[str, str]:
        item = by_id[placed.id]
        return (item.start, item.end or "9999-12")  # « en cours » est le plus récent

    return sorted(items, key=when, reverse=order == "recent_first")


def _victim(
    key: list[Placed],
    others: list[Placed],
    relevance: Mapping[str, float] | None,
    pinned: frozenset[str] = frozenset(),
) -> Placed | None:
    """Prochain accomplissement à retirer : le moins pertinent, la suite avant la section clé.

    Un épinglé n'est jamais retiré : ``None`` quand il ne reste que des épinglés. Sans pertinence
    calculée (étape 5), le dernier cité du brouillon est le moins pertinent.
    """
    pool = [p for p in others if p.id not in pinned] or [p for p in key if p.id not in pinned]
    if not pool:
        return None

    def score(placed: Placed) -> tuple[float, int]:
        value = relevance.get(placed.id, 0.0) if relevance is not None else -float(placed.rank)
        return (value, -placed.rank)

    return min(pool, key=score)


# --- rendu ------------------------------------------------------------------------------------


def _sections(
    cv: CvSource,
    language: Language,
    key: list[Placed],
    others: list[Placed],
    views: Mapping[str, AchievementView],
) -> list[Section]:
    labels = labels_for(language)

    def part(title: str, items: list[Placed]) -> Section:
        return Section(title, tuple(views[p.id] for p in items))

    if key:
        sections = [part(labels["key"], key)]
        if others:
            sections.append(part(labels["others"], others))
        return sections
    return [part(labels["achievements"], others)]  # vide : la page 2 existe toujours


def _page1_candidates(
    page1: Page1, cv: CvSource, droppable: tuple[tuple[str, str], ...]
) -> list[tuple[str, Page1]]:
    """Page 1 de plus en plus prudentes (spec cv 7) : brouillon, lignes d'expérience du modèle,
    modèles complets, puis formation et certifications non épinglées retirées une à une (la moins
    pertinente d'abord). Le gras ne fait pas l'objet d'un palier."""
    templates = replace(page1, experience=None)
    reference = replace(
        reference_page1(cv), education=page1.education, certifications=page1.certifications
    )
    candidates = [
        ("brouillon", page1),
        ("modèles", templates),
        ("référence", reference),
    ]
    current = reference
    for name, item_id in droppable:
        if name == "education":
            current = replace(
                current, education=tuple(i for i in current.education or () if i != item_id)
            )
        else:
            current = replace(
                current,
                certifications=tuple(i for i in current.certifications or () if i != item_id),
            )
        candidates.append(("référence réduite", current))
    unique: list[tuple[str, Page1]] = []
    for name, candidate in candidates:
        if all(candidate != other for _, other in unique):
            unique.append((name, candidate))
    return unique


def slug(text: str) -> str:
    """Nom réduit à ``[a-z0-9-]`` pour un nom de fichier (entreprise)."""
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-") or "offre"


def output_stem(company: str, today: date) -> str:
    return f"cv-{slug(company)}-{today.isoformat()}"


def _escape(text: str) -> str:
    return re.sub(r"([\\`*_\[\]<>|#])", r"\\\1", text)


def _markdown_contact(item: dict[str, str | None]) -> str:
    """Élément d'en-tête : texte seul, ou lien court dont la cible est l'URL complète."""
    text = _escape(item["text"] or "")
    if item["url"] is None:
        return text
    target = re.sub(r"[ ()<>]", lambda m: f"%{ord(m.group()):02X}", item["url"])
    return f"[{text}]({target})"


def _year_suffix(year: int) -> str:
    shown = shown_year(year)
    return "" if shown is None else f", {shown}"


def _markdown_description(text: str, terms: tuple[str, ...]) -> str:
    parts = bold_segments(text, terms)
    return "".join(
        f"**{_escape(part['text'])}**" if part["bold"] else _escape(part["text"]) for part in parts
    )


def to_markdown(cv: CvSource, language: Language, page1: Page1, sections: list[Section]) -> str:
    """Même contenu que le PDF, pour relecture et copier-coller dans un formulaire."""
    labels = labels_for(language)
    identity = cv.identity
    contact = [_markdown_contact(item) for item in header_items(identity)]
    out = [f"# {_escape(identity.name)}", "", _escape(page1.headline)]
    if contact:
        out += ["", " · ".join(contact)]
    if page1.summary:
        out += ["", _escape(" ".join(page1.summary))]
    experience = page1_experience(cv, page1, language)
    if experience:
        out += ["", f"## {labels['experience']}", ""]
        out += [f"- {_escape(text)}" for text in experience]
    out += ["", f"## {labels['career']}", ""]
    for job in cv.career:
        employer = _escape(job.employer)
        employer = f"**{employer}**" if job.id in page1.bold_jobs else employer
        place = f", {_escape(job.location)}" if job.location else ""
        out.append(
            f"**{_escape(job.title)}** — {employer}{place} ({period(job.start, job.end, language)})"
        )
        if job.description:
            out.append(_markdown_description(job.description, page1.bold_terms))
        out.append("")
    if page1.skills:
        out += [f"## {labels['skills']}", ""]
        out += [
            f"- **{_escape(name)}** : {_escape(', '.join(items))}" for name, items in page1.skills
        ]
        out.append("")
    education = page1_education(cv, page1)
    if education:
        out += [f"## {labels['education']}", ""]
        out += [
            f"- {_escape(e.degree)} — {_escape(e.school)}{_year_suffix(e.year)}" for e in education
        ]
        out.append("")
    certifications = page1_certifications(cv, page1)
    if certifications:
        out += [f"## {labels['certifications']}", ""]
        out += [f"- {_escape(c.name)}{_year_suffix(c.year)}" for c in certifications]
        out.append("")
    if cv.languages:
        out += [f"## {labels['languages']}", ""]
        out += [f"- {_escape(item.name)} ({_escape(item.level)})" for item in cv.languages]
        out.append("")
    for section in sections:
        out += [f"## {section.title}", ""]
        for view in section.items:
            client = f" / {_escape(view.client)}" if view.client else ""
            out += [f"### {_escape(view.title)}{client} ({view.dates})", "", _escape(view.summary)]
            if view.bullets:
                out += ["", *(f"- {_escape(bullet.text)}" for bullet in view.bullets)]
            out.append("")
    if cv.activities:
        out += [f"## {labels['activities']}", ""]
        out.append(" · ".join(_escape(text) for text in activities_texts(cv, language)))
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
    sections = _sections(cv, language, key, others, views)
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
    view = achievement_view(cv, item, language)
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
    others = _chronological(list(plan.others), by_id, order)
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
) -> RenderedDraft:
    """CV de deux pages exactement, ne contenant que des éléments vérifiés ou recopiés du CV.

    ``llm`` (``model``, ``prompt_version``, ``calls``, ``tokens_in``, ``tokens_out``,
    ``verifications``, ``outcome``, ``cost``) alimente les clés ``llm`` et ``tokens`` du rapport ;
    ``None`` sans LLM.
    """
    language: Language = draft.language
    plan = plan_draft(draft, cv, rejections, key_max=key_max, letter_max_words=letter_max_words)
    key, others, views, measures = _selection(plan, cv, language, order, cache)

    pinned = frozenset(cv.pinned_achievements())
    layout_rejections: list[Rejection] = []
    candidates = _page1_candidates(plan.page1, cv, plan.droppable)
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
        victim = _victim(key, others, relevance, pinned)
        if victim is None:  # il ne reste que des épinglés, qui ne sont jamais retirés
            raise RenderError("page 2 : deux pages exactement impossibles")
        excess = _excess(measures, key, others)
        (others if victim in others else key).remove(victim)
        layout_rejections.append(
            Rejection(
                f"{victim.group}[{victim.index}]", LAYOUT_CONTROL, f"{excess} ligne(s) en trop"
            )
        )
    pdf = compile_pdf(composition.inputs)
    page1_name, page1 = candidates[level]
    free_pt = max(0.0, composition.free_pt)
    shown = [*key, *others]
    heights = [measures.heights[p.id] for p in shown]
    sections = _sections(cv, language, key, others, views)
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
