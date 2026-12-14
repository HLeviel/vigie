"""Rendu Typst du CV (section 8 de la spec ``cv``) : gabarit, données, PDF et requêtes.

Les données passent au gabarit en JSON par ``sys.inputs`` (jamais concaténées dans le code Typst).
Ce module sert au CV complet (``vigie cv full``), au contrôle de la page 1, à la mesure des lignes
et, avec ``draft_render``, au rendu d'un brouillon (deux pages, section clé, mises en gras).
Les polices sont celles que Typst embarque : le rendu et la mesure ne dépendent pas de la machine.
"""

import hashlib
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import typst

from vigie.career.source import (
    UNKNOWN_MONTH,
    UNKNOWN_YEAR,
    Achievement,
    Activity,
    Bullet,
    Certification,
    CvSource,
    Education,
    ExperienceLine,
    Identity,
    Job,
)
from vigie.cv import theme as theme_module

Language = Literal["fr", "en"]
TEMPLATE = Path(__file__).parent / "templates" / "cv.typ"

LABELS: dict[str, dict[str, str]] = {
    "fr": {
        "experience": "Expérience",
        "career": "Parcours",
        "skills": "Compétences",
        "education": "Formation",
        "certifications": "Certifications",
        "languages": "Langues",
        "achievements": "Réalisations",
        "key": "Expériences clés pour ce poste",
        "others": "Autres réalisations",
        "activities": "Activités",
        "present": "aujourd'hui",
        "until": "jusqu'en",
        "to": "à",
    },
    "en": {
        "experience": "Experience",
        "career": "Career",
        "skills": "Skills",
        "education": "Education",
        "certifications": "Certifications",
        "languages": "Languages",
        "achievements": "Achievements",
        "key": "Key experience for this role",
        "others": "Other achievements",
        "activities": "Interests",
        "present": "present",
        "until": "until",
        "to": "to",
    },
}
_MONTHS = {
    "fr": "janv. févr. mars avr. mai juin juil. août sept. oct. nov. déc.".split(),
    "en": "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(),
}


class RenderError(Exception):
    """Compilation Typst impossible. Le message ne contient aucune donnée du CV."""


def active_template() -> Path:
    """Gabarit du CV : celui de ``cv.template`` s'il est réglé, sinon le gabarit livré."""
    return theme_module.current().template or TEMPLATE


def template_version() -> str:
    """Empreinte du gabarit choisi, du thème et des polices (clé du cache de mesure, section 8)."""
    return theme_module.fingerprint(active_template().read_bytes())


def labels_for(language: Language) -> dict[str, str]:
    """Libellés de la langue, titres de section surchargés par ``cv.theme.section_titles``."""
    titles = theme_module.current().theme.section_titles
    return {**LABELS[language], **(titles.fr if language == "fr" else titles.en)}


def month_label(month: str | None, language: Language) -> str:
    if month is None:
        return labels_for(language)["present"]
    year, number = month.split("-")
    return f"{_MONTHS[language][int(number) - 1]} {year}"


def period(start: str, end: str | None, language: Language) -> str:
    """Période affichée, partout (section 8) : « janv. 2024 à mars 2025 », « … à aujourd'hui »,
    « jusqu'en mars 2025 » (début non renseigné, jamais 1970) ; en anglais « to », « present »,
    « until »."""
    labels = labels_for(language)
    if start == UNKNOWN_MONTH and end is not None:
        return f"{labels['until']} {month_label(end, language)}"
    return f"{month_label(start, language)} {labels['to']} {month_label(end, language)}"


UNKNOWN_START = "début non renseigné"  # ce que voient le contexte et le LLM


def shown_month(month: str) -> str:
    """Début tel que transmis au LLM : jamais la valeur conventionnelle 1970-01."""
    return UNKNOWN_START if month == UNKNOWN_MONTH else month


_SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*://", re.IGNORECASE)


def short_link(link: str) -> str:
    """Forme courte d'un lien : sans ``https://``, ``http://`` ni ``www.``, sans barre finale."""
    short = re.sub(r"^https?://", "", link.strip(), flags=re.IGNORECASE)
    short = re.sub(r"^www\.", "", short, flags=re.IGNORECASE)
    return short.rstrip("/") or link.strip()


def link_target(link: str) -> str:
    """URL complète, cible du lien cliquable : un lien sans schéma est lu comme du ``https``."""
    link = link.strip()
    return link if _SCHEME.match(link) else f"https://{link}"


def header_items(identity: Identity) -> list[dict[str, str | None]]:
    """Éléments de l'en-tête dans l'ordre : e-mail, téléphone, lieu, puis tous les liens saisis.

    Chaque élément est insécable au rendu ; seuls les liens ont une cible cliquable.
    """
    plain = [value for value in (identity.email, identity.phone, identity.location) if value]
    links = [link for link in identity.links if link.strip()]
    items: list[dict[str, str | None]] = [{"text": value, "url": None} for value in plain]
    items += [{"text": short_link(link), "url": link_target(link)} for link in links]
    return items


def shown_year(year: int) -> int | None:
    """Année affichée d'une formation ou d'une certification : aucune si non renseignée."""
    return None if year == UNKNOWN_YEAR else year


UNKNOWN_YEAR_LABEL = "année non renseignée"  # ce que voient le contexte et le LLM


def year_for_llm(year: int) -> int | str:
    """Année transmise au LLM : jamais la valeur conventionnelle 1970 (section 3)."""
    return UNKNOWN_YEAR_LABEL if year == UNKNOWN_YEAR else year


def experience_text(item: ExperienceLine, language: Language) -> str:
    """Ligne d'expérience dans la langue demandée : ``text_en`` en anglais s'il existe."""
    return item.text_en if language == "en" and item.text_en else item.text


def activity_text(item: Activity, language: Language) -> str:
    """Activité dans la langue demandée : ``text_en`` en anglais s'il existe."""
    return item.text_en if language == "en" and item.text_en else item.text


def activities_texts(cv: CvSource, language: Language) -> list[str]:
    return [activity_text(item, language) for item in cv.activities]


def achievement_summary(item: Achievement, language: Language) -> str:
    """Résumé dans la langue demandée : ``summary_en`` en priorité pour l'anglais."""
    return item.summary_en if language == "en" and item.summary_en else item.summary


def title_choices(item: Achievement, language: Language) -> list[tuple[str, str]]:
    """Intitulés d'un accomplissement (``id``, texte affiché), le défaut d'abord (son ``id`` est
    celui de l'accomplissement) ; l'anglais utilise ``title_en`` / ``text_en`` s'ils existent."""
    default = item.title_en if language == "en" and item.title_en else item.title
    return [
        (item.id, default),
        *((a.id, a.text_en if language == "en" and a.text_en else a.text) for a in item.alt_titles),
    ]


def title_text(item: Achievement, title_id: str | None, language: Language) -> str:
    """Intitulé affiché pour ``title_id`` (``None`` : le défaut) ; ``KeyError`` s'il est inconnu."""
    wanted = item.id if title_id is None else title_id
    return dict(title_choices(item, language))[wanted]


def bullet_text(item: Bullet, language: Language) -> str:
    """Puce dans la langue demandée : ``text_en`` en priorité pour l'anglais."""
    return item.text_en if language == "en" and item.text_en else item.text


def achievement_dates(start: str, end: str | None, language: Language) -> str:
    """Dates de la ligne de titre d'un accomplissement : même format que le parcours."""
    return period(start, end, language)


@dataclass(frozen=True)
class BulletView:
    id: str
    text: str


@dataclass(frozen=True)
class Part:
    """Une partie mesurable d'un accomplissement : ligne de titre, résumé ou une puce."""

    kind: Literal["title", "summary", "bullet"]
    key: str  # empreinte de ce qui est affiché (clé de la mesure et du cache)
    data: dict[str, str | None]


def _part(kind: Literal["title", "summary", "bullet"], **data: str | None) -> Part:
    payload = json.dumps({"kind": kind, **data}, sort_keys=True, ensure_ascii=False)
    key = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
    return Part(
        kind,
        key,
        {
            "key": key,
            "kind": kind,
            "title": None,
            "title_id": None,
            "client": None,
            "dates": None,
            "body": None,
            **data,
        },
    )


@dataclass(frozen=True)
class AchievementView:
    """Ce que le gabarit affiche d'un accomplissement : ligne de titre (titre, client, dates),
    résumé, puces gardées. Le texte du résumé et des puces change selon la langue."""

    id: str
    title: str
    client: str | None
    dates: str
    summary: str
    bullets: tuple[BulletView, ...] = ()
    title_id: str | None = None  # intitulé affiché : ``None`` ou ``id`` : le défaut

    def as_data(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "client": self.client,
            "dates": self.dates,
            "summary": self.summary,
            "bullets": [{"id": b.id, "text": b.text} for b in self.bullets],
        }

    def title_part(self) -> Part:
        return _part(
            "title",
            title=self.title,
            title_id=self.title_id or self.id,
            client=self.client,
            dates=self.dates,
        )

    def parts(self) -> list[Part]:
        """Parties affichées, dans l'ordre : la hauteur de l'accomplissement est leur somme."""
        return [
            self.title_part(),
            _part("summary", body=self.summary),
            *(_part("bullet", body=b.text) for b in self.bullets),
        ]


def achievement_view(
    cv: CvSource, item: Achievement, language: Language, title_id: str | None = None
) -> AchievementView:
    """Vue d'un accomplissement ; ``title_id`` choisit un intitulé (``None`` : le défaut)."""
    return AchievementView(
        item.id,
        title_text(item, title_id, language),
        item.client,
        achievement_dates(item.start, item.end, language),
        achievement_summary(item, language),
        tuple(BulletView(b.id, bullet_text(b, language)) for b in item.bullets),
        None if title_id in (None, item.id) else title_id,
    )


@dataclass(frozen=True)
class Page1:
    """Ce qu'un brouillon peut changer en page 1 : titre, accroche, lignes d'expérience,
    compétences, formation et certifications choisies, et gras.

    Le parcours (emplois) et les langues n'y figurent pas : ils sont toujours recopiés du CV.
    ``None`` pour les lignes d'expérience, la formation ou les certifications : le modèle complet
    du CV de référence (toutes les lignes, toute la formation).
    """

    headline: str
    summary: tuple[str, ...]
    skills: tuple[tuple[str, tuple[str, ...]], ...]
    bold_jobs: frozenset[str] = frozenset()
    bold_terms: tuple[str, ...] = ()
    experience: tuple[str, ...] | None = None  # textes affichés
    education: tuple[str, ...] | None = None  # `id` retenus
    certifications: tuple[str, ...] | None = None  # `id` retenus


def page1_experience(cv: CvSource, page1: Page1, language: Language) -> list[str]:
    if page1.experience is not None:
        return list(page1.experience)
    return [experience_text(item, language) for item in cv.experience]


def page1_education(cv: CvSource, page1: Page1) -> list[Education]:
    keep = None if page1.education is None else set(page1.education)
    return [e for e in cv.education if keep is None or e.id in keep]


def page1_certifications(cv: CvSource, page1: Page1) -> list[Certification]:
    keep = None if page1.certifications is None else set(page1.certifications)
    return [c for c in cv.certifications if keep is None or c.id in keep]


@dataclass(frozen=True)
class Section:
    """Section de la page 2 : un titre et les accomplissements, déjà dans l'ordre d'affichage."""

    title: str
    items: tuple[AchievementView, ...]


def reference_page1(cv: CvSource) -> Page1:
    """Page 1 du CV de référence : celle du CV complet, sans mise en gras."""
    return Page1(
        headline=cv.identity.headline,
        summary=tuple(item.text for item in cv.summary),
        skills=tuple((g.name, tuple(g.labels)) for g in cv.skills_groups),
    )


def bold_segments(text: str, terms: tuple[str, ...]) -> list[dict[str, Any]]:
    """Découpe ``text`` en segments ``{text, bold}`` ; les termes (mot pour mot, sensibles à la
    casse) sont en gras. Le gras est une donnée, jamais du balisage dans le texte."""
    spans: list[tuple[int, int]] = []
    for term in terms:
        start = text.find(term) if term else -1
        while start != -1:
            spans.append((start, start + len(term)))
            start = text.find(term, start + len(term))
    merged: list[tuple[int, int]] = []
    for begin, end in sorted(spans):
        if merged and begin <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((begin, end))
    segments: list[dict[str, Any]] = []
    cursor = 0
    for begin, end in merged:
        if begin > cursor:
            segments.append({"text": text[cursor:begin], "bold": False})
        segments.append({"text": text[begin:end], "bold": True})
        cursor = end
    if cursor < len(text):
        segments.append({"text": text[cursor:], "bold": False})
    return segments


def _job_data(job: Job, language: Language, page1: Page1) -> dict[str, Any]:
    return {
        "title": job.title,
        "employer": job.employer,
        "location": job.location,
        "period": period(job.start, job.end, language),
        "description": job.description,
        "bold": job.id in page1.bold_jobs,
        "segments": bold_segments(job.description, page1.bold_terms) if job.description else [],
    }


def build_inputs(
    cv: CvSource,
    language: Language,
    mode: Literal["full", "page1", "measure", "draft"],
    achievements: list[AchievementView],
    *,
    page1: Page1 | None = None,
    sections: list[Section] | None = None,
    parts: Sequence[Part] = (),
) -> dict[str, str]:
    """Entrées Typst : un seul objet JSON, passé tel quel au gabarit."""
    identity = cv.identity
    page1 = page1 or reference_page1(cv)
    data = {
        "mode": mode,
        "lang": language,
        "labels": labels_for(language),
        "theme": theme_module.current().theme.model_dump(),
        "identity": {"name": identity.name, "contact": header_items(identity)},
        "headline": page1.headline,
        "summary": list(page1.summary),
        "experience": page1_experience(cv, page1, language),
        "career": [_job_data(job, language, page1) for job in cv.career],
        "skills": [{"name": name, "items": list(items)} for name, items in page1.skills],
        "education": [
            {"degree": e.degree, "school": e.school, "year": shown_year(e.year)}
            for e in page1_education(cv, page1)
        ],
        "certifications": [
            {"name": c.name, "year": shown_year(c.year)} for c in page1_certifications(cv, page1)
        ],
        "languages": [{"name": lang.name, "level": lang.level} for lang in cv.languages],
        "activities": activities_texts(cv, language),
        "achievements": [view.as_data() for view in achievements],
        "parts": [part.data for part in parts],  # mode `measure` : parties à mesurer
        "sections": [
            {"title": part.title, "items": [view.as_data() for view in part.items]}
            for part in sections or []
        ],
    }
    return {"data": json.dumps(data, ensure_ascii=False)}


def _detail(exc: Exception) -> str:
    return " ".join(str(exc).split())[:300]


def compile_pdf(inputs: dict[str, str], *, detail: bool = False) -> bytes:
    """PDF du gabarit actif. La racine Typst est le dossier du gabarit : il ne peut lire aucun
    autre fichier. ``detail`` ajoute le message de Typst (données fictives seulement : il peut
    citer le contenu des données)."""
    template = active_template()
    try:
        return typst.compile(
            template,
            root=template.parent,
            sys_inputs=inputs,
            ignore_system_fonts=True,
            font_paths=theme_module.font_paths(),
        )
    except (typst.TypstError, RuntimeError) as exc:
        message = "compilation Typst impossible (gabarit ou données invalides)"
        raise RenderError(f"{message} : {_detail(exc)}" if detail else message) from None


def query_marks(inputs: dict[str, str], *, detail: bool = False) -> list[dict[str, Any]]:
    """Valeurs des marques ``<m>`` posées par le gabarit (mesures, fin de la page 1)."""
    template = active_template()
    try:
        raw = typst.query(
            template,
            "<m>",
            root=template.parent,
            field="value",
            sys_inputs=inputs,
            ignore_system_fonts=True,
            font_paths=theme_module.font_paths(),
        )
    except (typst.TypstError, RuntimeError) as exc:
        message = "requête Typst impossible (gabarit ou données invalides)"
        raise RenderError(f"{message} : {_detail(exc)}" if detail else message) from None
    marks = json.loads(raw)
    if not isinstance(marks, list):  # pragma: no cover - `query` renvoie toujours une liste
        raise RenderError("réponse Typst inattendue")
    return [mark for mark in marks if isinstance(mark, dict)]


def all_views(cv: CvSource, language: Language) -> list[AchievementView]:
    return [achievement_view(cv, item, language) for item in cv.achievements]


def full_cv_pdf(cv: CvSource, language: Language) -> bytes:
    """CV complet : page 1 puis tous les accomplissements, sur autant de pages que nécessaire."""
    return compile_pdf(build_inputs(cv, language, "full", all_views(cv, language)))


def page1_fits(cv: CvSource, language: Language) -> bool:
    """Vrai si la page 1 (accroche et compétences complètes) tient sur une seule page."""
    marks = query_marks(build_inputs(cv, language, "page1", []))
    pages = [mark["page"] for mark in marks if mark.get("kind") == "page1-end"]
    return pages == [1]
