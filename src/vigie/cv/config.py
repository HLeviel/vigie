"""Section ``cv`` de ``config/radar.yaml`` (section 11 de la spec ``cv``).

Schéma strict comme le reste de la configuration. Aucun modèle LLM n'est écrit dans le code :
``llm.model`` est obligatoire dès que ``llm.enabled`` est vrai.
"""

from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from vigie.cv.theme import CvTheme
from vigie.match.config import WeightsConfig

DEFAULT_CV_PATH = Path("profile/cv.yaml")
# Identifiant OpenRouter : « fournisseur/modèle » (même forme que pour ``match``).
_MODEL_ID = r"^[^/\s]+/\S+$"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LetterConfig(_Strict):
    enabled: bool = True
    max_words: int = Field(default=250, gt=0)


class CvLlmConfig(_Strict):
    """Rédaction par LLM (lot C2) : OpenRouter, modèle choisi par la configuration."""

    enabled: bool = False
    provider: Literal["openrouter"] = "openrouter"
    model: Annotated[str, Field(pattern=_MODEL_ID)] | None = None
    temperature: float = Field(default=0.2, ge=0, le=2)
    max_tokens: int = Field(default=8000, gt=0)  # par appel ; une réponse coupée est une erreur
    max_tool_calls: int = Field(default=4, ge=0)  # appels de `verifier_brouillon` au plus
    max_total_tokens: int = Field(default=40000, gt=0)  # jetons cumulés au plus sur la boucle

    @model_validator(mode="after")
    def _model_required_when_enabled(self) -> Self:
        if self.enabled and self.model is None:
            raise ValueError("model est obligatoire quand llm.enabled est vrai")
        return self


class CvVerifyConfig(_Strict):
    llm_check: bool = False


class CvEvaluationConfig(_Strict):
    """``vigie cv eval`` : modèles OpenRouter comparés à la sélection sans LLM (spec 12)."""

    models: list[Annotated[str, Field(pattern=_MODEL_ID)]] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique_models(self) -> Self:
        if len(set(self.models)) != len(self.models):
            raise ValueError("models : un modèle ne peut figurer qu'une fois")
        return self


class CvConfig(_Strict):
    enabled: bool = False
    source: Path = DEFAULT_CV_PATH
    language: Literal["auto", "fr", "en"] = "auto"
    # Ordre chronologique de la page 2 : du plus récent au plus ancien par défaut.
    order: Literal["recent_first", "oldest_first"] = "recent_first"
    key_max: int = Field(default=3, gt=0)  # accomplissements au plus dans la section clé
    experience_max: int = Field(default=4, gt=0)  # lignes d'expérience au plus en page 1
    weights: WeightsConfig = Field(default_factory=WeightsConfig)
    letter: LetterConfig = Field(default_factory=LetterConfig)
    llm: CvLlmConfig = Field(default_factory=CvLlmConfig)
    verify: CvVerifyConfig = Field(default_factory=CvVerifyConfig)
    evaluation: CvEvaluationConfig = Field(default_factory=CvEvaluationConfig)
    theme: CvTheme = Field(default_factory=CvTheme)  # niveau 1 du gabarit (section 8)
    template: Path | None = None  # niveau 2 : gabarit .typ du CV (section 8), contrat 1
    letter_template: Path | None = None  # niveau 2 : gabarit .typ de la lettre
    fonts_dir: Path | None = None  # polices .ttf/.otf, relatif au dossier courant comme `source`

    @model_validator(mode="after")
    def _llm_check_needs_llm(self) -> Self:
        if self.verify.llm_check and not self.llm.enabled:
            raise ValueError("verify.llm_check exige llm.enabled")
        return self
