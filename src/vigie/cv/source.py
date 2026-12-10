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
    StrictBool,
    ValidationError,
    model_validator,
)

from vigie.match.profile import Profile, Skills, canonical_skill, normalize_skill
from vigie.radar.normalize import normalize_spaces

_ID = re.compile(r"^[a-z0-9.-]+$")
_MONTH = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
# Convention (section 3, « Dates non renseignées ») : ce mois ou cette année veut dire « non
# renseignée ». La valeur n'est jamais affichée ni transmise au LLM.
UNKNOWN_MONTH = "1970-01"
UNKNOWN_YEAR = 1970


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


def _check_period(start: str, end: str | None) -> None:
    if end is not None and end < start:
        raise ValueError("end doit être postérieur ou égal à start")
    if start == UNKNOWN_MONTH and end is None:
        raise ValueError("début non renseigné : la fin est obligatoire (ni début ni fin connus)")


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


class ExperienceLine(_Strict):
    """Ligne de synthèse de la page 1 (« 15 ans en… ») : recopiée telle quelle, jamais réécrite."""

    id: Id
    text: Text
    text_en: Text | None = None  # version anglaise facultative, prioritaire pour la langue `en`


class Activity(_Strict):
    """Activité de fin de CV : recopiée telle quelle, jamais transmise au LLM (section 3)."""

    id: Id
    text: Text
    text_en: Text | None = None


class Job(_Strict):
    """Emploi du parcours professionnel (page 1) : recopié tel quel au rendu, jamais réécrit."""

    id: Id
    title: Text
    employer: Text
    location: str | None = None
    start: Month
    end: OptionalMonth = None  # None : en cours
    description: Annotated[str, AfterValidator(normalize_spaces)] = (
        ""  # secteur, employeur, clients
    )
    sectors: list[Text] = Field(default_factory=list)  # termes que le LLM peut mettre en gras

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        _check_period(self.start, self.end)
        return self


class Bullet(_Strict):
    """Puce d'un accomplissement : sans compétences (le LLM juge), recopiée ou condensée."""

    id: Id
    text: Text
    text_en: Text | None = None  # version anglaise facultative, prioritaire pour la langue `en`


class AltTitle(_Strict):
    """Intitulé alternatif d'un accomplissement : une autre façon, vraie, de le nommer (§3)."""

    id: Id
    text: Text
    text_en: Text | None = None  # version anglaise facultative, prioritaire pour la langue `en`


class Achievement(_Strict):
    """Accomplissement (page 2) rattaché à un emploi ; ses dates, titre et client sont recopiés."""

    id: Id
    job: Id
    client: Text | None = None  # doit figurer mot pour mot dans la description de l'emploi
    start: Month
    end: OptionalMonth = None  # None : en cours
    title: Text  # intitulé par défaut
    title_en: Text | None = None  # version anglaise facultative de l'intitulé par défaut
    alt_titles: list[AltTitle] = Field(default_factory=list)  # choisis par le LLM selon l'offre
    summary: Text
    summary_en: Text | None = None  # version anglaise facultative, prioritaire pour la langue `en`
    skills: Skills = Field(default_factory=list)
    bullets: list[Bullet] = Field(default_factory=list)
    pin: StrictBool = False  # toujours présent dans tout CV produit (section 3, « Épingles »)

    @model_validator(mode="before")
    @classmethod
    def _renamed_fields(cls, data: Any) -> Any:
        # Spec 1.5 : `text` et `text_en` sont devenus `summary` et `summary_en`.
        if isinstance(data, dict) and ("text" in data or "text_en" in data):
            raise ValueError("« text » et « text_en » sont renommés « summary » et « summary_en »")
        return data

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        _check_period(self.start, self.end)
        return self


class SkillGroup(_Strict):
    name: Text
    items: Skills = Field(default_factory=list)
    # Graphie saisie (« RAG », « AWS »), pour l'affichage : `items` est normalisé (forme
    # canonique, minuscules). Calculé au chargement, jamais saisi, hors de l'empreinte.
    labels: list[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _keep_spelling(cls, data: Any) -> Any:
        if isinstance(data, dict):
            if "labels" in data:
                raise ValueError("labels est calculé : ne pas le saisir")
            raw = data.get("items")
            if isinstance(raw, list):
                labels: list[str] = []
                for entry in raw:
                    if isinstance(entry, str) and normalize_spaces(entry):
                        labels.append(normalize_spaces(entry))
                return {**data, "labels": labels}
        return data

    @model_validator(mode="after")
    def _align_labels(self) -> Self:
        # Une graphie par compétence normalisée (la première), dans l'ordre de `items`.
        spelling: dict[str, str] = {}
        for label in self.labels:
            spelling.setdefault(canonical_skill(label), label)
        self.labels = [spelling[item] for item in self.items]
        return self


class Education(_Strict):
    id: Id
    degree: Text
    school: Text
    year: int = Field(gt=1900, lt=2200)
    pin: StrictBool = False


class Certification(_Strict):
    id: Id
    name: Text
    year: int = Field(gt=1900, lt=2200)
    pin: StrictBool = False


class Language(_Strict):
    name: Text
    level: Text


class CvSource(_Strict):
    identity: Identity
    summary: list[SummarySource] = Field(default_factory=list)
    experience: list[ExperienceLine] = Field(default_factory=list)
    career: list[Job] = Field(default_factory=list)
    achievements: list[Achievement] = Field(default_factory=list)
    skills_groups: list[SkillGroup] = Field(default_factory=list)
    education: list[Education] = Field(default_factory=list)
    certifications: list[Certification] = Field(default_factory=list)
    languages: list[Language] = Field(default_factory=list)
    activities: list[Activity] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique_ids(self) -> Self:
        # Les brouillons citent les sources par `id` : un identifiant désigne une seule chose.
        seen: set[str] = set()
        for source_id in self.all_ids():
            if source_id in seen:
                raise ValueError("identifiants non uniques dans le fichier")
            seen.add(source_id)
        return self

    @model_validator(mode="after")
    def _achievements_fit_their_job(self) -> Self:
        # Les messages désignent une position (à partir de 1), jamais une valeur saisie.
        jobs = {job.id: job for job in self.career}
        for position, item in enumerate(self.achievements, start=1):
            job = jobs.get(item.job)
            if job is None:
                raise ValueError(f"accomplissement {position} : emploi de rattachement inconnu")
            # Un début non renseigné (emploi ou accomplissement) rend la comparaison des débuts
            # sans objet ; celle des fins s'applique toujours.
            starts_known = UNKNOWN_MONTH not in (item.start, job.start)
            if starts_known and item.start < job.start:
                raise ValueError(
                    f"accomplissement {position} : début antérieur à celui de l'emploi"
                )
            if job.end is not None and (item.end is None or item.end > job.end):
                raise ValueError(
                    f"accomplissement {position} : fin postérieure à celle de l'emploi"
                )
            if item.client is not None and item.client not in job.description:
                raise ValueError(
                    f"accomplissement {position} : client absent de la description de l'emploi"
                )
        return self

    def unknown_dates(self) -> int:
        """Nombre de dates non renseignées (emplois, accomplissements, formations, diplômes)."""
        return (
            sum(job.start == UNKNOWN_MONTH for job in self.career)
            + sum(item.start == UNKNOWN_MONTH for item in self.achievements)
            + sum(item.year == UNKNOWN_YEAR for item in self.education)
            + sum(item.year == UNKNOWN_YEAR for item in self.certifications)
        )

    def pinned_achievements(self) -> list[str]:
        return [item.id for item in self.achievements if item.pin]

    def all_ids(self) -> Iterator[str]:
        yield from (item.id for item in self.summary)
        yield from (item.id for item in self.experience)
        yield from (job.id for job in self.career)
        yield from (item.id for item in self.achievements)
        yield from (alt.id for item in self.achievements for alt in item.alt_titles)
        yield from (bullet.id for item in self.achievements for bullet in item.bullets)
        yield from (item.id for item in self.education)
        yield from (item.id for item in self.certifications)
        yield from (item.id for item in self.activities)

    def normalized_content(self) -> dict[str, Any]:
        """Contenu normalisé hors ``identity``, indépendant de la mise en forme du YAML et de
        l'ordre des compétences (l'ordre des emplois, des accomplissements et des sections est
        conservé).
        """
        data = self.model_dump(mode="json", exclude={"identity"})
        # Une épingle absente et une épingle `false` sont le même contenu, comme une liste
        # d'activités vide et absente : l'empreinte d'un CV sans épingle ni activité ne change pas.
        for section in ("achievements", "education", "certifications"):
            for item in data[section]:
                if not item["pin"]:
                    del item["pin"]
        if not data["activities"]:
            del data["activities"]
        for achievement in data["achievements"]:
            achievement["skills"] = sorted(achievement["skills"])
            # Intitulés absents, `title_en` absent ou liste vide : même contenu que l'ancien format.
            if achievement["title_en"] is None:
                del achievement["title_en"]
            if not achievement["alt_titles"]:
                del achievement["alt_titles"]
        for group in data["skills_groups"]:
            group["items"] = sorted(group["items"])
            del group["labels"]  # graphie d'affichage : sans effet sur le contenu
        return data

    @property
    def cv_hash(self) -> str:
        """SHA-256 du contenu normalisé : identifie la version du CV auquel un brouillon se
        rapporte."""
        payload = json.dumps(
            self.normalized_content(), sort_keys=True, ensure_ascii=False, separators=(",", ":")
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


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
    """Divergences entre le parcours (``career``) et les expériences de ``profile.yaml``.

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
    for position, job in enumerate(cv.career, start=1):
        found = profile_by_company.get(normalize_skill(job.employer))
        if found is None:
            divergences.append(f"emploi {position} du CV : employeur absent du profil")
            continue
        index, other = found
        matched.add(index)
        where = f"emploi {position} du CV (profil : {index})"
        if normalize_skill(job.title) != normalize_skill(other.title):
            divergences.append(f"{where} : intitulé différent")
        if job.start != other.start:
            divergences.append(f"{where} : début différent")
        if job.end != other.end:
            divergences.append(f"{where} : fin différente")
    for index in range(1, len(profile.experiences) + 1):
        if index not in matched:
            divergences.append(f"expérience {index} du profil : absente du parcours du CV")
    return divergences
