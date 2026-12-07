"""Rendu Typst du CV (section 8 de la spec ``cv``) : gabarit, données, PDF et requêtes.

Les données passent au gabarit en JSON par ``sys.inputs`` (jamais concaténées dans le code Typst).
Ce module sert, à l'étape 4, au CV complet (``vigie cv full``), au contrôle de la page 1 et à la
mesure des lignes ; le rendu d'un brouillon (deux pages, section clé) viendra à l'étape 4 bis.
Les polices sont celles que Typst embarque : le rendu et la mesure ne dépendent pas de la machine.
"""

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import typst

from vigie.cv.source import Achievement, CvSource, Job

Language = Literal["fr", "en"]
TEMPLATE = Path(__file__).parent / "templates" / "cv.typ"

LABELS: dict[str, dict[str, str]] = {
    "fr": {
        "career": "Expérience",
        "skills": "Compétences",
        "education": "Formation",
        "certifications": "Certifications",
        "languages": "Langues",
        "achievements": "Réalisations",
        "present": "présent",
    },
    "en": {
        "career": "Experience",
        "skills": "Skills",
        "education": "Education",
        "certifications": "Certifications",
        "languages": "Languages",
        "achievements": "Achievements",
        "present": "present",
    },
}
_MONTHS = {
    "fr": "janv. févr. mars avr. mai juin juil. août sept. oct. nov. déc.".split(),
    "en": "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(),
}


class RenderError(Exception):
    """Compilation Typst impossible. Le message ne contient aucune donnée du CV."""


def template_version() -> str:
    """Empreinte du gabarit : change dès que le fichier change (clé du cache de mesure)."""
    return hashlib.sha256(TEMPLATE.read_bytes()).hexdigest()[:12]


def month_label(month: str | None, language: Language) -> str:
    if month is None:
        return LABELS[language]["present"]
    year, number = month.split("-")
    return f"{_MONTHS[language][int(number) - 1]} {year}"


def period(start: str, end: str | None, language: Language) -> str:
    return f"{month_label(start, language)} – {month_label(end, language)}"


def achievement_text(item: Achievement, language: Language) -> str:
    """Texte dans la langue demandée : ``text_en`` en priorité pour l'anglais, sinon ``text``."""
    return item.text_en if language == "en" and item.text_en else item.text


@dataclass(frozen=True)
class AchievementView:
    """Ce que le gabarit affiche d'un accomplissement ; le texte, lui, change selon la langue."""

    id: str
    title: str
    meta: str
    text: str

    def as_data(self) -> dict[str, str]:
        return {"id": self.id, "title": self.title, "meta": self.meta, "text": self.text}

    def fingerprint(self) -> str:
        """Empreinte de tout ce qui influe sur les lignes mesurées."""
        payload = json.dumps(self.as_data(), sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def achievement_view(cv: CvSource, item: Achievement, language: Language) -> AchievementView:
    job = next(job for job in cv.career if job.id == item.job)
    parts = [job.title, job.employer, *([item.client] if item.client else [])]
    meta = f"{' · '.join(parts)} · {period(item.start, item.end, language)}"
    return AchievementView(item.id, item.title, meta, achievement_text(item, language))


def _job_data(job: Job, language: Language) -> dict[str, Any]:
    return {
        "title": job.title,
        "employer": job.employer,
        "location": job.location,
        "period": period(job.start, job.end, language),
        "description": job.description,
    }


def build_inputs(
    cv: CvSource,
    language: Language,
    mode: Literal["full", "page1", "measure"],
    achievements: list[AchievementView],
) -> dict[str, str]:
    """Entrées Typst : un seul objet JSON, passé tel quel au gabarit."""
    identity = cv.identity
    contact = [v for v in (identity.email, identity.phone, identity.location, *identity.links) if v]
    data = {
        "mode": mode,
        "lang": language,
        "labels": LABELS[language],
        "identity": {"name": identity.name, "contact": contact},
        "headline": identity.headline,
        "summary": [item.text for item in cv.summary],
        "career": [_job_data(job, language) for job in cv.career],
        "skills": [{"name": g.name, "items": g.labels} for g in cv.skills_groups],
        "education": [
            {"degree": e.degree, "school": e.school, "year": e.year} for e in cv.education
        ],
        "certifications": [{"name": c.name, "year": c.year} for c in cv.certifications],
        "languages": [{"name": lang.name, "level": lang.level} for lang in cv.languages],
        "achievements": [view.as_data() for view in achievements],
    }
    return {"data": json.dumps(data, ensure_ascii=False)}


def compile_pdf(inputs: dict[str, str]) -> bytes:
    try:
        return typst.compile(TEMPLATE, sys_inputs=inputs, ignore_system_fonts=True)
    except (typst.TypstError, RuntimeError):
        raise RenderError("compilation Typst impossible (gabarit ou données invalides)") from None


def query_marks(inputs: dict[str, str]) -> list[dict[str, Any]]:
    """Valeurs des marques ``<m>`` posées par le gabarit (mesures, fin de la page 1)."""
    try:
        raw = typst.query(
            TEMPLATE, "<m>", field="value", sys_inputs=inputs, ignore_system_fonts=True
        )
    except (typst.TypstError, RuntimeError):
        raise RenderError("requête Typst impossible (gabarit ou données invalides)") from None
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
