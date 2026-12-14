"""Profil de l'utilisateur (section 3 de la spec ``match``) : schéma, normalisation, empreinte.

Le vrai ``profile.yaml`` vit dans le dépôt privé d'exécution ; le dépôt public ne contient que
``config/profile.example.yaml`` (fictif). Les messages d'erreur ne reprennent jamais une valeur
saisie.
"""

import hashlib
import json
from pathlib import Path
from typing import Annotated, Any, Self

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    ValidationError,
    model_validator,
)

from vigie.career.skills import Skills
from vigie.career.source import CvSource, CvSourceError, load_cv_file
from vigie.errors import SafeMessageError
from vigie.match.config import MatchConfig
from vigie.radar.models import ContractType, RemoteMode
from vigie.radar.normalize import normalize_spaces

DEFAULT_PROFILE_PATH = Path("profile/profile.yaml")


class ProfileError(SafeMessageError):
    """Profil absent ou invalide. Le message ne contient jamais de valeur saisie."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SkillsConfig(_Strict):
    must_have: Skills = Field(default_factory=list)
    nice_to_have: Skills = Field(default_factory=list)
    avoid: Skills = Field(default_factory=list)

    @model_validator(mode="after")
    def _no_contradiction(self) -> Self:
        if set(self.avoid) & (set(self.must_have) | set(self.nice_to_have)):
            raise ValueError("une compétence ne peut pas être à la fois recherchée et à éviter")
        # Une compétence présente dans les deux listes recherchées compte comme must_have.
        self.nice_to_have = [s for s in self.nice_to_have if s not in set(self.must_have)]
        return self


class Preferences(_Strict):
    remote: list[RemoteMode] = Field(default_factory=list)
    contract_types: list[ContractType] = Field(default_factory=list)
    min_salary: float | None = Field(default=None, gt=0)
    languages: list[Annotated[str, Field(pattern=r"^[a-z]{2}$")]] = Field(default_factory=list)


_MOVED = (
    "« {field} » n'est plus dans profile.yaml : il est dans cv.yaml (source unique du parcours, "
    "spec cv 1.11) ; profile.yaml ne garde que les attentes (target_roles, skills, preferences)"
)


class Profile(_Strict):
    """Attentes de l'utilisateur ; le parcours vient de ``cv.yaml`` (``with_cv``)."""

    target_roles: list[str] = Field(min_length=1)
    skills: SkillsConfig
    preferences: Preferences = Field(default_factory=Preferences)
    _cv: CvSource | None = PrivateAttr(default=None)

    @model_validator(mode="before")
    @classmethod
    def _moved_fields(cls, data: Any) -> Any:
        if isinstance(data, dict):
            for field in ("summary", "experiences"):
                if field in data:
                    raise ValueError(_MOVED.format(field=field))
        return data

    @model_validator(mode="after")
    def _clean_text(self) -> Self:
        self.target_roles = [normalize_spaces(r) for r in self.target_roles]
        if not all(self.target_roles):
            raise ValueError("target_roles ne peut pas contenir de rôle vide")
        return self

    def with_cv(self, cv: CvSource) -> Self:
        """Rattache le CV de référence (source de l'accroche et des missions)."""
        self._cv = cv
        return self

    @property
    def career(self) -> CvSource:
        if self._cv is None:
            raise ProfileError("CV de référence non rattaché au profil (section cv absente)")
        return self._cv

    def normalized_content(self) -> dict[str, Any]:
        """Contenu normalisé de ``profile.yaml``, indépendant de la mise en forme du YAML et de
        l'ordre des listes de compétences (l'ordre des rôles est conservé)."""
        data = self.model_dump(mode="json")
        data["skills"] = {key: sorted(value) for key, value in data["skills"].items()}
        prefs = data["preferences"]
        prefs["remote"] = sorted(prefs["remote"])
        prefs["contract_types"] = sorted(prefs["contract_types"])
        prefs["languages"] = sorted(prefs["languages"])
        return data

    @property
    def profile_hash(self) -> str:
        """SHA-256 du contenu normalisé de ``profile.yaml`` et du ``cv_hash`` : identifie la version
        du couple utilisée pour un score."""
        payload = json.dumps(
            {"profile": self.normalized_content(), "cv_hash": self.career.cv_hash},
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _format_errors(exc: ValidationError) -> str:
    lines = [
        f"  - {'.'.join(str(part) for part in err['loc']) or '(racine)'} : {err['msg']}"
        for err in exc.errors(include_input=False, include_url=False)
    ]
    return "Profil invalide :\n" + "\n".join(lines)


def load_profile_text(text: str, cv: CvSource) -> Profile:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" (ligne {mark.line + 1}, colonne {mark.column + 1})" if mark else ""
        raise ProfileError(f"YAML invalide{where}") from None
    if not isinstance(data, dict):
        raise ProfileError("Profil invalide : le document doit être un dictionnaire YAML")
    try:
        return Profile.model_validate(data).with_cv(cv)
    except ValidationError as exc:
        raise ProfileError(_format_errors(exc)) from None


def load_profile_file(path: Path, cv: CvSource) -> Profile:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ProfileError(f"Fichier de profil illisible : {exc.strerror}") from None
    return load_profile_text(text, cv)


def load_match_profile(config: MatchConfig) -> Profile:
    """Profil de la configuration ``match`` avec le CV de ``cv.source`` (section ``cv`` requise)."""
    if config.cv_source is None:
        raise ProfileError("section cv absente : match lit le CV de référence (cv.source)")
    try:
        cv = load_cv_file(config.cv_source)
    except CvSourceError as exc:
        raise ProfileError(str(exc)) from None
    return load_profile_file(config.profile, cv)
