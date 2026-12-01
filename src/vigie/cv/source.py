"""CV de référence ``cv.yaml`` (section 3 de la spec ``cv``) : schéma, identifiants, empreinte.

Le vrai ``cv.yaml`` vit dans le dépôt privé d'exécution ; le dépôt public ne contient que
``config/cv.example.yaml`` (entièrement fictif). Les messages d'erreur ne reprennent jamais une
valeur saisie. Le bloc ``identity`` n'entre jamais dans l'empreinte ``cv_hash``.
"""

import hashlib
import json
import re
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Annotated, Any, Self

import yaml
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)

from vigie.match.profile import Profile, Skills, normalize_skill
from vigie.radar.normalize import normalize_spaces

_ID = re.compile(r"^[a-z0-9.-]+$")
_MONTH = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


class CvSourceError(Exception):
    """CV de référence absent ou invalide. Le message ne contient jamais de valeur saisie."""


def _check_id(value: str) -> str:
    if not _ID.match(value):
        raise ValueError("identifiant attendu : lettres minuscules, chiffres, « . » et « - »")
    return value


def _check_month(value: object) -> str | None:
    if value is None:
        return None
    # ``2021-01`` est lu comme une chaîne par YAML ; une date complète ou un entier sont refusés.
    if isinstance(value, date) or not isinstance(value, str) or not _MONTH.match(value):
        raise ValueError("mois attendu au format AAAA-MM")
    return value


def _required_month(value: str) -> str:
    return _check_month(value) or ""


def _clean(value: str) -> str:
    cleaned = normalize_spaces(value)
    if not cleaned:
        raise ValueError("le texte ne peut pas être vide")
    return cleaned


Id = Annotated[str, AfterValidator(_check_id)]
Text = Annotated[str, AfterValidator(_clean)]
Month = Annotated[str, AfterValidator(_required_month)]
OptionalMonth = Annotated[str | None, AfterValidator(_check_month)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Identity(_Strict):
    """Jamais envoyé au LLM (section 6) ; hors de l'empreinte."""

    name: Text
    headline: Text
    email: str | None = None
    phone: str | None = None
    location: str | None = None
    links: list[str] = Field(default_factory=list)


class SummarySource(_Strict):
    id: Id
    text: Text


class Achievement(_Strict):
    id: Id
    text: Text
    skills: Skills = Field(default_factory=list)
    text_en: Text | None = None  # version anglaise facultative, prioritaire pour la langue `en`


class Experience(_Strict):
    id: Id
    title: Text
    company: Text
    location: str | None = None
    start: Month
    end: OptionalMonth = None  # None : en cours
    achievements: list[Achievement] = Field(default_factory=list)

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.end is not None and self.end < self.start:
            raise ValueError("end doit être postérieur ou égal à start")
        return self


class Project(_Strict):
    id: Id
    name: Text
    url: str | None = None
    text: Text
    skills: Skills = Field(default_factory=list)
    text_en: Text | None = None


class Education(_Strict):
    id: Id
    degree: Text
    school: Text
    year: int = Field(gt=1900, lt=2200)


class Certification(_Strict):
    id: Id
    name: Text
    year: int = Field(gt=1900, lt=2200)


class Language(_Strict):
    name: Text
    level: Text


class CvSource(_Strict):
    identity: Identity
    summary: list[SummarySource] = Field(default_factory=list)
    experiences: list[Experience] = Field(default_factory=list)
    projects: list[Project] = Field(default_factory=list)
    education: list[Education] = Field(default_factory=list)
    certifications: list[Certification] = Field(default_factory=list)
    languages: list[Language] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique_ids(self) -> Self:
        # Les brouillons citent les sources par `id` : un identifiant désigne une seule chose.
        seen: set[str] = set()
        for source_id in self.all_ids():
            if source_id in seen:
                raise ValueError("identifiants non uniques dans le fichier")
            seen.add(source_id)
        return self

    def all_ids(self) -> Iterator[str]:
        yield from (item.id for item in self.summary)
        for exp in self.experiences:
            yield exp.id
            yield from (achievement.id for achievement in exp.achievements)
        yield from (project.id for project in self.projects)
        yield from (item.id for item in self.education)
        yield from (item.id for item in self.certifications)

    def normalized_content(self) -> dict[str, Any]:
        """Contenu normalisé hors ``identity``, indépendant de la mise en forme du YAML et de
        l'ordre des compétences (l'ordre des expériences, des puces et des sections est conservé).
        """
        data = self.model_dump(mode="json", exclude={"identity"})
        for exp in data["experiences"]:
            for achievement in exp["achievements"]:
                achievement["skills"] = sorted(achievement["skills"])
        for project in data["projects"]:
            project["skills"] = sorted(project["skills"])
        return data

    @property
    def cv_hash(self) -> str:
        """SHA-256 du contenu normalisé : identifie la version du CV auquel un brouillon se
        rapporte."""
        payload = json.dumps(
            self.normalized_content(), sort_keys=True, ensure_ascii=False, separators=(",", ":")
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def achievement_count(self) -> int:
        return sum(len(exp.achievements) for exp in self.experiences)


def _format_errors(exc: ValidationError) -> str:
    lines = [
        f"  - {'.'.join(str(part) for part in err['loc']) or '(racine)'} : {err['msg']}"
        for err in exc.errors(include_input=False, include_url=False)
    ]
    return "CV de référence invalide :\n" + "\n".join(lines)


def load_cv_text(text: str) -> CvSource:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" (ligne {mark.line + 1}, colonne {mark.column + 1})" if mark else ""
        raise CvSourceError(f"YAML invalide{where}") from None
    if not isinstance(data, dict):
        raise CvSourceError("CV de référence invalide : le document doit être un dictionnaire YAML")
    try:
        return CvSource.model_validate(data)
    except ValidationError as exc:
        raise CvSourceError(_format_errors(exc)) from None


def load_cv_file(path: Path) -> CvSource:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise CvSourceError(f"CV de référence illisible : {exc.strerror}") from None
    return load_cv_text(text)


def compare_with_profile(cv: CvSource, profile: Profile) -> list[str]:
    """Divergences entre les expériences du CV et celles de ``profile.yaml`` (section 3).

    Rapprochement par employeur (forme normalisée). Les messages désignent une position et un
    champ, jamais une valeur saisie. Ne lève rien : ce sont des signalements, pas des erreurs.
    """
    divergences: list[str] = []
    profile_by_company = {
        normalize_skill(exp.company): (index, exp)
        for index, exp in enumerate(profile.experiences, start=1)
        if exp.company
    }
    matched: set[int] = set()
    for position, exp in enumerate(cv.experiences, start=1):
        found = profile_by_company.get(normalize_skill(exp.company))
        if found is None:
            divergences.append(f"expérience {position} du CV : employeur absent du profil")
            continue
        index, other = found
        matched.add(index)
        where = f"expérience {position} du CV (profil : {index})"
        if normalize_skill(exp.title) != normalize_skill(other.title):
            divergences.append(f"{where} : intitulé différent")
        if exp.start != other.start:
            divergences.append(f"{where} : début différent")
        if exp.end != other.end:
            divergences.append(f"{where} : fin différente")
    for index in range(1, len(profile.experiences) + 1):
        if index not in matched:
            divergences.append(f"expérience {index} du profil : absente du CV")
    return divergences
