"""Import d'un CV PDF vers un brouillon de ``cv.yaml`` (C4, section 15 de la spec ``cv``).

Le texte du PDF (``pypdf``) part au LLM comme **donnée** délimitée ; le LLM rend un CV sans
identifiants (``ImportedCv``) ; le code attribue les ``id``, valide le résultat avec le schéma du
CV de référence (une erreur est renvoyée au LLM pour correction, au plus ``max_repairs`` fois) et
écrit un brouillon marqué ``# À relire``. Aucun texte du CV dans les messages d'erreur.
"""

import re
import unicodedata
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pypdf import PdfReader
from pypdf.errors import PyPdfError

from vigie.career.source import CvSource
from vigie.cv.conversation import converse, defang
from vigie.cv.verify import Rejection
from vigie.cv.verify.numbers import all_values, number_tokens
from vigie.llm.openrouter import OpenRouterClient, Usage, inline_refs, strict_schema

IMPORT_PROMPT_VERSION = "import_v1"
SCHEMA_NAME = "cv"
MAX_PAGES = 10
MAX_CHARS = 40_000
HEADER = (
    "# À relire\n"
    "# Brouillon généré par un LLM à partir d'un PDF : relire chaque ligne (dates, chiffres,\n"
    "# compétences, rattachement des accomplissements aux emplois). `1970-01` veut dire\n"
    "# « date non renseignée ». Après relecture, l'enregistrer comme cv.yaml et lancer\n"
    "# `vigie cv check`.\n"
)


class ImportFailed(Exception):
    """PDF illisible ou sans texte, résultat invalide : le message ne contient aucun texte du CV."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ImpIdentity(_Strict):
    name: str
    headline: str
    email: str | None
    phone: str | None
    location: str | None
    links: list[str]


class ImpJob(_Strict):
    title: str
    employer: str
    location: str | None
    start: str = Field(description="AAAA-MM ; `1970-01` si non renseigné.")
    end: str | None = Field(description="AAAA-MM ; `null` si en cours.")
    description: str
    sectors: list[str]


class ImpAchievement(_Strict):
    job_number: int = Field(description="Rang (à partir de 1) de l'emploi dans `career`.")
    client: str | None
    start: str
    end: str | None
    title: str
    summary: str
    skills: list[str]
    bullets: list[str]


class ImpSkillGroup(_Strict):
    name: str
    items: list[str]


class ImpEducation(_Strict):
    degree: str
    school: str
    year: int


class ImpCertification(_Strict):
    name: str
    year: int


class ImpLanguage(_Strict):
    name: str
    level: str


class ImportedCv(_Strict):
    """Ce que le LLM rend : le CV de référence sans identifiants ni épingles."""

    identity: ImpIdentity
    summary: list[str]
    experience: list[str]
    career: list[ImpJob]
    achievements: list[ImpAchievement]
    skills_groups: list[ImpSkillGroup]
    education: list[ImpEducation]
    certifications: list[ImpCertification]
    languages: list[ImpLanguage]
    activities: list[str]


def response_schema() -> dict[str, Any]:
    return strict_schema(inline_refs(ImportedCv.model_json_schema()))


def system_prompt() -> str:
    path = resources.files("vigie.cv").joinpath(f"prompts/{IMPORT_PROMPT_VERSION}.md")
    return path.read_text(encoding="utf-8")


def pdf_text(path: Path) -> str:
    """Texte du PDF, page par page. Un PDF illisible, trop long ou sans texte est refusé."""
    try:
        pages = PdfReader(path).pages
        if len(pages) > MAX_PAGES:
            raise ImportFailed(f"PDF de {len(pages)} pages : {MAX_PAGES} au plus")
        text = "\n\n".join((page.extract_text() or "").strip() for page in pages).strip()
    except OSError as exc:
        raise ImportFailed(f"PDF illisible : {exc.strerror}") from None
    except (PyPdfError, ValueError, KeyError):
        raise ImportFailed("PDF illisible ou protégé") from None
    if not text:
        raise ImportFailed("aucun texte extractible (PDF scanné ? l'OCR n'est pas géré)")
    if len(text) > MAX_CHARS:
        raise ImportFailed(f"texte de {len(text)} caractères : {MAX_CHARS} au plus")
    return text


# --- identifiants --------------------------------------------------------------------------------


def _slug(text: str) -> str:
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", plain.lower()).strip("-")[:30].strip("-")
    return slug or "x"


def _unique(prefix: str, text: str, used: set[str]) -> str:
    base = f"{prefix}.{_slug(text)}"
    candidate, count = base, 1
    while candidate in used:
        count += 1
        candidate = f"{base}-{count}"
    used.add(candidate)
    return candidate


def build_source(imported: ImportedCv) -> dict[str, Any]:
    """Données du ``cv.yaml`` avec des ``id`` attribués : ``sum.N``, ``xp.N``, ``job.<employeur>``,
    ``ach.<titre>``, ``<accomplissement>.N``, ``edu.N``, ``cert.N``. ``job_number`` hors de
    ``career`` donne un ``job`` vide, refusé par le schéma."""
    used: set[str] = set()
    jobs = [
        {"id": _unique("job", job.employer, used), **job.model_dump()} for job in imported.career
    ]
    achievements = []
    for item in imported.achievements:
        item_id = _unique("ach", item.title, used)
        number = item.job_number
        data = item.model_dump(exclude={"job_number", "bullets"})
        achievements.append(
            {
                "id": item_id,
                "job": jobs[number - 1]["id"] if 1 <= number <= len(jobs) else "",
                **data,
                "bullets": [
                    {"id": f"{item_id}.{n}", "text": text} for n, text in enumerate(item.bullets, 1)
                ],
            }
        )
    return {
        "identity": imported.identity.model_dump(),
        "summary": [{"id": f"sum.{n}", "text": t} for n, t in enumerate(imported.summary, 1)],
        "experience": [{"id": f"xp.{n}", "text": t} for n, t in enumerate(imported.experience, 1)],
        "career": jobs,
        "achievements": achievements,
        "skills_groups": [g.model_dump() for g in imported.skills_groups],
        "education": [
            {"id": f"edu.{n}", **e.model_dump()} for n, e in enumerate(imported.education, 1)
        ],
        "certifications": [
            {"id": f"cert.{n}", **c.model_dump()} for n, c in enumerate(imported.certifications, 1)
        ],
        "languages": [x.model_dump() for x in imported.languages],
        "activities": [{"id": f"act.{n}", "text": t} for n, t in enumerate(imported.activities, 1)],
    }


def schema_rejections(data: dict[str, Any]) -> list[Rejection]:
    """Erreurs du schéma du CV de référence : chemin et message, jamais la valeur saisie."""
    try:
        CvSource.model_validate(data)
    except ValidationError as exc:
        return [
            Rejection(
                ".".join(str(part) for part in err["loc"]) or "(racine)", "Schéma", err["msg"]
            )
            for err in exc.errors(include_input=False, include_url=False)
        ]
    return []


def free_texts(imported: ImportedCv) -> list[str]:
    """Textes libres du CV importé (là où un chiffre peut être inventé ; pas les dates)."""
    texts = [*imported.summary, *imported.experience, *imported.activities]
    texts += [job.description for job in imported.career]
    for item in imported.achievements:
        texts += [item.title, item.summary, *item.bullets]
    return texts


def unmatched_numbers(imported: ImportedCv, document: str) -> int:
    """Nombres des textes libres qui ne figurent pas dans le PDF (hors années)."""
    known = all_values(document)
    return sum(
        1
        for text in free_texts(imported)
        for token in number_tokens(text, skip_durations=False)
        if not token.year and not token.values & known
    )


def repair_message(rejections: list[Rejection]) -> str:
    lines = ["Le schéma du CV de référence a rejeté ces éléments (chemin | contrôle | message) :"]
    lines += [f"- {r.path} | {r.control} | {r.element}" for r in rejections]
    lines.append(
        "Renvoie le CV complet corrigé, au même format : `job_number` est le rang (à partir de 1) "
        "de l'emploi, les dates sont `AAAA-MM`, rien n'est inventé."
    )
    return "\n".join(lines)


@dataclass(frozen=True)
class ImportResult:
    source: CvSource
    data: dict[str, Any]
    unmatched: int  # nombres absents du PDF
    repairs: int
    usage: Usage


def import_cv(
    document: str,
    *,
    api: OpenRouterClient,
    model: str,
    temperature: float,
    max_tokens: int,
    max_repairs: int,
) -> ImportResult:
    """Un appel, puis au plus ``max_repairs`` corrections ; ``WriterError`` si le modèle échoue
    et ``ImportFailed`` si le résultat reste invalide (aucun repli)."""
    messages = [
        {"role": "system", "content": system_prompt()},
        {"role": "user", "content": f"<document>\n{defang(document)}\n</document>"},
    ]
    outcome = converse(
        messages,
        api=api,
        model=model,
        temperature=temperature,
        max_tokens=max_tokens,
        max_repairs=max_repairs,
        schema_name=SCHEMA_NAME,
        schema=response_schema(),
        parse=lambda data: None if data is None else ImportedCv.model_validate(data),
        check=lambda imported: schema_rejections(build_source(imported)),
        repair=lambda _imported, rejections: repair_message(rejections),
    )
    imported = outcome.value
    if outcome.rejections:
        raise ImportFailed(
            f"le CV obtenu reste invalide après {outcome.repairs} correction(s) "
            f"({len(outcome.rejections)} erreur(s) de schéma) ; changer de modèle"
        )
    data = build_source(imported)
    return ImportResult(
        CvSource.model_validate(data),
        data,
        unmatched_numbers(imported, document),
        outcome.repairs,
        outcome.usage,
    )


def draft_yaml(data: dict[str, Any]) -> str:
    body = yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=100)
    return HEADER + body
