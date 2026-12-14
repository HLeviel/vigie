"""Brouillon de CV et de lettre (section 6 de la spec ``cv``) : schéma pydantic et export JSON.

Le brouillon est ce que rédige le LLM (OpenRouter). Il ne contient ni identité, ni parcours, ni
texte d'intitulé (seulement un ``id``), ni dates ou clients d'accomplissements : le rendu les
recopie depuis ``cv.yaml`` à partir des ``id``. Ce module ne fait que valider la **structure** ;
les contrôles de contenu (sources, chiffres, compétences, présentation, longueur…) appartiennent
au vérificateur (étape 3).

Tous les champs sont obligatoires (aucune valeur par défaut) : le schéma reste ainsi utilisable
comme ``response_format`` strict d'OpenRouter pour la rédaction par LLM. Les messages d'erreur ne
reprennent jamais une valeur saisie.
"""

import json
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from vigie.career.source import Id
from vigie.llm.openrouter import inline_refs, strict_schema

# Une source citée par une phrase : un `id` du CV de référence, ou « offer » (lettre seulement ;
# cette restriction est un contrôle du vérificateur).
Source = Id
Sources = Annotated[
    list[Source], Field(min_length=1, description="`id` des sources citées (au moins une).")
]
Reformulation = Annotated[
    str | None,
    Field(
        min_length=1,
        description="Condensation du seul texte source (résumé ou puce) ; null : source recopiée.",
    ),
]


class DraftError(Exception):
    """Brouillon illisible ou invalide. Le message ne contient jamais de valeur saisie."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SummaryLine(_Strict):
    text: str = Field(min_length=1)
    sources: Sources


class ExperienceChoice(_Strict):
    """Ligne d'expérience de la page 1 : rédigée à partir du modèle, sources citées."""

    text: str = Field(min_length=1)
    sources: Sources


class Highlights(_Strict):
    """Mises en gras de la page 1 : appliquées par le gabarit, jamais par du balisage."""

    jobs: list[Source] = Field(description="`id` d'emplois de `career` à mettre en gras.")
    terms: list[str] = Field(
        description="Termes pris dans `sectors`, une description de `career` ou un `client`."
    )


class SkillsLine(_Strict):
    group: str = Field(min_length=1, description="Nom d'un groupe de `skills_groups`.")
    items: list[str] = Field(description="Compétences de ce groupe, dans l'ordre souhaité.")


class BulletChoice(_Strict):
    source: Source = Field(description="`id` d'une puce de l'accomplissement choisi.")
    text: Reformulation


class AchievementChoice(_Strict):
    source: Source = Field(description="`id` de l'accomplissement choisi.")
    title: Source | None = Field(
        description=(
            "`id` de l'intitulé choisi : un des `titles` de cet accomplissement ; "
            "null : intitulé par défaut."
        )
    )
    summary: Reformulation
    bullets: list[BulletChoice] = Field(
        description="Puces gardées (de zéro à toutes, dans l'ordre saisi) ; les autres sont omises."
    )


class LetterParagraph(_Strict):
    text: str = Field(min_length=1)
    sources: Sources


class Draft(_Strict):
    offer_uid: str = Field(min_length=1)
    cv_hash: str = Field(pattern=r"^[0-9a-f]{64}$", description="`cv_hash` du CV de référence.")
    language: Literal["fr", "en"]
    headline: str = Field(min_length=1, description="Titre de la page 1.")
    summary: list[SummaryLine]
    experience: list[ExperienceChoice] = Field(
        description="Lignes d'expérience de la page 1 : de 1 à `experience_max`, sources citées."
    )
    education: list[Source] = Field(
        description="`id` des formations choisies (épinglées incluses)."
    )
    certifications: list[Source] = Field(
        description="`id` des certifications choisies (épinglées incluses)."
    )
    highlights: Highlights
    skills: list[SkillsLine]
    layout: Literal["chronological", "key_first"]
    key_achievements: list[AchievementChoice] = Field(
        description="Section « Expériences clés » ; vide si `layout` vaut `chronological`."
    )
    achievements: list[AchievementChoice]
    letter: list[LetterParagraph] = Field(description="Vide si aucune lettre n'est demandée.")
    gaps: list[str] = Field(description="Compétences manquantes signalées par `match`.")
    rationale: str = Field(
        description="Pourquoi cette présentation et ce choix ; affiché dans le rapport seulement."
    )


class LlmDraft(_Strict):
    """Ce que le LLM rédige : le brouillon sans ce que le code impose (``offer_uid``, ``cv_hash``,
    ``language``, ``letter`` à l'étape 6, ``gaps`` tirés de l'évaluation de ``match``)."""

    headline: str = Field(min_length=1, description="Titre de la page 1.")
    summary: list[SummaryLine]
    experience: list[ExperienceChoice] = Field(
        description="Lignes d'expérience de la page 1 : de 1 à `experience_max`, sources citées."
    )
    education: list[Source] = Field(
        description="`id` des formations choisies (épinglées incluses)."
    )
    certifications: list[Source] = Field(
        description="`id` des certifications choisies (épinglées incluses)."
    )
    highlights: Highlights
    skills: list[SkillsLine]
    layout: Literal["chronological", "key_first"]
    key_achievements: list[AchievementChoice] = Field(
        description="Section « Expériences clés » ; vide si `layout` vaut `chronological`."
    )
    achievements: list[AchievementChoice]
    rationale: str = Field(
        description="Pourquoi cette présentation et ce choix ; affiché dans le rapport seulement."
    )

    def to_draft(
        self, *, offer_uid: str, cv_hash: str, language: Literal["fr", "en"], gaps: list[str]
    ) -> Draft:
        return Draft(
            offer_uid=offer_uid,
            cv_hash=cv_hash,
            language=language,
            letter=[],
            gaps=gaps,
            **self.model_dump(),
        )


class LlmLetter(_Strict):
    """Ce que le LLM rédige pour la lettre : les paragraphes, rien d'autre."""

    letter: list[LetterParagraph] = Field(description="Trois paragraphes (section 5).")


def llm_letter_response_schema() -> dict[str, Any]:
    return strict_schema(inline_refs(LlmLetter.model_json_schema()))


def llm_draft_response_schema() -> dict[str, Any]:
    """Schéma strict du ``response_format`` de la rédaction (références mises à plat)."""
    return strict_schema(inline_refs(LlmDraft.model_json_schema()))


def draft_json_schema() -> dict[str, Any]:
    """Schéma JSON du brouillon (utile au ``response_format`` du LLM)."""
    return Draft.model_json_schema()


def draft_json_schema_text() -> str:
    """Schéma sérialisé de façon stable (clés dans l'ordre de définition, fin de ligne finale)."""
    return json.dumps(draft_json_schema(), indent=2, ensure_ascii=False) + "\n"


def _format_errors(exc: ValidationError) -> str:
    lines = [
        f"  - {'.'.join(str(part) for part in err['loc']) or '(racine)'} : {err['msg']}"
        for err in exc.errors(include_input=False, include_url=False)
    ]
    return "Brouillon invalide :\n" + "\n".join(lines)


def load_draft_text(text: str) -> Draft:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise DraftError(f"JSON invalide (ligne {exc.lineno}, colonne {exc.colno})") from None
    if not isinstance(data, dict):
        raise DraftError("Brouillon invalide : le document doit être un objet JSON")
    try:
        return Draft.model_validate(data)
    except ValidationError as exc:
        raise DraftError(_format_errors(exc)) from None


def load_draft_file(path: Path) -> Draft:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise DraftError(f"Brouillon illisible : {exc.strerror}") from None
    return load_draft_text(text)


def ensure_matches_cv(draft: Draft, cv_hash: str) -> None:
    """Refuse un brouillon écrit pour une autre version du CV de référence (section 6)."""
    if draft.cv_hash != cv_hash:
        raise DraftError(
            "Brouillon refusé : cv_hash différent de celui du CV de référence courant "
            "(régénérer le contexte et le brouillon)"
        )
